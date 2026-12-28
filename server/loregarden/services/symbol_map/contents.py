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
