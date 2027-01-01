"""The symbol map built against this checkout (lg-code-knowledge-281, R7).

Two things only, both of which need the real repository and neither of which a
`tmp_path` fixture can prove:

1. **R7.2 — the build writes nothing into the tree.** Two wrong shapes pass
   review. Asserting `git status --porcelain == ""` against the working
   checkout fails by construction during an orchestration run, which has
   uncommitted work; asserting it against a throwaway fixture repo proves the
   build wrote nothing *there*, which is not the claim. So the porcelain is
   captured with an explicit `cwd` BEFORE and AFTER a real build and the two
   outputs are asserted EQUAL — an empty diff, not an empty status.

2. **R7.1 / R7.3 — the AC11 measurement, re-produced.** Build time, row count
   and one partition's on-disk bytes are measured into evidence before the
   migration is written, because 481 v4 section 4 names that measurement as
   the only thing that reverses the per-checkout partition key the migration
   encodes. A number that lives only in an evidence artifact goes stale
   silently; the assertions below are how it cannot.

Kept to this file, and to these assertions, so the fast suite stays
`tmp_path`-only and the pre-push selection graph is honest about what the slow
one costs.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar
from unittest import mock

import pytest
from loregarden.models.domain import (
    Freshness,
    ParseStatus,
    SymbolMapPartition,
    Workspace,
)
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.symbol_map import (
    BuildReport,
    RefreshReport,
    build_symbol_map,
    definitions_for,
    map_status,
    outline_for,
    refresh_symbol_map,
    store,
)
from loregarden.services.symbol_map import refresh as refresh_module
from loregarden.services.symbol_map.checkout_identity import identify
from sqlmodel import Session, create_engine, select
from tests.db_templates import copy_database
from tests.package_tree_lock import shared as package_tree_shared
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.symbol_map_repos import file_rows

#: One worker for the whole module: `cold_map` builds the symbol map of this whole checkout, a module fixture
#: each worker would otherwise build again. Every `-n` run passes `--dist loadgroup`
#: (CI, server-tests.sh, Taskfile); without it the mark is inert.
pytestmark = pytest.mark.xdist_group("test_symbol_map_on_this_repo")

R = TypeVar("R")

#: MEASURED, not estimated. One partition built on this repository at HEAD
#: ca54966801 on 2026-11-17, into a scratch SQLite carrying the final schema
#: before the migration was written (AC11 / R7.1, evidence artifact
#: f983c877-d074-4f83-bc3b-56f672d2e0ae):
#:
#:     files_seen 3,479   symbol_rows 33,583   unsupported 448
#:     parse_failures 0   elapsed 7.9 s        partition 18.78 MB
#:
#: The plan's section 0 estimate of 45-50k symbols was an upper bound over
#: TypeScript declarations that counted indented and commented-out ones the
#: shipped tier does not claim; its 1.9-2.7 s timed extraction alone, with no
#: git read, no 3,479 file reads and no SQLite write.
#:
#: Each bound below fails on a different regression, and each is wide enough
#: that ordinary growth does not fail the suite: a collapsed file
#: enumeration, an extractor that stops producing rows, a build slow enough
#: to be felt on a run's critical path (7x headroom, because this suite runs
#: under xdist on a shared machine), and a row width that would make
#: per-checkout keying the wrong trade.
EXPECTED_MIN_FILES = 3_000
EXPECTED_MIN_SYMBOLS = 28_000
EXPECTED_MAX_SECONDS = 60.0
#: Bytes added to the database by one partition. 18.78 MB measured; the
#: ceiling is the term that prices per-checkout keying across the ~83 live
#: checkouts, so a threefold regression here is a design question and not a
#: slow test. Most of the present width is the 36-character uuid4 string
#: primary keys, three per symbol row, plus three indexes on the symbol
#: table — narrowing them is additive and does not reverse the partition key.
EXPECTED_MAX_PARTITION_BYTES = 60 * 1024 * 1024


@dataclass(frozen=True)
class MappedDatabase:
    """A database a real operation over this checkout has run in, once per module.

    Each full parse of this checkout costs ~14s on CI. Every test here used to
    run its own, seven in all, and then the module still ran two: a build of
    this checkout and a cold refresh of a second worktree cut at the same
    commit. A cold, unseeded refresh IS that build (`refresh._full_build`
    calls `store.build_symbol_map`), so one refresh of this checkout serves
    both: the build's own report is taken from the call it makes. The
    assertions read either an operation's report, the measurements taken
    around it, or the rows it wrote; each test still reads its own copy of the
    database.
    """

    database: Path
    workspace_id: str
    #: `git status --porcelain` of the operated-on tree, before and after.
    porcelain_before: list[str]
    porcelain_after: list[str]
    #: The database's size before and after, in bytes.
    bytes_before: int
    bytes_after: int


def _new_workspace(session: Session, slug: str) -> Workspace:
    ws = Workspace(slug=slug, name=slug, repo_path="")
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _map_once(
    root: Path, schema_template: Path, tree: Path, operation: Callable[[Session, str, Path], R]
) -> tuple[MappedDatabase, R]:
    """Run ``operation`` over ``tree`` in a fresh database under ``root``, measuring around it.

    Holds the package-tree lock shared: `test_package_tree_drift.py` rewrites live
    source files from another worker, and one caught between the two porcelain
    reads looks like something this operation wrote.
    """
    database = root / "mapped.db"
    copy_database(schema_template, database)
    engine = create_engine(f"sqlite:///{database}")
    try:
        with package_tree_shared(), Session(engine) as session:
            workspace_id = _new_workspace(session, "this-checkout").id
            porcelain_before = _porcelain(tree)
            bytes_before = _database_bytes(session)
            report = operation(session, workspace_id, tree)
            bytes_after = _database_bytes(session)
            porcelain_after = _porcelain(tree)
    finally:
        engine.dispose()
    mapped = MappedDatabase(
        database=database,
        workspace_id=workspace_id,
        porcelain_before=porcelain_before,
        porcelain_after=porcelain_after,
        bytes_before=bytes_before,
        bytes_after=bytes_after,
    )
    return mapped, report


def _restore(mapped: MappedDatabase, engine) -> Session:
    """A session over this test's copy of ``mapped``'s database."""
    engine.dispose()
    copy_database(mapped.database, Path(engine.url.database))
    return Session(engine)


#: The checkout holding THIS file: `server/tests/x.py` -> up three.
#:
#: Deliberately not `settings.repo_root`. That field is pydantic-settings
#: under `env_prefix="LOREGARDEN_"`, so `LOREGARDEN_REPO_ROOT` — which the
#: running dev server exports, pointing at the PRIMARY checkout, and which
#: `land_verification.run_verify_command` passes straight through, since
#: `scrubbed_git_env` strips only git's own location vars — silently
#: redirects every assertion in this file at another branch's source. The
#: failure that surfaced it was loud (a symbol this branch added, looked up
#: in a checkout that does not have it). The three that did not are the
#: reason this constant exists: the AC5 porcelain delta and the AC11
#: measurement bounds both stayed GREEN against the wrong tree, proving
#: nothing about the branch under test. A test that asserts against its own
#: branch's source must locate that source the one way no environment can
#: override.
THIS_CHECKOUT = OWN_CHECKOUT_ROOT


def _this_checkout() -> Path:
    if not (THIS_CHECKOUT / ".git").exists():
        pytest.skip("this checkout is not a git repository")
    return THIS_CHECKOUT


@pytest.fixture(name="repo_root")
def repo_root_fixture() -> Path:
    return _this_checkout()


@dataclass(frozen=True)
class BuiltMap:
    """One `build_symbol_map` over this checkout, and what was measured around it."""

    mapped: MappedDatabase
    report: BuildReport


@dataclass(frozen=True)
class RefreshedCheckout:
    """One cold, unseeded `refresh_symbol_map` of this checkout."""

    root: Path
    mapped: MappedDatabase
    report: RefreshReport


@dataclass(frozen=True)
class ColdRefresh:
    """A cold refresh's own report, and the report of the build it ran."""

    build: BuildReport
    refresh: RefreshReport


def _cold_refresh(session: Session, workspace_id: str, tree: Path) -> ColdRefresh:
    """`refresh_symbol_map` into a database holding no partition, keeping its build's report.

    Wrapped at `store.build_symbol_map`, the attribute `refresh._full_build`
    calls through, so the build runs unaltered and is timed by itself. A
    refresh that did not run exactly one build (one that found something to
    seed from, or that rebuilt twice) is not the cold path these tests
    measure, and fails here rather than reading as a build that took no time.
    """
    builds: list[BuildReport] = []

    def build(session: Session, workspace_id: str, repo_root: Path) -> BuildReport:
        report = build_symbol_map(session, workspace_id, repo_root)
        builds.append(report)
        return report

    with mock.patch.object(store, "build_symbol_map", side_effect=build):
        refreshed = refresh_symbol_map(session, workspace_id, tree)
    assert len(builds) == 1, f"a cold, unseeded refresh ran {len(builds)} builds"
    return ColdRefresh(build=builds[0], refresh=refreshed)


@pytest.fixture(name="cold_map", scope="module")
def cold_map_fixture(tmp_path_factory, schema_template) -> tuple[MappedDatabase, ColdRefresh]:
    """The module's one full parse of this checkout."""
    return _map_once(
        tmp_path_factory.mktemp("cold-map"), schema_template, _this_checkout(), _cold_refresh
    )


@pytest.fixture(name="built_map", scope="module")
def built_map_fixture(cold_map: tuple[MappedDatabase, ColdRefresh]) -> BuiltMap:
    mapped, reports = cold_map
    return BuiltMap(mapped=mapped, report=reports.build)


@pytest.fixture(name="refreshed_checkout", scope="module")
def refreshed_checkout_fixture(cold_map: tuple[MappedDatabase, ColdRefresh]) -> RefreshedCheckout:
    mapped, reports = cold_map
    return RefreshedCheckout(root=_this_checkout(), mapped=mapped, report=reports.refresh)


@pytest.fixture(name="built_session")
def built_session_fixture(isolated_db, built_map: BuiltMap):
    """This test's copy of the built map."""
    with _restore(built_map.mapped, isolated_db) as session:
        yield session


def _porcelain(root: Path) -> list[str]:
    """`git status --porcelain` with an explicit cwd.

    Explicit because `run_git` defaults `cwd=None` — the process's working
    directory — and a test that reads the porcelain of whatever directory
    pytest happened to start in is asserting nothing about this build.
    """
    result = run_git(
        ["status", "--porcelain"], cwd=root, check=False, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    return sorted(result.stdout.splitlines())


def _database_bytes(session: Session) -> int:
    conn = session.connection()
    page_count = conn.exec_driver_sql("PRAGMA page_count").scalar_one()
    page_size = conn.exec_driver_sql("PRAGMA page_size").scalar_one()
    return int(page_count) * int(page_size)


def test_a_build_in_this_checkout_leaves_git_status_exactly_as_it_found_it(built_map: BuiltMap):
    """AC5 / R7.2. A delta, not an empty status: during the implement stage
    this worktree legitimately holds the implementer's own new files, and a
    test that demanded a clean tree would be deleted rather than satisfied.

    Verified already safe on one axis: `data/` is gitignored, so the database
    cannot dirty the status. What this catches is a cache, a temp file or a
    log the build decides to write beside the source it is reading.
    """
    assert built_map.mapped.porcelain_after == built_map.mapped.porcelain_before


def test_the_build_over_this_checkout_reproduces_the_recorded_measurement(
    built_map: BuiltMap, repo_root
):
    """AC11 / R7.1, R7.3. The numbers attached as evidence, asserted where
    they cannot go stale. Each bound fails on a different regression: a
    collapsed file enumeration, an extractor that stops producing rows, a
    build slow enough to be felt on a run's critical path, and a row width
    that would make per-checkout keying the wrong trade.
    """
    report = built_map.report

    assert report.files_seen >= EXPECTED_MIN_FILES
    assert report.symbol_rows >= EXPECTED_MIN_SYMBOLS
    assert report.elapsed_seconds < EXPECTED_MAX_SECONDS
    assert report.head_sha
    assert report.checkout_identity == identify(repo_root)
    mapped = built_map.mapped
    assert mapped.bytes_after - mapped.bytes_before < EXPECTED_MAX_PARTITION_BYTES


def test_the_stored_rows_agree_with_the_report_on_this_checkouts_scale(
    built_map: BuiltMap, built_session: Session, repo_root
):
    """The same counts, read back from the database rather than from the
    object the build returned. A report computed from the extraction and never
    compared to the write cannot tell a successful build from a partial one.
    """
    session, report = built_session, built_map.report
    partition = session.exec(
        select(SymbolMapPartition).where(
            SymbolMapPartition.workspace_id == built_map.mapped.workspace_id,
            SymbolMapPartition.checkout_identity == identify(repo_root),
        )
    ).one()
    rows = list(file_rows(session, partition.id).values())

    assert len(rows) == report.files_seen
    assert partition.head_sha == report.head_sha
    assert sum(1 for row in rows if row.parse_status == ParseStatus.UNSUPPORTED_LANGUAGE) == (
        report.unsupported_files
    )
    assert sum(1 for row in rows if row.parse_status == ParseStatus.PARSE_FAILED) == (
        report.parse_failures
    )
    assert report.parse_failures == 0, (
        "verified at HEAD a4d45f9f8f: no tracked source in this checkout fails to parse "
        "under the 3.11 this suite runs on. A non-zero count here is either a real "
        "unparseable file or the interpreter guard (R3.5) failing to fire."
    )


def test_a_symbol_this_suite_can_name_is_findable_at_its_real_line(
    built_map: BuiltMap, built_session: Session, repo_root
):
    """The end-to-end claim, stated against a definition the test can verify
    independently: the map's line number must be the line the file actually
    holds. A map that is confidently wrong about a line is worse than no map,
    which is the whole reason the sha stamp exists.
    """
    target = "server/loregarden/services/symbol_map/checkout_identity.py"
    workspace_id = built_map.mapped.workspace_id

    read = definitions_for(built_session, workspace_id, repo_root, "identify")
    outline = outline_for(built_session, workspace_id, repo_root, target)

    sites = [row for row in read.rows if row.path == target]
    assert len(sites) == 1
    line = sites[0].line
    source_lines = (repo_root / target).read_text(encoding="utf-8").splitlines()
    assert source_lines[line - 1].startswith("def identify(")
    assert [row.line for row in outline.rows] == sorted(row.line for row in outline.rows)


# ==========================================================================
# lg-code-knowledge-284, AC10 — what the refresh adds to a dispatch
#
# Three numbers, measured here rather than estimated, because the ticket's
# whole trade turns on which of them is on the critical path:
#
#   cold without seed   a checkout nothing has mapped, full parse
#   cold with seed      a fresh worktree copying an ancestor's rows, then
#                       re-analyzing only what moved since that ancestor
#   warm incremental    the ordinary case, a handful of edited files
#
# **The decision this records.** The cold case STAYS on the critical path.
# It is paid once per worktree, seeding is what keeps it off the dominant
# path (`symbol_map_partitions` held 0 rows in production against ~94 live
# worktrees, and worktrees are cut per ticket), and moving it to a thread or
# a queue is out of scope for this ticket by name. If the measured
# cold-with-seed number is one anyone would feel after seeding, the follow-up
# ticket is filed WITH the number on it — not a budget raised here.
#
# The budgets below are ceilings, not measurements: wide enough that ordinary
# repository growth does not fail the suite, tight enough that each one fails
# on a different regression. The implementer re-measures all three on this
# checkout and attaches them with `loregarden_attach_evidence`, together with
# one read-only count of `symbol_map_partitions` against live worktrees.
# ==========================================================================

#: 7.9 s measured for a full build at HEAD ca54966801; the same 7x headroom
#: EXPECTED_MAX_SECONDS carries, because this suite runs under xdist on a
#: shared machine. A cold unseeded refresh IS a full build, so a number above
#: this is a refresh doing more work than the build it replaces.
COLD_WITHOUT_SEED_BUDGET_SECONDS = 60.0
#: Seeding copies rows inside SQLite and parses only the delta from the
#: ancestor. Against an ancestor at the SAME commit the delta is empty, so
#: this is the row copy and two git reads and nothing else.
COLD_WITH_SEED_BUDGET_SECONDS = 25.0
#: The dominant case once a worktree has been dispatched into once. This is
#: the number that would be felt, because it is paid on every stage.
WARM_INCREMENTAL_BUDGET_SECONDS = 10.0
#: A realistic changed-file set for the warm case: a stage that edited a
#: dozen modules is an ordinary implement round in this repository.
WARM_CHANGED_FILES = 12


@contextmanager
def _cut_worktree(target: Path, repo_root: Path):
    """A second checkout of THIS repository, detached at the same commit.

    Two checkouts is the only way to measure the seeded cold path honestly:
    seeding is keyed on `checkout_identity`, so one root cannot play both
    parts. Removed on exit — a `git worktree add` that leaks leaves an entry
    in this checkout's admin data that every later `git worktree list` carries.
    """
    added = run_git(
        ["worktree", "add", "-q", "--detach", str(target), "HEAD"],
        cwd=repo_root,
        check=False,
        capture_output=True,
        text=True,
    )
    if added.returncode != 0:
        pytest.skip(f"could not cut a worktree of this checkout: {added.stderr.strip()}")
    try:
        yield target
    finally:
        run_git(
            ["worktree", "remove", "--force", str(target)],
            cwd=repo_root,
            check=False,
            capture_output=True,
            text=True,
        )


@pytest.fixture(name="measurement_worktree")
def measurement_worktree_fixture(tmp_path: Path, repo_root: Path):
    """A worktree of this checkout of the test's own, for a test that edits it."""
    with _cut_worktree(tmp_path / "measured-checkout", repo_root) as target:
        yield target


def _touch_sources(root: Path, count: int) -> list[str]:
    """Append a comment to *count* tracked Python modules, and leave them UNCOMMITTED.

    Uncommitted is the realistic shape, not a shortcut: the delta oracle
    diffs the stored sha against the WORKING TREE precisely because every
    mid-stage edit this control plane makes is uncommitted, so a warm pass
    measured over committed edits would measure the easier half of its own
    contract.

    It also keeps git's hooks out of a latency measurement. A freshly cut
    worktree has no `server/.venv`, so a `git commit` here runs lefthook's
    pre-commit, which fails on the missing environment and — on the gates
    that do find one — builds a throwaway virtualenv inside the tree being
    timed.
    """
    paths = sorted(
        str(path.relative_to(root))
        for path in (root / "server" / "loregarden" / "services").glob("*.py")
    )[:count]
    assert len(paths) == count, f"only {len(paths)} modules to edit"
    for relative in paths:
        with (root / relative).open("a", encoding="utf-8") as handle:
            handle.write("\n# measured edit (lg-code-knowledge-284)\n")
    return paths


def test_the_three_refresh_latencies_on_this_checkout_stay_inside_their_budgets(
    built_map: BuiltMap,
    built_session: Session,
    refreshed_checkout: RefreshedCheckout,
    measurement_worktree,
):
    """AC10. The measurement, asserted where it cannot go stale.

    Each budget fails on a different regression: a cold refresh that does more
    work than the full build it replaces; a seed that re-parses instead of
    copying; and a warm pass whose cost scales with the repository rather than
    with the diff. The last is the one that would be felt, because it is paid
    on every stage of every ticket.

    The cold refresh is the shared one, of this checkout into a database
    holding no partition, and the build it ran is the seed's ancestor: the
    seeded and warm passes run over a second worktree cut at the same commit,
    under the ancestor's workspace.
    """
    cold = refreshed_checkout.report
    assert cold.ok is True
    assert cold.cold is True and cold.seeded is False

    session, ancestor = built_session, built_map.mapped.workspace_id
    seeded = refresh_symbol_map(session, ancestor, measurement_worktree)
    assert seeded.ok is True
    assert seeded.cold is True and seeded.seeded is True
    assert seeded.files_reanalyzed == 0, (
        "the ancestor is at the same commit, so nothing moved — a non-zero count "
        "here is the mtime trap AC12 names, arriving by another route"
    )

    edited = _touch_sources(measurement_worktree, WARM_CHANGED_FILES)
    warm = refresh_symbol_map(session, ancestor, measurement_worktree)

    assert warm.ok is True
    assert warm.files_reanalyzed == len(edited)
    assert cold.elapsed_ms / 1000 < COLD_WITHOUT_SEED_BUDGET_SECONDS
    assert seeded.elapsed_ms / 1000 < COLD_WITH_SEED_BUDGET_SECONDS
    assert warm.elapsed_ms / 1000 < WARM_INCREMENTAL_BUDGET_SECONDS
    assert seeded.elapsed_ms < cold.elapsed_ms, (
        "seeding is in scope precisely because it is cheaper than a cold build; "
        "if it is not, the ~98-worktree cold path is still the dominant one"
    )
    assert refresh_module.COLD_BUILD_BUDGET_MS > 0


def test_a_refresh_of_this_checkout_leaves_git_status_exactly_as_it_found_it(
    refreshed_checkout: RefreshedCheckout,
):
    """AC8, on a real checkout and as a DELTA rather than an empty status.

    The `tmp_path` half of this claim lives in `test_symbol_map_refresh.py`;
    this half catches a cache, a temp file or a log the refresh decides to
    write beside the source it is reading, at this repository's scale.
    """
    mapped = refreshed_checkout.mapped
    assert mapped.porcelain_after == mapped.porcelain_before


def test_a_refreshed_checkout_reads_back_as_fresh_at_its_real_lines(
    refreshed_checkout: RefreshedCheckout, isolated_db
):
    """The end-to-end claim for the writer, stated against a definition the
    test verifies independently: after a refresh the map must say MATCHES and
    the line it names must be the line the file holds."""
    target = "server/loregarden/services/symbol_map/checkout_identity.py"
    worktree, workspace_id = refreshed_checkout.root, refreshed_checkout.mapped.workspace_id

    with _restore(refreshed_checkout.mapped, isolated_db) as session:
        assert map_status(session, workspace_id, worktree).freshness is (Freshness.MATCHES)
        sites = [
            row
            for row in definitions_for(session, workspace_id, worktree, "identify").rows
            if row.path == target
        ]
    assert len(sites) == 1
    source_lines = (worktree / target).read_text(encoding="utf-8").splitlines()
    assert source_lines[sites[0].line - 1].startswith("def identify(")
