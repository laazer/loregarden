"""Derived state carries its schema generation (lg-code-knowledge-1149, R4).

Spec artifact `fb9f43b2-9f84-4495-af97-71d23e795062`, requirement R4 with
corrections C2 and C3.

`symbol_map_partitions` gains `index_generation`, and one constant in
`services/derived_index_generation.py` is what it is compared against —
`==`/`!=` only, never ordered, because "newer is compatible" is the reasoning
this mechanism exists to forbid. Bumping the constant invalidates every stored
partition with NO migration; that is the whole point, and the price is one cold
build per checkout (12.7 s measured, ~90 live checkouts).

**C2 is the test that matters most and reads like a detail.** A generation
mismatch is `NO_PARTITION`, not `SHA_MISMATCH`, and the reason is that under a
generation bump the stored sha may EQUAL live HEAD — so `SHA_MISMATCH` would
make `retrieval_basis.index_envelope` fire `index_stale_warning` with the
sentence "the indexed sha is not the commit in front of you", which would be a
confident lie in the field written to prevent one. Every test here that
constructs a mismatch does so at a MATCHING sha for exactly that reason; a
suite that bumped the generation and the sha together would pass against the
wrong verdict.

**C3 is the half that makes the mechanism work at all.** An incremental refresh
rewrites only git's changed set, so a partition left at an old generation would
never have its remaining rows re-minted and would sit unusable forever. Two
halves: a stale-generation partition rebuilds through `_full_build`, and
`_ancestor_partition` does not offer one as a seed.

Imports of the not-yet-written module are made INSIDE each test, so a missing
module fails the tests that need it rather than collection of the whole file.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from loregarden.models.domain import (
    Freshness,
    SymbolMapFile,
    SymbolMapPartition,
    Workspace,
)
from loregarden.services.symbol_map import build_symbol_map, map_status, refresh_symbol_map
from loregarden.services.symbol_map.checkout_identity import identify
from loregarden.services.symbol_map.values import UNMEASURED_COVERAGE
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

#: The module and the constant, as test-design names them. The spec settled the
#: module path, the format (`smp1` form) and the equality-only rule, and left
#: the constant's spelling open; implement matches this.
GENERATION_MODULE = "loregarden.services.derived_index_generation"
GENERATION_CONSTANT = "SYMBOL_MAP_PARTITION_GENERATION"

#: A generation no build will ever mint. Short and opaque, the same form as the
#: real one, so a test cannot accidentally depend on its shape.
A_FOREIGN_GENERATION = "smpz"


def _generation() -> str:
    """The one constant, resolved when a test needs it."""
    import importlib

    module = importlib.import_module(GENERATION_MODULE)
    return getattr(module, GENERATION_CONSTANT)


# ---------------------------------------------------------------------------
# R4.1 / C2 — what a stale generation reads as
# ---------------------------------------------------------------------------


def test_a_partition_at_the_current_generation_still_reads_matches(
    session: Session, workspace, refresh_repo: Path
):
    """The control. MUTANT THIS KILLS: a comparison written inverted, or one
    that compares against the empty string, which would make every partition
    unusable and every other test in this file green."""
    build_symbol_map(session, workspace.id, refresh_repo)

    partition = _partition(session, workspace.id, refresh_repo)
    assert partition.index_generation == _generation(), "R7.2: the build stamps the constant"
    assert map_status(session, workspace.id, refresh_repo).freshness is Freshness.MATCHES


def test_a_stale_generation_reads_no_partition_even_at_a_matching_sha(
    session: Session, workspace, refresh_repo: Path
):
    """R4.1 and C2, in the one arrangement that tells the two verdicts apart.

    The sha is left EXACTLY as the build wrote it, so it equals live HEAD. A
    reader that answered `SHA_MISMATCH` here would make `index_envelope` fire
    `index_stale_warning` saying the indexed sha is not the commit in front of
    the caller — false, in the field lg-code-knowledge-304 added to stop a
    confident lie. `NO_PARTITION` is the honest answer: rows written under rules
    this build does not know are not an index this build has.

    MUTANT THIS KILLS: `SHA_MISMATCH` for a generation mismatch. A suite that
    bumped the generation AND moved the sha could not see the difference.
    """
    build_symbol_map(session, workspace.id, refresh_repo)
    partition = _partition(session, workspace.id, refresh_repo)
    head_at_build = partition.head_sha
    _set_generation(session, partition.id, A_FOREIGN_GENERATION)

    status = map_status(session, workspace.id, refresh_repo)

    assert _partition(session, workspace.id, refresh_repo).head_sha == head_at_build, (
        "the arrangement: the stored sha still equals live HEAD"
    )
    assert status.freshness is Freshness.NO_PARTITION
    assert status.indexed_sha is None, "nothing it holds can be trusted, the sha included"
    assert status.age_ms == 0
    assert status.files_behind == 0
    assert status.build_progress == 0.0
    assert status.coverage == UNMEASURED_COVERAGE, "rows nobody can read are not measured coverage"


def test_a_pre_migration_empty_generation_reads_no_partition(
    session: Session, workspace, refresh_repo: Path
):
    """`""` is the pre-migration value and differs from every constant, which
    is the fail-OPEN direction: a partition written before this ticket landed
    was written under rules this build no longer promises to honour.

    MUTANT THIS KILLS: a comparison that treats the empty string as "not stated,
    so assume current" — the kindness that would make the migration a no-op and
    leave 38,146 existing file rows served under unknown rules.
    """
    build_symbol_map(session, workspace.id, refresh_repo)
    partition = _partition(session, workspace.id, refresh_repo)
    _set_generation(session, partition.id, "")

    assert map_status(session, workspace.id, refresh_repo).freshness is Freshness.NO_PARTITION


def test_bumping_the_constant_invalidates_a_matching_partition_with_no_migration(
    session: Session, workspace, refresh_repo: Path, monkeypatch
):
    """R4.2 — the mechanism's whole claim, exercised the way a real bump works.

    The partition is NOT edited; the CONSTANT moves, which is what a bump is.
    Nothing is migrated, nothing is deleted, and the next read declines to
    serve rows written under the old rules.

    Patched on the DEFINING module, which constrains how the reader may import
    it: a `from … import SYMBOL_MAP_PARTITION_GENERATION` binds the value once
    at import and this test would not see the bump. Resolve it through the
    module (`derived_index_generation.SYMBOL_MAP_PARTITION_GENERATION`) at call
    time. That is not test convenience — a constant bound at import is a bump
    that needs a process restart, which is not "no migration".
    """
    build_symbol_map(session, workspace.id, refresh_repo)
    assert map_status(session, workspace.id, refresh_repo).freshness is Freshness.MATCHES

    import importlib

    monkeypatch.setattr(
        importlib.import_module(GENERATION_MODULE), GENERATION_CONSTANT, A_FOREIGN_GENERATION
    )

    assert map_status(session, workspace.id, refresh_repo).freshness is Freshness.NO_PARTITION, (
        "a bump must invalidate on the next READ, with no migration and no restart"
    )
    assert _file_row_count(session, _partition(session, workspace.id, refresh_repo).id) > 0, (
        "and it invalidates without deleting a row: the rebuild replaces them"
    )


# ---------------------------------------------------------------------------
# R4.3 / R4.4 / C3 — what the next refresh does about it
# ---------------------------------------------------------------------------


def test_a_stale_generation_rebuilds_fully_rather_than_incrementally(
    session: Session, workspace, refresh_repo: Path
):
    """R4.3 and C3.

    An incremental pass rewrites only git's changed set. With nothing changed
    in the tree, an incremental refresh of a stale-generation partition would
    re-mint ZERO rows and re-stamp the constant over rows nobody re-read —
    laundering the old generation as current, which is strictly worse than
    leaving it stale. The full-build arm is what makes the bump honest.

    MUTANT THIS KILLS: the generation checked on READ and nowhere in the
    writer. Every freshness test above would pass; the partition would sit at
    `NO_PARTITION` forever and every consumer would grep for the rest of time.
    """
    build_symbol_map(session, workspace.id, refresh_repo)
    partition = _partition(session, workspace.id, refresh_repo)
    before = {row.path: row.id for row in _file_rows(session, partition.id)}
    _set_generation(session, partition.id, A_FOREIGN_GENERATION)

    report = refresh_symbol_map(session, workspace.id, refresh_repo)

    assert report.ok is True
    assert report.files_reanalyzed == len(before), (
        "a full build re-reads the tree; an incremental pass with nothing changed reads nothing"
    )
    after = {row.path: row.id for row in _file_rows(session, partition.id)}
    assert set(after) == set(before)
    assert set(after.values()).isdisjoint(before.values()), (
        "a full build re-mints every row; reused ids mean the old generation survived"
    )


def test_the_rebuilt_partition_carries_the_constant(
    session: Session, workspace, refresh_repo: Path
):
    """R4.3's second half, and R7.2 for the rebuild path.

    MUTANT THIS KILLS: a full build that rebuilds the rows and leaves the
    stale generation on the partition row. The rows would be current, the
    verdict would stay `NO_PARTITION`, and the checkout would cold-build on
    every single dispatch forever.
    """
    build_symbol_map(session, workspace.id, refresh_repo)
    _set_generation(
        session, _partition(session, workspace.id, refresh_repo).id, A_FOREIGN_GENERATION
    )

    refresh_symbol_map(session, workspace.id, refresh_repo)

    assert _partition(session, workspace.id, refresh_repo).index_generation == _generation()
    assert map_status(session, workspace.id, refresh_repo).freshness is Freshness.MATCHES


def test_an_ancestor_at_another_generation_is_not_offered_as_a_seed(
    session: Session, workspace, ancestor_checkouts
):
    """R4.4 and C3's first half.

    A seed copies file rows verbatim. Copying an ancestor at a generation this
    build does not know would propagate the stale generation into a brand-new
    partition, which then needs a full build anyway — so the seed saved
    nothing and cost a round trip. Worse, a seed that copied the rows and
    stamped the CURRENT generation on the new partition would launder them.
    """
    from loregarden.services.symbol_map.refresh import seed_from_ancestor
    from loregarden.services.symbol_map.sources import head_sha

    primary, cold, _moved = ancestor_checkouts
    build_symbol_map(session, workspace.id, primary)
    _set_generation(session, _partition(session, workspace.id, primary).id, A_FOREIGN_GENERATION)

    assert seed_from_ancestor(session, workspace.id, cold, head_sha(cold)) is None


def test_an_ancestor_at_the_current_generation_is_still_offered_as_a_seed(
    session: Session, workspace, ancestor_checkouts
):
    """The control for the test above.

    MUTANT THIS KILLS: a filter written as "skip every candidate", which
    disables seeding altogether and makes every new worktree pay a 12.7 s cold
    build while the test above stays green.
    """
    from loregarden.services.symbol_map.refresh import seed_from_ancestor
    from loregarden.services.symbol_map.sources import head_sha

    primary, cold, _moved = ancestor_checkouts
    build_symbol_map(session, workspace.id, primary)

    seeded = seed_from_ancestor(session, workspace.id, cold, head_sha(cold))

    assert seeded is not None
    assert seeded.index_generation == _generation(), "R7.2: the seed stamps the constant too"


def test_a_cold_checkout_whose_only_ancestor_is_stale_full_builds_and_says_so(
    session: Session, workspace, ancestor_checkouts
):
    """The two halves of C3 meeting: no seed available, so the cold start is a
    full build, and the report says `seeded=False` rather than quietly
    reporting a seed it did not take.

    An integration-level test on purpose — `seed_from_ancestor` returning None
    is an interaction, and what a caller needs to know is that the refresh
    still lands a complete, current map.
    """
    primary, cold, _moved = ancestor_checkouts
    build_symbol_map(session, workspace.id, primary)
    _set_generation(session, _partition(session, workspace.id, primary).id, A_FOREIGN_GENERATION)

    report = refresh_symbol_map(session, workspace.id, cold)

    assert report.ok is True
    assert report.cold is True
    assert report.seeded is False
    assert map_status(session, workspace.id, cold).freshness is Freshness.MATCHES
    assert _partition(session, workspace.id, cold).index_generation == _generation()


# ---------------------------------------------------------------------------
# R4.5 — the constant lives in exactly one place, and is only ever compared
# ---------------------------------------------------------------------------


@pytest.fixture(name="package_sources", scope="module")
def package_sources_fixture() -> dict[str, str]:
    """Every module under `server/loregarden/`, read once for this module.

    Text first; only the handful of files mentioning the constant are parsed.
    """
    return {
        path.relative_to(SERVER_PACKAGE).as_posix(): path.read_text(encoding="utf-8")
        for path in SERVER_PACKAGE.rglob("*.py")
    }


def test_the_constant_is_defined_in_exactly_one_file(package_sources):
    """R4.5.

    A second definition is two vocabularies that agree until the day somebody
    bumps one — and the failure of a half-bumped generation is the worst shape
    this mechanism has: half the checkouts serve rows the other half refuses.

    `lg-code-knowledge-1189` is the live reason this is a test and not a
    convention: it owns derived-artifact-to-source anchors and must import this
    module rather than mint a generation vocabulary of its own.
    """
    definers = {
        path
        for path, source in package_sources.items()
        if GENERATION_CONSTANT in source and GENERATION_CONSTANT in _module_level_names(source)
    }

    assert definers == {"services/derived_index_generation.py"}, (
        f"{GENERATION_CONSTANT} is defined once; found {sorted(definers)}"
    )


def test_the_generation_is_compared_only_by_equality(package_sources):
    """R4's rule, enforced rather than written down.

    MUTANT THIS KILLS — and it is the one a reasonable author writes: an
    ordering comparison, `stored < CURRENT`, reasoning that an older generation
    can be upgraded in place. That is precisely the "newer is compatible"
    inference the format exists to forbid; a token has no order, and any
    difference means rebuild.

    Also refuses `int(...)` and `float(...)` over the value, which is how an
    ordering sneaks back in after the comparison operator is fixed.
    """
    assert _generation(), (
        "this census is vacuous until the generation exists: resolve the constant "
        "first, so the test cannot pass by nothing mentioning it"
    )
    ordered: dict[str, list[str]] = {}
    for path, source in package_sources.items():
        if GENERATION_CONSTANT not in source and "index_generation" not in source:
            continue
        offences = _ordering_offences(source)
        if offences:
            ordered[path] = offences

    assert ordered == {}, (
        "a schema generation is compared with == / != only, never ordered and never "
        f"parsed into a number: {ordered}"
    )


def test_the_module_names_the_two_compare_on_read_instances_that_already_exist():
    """R4's third job: the new module RECORDS the two existing instances rather
    than becoming a third.

    `fingerprint.FINGERPRINT_SCHEME` is hashed in and stored as a prefix and
    compared on read by `grounding.py` step 2; `contents.content_key` is
    self-invalidating. Neither is changed by this ticket (they are
    lg-code-knowledge-368's landed answer), and a reader of the new module has
    to be told they exist or will duplicate one.
    """
    import importlib

    doc = importlib.import_module(GENERATION_MODULE).__doc__ or ""

    assert "FINGERPRINT_SCHEME" in doc
    assert "content_key" in doc
    assert "lg-code-knowledge-1189" in doc, (
        "and the boundary against 1189, which must import this rather than invent one"
    )


def test_the_constant_has_the_decided_format():
    """R4's format decision, pinned so a later edit cannot quietly make it an
    integer or a date.

    Short, opaque, lowercase. An integer invites ordering; a date invites
    "newer than" reasoning. Both are the inference this mechanism forbids, and
    both would pass a test that only checked the value was a non-empty string.
    """
    value = _generation()

    assert isinstance(value, str)
    assert re.fullmatch(r"[a-z]{2,8}[0-9]{1,3}", value), (
        f"the FINGERPRINT_SCHEME form — a short opaque lowercase token, not an "
        f"integer and not a date; got {value!r}"
    )
    assert value != "", "the empty string is the PRE-MIGRATION value and must differ"


# ---------------------------------------------------------------------------
# The column's own shape
# ---------------------------------------------------------------------------


def test_the_generation_column_defaults_to_the_empty_string(migrated_engine):
    """A default of `""` and not of the constant.

    MUTANT THIS KILLS: a migration that backfills the constant onto every
    existing partition. That reads as tidiness and is the one thing the column
    may not do — it would stamp 9 live partitions as built under rules nobody
    checked, which is the laundering this whole requirement exists to prevent.
    """
    from loregarden.db.versions import symbol_map as symbol_map_migration
    from loregarden.db.versions import symbol_map_contents as contents_migration
    from loregarden.db.versions import symbol_map_fingerprint as fingerprint_migration
    from loregarden.db.versions import symbol_map_refresh as refresh_migration

    # `symbol_map_partitions.workspace_id` is a real foreign key the engine
    # enforces, so the legacy row needs a workspace to belong to. Written
    # through the model rather than as SQL: the table's NOT NULL columns are
    # not this test's subject, and hand-listing them is a setup that breaks
    # whenever an unrelated column is added.
    with Session(migrated_engine) as setup:
        setup.add(Workspace(id="w", slug="w", name="w", repo_path=""))
        setup.commit()

    with migrated_engine.begin() as conn:
        symbol_map_migration.m_symbol_map(conn)
        fingerprint_migration.m_symbol_map_fingerprint(conn)
        refresh_migration.m_symbol_map_refresh(conn)
        contents_migration.m_symbol_map_contents(conn)
        conn.execute(
            text(
                "INSERT INTO symbol_map_partitions "
                "(id, workspace_id, checkout_identity, checkout_root, head_sha, built_at) "
                "VALUES ('legacy', 'w', 'abc', '/tmp/legacy', 'deadbeef', '2026-12-01 00:00:00')"
            )
        )
        _apply_this_tickets_migration(conn)

    with migrated_engine.connect() as conn:
        stored = conn.execute(
            text("SELECT index_generation FROM symbol_map_partitions WHERE id = 'legacy'")
        ).scalar_one()

    assert stored in ("", None), (
        "a partition that predates this ticket must not be backfilled with the "
        f"current generation; got {stored!r}"
    )
    assert stored != _generation()


def test_the_model_declares_the_column(migrated_engine):
    """MUTANT THIS KILLS: the column on the model and not in the migration.

    Every other test here runs against `SQLModel.metadata.create_all`, which
    reads the MODEL, so a missing migration is invisible to all of them and
    arrives as a live `no such column` on the first production read.
    """
    assert "index_generation" in {column.name for column in inspect(SymbolMapPartition).columns}


def _apply_this_tickets_migration(conn) -> None:
    """Run this ticket's migration, resolved by the column it adds.

    Resolved rather than imported by name: the spec left the migration id to
    implement (trap 1 — the `after=` anchor is re-read from main), and read out
    of the registry so a migration written and never registered fails here.
    """
    import inspect as _inspect

    from loregarden.db.migrations import MIGRATIONS

    ours = [
        migrate
        for _migration_id, migrate in MIGRATIONS
        if "index_generation" in _source_of(migrate, _inspect)
    ]
    assert ours, "no REGISTERED migration adds index_generation; R4 needs one in db/versions/"
    for migrate in ours:
        migrate(conn)


def _source_of(migrate, _inspect) -> str:
    try:
        return _inspect.getsource(migrate)
    except (OSError, TypeError):  # pragma: no cover
        return ""


# ---------------------------------------------------------------------------
# Readers and small helpers.
# ---------------------------------------------------------------------------


def _module_level_names(source: str) -> set[str]:
    """Names this module BINDS at module level, imports excluded.

    An import of the constant is a use; an assignment is a second definition.
    """
    bound: set[str] = set()
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign):
            bound |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            bound.add(node.target.id)
    return bound


def _ordering_offences(source: str) -> list[str]:
    """Every `<`/`>`/`<=`/`>=` or numeric parse touching the generation."""
    offences: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Compare) and any(
            isinstance(op, (ast.Lt, ast.LtE, ast.Gt, ast.GtE)) for op in node.ops
        ):
            if _mentions_generation(node):
                offences.append(f"ordered comparison at line {node.lineno}")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"int", "float"}
            and _mentions_generation(node)
        ):
            offences.append(f"numeric parse at line {node.lineno}")
    return offences


def _mentions_generation(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and child.id == GENERATION_CONSTANT:
            return True
        if isinstance(child, ast.Attribute) and child.attr in {
            GENERATION_CONSTANT,
            "index_generation",
        }:
            return True
    return False


def _partition(session: Session, workspace_id: str, root: Path) -> SymbolMapPartition:
    return session.exec(
        select(SymbolMapPartition).where(
            SymbolMapPartition.workspace_id == workspace_id,
            SymbolMapPartition.checkout_identity == identify(root),
        )
    ).one()


def _set_generation(session: Session, partition_id: str, value: str) -> None:
    """Put a partition at *value* without going through a writer.

    A direct UPDATE rather than an ORM attribute set: the ORM identity map
    would leave the in-session object and the row disagreeing, and a reader
    that happened to use the cached object would read the generation the test
    thought it had replaced.
    """
    session.rollback()
    session.execute(
        text("UPDATE symbol_map_partitions SET index_generation = :value WHERE id = :pid"),
        {"value": value, "pid": partition_id},
    )
    session.commit()
    session.expire_all()


def _file_rows(session: Session, partition_id: str) -> list[SymbolMapFile]:
    return list(
        session.exec(select(SymbolMapFile).where(SymbolMapFile.partition_id == partition_id)).all()
    )


def _file_row_count(session: Session, partition_id: str) -> int:
    return len(_file_rows(session, partition_id))
