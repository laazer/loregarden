"""The symbol map's content store: one extraction result, written once.

A checkout's file row names a `SymbolMapContent` by key; the symbols hang off
the content. Every worktree seeded from an ancestor used to carry its own copy
of every symbol row, and the live database held 20 copies of each on average.

**The key is a hash of the extraction, not of the source.** Two file rows
share a content exactly when they would have stored the same symbols, so no
extractor version has to be threaded into the key: an extractor that starts
reading a file differently produces a different result and so a different
key, and a row written by the old extractor is never handed out for it.

**A content lives exactly as long as a file row names it.** Every writer that
deletes file rows collects the content ids it released (`DELETE … RETURNING`,
inside the same write transaction) and hands them to `drop_unreferenced`
before it commits. SQLite serialises writers, so a peer cannot point a new
file row at a content between the reference check and the delete. The
`unreferenced_symbol_contents_are_removed` invariant is the detector for a
writer that forgets.

**Two watermarks over that one key.** `SymbolMapFile.content_id` is the FREE
AST pass's watermark: it moves whenever the cheap extractor reads the file
differently. `SymbolMapFile.semantic_content_id` is the expensive pass's, and
records the `content_id` that pass last read the row at. Two independent
watermarks over one hash is what stops a cheap pass laundering an expensive
one as fresh — move `content_id` and the row is AST-fresh and semantically
stale in the same breath. `is_semantically_stale` below is the reader.

**The reader ships before its producer, on purpose.** Nothing in
`server/loregarden/` writes `semantic_content_id`; the semantic pass that will
is lg-code-knowledge-285, still in `backlog`, and a census test
(`test_symbol_map_watermarks.py`) fails the moment a producer appears. The
legacy-miss rule — a NULL watermark is a MISS that fails open to
re-extraction, never a hit — deliberately predates it, so the rule is not
written to match whatever the producer happens to do.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Iterable, Sequence
from datetime import date

from loregarden.models.domain import InvariantReentry
from loregarden.models.domain.symbol_map_tables import (
    SymbolMapContent,
    SymbolMapFile,
    SymbolMapSymbol,
)
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.symbol_map.values import FileExtraction
from sqlalchemy import ColumnElement, delete, exists
from sqlmodel import Session, col, select

#: How many ids one `IN (...)` carries. SQLite caps bound parameters per
#: statement, and a full rebuild releases every content a checkout named.
_CHUNK = 400


def content_key(extraction: FileExtraction) -> str:
    """64 hex characters of sha256 over every stored field of *extraction*.

    Order-preserving over the symbols: the extractors walk a file in source
    order, so the same input yields the same list, and two orders of one set
    would cost a duplicate row, never a wrong answer.
    """
    payload = [
        extraction.language.value,
        extraction.extractor_tier.value,
        extraction.parse_status.value,
        extraction.parse_error,
        [
            [s.name, s.qualified_name, s.kind.value, s.line, s.parent, s.fingerprint]
            for s in extraction.symbols
        ],
    ]
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def is_semantically_stale(row: SymbolMapFile) -> bool:
    """Whether the expensive semantic pass needs to read *row* again.

    A leaf over ONE row: no session, no partition, no I/O. The question is
    entirely answered by the two watermarks the row already carries, and a
    reader that reached for anything else would be a reader that could fail.

    Three misses, one answer. The watermark is a miss when it is absent
    (NULL — a row written before the column existed, or one the semantic pass
    has never read), when it is empty (`""` — representable because the column
    takes no default, and not a key this vocabulary mints), and when it names
    ANOTHER content (the free AST pass moved `content_id` underneath it). All
    three are stale, which is the fail-OPEN direction: the cost of an
    unnecessary re-extraction is one pass, and the cost of a false fresh is an
    expensive result served for source the pass never read.

    Compared verbatim. `content_key` returns `hexdigest()`, which is always
    lowercase and never padded, so a value differing in case or in whitespace
    was not written by this vocabulary and names nothing this build can match
    — normalising it would invent a second spelling of a key and turn an
    unreadable watermark into a confident fresh.
    """
    watermark = row.semantic_content_id
    if not watermark:
        return True
    return watermark != row.content_id


def _chunks(values: Iterable[str]) -> Iterable[list[str]]:
    ordered = sorted(set(values))
    for start in range(0, len(ordered), _CHUNK):
        yield ordered[start : start + _CHUNK]


def write_contents(session: Session, extractions: Iterable[FileExtraction]) -> dict[int, str]:
    """Store each extraction not already stored; return its key by `id()`.

    Called inside the caller's write transaction, after its deletes. The
    existence check is read in that transaction, so a content a peer wrote
    and committed a moment ago is reused rather than collided with.
    """
    by_key: dict[str, FileExtraction] = {}
    keys: dict[int, str] = {}
    for extraction in extractions:
        key = content_key(extraction)
        keys[id(extraction)] = key
        by_key.setdefault(key, extraction)

    stored: set[str] = set()
    for chunk in _chunks(by_key):
        stored.update(
            session.exec(
                select(SymbolMapContent.id).where(col(SymbolMapContent.id).in_(chunk))
            ).all()
        )

    fresh = {key: extraction for key, extraction in by_key.items() if key not in stored}
    session.add_all(
        SymbolMapContent(
            id=key,
            language=extraction.language,
            extractor_tier=extraction.extractor_tier,
            parse_status=extraction.parse_status,
            parse_error=extraction.parse_error,
        )
        for key, extraction in fresh.items()
    )
    # Contents before the symbols and file rows that reference them: the
    # foreign keys are plain strings, so the unit of work cannot order them.
    session.flush()
    session.add_all(
        SymbolMapSymbol(
            content_id=key,
            name=symbol.name,
            qualified_name=symbol.qualified_name,
            kind=symbol.kind,
            line=symbol.line,
            parent=symbol.parent,
            fingerprint=symbol.fingerprint,
        )
        for key, extraction in fresh.items()
        for symbol in extraction.symbols
    )
    return keys


def semantic_watermarks(
    session: Session, partition_id: str, paths: Collection[str] | None = None
) -> dict[str, str]:
    """The semantic watermark each of *paths* currently carries, where it has one.

    Read BEFORE a writer drops those rows, so the value can be put back on the
    row that replaces them. Rows with no watermark are left out: today that is
    every row (the producer is lg-code-knowledge-285), so this costs one
    SELECT returning nothing.

    *paths* `None` means the whole partition, which is the full build's scope.
    """
    conditions: list[ColumnElement[bool]] = [
        col(SymbolMapFile.partition_id) == partition_id,
        col(SymbolMapFile.semantic_content_id).is_not(None),
    ]
    if paths is None:
        rows = session.exec(
            select(SymbolMapFile.path, SymbolMapFile.semantic_content_id).where(*conditions)
        ).all()
        return {path: value for path, value in rows if value}
    carried: dict[str, str] = {}
    for chunk in _chunks(paths):
        rows = session.exec(
            select(SymbolMapFile.path, SymbolMapFile.semantic_content_id).where(
                *conditions, col(SymbolMapFile.path).in_(chunk)
            )
        ).all()
        carried.update({path: value for path, value in rows if value})
    return carried


def carry_semantic_watermarks(
    session: Session, partition_id: str, watermarks: dict[str, str]
) -> None:
    """Put each watermark back on the row that replaced the one it came from.

    The free AST pass re-mints a changed path's row — `apply_extractions`
    deletes and inserts rather than updating — so without this, every cheap
    re-read would silently throw away an expensive pass's record of what it
    last looked at. The watermark is a fact about the FILE and about the
    semantic pass, not about the AST pass's generation, and the row it lands
    on reads semantically stale anyway (its `content_id` moved), which is the
    point: AST-fresh and semantically stale at once.

    One driver-level `executemany` rather than a statement per path: this runs
    inside the write transaction that publishes a generation, and on a full
    build the set is the whole repository, so a round trip per row would put
    the repository's width inside the one short transaction SQLite serialises
    every other writer behind.

    It is NOT written this way to stay out of the census — the earlier version
    of this docstring claimed that and was wrong (review round 2, item A4).
    `_columns_written_at` reads `.values(semantic_content_id=…)` as a write
    just as it reads this UPDATE, and either way `_writing_sites` attributes it
    to this function, which `CARRY_SITES` exempts by name. The census tells a
    carry from a mint by the NAME doing it, not by the shape it is written in.

    Called inside the caller's write transaction, after the new rows flush.
    """
    if not watermarks:
        return
    session.connection().exec_driver_sql(
        "UPDATE symbol_map_checkout_files SET semantic_content_id = ? "
        "WHERE partition_id = ? AND path = ?",
        [(value, partition_id, path) for path, value in sorted(watermarks.items())],
    )


def release_files(session: Session, *conditions: ColumnElement[bool]) -> set[str]:
    """Delete the file rows matching *conditions*; return the contents they named."""
    rows = session.execute(
        delete(SymbolMapFile).where(*conditions).returning(col(SymbolMapFile.content_id))
    ).all()
    return {row[0] for row in rows}


def _referenced(table_column: ColumnElement[str]) -> ColumnElement[bool]:
    return exists().where(SymbolMapFile.content_id == table_column)


def drop_unreferenced(session: Session, content_ids: Collection[str]) -> int:
    """Delete each of *content_ids* that no file row names, symbols first.

    The reference check is part of each DELETE, so a content that was
    released and named again in the same transaction (a file re-read with no
    change) is kept rather than deleted and written back.
    """
    dropped = 0
    for chunk in _chunks(content_ids):
        session.execute(
            delete(SymbolMapSymbol).where(
                col(SymbolMapSymbol.content_id).in_(chunk),
                ~_referenced(SymbolMapSymbol.content_id),
            )
        )
        result = session.execute(
            delete(SymbolMapContent)
            .where(col(SymbolMapContent.id).in_(chunk), ~_referenced(SymbolMapContent.id))
            .returning(col(SymbolMapContent.id))
        )
        dropped += len(result.all())
    return dropped


# -- the re-entry detector -----------------------------------------------------


def unreferenced_contents(session: Session) -> list[Violation]:
    """Every content no file row names."""
    ids = session.exec(select(SymbolMapContent.id).where(~_referenced(SymbolMapContent.id))).all()
    return [
        Violation(
            subject_id=content_id,
            ticket_id=None,
            entered_at=None,
            detail=f"symbol map content {content_id[:12]} is named by no checkout file",
        )
        for content_id in ids
    ]


def repair_unreferenced(session: Session, violations: Sequence[Violation]) -> int:
    dropped = drop_unreferenced(session, [violation.subject_id for violation in violations])
    session.commit()
    return dropped


UNREFERENCED_SYMBOL_CONTENTS_ARE_REMOVED = Invariant(
    name="unreferenced_symbol_contents_are_removed",
    ticket="lg-workflow-integrity-3070",
    statement="every stored symbol map content is named by at least one checkout file",
    detect=unreferenced_contents,
    repair=repair_unreferenced,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 8),
    prevented_by=(
        "server/tests/test_symbol_map_contents.py::"
        "test_every_writer_that_drops_file_rows_drops_the_contents_it_released"
    ),
)
