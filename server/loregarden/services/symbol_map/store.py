"""The symbol map's only database writer, and its three readers.

A build is a FULL replace of one checkout's partition, and the order is the
whole point: every row is computed BEFORE a single old row is deleted, in one
transaction. The other order turns a transient read failure into a map that
is gone, which is worse than a map that is one commit stale.

`apply_extractions` is the package's ONLY place that mints a `SymbolMapFile`
(and, through `contents.write_contents`, a `SymbolMapSymbol`), and a full build is the special case of it where the
changed set is every tracked path and the deleted set is empty. Two loops is
the shape where a later extractor change reaches the build and misses the
incremental refresh — and nothing fails, because both still produce rows.

Nothing here shells git. `sources` is the package's single process seam and
hands this module the paths and the sha.

The interpreter guard fires FIRST, before anything is read or written.
`ast.parse` is only as new as the running interpreter — seven files in
`server/loregarden` fail under system 3.9 and parse clean under 3.11, and
this repo's hook scripts run under 3.9. A build on the wrong interpreter
would succeed, report a plausible row count, and lose whole modules; the
consumer whose entire contract is an honest NOT-FOUND would then report a
confident one.
"""

from __future__ import annotations

import difflib
import math
import os
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from time import perf_counter
from typing import Generic, TypeVar

from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.symbol_map_enums import (
    ExtractorTier,
    Freshness,
    MapOutcome,
    ParseStatus,
    SourceLanguage,
    SymbolKind,
)
from loregarden.models.domain.symbol_map_tables import (
    SymbolMapContent,
    SymbolMapFile,
    SymbolMapPartition,
    SymbolMapSymbol,
)
from loregarden.services import derived_index_generation
from loregarden.services.symbol_map import contents
from loregarden.services.symbol_map.checkout_identity import identify
from loregarden.services.symbol_map.extract import extract
from loregarden.services.symbol_map.freshness import MapStatus, partition_for, status_for
from loregarden.services.symbol_map.sources import head_sha, tracked_files
from loregarden.services.symbol_map.values import (
    FileExtraction,
    UnparsedFile,
    detect,
    tier_for,
)
from pydantic import BaseModel, ConfigDict
from sqlalchemy import ColumnElement
from sqlmodel import Session, col, select

T = TypeVar("T")

#: How many paths one `IN (...)` carries. SQLite caps bound parameters per
#: statement, and a refresh seeded three commits behind can name more paths
#: than the warm case ever does.
_PATH_CHUNK = 400

#: `server/pyproject.toml` says `requires-python = ">=3.11"`.
_REQUIRED_PYTHON = (3, 11)

#: `difflib.get_close_matches`' own defaults. The two are coupled: the SQL
#: window below is derived from the cutoff, so changing one changes the other.
_CUTOFF = 0.6
_DEFAULT_LIMIT = 5

#: Select only the name column, and only the names whose length could possibly
#: reach the cutoff. `ratio = 2M/(L+n) <= 2*min(L,n)/(L+n)`, so a name outside
#: `[ceil(3L/7), floor(7L/3)]` cannot score 0.6 and can never have been a
#: suggestion: the window is provably lossless, not merely a good guess. No
#: symbol row is ever selected and the partition is never materialised.
_SUGGEST_SQL = (
    "SELECT DISTINCT s.name FROM symbol_map_checkout_files f "
    "JOIN symbol_map_content_symbols s ON s.content_id = f.content_id "
    "WHERE f.partition_id = ? AND length(s.name) BETWEEN ? AND ?"
)


class InterpreterTooOldError(RuntimeError):
    """The running interpreter is older than the sources it would be parsing."""


class BuildReport(BaseModel):
    """What one build actually did.

    A return value rather than a log line: a count nobody reads cannot tell a
    working build from a silent no-op, and these numbers are the measurement
    this feature has.
    """

    model_config = ConfigDict(frozen=True)

    files_seen: int
    symbol_rows: int
    unsupported_files: int
    parse_failures: int
    elapsed_seconds: float
    head_sha: str
    checkout_identity: str


@dataclass(frozen=True)
class SymbolLocation:
    """One definition site as a value, not as a live ORM row.

    Frozen and detached so a consumer cannot lazy-load through a closed
    session and get an exception where it expected a line number.
    """

    name: str
    qualified_name: str
    kind: SymbolKind
    path: str
    #: **A line number is scoped to the partition's `head_sha` and to nothing
    #: else.** It is valid only read against that commit, it is unstable under
    #: a reformat and under a rename of the file it sits in, and it is NEVER
    #: the identity of the symbol: the `fingerprint` beside it
    #: (lg-code-knowledge-368) is. Anchor a claim on the fingerprint and use
    #: the line to go and look.
    line: int
    parent: str
    extractor_tier: ExtractorTier
    #: `sym1:<32 hex>`, or "" for a tier that produces none (368).
    fingerprint: str = ""


@dataclass(frozen=True)
class MapRead(Generic[T]):
    """Rows and the verdict on whether to trust them, together.

    No public reader returns bare rows. A `map_status()` the caller is
    trusted to call first is a convention; this is a contract. The verdict
    arrives with its own lag attached (lg-code-knowledge-284), so a consumer
    can say how far behind the answer is rather than only that it is stale.
    """

    rows: T
    status: MapStatus

    @property
    def outcome(self) -> MapOutcome:
        """What this read ESTABLISHED, so a consumer cannot collapse the three
        with `if rows:`.

        DERIVED over `(rows, status.freshness)` and deliberately not a field: a
        stored outcome can be written, and a written outcome can disagree with
        the status it was supposed to be computed from — which is the defect
        `MapRead` exists to prevent one layer up, where `map_status()` was a
        convention the caller was trusted to call and this is a contract.

        **Not `RetrievalEmptiness`**: that vocabulary describes a text search
        over a corpus, and a symbol lookup tokenises nothing and has no corpus
        to overlap with, so `NO_TERMS` and `NO_OVERLAP` could never occur here.

        The row this exists for is MATCHES with no rows: the index described
        this commit and the name is not in it, which IS an answer. Under a sha
        mismatch or a build in progress, no rows establishes nothing — an
        absent name under an index describing another commit has said nothing
        about this one — so that lands COULD_NOT_ANSWER rather than ANSWERED.
        """
        if self.status.freshness is Freshness.MATCHES:
            return MapOutcome.ANSWERED
        if self.rows:
            return MapOutcome.DEGRADED
        return MapOutcome.COULD_NOT_ANSWER


def require_a_new_enough_interpreter() -> None:
    """Refuse before anything is read or written on too old an interpreter.

    Public because the incremental refresh fires it too: a warm pass never
    reaches `build_symbol_map`, and parsing modern syntax under 3.9 records
    whole modules as unparseable without raising anything.
    """
    running = ".".join(str(part) for part in sys.version_info[:3])
    if sys.version_info[:2] < _REQUIRED_PYTHON:
        raise InterpreterTooOldError(
            f"the symbol map needs Python 3.11 or newer to parse this repository's "
            f"sources; this interpreter is {running}. Building under an older one "
            f"records modern syntax as unparseable and loses whole modules silently."
        )


def extraction_for(repo_root: Path, path: str) -> FileExtraction:
    """One tracked path's contribution, without ever letting a read escape.

    A file of an unsupported language is NEVER read — which is also why a
    binary path cannot raise a decode error. A supported one is, and git
    lists paths the filesystem will not produce bytes for: a symlink whose
    target is gone, a file without read permission, one deleted since it was
    listed. A read failure is a parse failure, recorded on the row and counted
    on the report; the alternative loses the whole map over one path.
    """
    language = detect(path)
    if language is SourceLanguage.OTHER:
        return FileExtraction(
            language=language,
            extractor_tier=tier_for(language),
            parse_status=ParseStatus.UNSUPPORTED_LANGUAGE,
        )
    try:
        data = (repo_root / path).read_bytes()
    except OSError as exc:
        return FileExtraction(
            language=language,
            extractor_tier=tier_for(language),
            parse_status=ParseStatus.PARSE_FAILED,
            parse_error=str(exc) or type(exc).__name__,
        )
    return extract(path, data)


def build_symbol_map(session: Session, workspace_id: str, repo_root: Path) -> BuildReport:
    """Build this checkout's map and return what it measured.

    *repo_root* is explicit and the package never reads the workspace's
    recorded path. One derivation, at the top of the request: the identity,
    the git calls and the file reads all take this same root, so a build
    invoked from a linked checkout cannot store that checkout's identity over
    the primary's line numbers.
    """
    require_a_new_enough_interpreter()
    started = perf_counter()

    sha = head_sha(repo_root)
    identity = identify(repo_root)
    resolved_root = os.path.realpath(repo_root)

    # Everything is extracted before anything is deleted (AC2/AC5.8).
    extractions = [(path, extraction_for(repo_root, path)) for path in tracked_files(repo_root)]

    stamped_at = utcnow()
    partition = partition_for(session, workspace_id, repo_root)
    if partition is None:
        partition = SymbolMapPartition(
            workspace_id=workspace_id,
            checkout_identity=identity,
            checkout_root=resolved_root,
            head_sha=sha,
            built_at=stamped_at,
        )
    else:
        partition.checkout_root = resolved_root
    apply_extractions(
        session,
        partition,
        extractions,
        deleted=(),
        sha=sha,
        stamped_at=stamped_at,
        replace_everything=True,
    )

    symbol_rows = [symbol for _, extraction in extractions for symbol in extraction.symbols]
    statuses = [extraction.parse_status for _, extraction in extractions]
    return BuildReport(
        files_seen=len(extractions),
        symbol_rows=len(symbol_rows),
        unsupported_files=statuses.count(ParseStatus.UNSUPPORTED_LANGUAGE),
        parse_failures=statuses.count(ParseStatus.PARSE_FAILED),
        elapsed_seconds=perf_counter() - started,
        head_sha=sha,
        checkout_identity=identity,
    )


def _drop_paths(session: Session, partition_id: str, paths: set[str]) -> set[str]:
    """Remove the file row for each of *paths*; return the contents they named.

    The rows are matched by a predicate inside the write transaction rather
    than by ids read into Python first. A SELECT run before the transaction
    reads whatever a peer refresh had committed a moment earlier, deletes ids
    that peer has already replaced, and then collides on
    `uq_symbol_map_checkout_file_path` when it inserts its own.
    """
    released: set[str] = set()
    ordered = sorted(paths)
    for start in range(0, len(ordered), _PATH_CHUNK):
        chunk = ordered[start : start + _PATH_CHUNK]
        released |= contents.release_files(
            session,
            SymbolMapFile.partition_id == partition_id,
            col(SymbolMapFile.path).in_(chunk),
        )
    return released


def apply_extractions(
    session: Session,
    partition: SymbolMapPartition,
    extractions: Sequence[tuple[str, FileExtraction]],
    *,
    deleted: Iterable[str],
    sha: str,
    stamped_at: datetime,
    replace_everything: bool = False,
) -> None:
    """Write one generation of rows for *extractions*, in ONE transaction.

    The package's single row-minting site (the full build and the incremental
    refresh are both this function), and the single place the partition's sha
    advances. Deletes come first and the commit comes last, so a failure
    anywhere in between leaves the OLD rows intact — never a file row with
    zero symbols.

    `replace_everything` is the full build: every row of the partition goes,
    including paths the tree no longer has. The incremental caller names its
    own paths instead, so a file nobody touched keeps its row AND its id,
    which is the only thing that distinguishes a refresh from a rebuild
    wearing the right return value.
    """
    # Read before the deletes below, and put back after the inserts: a row
    # this pass re-mints keeps the watermark the EXPENSIVE pass left on it,
    # because dropping a path's row to write its new AST reading is not a
    # reason to forget what the semantic pass last read. Nothing writes that
    # column yet, so this is one SELECT returning nothing until 285 lands.
    carried = contents.semantic_watermarks(
        session,
        partition.id,
        None if replace_everything else {path for path, _ in extractions},
    )
    if replace_everything:
        released = contents.release_files(session, SymbolMapFile.partition_id == partition.id)
    else:
        released = _drop_paths(
            session, partition.id, {path for path, _ in extractions} | set(deleted)
        )

    partition.head_sha = sha
    partition.built_at = stamped_at
    # The generation these rows are being written under, stamped in the same
    # transaction that writes them. This is the package's single row-minting
    # site, so stamping here covers the full build and the incremental pass
    # at once; a partition at another generation never reaches the
    # incremental arm (`refresh.refresh_symbol_map` sends it to a full build),
    # so this can never re-stamp rows nobody re-read.
    partition.index_generation = derived_index_generation.SYMBOL_MAP_PARTITION_GENERATION
    # Cleared in the same transaction that writes the rows, so BUILDING ends
    # exactly when the index it describes becomes readable.
    partition.refresh_started_at = None
    session.add(partition)
    # The file rows carry `partition_id` as a plain string rather than through
    # a relationship, so the unit of work does not know the partition must be
    # inserted first; without this the foreign key fails on a first build.
    session.flush()

    keys = contents.write_contents(session, (extraction for _, extraction in extractions))
    session.add_all(
        SymbolMapFile(
            partition_id=partition.id,
            path=path,
            content_id=keys[id(extraction)],
            # A FAILED extraction is not watermarked (lg-code-knowledge-1146,
            # criterion 6). `indexed_sha=sha` is the claim "this path is
            # indexed as of this commit", and a read that did not happen has
            # indexed nothing: `extraction_for`'s own docstring names the
            # transient cases it folds into PARSE_FAILED — a file deleted but
            # not yet committed as deleted, a symlink whose target is gone —
            # and stamping those cached a transient failure as the answer for
            # this commit, forever, because the incremental refresh only ever
            # re-read git's changed set. `""` is what `refresh._retryable`
            # selects on, and no reader outside this package consults either
            # column.
            #
            # An UNSUPPORTED_LANGUAGE row IS stamped. That is a DECLINE, not a
            # failure — the file is never read at all — and a decline that
            # re-queued on every refresh would be a per-refresh cost nobody
            # asked for.
            #
            # Only the sha is withheld. `index_built_at` is NOT NULL with no
            # absent value, and a timestamp beside an empty sha names no
            # commit, so inventing an epoch here would be a fabricated claim
            # where "" is already an honest one.
            indexed_sha="" if extraction.parse_status is ParseStatus.PARSE_FAILED else sha,
            index_built_at=stamped_at,
        )
        for path, extraction in extractions
    )
    # Last, so a content this pass released and named again is kept.
    session.flush()
    contents.carry_semantic_watermarks(session, partition.id, carried)
    contents.drop_unreferenced(session, released)
    session.commit()


def parse_failed_paths(session: Session, partition_id: str) -> set[str]:
    """The paths of one partition whose last extraction FAILED to parse.

    The retry set (lg-code-knowledge-1146, criterion 6), and the reason it is
    keyed on `parse_status` rather than on the watermark being behind: the rows
    already in this state were written BEFORE the withheld stamp above, so they
    carry `indexed_sha == head_sha` and are not behind at all. A predicate on
    the sha would never select them and the state would need a migration to
    clear; this one repairs them on the next refresh with no migration.

    PARSE_FAILED only. UNSUPPORTED_LANGUAGE is a decline and must not re-queue.
    """
    rows = session.exec(
        select(SymbolMapFile.path)
        .join(SymbolMapContent, col(SymbolMapContent.id) == SymbolMapFile.content_id)
        .where(
            SymbolMapFile.partition_id == partition_id,
            SymbolMapContent.parse_status == ParseStatus.PARSE_FAILED,
        )
    ).all()
    return set(rows)


def locations_where(
    session: Session, partition_id: str, *conditions: ColumnElement[bool]
) -> list[SymbolLocation]:
    """Every symbol of one partition matching *conditions*, located.

    One query: the symbol, the path of each of this partition's files that
    names its content, and the content's tier. A content shared by two paths
    of one checkout is two locations, as it would be if each path had its own
    rows.
    """
    rows = session.exec(
        select(SymbolMapSymbol, SymbolMapFile.path, SymbolMapContent.extractor_tier)
        .join(SymbolMapFile, col(SymbolMapFile.content_id) == SymbolMapSymbol.content_id)
        .join(SymbolMapContent, col(SymbolMapContent.id) == SymbolMapSymbol.content_id)
        .where(SymbolMapFile.partition_id == partition_id, *conditions)
    ).all()
    return [
        SymbolLocation(
            name=symbol.name,
            qualified_name=symbol.qualified_name,
            kind=symbol.kind,
            path=path,
            line=symbol.line,
            parent=symbol.parent,
            extractor_tier=tier,
            fingerprint=symbol.fingerprint,
        )
        for symbol, path, tier in rows
    ]


def qualified_names(session: Session, partition_id: str) -> set[str]:
    """Every qualified name one partition holds."""
    return set(
        session.exec(
            select(SymbolMapSymbol.qualified_name)
            .join(SymbolMapFile, col(SymbolMapFile.content_id) == SymbolMapSymbol.content_id)
            .where(SymbolMapFile.partition_id == partition_id)
        ).all()
    )


def definitions_for(
    session: Session, workspace_id: str, repo_root: Path, name: str
) -> MapRead[list[SymbolLocation]]:
    """Every definition site for a bare *name*, ordered by (path, line).

    Deterministic and unranked: with no edges in the schema a ranker would
    ship a constant sort key, so 282 and 283 own ranking instead.
    """
    partition = partition_for(session, workspace_id, repo_root)
    if partition is None:
        return MapRead(rows=[], status=status_for(session, repo_root, None))
    locations = sorted(
        locations_where(session, partition.id, SymbolMapSymbol.name == name),
        key=lambda location: (location.path, location.line),
    )
    return MapRead(rows=locations, status=status_for(session, repo_root, partition))


def outline_for(
    session: Session, workspace_id: str, repo_root: Path, path: str
) -> MapRead[list[SymbolLocation]]:
    """Every symbol recorded for one repo-relative path, ordered by line."""
    partition = partition_for(session, workspace_id, repo_root)
    if partition is None:
        return MapRead(rows=[], status=status_for(session, repo_root, None))
    status = status_for(session, repo_root, partition)
    locations = sorted(
        locations_where(session, partition.id, SymbolMapFile.path == path),
        key=lambda location: location.line,
    )
    return MapRead(rows=locations, status=status)


def unparsed_files(
    session: Session, workspace_id: str, repo_root: Path
) -> MapRead[list[UnparsedFile]]:
    """Every file the index holds no symbols for, ordered by path.

    The enumeration this package provides so no consumer walks
    `SymbolMapFile` itself. A hand-rolled walk can list the rows but cannot
    report what the index is *missing*, which is why this returns a `MapRead`
    like every other reader: the defect list arrives with the freshness and
    the parse coverage of the index it was read from.

    Both reasons a file has no symbols are returned, not only the failures. A
    list of failures alone would make `parse_status` a constant on every row.
    """
    partition = partition_for(session, workspace_id, repo_root)
    if partition is None:
        return MapRead(rows=[], status=status_for(session, repo_root, None))
    # The parse outcome lives on the shared content row, not the checkout's file
    # row: one extraction is stored once and named by every file that produced it.
    rows = session.exec(
        select(SymbolMapFile.path, SymbolMapContent)
        .join(SymbolMapContent, col(SymbolMapContent.id) == SymbolMapFile.content_id)
        .where(
            SymbolMapFile.partition_id == partition.id,
            col(SymbolMapContent.parse_status) != ParseStatus.PARSED,
        )
    ).all()
    # Sorted explicitly, like every other reader here: an unordered
    # enumeration would make a diff of two reports show phantom changes the
    # first time SQLite picked a different plan.
    unparsed = sorted(
        (
            UnparsedFile(
                path=path,
                language=content.language,
                parse_status=content.parse_status,
                parse_error=content.parse_error,
            )
            for path, content in rows
        ),
        key=lambda row: row.path,
    )
    return MapRead(rows=unparsed, status=status_for(session, repo_root, partition))


def _length_window(length: int) -> tuple[int, int]:
    """The lossless length window for a query of *length* at cutoff 0.6."""
    return math.ceil(3 * length / 7), (7 * length) // 3


def suggest_names(
    session: Session,
    workspace_id: str,
    repo_root: Path,
    name: str,
    limit: int = _DEFAULT_LIMIT,
) -> MapRead[list[str]]:
    """The closest existing names to *name*, for catching invented identifiers.

    The narrowing happens in SQL, over the name column alone and under the
    provably lossless window above, so answering does not load the map.
    """
    partition = partition_for(session, workspace_id, repo_root)
    if partition is None:
        return MapRead(rows=[], status=status_for(session, repo_root, None))
    shortest, longest = _length_window(len(name))
    candidates = sorted(
        row[0]
        for row in session.connection()
        .exec_driver_sql(_SUGGEST_SQL, (partition.id, shortest, longest))
        .fetchall()
    )
    matches = difflib.get_close_matches(name, candidates, limit, _CUTOFF)
    return MapRead(rows=matches, status=status_for(session, repo_root, partition))
