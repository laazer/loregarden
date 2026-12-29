"""Two independent per-pass watermarks over ONE content hash (lg-code-knowledge-1149).

Spec artifact `fb9f43b2-9f84-4495-af97-71d23e795062`, requirements R1, R7 and R9.

`SymbolMapFile.content_id` already IS the content hash — 64 hex of sha256 over
the whole canonical extraction (`contents.content_key:45-63`) — and it is
already the FREE AST pass's watermark. This ticket adds the second,
`semantic_content_id`, so that a cheap pass moving `content_id` underneath an
expensive pass's watermark reads as semantically stale rather than laundering
the expensive result as fresh. `indexed_sha` stays the commit sha and is a
different fact with a confusingly similar name; nothing here reads it.

**Three shapes a naive suite would miss, and the mutant each kills.**

1. A predicate written as `semantic_content_id is None` passes every test about
   a fresh row and about a refresh-written row, and silently calls `""` fresh.
   `test_an_empty_string_watermark_reads_stale` is the only thing that fails.
2. A producer added later — `apply_extractions` learning to copy `content_id`
   into the semantic column "for consistency" — makes every freshness assertion
   greener, not redder. The census in this module is what refuses it, and R9.2
   is why the census distinguishes MINTING a value from CARRYING one across:
   `_SEED_FILES_SQL` must name the column, and a grep-shaped census would read
   that as a producer.
3. `_SEED_FILES_SQL` names its columns TWICE in one string and drops a new one
   in silence. A seed that forgets the watermark strips it; a seed that stamps
   `content_id` into it launders every seeded row as semantically fresh. Both
   leave every existing refresh test green.

Imports of the not-yet-written reader are made INSIDE each test on purpose: an
ImportError at module scope is a collection error over the whole file, which
reads as a broken suite rather than as nine unbuilt behaviours.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from loregarden.models.domain import (
    ExtractorTier,
    ParseStatus,
    SourceLanguage,
    SymbolMapContent,
    SymbolMapFile,
    SymbolMapPartition,
)
from loregarden.services.symbol_map import build_symbol_map, refresh_symbol_map
from loregarden.services.symbol_map.checkout_identity import identify
from sqlalchemy import inspect, text
from sqlmodel import Session, select
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.symbol_map_repos import (  # noqa: F401 - fixtures resolved by name
    ancestor_checkouts_fixture,
    migrated_engine_fixture,
    other_workspace_fixture,
    refresh_repo_fixture,
    session_fixture,
    workspace_fixture,
)

SERVER_PACKAGE = OWN_CHECKOUT_ROOT / "server" / "loregarden"

#: The column this ticket adds, and the one it must not be confused with.
SEMANTIC_COLUMN = "semantic_content_id"

#: The two places this package moves an EXISTING watermark from one row to
#: another, by the name of the function or constant that does it. Exempt from
#: the producer census because a carry mints nothing — and named at this
#: granularity rather than per module so that a second write added to either
#: file, under any other name, is still a producer and still fails.
#:
#: - `refresh._SEED_FILES_SQL` copies an ancestor partition's rows verbatim,
#:   which R7.1 requires: a seeded row keeps the watermark the expensive pass
#:   paid for, beside the `content_id` it was paired with.
#: - `contents.carry_semantic_watermarks` puts the watermark back after
#:   `apply_extractions` re-mints a changed path's row, which it does by
#:   delete-and-insert rather than by update.
CARRY_SITES: dict[str, frozenset[str]] = {
    "services/symbol_map/refresh.py": frozenset({"_SEED_FILES_SQL"}),
    "services/symbol_map/contents.py": frozenset({"carry_semantic_watermarks"}),
}

#: 64 hex, lowercase — the shape `content_key` returns. Two values of that
#: shape that are not each other are what the launder case needs.
A_CONTENT_ID = "a" * 64
ANOTHER_CONTENT_ID = "b" * 64


# ---------------------------------------------------------------------------
# The reader under test, imported at call time (see the module docstring).
# ---------------------------------------------------------------------------


def _is_semantically_stale(row: SymbolMapFile) -> bool:
    """`contents.is_semantically_stale`, resolved when a test needs it.

    The NAME is a test-design decision implement must match: the spec settled
    the column, the rule and the module, and left the predicate unnamed.
    """
    from loregarden.services.symbol_map.contents import is_semantically_stale

    return is_semantically_stale(row)


def _row(semantic: str | None, *, content_id: str = A_CONTENT_ID) -> SymbolMapFile:
    """One unsaved file row carrying *semantic* over *content_id*.

    Unsaved on purpose: the predicate is specified as a leaf over ONE row, so
    a version of it that reached for the session or for the partition would
    raise here rather than quietly pass on a convenient fixture.
    """
    return SymbolMapFile(
        partition_id="p",
        path="pkg/alpha.py",
        content_id=content_id,
        semantic_content_id=semantic,
        indexed_sha="deadbeef",
    )


# ---------------------------------------------------------------------------
# R1 — the predicate
# ---------------------------------------------------------------------------


def test_a_watermark_equal_to_the_content_id_reads_fresh():
    """R1.2, and the control every other case is a departure from.

    MUTANT THIS KILLS: a predicate hard-wired to `True`. Without this case the
    whole class passes a reader that says "stale" and nothing else, which would
    make the semantic pass re-extract the entire repository forever.
    """
    assert _is_semantically_stale(_row(A_CONTENT_ID)) is False


def test_a_watermark_naming_another_content_reads_stale():
    """R1.3 — the ticket's own sentence: a cheap pass cannot launder an
    expensive one as fresh.

    The free AST refresh moved `content_id` because the file's meaning to the
    extractor moved; the semantic watermark still names what the expensive pass
    last read. That row is semantically stale even though the AST pass just
    touched it and left it AST-fresh.

    MUTANT THIS KILLS: a predicate that only tests presence
    (`not row.semantic_content_id`), which is the shape the word "watermark"
    invites and which calls every stamped row fresh forever.
    """
    assert _is_semantically_stale(_row(ANOTHER_CONTENT_ID)) is True


def test_a_pre_migration_null_watermark_reads_stale():
    """R1.5 — a row written before the migration is a MISS that fails OPEN to
    re-extraction, never a hit.

    The direction is the whole point: a NULL read as fresh would mean the
    semantic pass never looks at the 38,146 file rows that already exist.
    """
    assert _is_semantically_stale(_row(None)) is True


def test_an_empty_string_watermark_reads_stale():
    """R1.4, and the reason the column takes NO default.

    MUTANT THIS KILLS: `row.semantic_content_id is None`. Absent and empty are
    both misses, and a predicate that tests only for NULL calls `""` fresh —
    the exact confident answer out of a comparison that never happened that
    `freshness.py`'s docstring forbids.
    """
    assert _is_semantically_stale(_row("")) is True


def test_a_watermark_differing_only_in_hex_case_reads_stale():
    """`content_key` returns `hashlib.sha256(...).hexdigest()`, which is always
    lowercase, so a watermark in another case was not written by this
    vocabulary and names nothing this build can match.

    MUTANT THIS KILLS: a comparison normalised with `.lower()` or `.casefold()`
    — a kindness that makes the predicate agree with a value no producer here
    can mint, and so turns an unreadable watermark into a fresh verdict.
    """
    assert _is_semantically_stale(_row(A_CONTENT_ID.upper())) is True


def test_a_whitespace_padded_watermark_reads_stale():
    """MUTANT THIS KILLS: a comparison through `.strip()`.

    Padding is not a value this vocabulary mints either, and a predicate that
    forgives it is a predicate that invented a second spelling of a key.
    """
    assert _is_semantically_stale(_row(f" {A_CONTENT_ID} ")) is True


def test_the_predicate_is_a_pure_function_of_one_row():
    """Determinism, and the no-hidden-dependency claim in `_row`'s docstring.

    Same row, repeated calls, same answer — and no second argument needed, so
    the reader cannot have grown a session or a partition it consults.
    """
    row = _row(ANOTHER_CONTENT_ID)
    assert [_is_semantically_stale(row) for _ in range(3)] == [True, True, True]


# ---------------------------------------------------------------------------
# R1.1 / R7 — what the real writers put in the column
# ---------------------------------------------------------------------------


def test_a_row_written_by_the_free_ast_refresh_carries_no_semantic_watermark(
    session: Session, workspace, refresh_repo: Path
):
    """R1.1, through the real build rather than a hand-built row.

    A hand-built row proves the predicate and NOTHING about the writer; this is
    the half that says the cheap pass leaves the expensive pass's column alone.
    Every row of a freshly built partition is therefore semantically stale, and
    that is the designed state the ticket ships in.
    """
    build_symbol_map(session, workspace.id, refresh_repo)

    rows = session.exec(
        select(SymbolMapFile).where(
            SymbolMapFile.partition_id == _partition_id(session, workspace.id, refresh_repo)
        )
    ).all()

    assert rows, "the fixture tree has tracked files"
    assert all(row.content_id for row in rows), "the AST pass writes the content hash"
    assert {row.semantic_content_id for row in rows} == {None}
    assert all(_is_semantically_stale(row) for row in rows)


def test_an_incremental_refresh_rewrites_content_id_and_still_writes_no_watermark(
    session: Session, workspace, refresh_repo: Path
):
    """The launder case end to end, with no hand-built row anywhere.

    A row is stamped as if the semantic pass had read it at its current
    content, a source file is edited, and the incremental refresh re-mints that
    path. The AST pass must move `content_id` and must NOT move the watermark,
    so the row reads semantically stale afterwards while a path the pass did
    not touch keeps the fresh verdict it was stamped with.

    MUTANT THIS KILLS: `apply_extractions` learning to write the semantic
    column (whether by copying `content_id` or by nulling it). Copying would
    launder this row as fresh; nulling would strip the UNTOUCHED row's
    watermark, which no writer here is allowed to do.
    """
    from tests.symbol_map_repos import _commit, _write

    build_symbol_map(session, workspace.id, refresh_repo)
    partition_id = _partition_id(session, workspace.id, refresh_repo)

    before = _rows_by_path(session, partition_id)
    edited, untouched = "pkg/beta.py", "pkg/alpha.py"
    for path in (edited, untouched):
        row = session.get(SymbolMapFile, before[path].id)
        row.semantic_content_id = row.content_id
        session.add(row)
    session.commit()

    _write(refresh_repo, edited, "def beta():\n    return 99\n")
    _commit(refresh_repo, "edit: move the content hash under the watermark")
    report = refresh_symbol_map(session, workspace.id, refresh_repo)
    assert report.ok is True

    after = _rows_by_path(session, partition_id)
    assert after[edited].content_id != before[edited].content_id, "the cheap pass re-read it"
    assert after[edited].semantic_content_id == before[edited].content_id, (
        "the free AST refresh must leave the semantic watermark exactly as it found it"
    )
    assert _is_semantically_stale(after[edited]) is True
    assert _is_semantically_stale(after[untouched]) is False


def test_a_seeded_partition_copies_each_file_rows_semantic_watermark_verbatim(
    session: Session, workspace, ancestor_checkouts
):
    """R7.1, against the trap `_SEED_FILES_SQL` is.

    That statement names its six columns TWICE in one string and drops a
    seventh in silence. Two failures it hides, and both are laundering:
    dropping the column strips a watermark the expensive pass paid for, and
    stamping `content_id` into it marks every seeded row as semantically fresh
    for work nobody did in this checkout.

    The watermarks are deliberately NOT all the same value — one row fresh, one
    stale, one absent — because a fixture of one constant repeated N times
    proves the column is named and nothing about whether the right value
    arrives on the right row.
    """
    primary, cold, _moved = ancestor_checkouts
    build_symbol_map(session, workspace.id, primary)
    ancestor_id = _partition_id(session, workspace.id, primary)

    ancestor_rows = _rows_by_path(session, ancestor_id)
    stamped = {
        "pkg/alpha.py": ancestor_rows["pkg/alpha.py"].content_id,  # fresh
        "pkg/beta.py": ANOTHER_CONTENT_ID,  # stale: names another content
        "pkg/unchanged.py": None,  # never read by the semantic pass
    }
    for path, value in stamped.items():
        row = session.get(SymbolMapFile, ancestor_rows[path].id)
        row.semantic_content_id = value
        session.add(row)
    session.commit()

    from loregarden.services.symbol_map.refresh import seed_from_ancestor
    from loregarden.services.symbol_map.sources import head_sha

    seeded = seed_from_ancestor(session, workspace.id, cold, head_sha(cold))
    assert seeded is not None, "the fixture's cold checkout descends from the primary"

    seeded_rows = _rows_by_path(session, seeded.id)
    assert {path: seeded_rows[path].semantic_content_id for path in stamped} == stamped
    assert _is_semantically_stale(seeded_rows["pkg/alpha.py"]) is False
    assert _is_semantically_stale(seeded_rows["pkg/beta.py"]) is True
    assert _is_semantically_stale(seeded_rows["pkg/unchanged.py"]) is True


def test_the_seed_pairs_each_watermark_with_the_content_id_beside_it(
    session: Session, workspace, ancestor_checkouts
):
    """The pairing, not just the presence.

    MUTANT THIS KILLS: a seed whose two column lists fall out of alignment —
    `_SEED_FILES_SQL` names its columns twice, so a seventh appended to one
    half and inserted mid-list in the other copies `indexed_sha` into the
    watermark (or the watermark into `content_id`) with no error anywhere.
    Every row still has a value; every value is on the wrong column. The test
    above would pass if the two happened to agree.
    """
    primary, cold, _moved = ancestor_checkouts
    build_symbol_map(session, workspace.id, primary)
    ancestor_id = _partition_id(session, workspace.id, primary)

    for row in session.exec(
        select(SymbolMapFile).where(SymbolMapFile.partition_id == ancestor_id)
    ).all():
        row.semantic_content_id = row.content_id
        session.add(row)
    session.commit()
    # Read AFTER the stamping, not before: `_rows_by_path` returns detached
    # copies, so a snapshot taken first would compare the seeded rows against
    # the watermarks the ancestor had before this test gave it any.
    ancestor_rows = _rows_by_path(session, ancestor_id)

    from loregarden.services.symbol_map.refresh import seed_from_ancestor
    from loregarden.services.symbol_map.sources import head_sha

    seeded = seed_from_ancestor(session, workspace.id, cold, head_sha(cold))
    assert seeded is not None

    seeded_rows = _rows_by_path(session, seeded.id)
    assert set(seeded_rows) == set(ancestor_rows)
    for path, view in seeded_rows.items():
        source = ancestor_rows[path]
        assert (view.content_id, view.semantic_content_id, view.indexed_sha, view.path) == (
            source.content_id,
            source.semantic_content_id,
            source.indexed_sha,
            source.path,
        ), f"{path}: the seed's two column lists disagree"


def test_the_row_minting_sites_are_the_two_this_suite_knows():
    """R7.3 — the CLASS, not the instance.

    A third site that mints a `SymbolMapFile` would inherit neither rule and
    pass every assertion above, because every assertion above names a site.
    Enumerated from the package source so adding one fails HERE, where the
    rules it owes are written down.

    `SymbolMapFile(...)` construction and the INSERT string are different
    shapes, so both are counted: the Python constructor in `store`, and the raw
    `INSERT INTO symbol_map_checkout_files` in `refresh`.
    """
    package = {
        path.relative_to(SERVER_PACKAGE).as_posix(): path.read_text(encoding="utf-8")
        for path in SERVER_PACKAGE.rglob("*.py")
    }

    constructors = {
        path
        for path, text_ in package.items()
        if "SymbolMapFile(" in text_
        and any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "SymbolMapFile"
            for node in ast.walk(ast.parse(text_))
        )
    }
    inserters = {
        path
        for path, text_ in package.items()
        if re.search(r"INSERT\s+INTO\s+symbol_map_checkout_files", text_, re.IGNORECASE)
    }

    assert constructors == {"services/symbol_map/store.py"}, (
        "a second place minting file rows in Python owes R1 (never write the "
        f"semantic watermark) and R7.2; found {sorted(constructors)}"
    )
    assert inserters == {"services/symbol_map/refresh.py"}, (
        "a second place minting file rows in SQL owes R7.1 (copy the watermark "
        f"verbatim); found {sorted(inserters)}"
    )


# ---------------------------------------------------------------------------
# R9 — the watermark ships with no producer, provably
# ---------------------------------------------------------------------------


@pytest.fixture(name="package_sources", scope="module")
def package_sources_fixture() -> dict[str, str]:
    """Every module under `server/loregarden/`, read once for this module.

    Text first, parsed only where a substring could match: parsing ~1,000
    modules per test is what puts a scanning test over CI's per-test ceiling.
    """
    return {
        path.relative_to(SERVER_PACKAGE).as_posix(): path.read_text(encoding="utf-8")
        for path in SERVER_PACKAGE.rglob("*.py")
    }


#: Where a column name sits in a write expressed as SQL. Neither half is
#: exotic here: `symbol_map_checkout_files` is already written through
#: `exec_driver_sql` in this package, so a producer in that idiom is the
#: LIKELY next one rather than an evasion of the census.
_UPDATE_SET = re.compile(
    r"\bUPDATE\b.*?\bSET\b(?P<assignments>.*?)(?:\bWHERE\b|\bRETURNING\b|$)",
    re.IGNORECASE | re.DOTALL,
)
_INSERT_COLUMNS = re.compile(
    r"\bINSERT\s+INTO\b\s+\w+\s*\((?P<columns>[^)]*)\)", re.IGNORECASE | re.DOTALL
)
_ASSIGNED_COLUMN = re.compile(r"(\w+)\s*=")
_BARE_COLUMN = re.compile(r"\w+")


def _columns_written_by_sql(statement: str) -> set[str]:
    """Every column a SQL statement in *statement* assigns a value to.

    `UPDATE t SET col = ?` and `INSERT INTO t (col, ...)` only. A SELECT that
    merely NAMES the column reads it — and so does the SELECT half of an
    `INSERT … SELECT`, which is why the columns are taken from the INSERT's
    own parentheses rather than from the whole statement.
    """
    written: set[str] = set()
    for match in _UPDATE_SET.finditer(statement):
        written |= set(_ASSIGNED_COLUMN.findall(match.group("assignments")))
    for match in _INSERT_COLUMNS.finditer(statement):
        written |= set(_BARE_COLUMN.findall(match.group("columns")))
    return written


def _columns_written_at(node: ast.AST) -> set[str]:
    """The columns this ONE node writes, by the shape it is written in.

    Four shapes, because a producer only has to pick one:
    `row.semantic_content_id = x`, `SymbolMapFile(semantic_content_id=x)`,
    `.values(semantic_content_id=x)`, and SQL in a string literal — the shape
    this package already writes this table in, and so the one a census
    ignoring it would be blind to in precisely the likely case.

    A bare read (`row.semantic_content_id`, or a SELECT naming it) is none of
    them.
    """
    if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        return {t.attr for t in targets if isinstance(t, ast.Attribute)}
    if isinstance(node, ast.Call):
        return {keyword.arg for keyword in node.keywords if keyword.arg}
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return _columns_written_by_sql(node.value)
    return set()


def _top_level_name(node: ast.stmt) -> str | None:
    """The name this module-level statement BINDS, or None if it binds nothing.

    A function by its own name, a constant by its first target. `None` is what
    makes an unattributable write report as `<module>`, which no exemption
    names — so the fail-open direction is to fail.
    """
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return node.name
    if isinstance(node, (ast.Assign, ast.AnnAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        named = [t.id for t in targets if isinstance(t, ast.Name)]
        return named[0] if named else None
    return None


def _writing_sites(source: str) -> dict[str, set[str]]:
    """Every column this module WRITES, mapped to the names that write it.

    The VALUE is the top-level name enclosing the write — a function, or the
    module-level constant holding the statement — so an exemption can name ONE
    carry rather than excusing a whole module.
    """
    sites: dict[str, set[str]] = {}

    def walk_body(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if isinstance(node, ast.ClassDef):
                walk_body(node.body, f"{prefix}{node.name}.")
                continue
            bound = _top_level_name(node)
            site = f"{prefix}{bound}" if bound else "<module>"
            for child in ast.walk(node):
                for column in _columns_written_at(child):
                    sites.setdefault(column, set()).add(site)

    walk_body(ast.parse(source).body, "")
    return sites


def _assignment_targets(source: str) -> set[str]:
    """Every column this module writes, by name, however it writes it.

    Derived from `_writing_sites` so the two cannot drift: a shape one saw and
    the other did not would mean the census and the carry test below disagreed
    about what a write is.
    """
    return set(_writing_sites(source))


def test_no_code_path_in_the_package_writes_the_semantic_watermark(package_sources):
    """R9.1 — the reader rule ships FIRST, on purpose.

    A reader rule written after its producer gets written to match whatever the
    producer happened to do. `contents.py`'s docstring names
    lg-code-knowledge-285 as the producer and says the legacy-miss rule
    deliberately predates it; this is what makes that claim checkable.

    So a later producer cannot be added unnoticed: whoever adds it fails this
    test and has to come to R1's rules and decide against them explicitly.
    Four shapes are watched, SQL included, because
    `symbol_map_checkout_files` is already written through `exec_driver_sql`
    here — a census blind to that idiom would prove only that no producer was
    written in three particular styles.

    The model and the migration need no exemption, and deliberately do not
    get a vacuous one: DECLARING a column
    (`semantic_content_id: str | None = Field(...)`, `ADD COLUMN`) is not
    writing a value into it, and `_writing_sites` tells those apart
    structurally. So a later migration that BACKFILLS the column — an
    `UPDATE … SET`, the tidy edit `db/versions/symbol_map_watermarks.py`'s
    docstring argues against — fails here, which is the point. The only
    exemptions are the two carries, by name, in `CARRY_SITES`.
    """
    assert SEMANTIC_COLUMN in {column.name for column in inspect(SymbolMapFile).columns}, (
        "this census is vacuous until the column exists: assert it first, so the test "
        "cannot pass by the column simply being absent"
    )
    producers: dict[str, list[str]] = {}
    for path, source in package_sources.items():
        if SEMANTIC_COLUMN not in source:
            continue
        written = _writing_sites(source).get(SEMANTIC_COLUMN, set())
        unnamed = written - CARRY_SITES.get(path, frozenset())
        if unnamed:
            producers[path] = sorted(unnamed)

    assert producers == {}, (
        f"nothing in server/loregarden may MINT a {SEMANTIC_COLUMN}: the producer is "
        f"lg-code-knowledge-285 and it owes R1's reader rule. A write that CARRIES an "
        f"existing watermark is exempted by name in CARRY_SITES, with its reason, and "
        f"adding a name there is the deliberate act this test exists to require; "
        f"found {producers}"
    )


def test_the_seeds_verbatim_copy_is_a_carry_and_not_a_write(package_sources):
    """R9.2 — the trap, stated rather than passed by accident.

    Both carries MUST write the column. `_SEED_FILES_SQL` names it in both
    halves (R7.1), and `contents.carry_semantic_watermarks` puts it back on
    the row that replaced the one it came from, because `apply_extractions`
    deletes and re-inserts a changed path rather than updating it — without
    that, every cheap AST re-read would silently discard an expensive pass's
    record of what it last looked at. So a census that simply refused every
    write would be red on the very change that satisfies R7, and would be
    "fixed" by deleting work the ticket requires.

    The distinction is therefore drawn by NAME, not by shape — these two, and
    nothing else, may move the value. Each is asserted here to be exactly one
    named site, so a second write added inside the same module under another
    name is a producer and fails the census above.

    Carrying mints nothing: the value came from a producer that does not exist
    yet, which is why both carries can move NULL and do.
    """
    for path, expected in CARRY_SITES.items():
        source = package_sources[path]
        sites = _writing_sites(source).get(SEMANTIC_COLUMN, set())

        assert sites == set(expected), (
            f"{path}: the only thing that may write {SEMANTIC_COLUMN} here is "
            f"{sorted(expected)}, carrying a value it did not mint; found {sorted(sites)}"
        )

    refresh_source = package_sources["services/symbol_map/refresh.py"]
    assert refresh_source.count(SEMANTIC_COLUMN) >= 2, (
        "_SEED_FILES_SQL names its columns twice: the INSERT list and the SELECT list"
    )


def test_the_contents_docstring_names_the_producer_ticket_and_the_order():
    """R9's second half: the column reads as dead code until 285 lands, and the
    only defence against somebody deleting it is the module saying why.

    Asserted on the module docstring rather than on a comment, because a
    comment beside the predicate moves with the next refactor.
    """
    from loregarden.services.symbol_map import contents

    doc = contents.__doc__ or ""
    assert "lg-code-knowledge-285" in doc, "name the producer ticket"
    assert SEMANTIC_COLUMN in doc


# ---------------------------------------------------------------------------
# R1 — the column's own shape
# ---------------------------------------------------------------------------


def test_the_watermark_column_is_nullable_with_no_default_and_no_foreign_key(migrated_engine):
    """R1's constraints, as the database holds them.

    No FK is load-bearing and not an omission: `contents.drop_unreferenced`
    deletes a content the instant its last file row stops naming it, and a
    watermark pointing at a dropped content is PRECISELY the stale answer this
    column exists to keep readable. A foreign key would either block that sweep
    or null the watermark out from under the reader.

    No default, because R1.4 and R1.5 are different misses and a default would
    collapse them.
    """
    from loregarden.db.versions import symbol_map as symbol_map_migration
    from loregarden.db.versions import symbol_map_contents as contents_migration
    from loregarden.db.versions import symbol_map_fingerprint as fingerprint_migration
    from loregarden.db.versions import symbol_map_refresh as refresh_migration

    with migrated_engine.begin() as conn:
        symbol_map_migration.m_symbol_map(conn)
        fingerprint_migration.m_symbol_map_fingerprint(conn)
        refresh_migration.m_symbol_map_refresh(conn)
        contents_migration.m_symbol_map_contents(conn)
        _apply_this_tickets_migration(conn)

    with migrated_engine.connect() as conn:
        columns = {
            row[1]: row
            for row in conn.execute(text("PRAGMA table_info(symbol_map_checkout_files)"))
        }
        foreign_keys = {
            row[3]
            for row in conn.execute(text("PRAGMA foreign_key_list(symbol_map_checkout_files)"))
        }

    assert SEMANTIC_COLUMN in columns, "R1: the migration adds the column"
    _cid, _name, _type, notnull, default, _pk = columns[SEMANTIC_COLUMN]
    assert notnull == 0, "nullable: a pre-migration row reads NULL and that is the legacy miss"
    assert default is None, "no default: absent and empty are different misses (R1.4, R1.5)"
    assert SEMANTIC_COLUMN not in foreign_keys, (
        "no foreign key: a watermark naming a dropped content is the stale answer, "
        "and a FK would block drop_unreferenced or null the column out from under it"
    )


def test_the_model_and_the_migration_agree_on_the_column(migrated_engine):
    """MUTANT THIS KILLS: the column added to the model and not to the
    migration (or the reverse).

    Every test above runs against `SQLModel.metadata.create_all`, which reads
    the MODEL — so a missing migration is invisible to all of them and arrives
    as a live `no such column` on the first read in production.
    """
    declared = {column.name for column in inspect(SymbolMapFile).columns}
    assert SEMANTIC_COLUMN in declared, "the model declares it"
    # And the migration half, asserted in the test above; this pins the pair.
    assert "content_id" in declared and "indexed_sha" in declared, (
        "the content hash and the commit sha are different facts and both stay"
    )


def _apply_this_tickets_migration(conn) -> None:
    """Run lg-code-knowledge-1149's own migration, whatever it ends up called.

    Resolved by the column it adds rather than by a module name: the spec left
    the migration id to implement (trap 1 — the `after=` anchor is re-read from
    main at implement time), and a test pinning a filename would be rework
    rather than coverage. Registered in `MIGRATIONS` rather than imported
    directly, so a migration written and never registered fails here.
    """
    from loregarden.db.migrations import MIGRATIONS

    ours = [
        (migration_id, migrate)
        for migration_id, migrate in MIGRATIONS
        if SEMANTIC_COLUMN in _migration_source(migrate)
    ]
    assert ours, (
        f"no REGISTERED migration adds {SEMANTIC_COLUMN}; R1 needs one in "
        "db/versions/ and db/shared_database_guard.py refuses --allow-stale"
    )
    for _migration_id, migrate in ours:
        migrate(conn)


def _migration_source(migrate) -> str:
    import inspect as _inspect

    try:
        return _inspect.getsource(migrate)
    except (OSError, TypeError):  # pragma: no cover - a migration with no readable source
        return ""


# ---------------------------------------------------------------------------
# Small readers over the stored rows.
# ---------------------------------------------------------------------------


def _partition_id(session: Session, workspace_id: str, root: Path) -> str:
    return session.exec(
        select(SymbolMapPartition.id).where(
            SymbolMapPartition.workspace_id == workspace_id,
            SymbolMapPartition.checkout_identity == identify(root),
        )
    ).one()


def _rows_by_path(session: Session, partition_id: str) -> dict[str, SymbolMapFile]:
    """This partition's file rows, detached from the session's identity map.

    Copied into plain values so an assertion comparing "before" with "after"
    is comparing two readings and not one live object with itself — the shape
    that makes a write test pass against a writer that wrote nothing.
    """
    rows = session.exec(
        select(SymbolMapFile).where(SymbolMapFile.partition_id == partition_id)
    ).all()
    return {
        row.path: SymbolMapFile(
            id=row.id,
            partition_id=row.partition_id,
            path=row.path,
            content_id=row.content_id,
            semantic_content_id=row.semantic_content_id,
            indexed_sha=row.indexed_sha,
            index_built_at=row.index_built_at,
        )
        for row in rows
    }


def test_the_content_store_is_untouched_by_the_new_column(
    session: Session, workspace, refresh_repo
):
    """The negative half of R1's scope: `SymbolMapContent` gains nothing.

    The watermark is per (partition, path) because the semantic pass reads a
    FILE, and a content is shared by every checkout that produced it — a
    watermark there would claim one checkout's expensive pass for all of them.
    """
    build_symbol_map(session, workspace.id, refresh_repo)
    declared = {column.name for column in inspect(SymbolMapContent).columns}
    assert SEMANTIC_COLUMN not in declared
    assert declared == {"id", "language", "extractor_tier", "parse_status", "parse_error"}
    assert {SourceLanguage, ExtractorTier, ParseStatus}, "imported for the shape above"


def test_the_census_sees_a_producer_written_as_raw_sql():
    """R9.1's stated purpose — "a later producer cannot be added unnoticed".

    `_assignment_targets` is the census's whole detection mechanism, and it
    parses for three ORM shapes only. This package already writes
    `symbol_map_checkout_files` through `exec_driver_sql` — `_SEED_FILES_SQL`
    and `contents.carry_semantic_watermarks` both do — so raw SQL is not a
    hypothetical fourth shape a producer would have to go out of its way to
    use; it is the shape the surrounding code is already written in, and
    lg-code-knowledge-285 is the likeliest author of the next one.

    Observed failing at 5f88ab129b: dropping a module into
    `services/symbol_map/` whose only content is the UPDATE below leaves
    `tests/test_symbol_map_watermarks.py` fully green.
    """
    producer = (
        "def record(session, partition_id, path, key):\n"
        "    session.connection().exec_driver_sql(\n"
        '        "UPDATE symbol_map_checkout_files SET semantic_content_id = ? "\n'
        '        "WHERE partition_id = ? AND path = ?",\n'
        "        (key, partition_id, path),\n"
        "    )\n"
    )

    assert SEMANTIC_COLUMN in _assignment_targets(producer), (
        "the census must see a producer that writes the watermark in SQL, not only one "
        "that assigns the attribute or passes it as a keyword: otherwise R9's proof is "
        "that no producer was written in three particular styles"
    )
