"""What committing a plan COSTS: the ceiling, the growth curve, and the write-free path.

Measured 2026-12-15 with cProfile and re-measured 2026-12-19 on the landed tree:
committing the 121-item / 279-edge reference plan ran 40,802 SQL statements inside
`studio_plan_commit.commit_plan`, 34,132 of them (83.6%) inside `wait_path` — cycle
detection walked the dependency graph from scratch for every edge the commit added
(lg-carry-product-3348).

Three things are measured here, and the second is the one a ceiling alone would
not catch:

* `test_committing_the_reference_plan_stays_under_the_statement_ceiling` — C1. The
  ceiling, over `commit_plan` rather than `commit_session`, because `commit_plan`
  has two callers (`ticket_studio_service.commit_session` and
  `ticket_plans.commit_ticket_plan`) and the ceiling covers both.
* `test_statements_grow_linearly_in_the_plans_edges` — C2. A per-edge graph walk
  reintroduced on a smaller fixture passes a ceiling; it cannot pass this.
* `test_building_a_plan_commit_and_asking_for_violations_runs_no_more_sql` — C9.
  `ticket_plans.propose_plan` and `update_plan_draft` build a `PlanCommit` solely
  to call `violations()`, on every proposal and every draft edit, writing nothing.
  Loading the wait graph in `__init__` would tax that path — a regression wearing
  this fix's clothes.

Both counters are read, statements AND bound parameters, following
`tests/test_polled_endpoint_query_counts.py`: one `IN (...)` of every ticket in the
database is a single statement whose cost still grows with the table, so a batched
read that merely moved the growth from the statement count into the parameter count
has to be visible here.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import pytest
from loregarden.models.domain import TicketStudioSession, Workspace
from loregarden.models.domain.ticket_studio_schemas import TicketStudioSessionCreate
from loregarden.services.tickets import studio_plan_commit, ticket_studio_service
from loregarden.services.tickets.studio_plan_commit import PlanCommit
from loregarden.services.tickets.ticket_studio_service import TicketStudioService
from loregarden.testing.factories import make_workspace_with_workflow
from loregarden.testing.plan_shapes import (
    DOUBLED_MILESTONES,
    PLAN_WORKSPACES,
    reference_shaped_draft,
)
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlmodel import Session, select
from tests.conftest import _ENGINE_BINDINGS
from tests.db_templates import copy_database, open_wal, without_fsync

#: The ceiling on statements inside `commit_plan` over the reference plan, against the
#: 40,802 measured on the landed tree (evidence 61604b5c). The ticket was written
#: asking for an order of magnitude — 4,080 — and the operator RAISED that bar to
#: 5,400 on 2026-12-21, after implement measured 5,198 and reported the per-function
#: attribution rather than re-shaping `ticket_service.create_ticket` to reach lower.
#: So this is not a tenth of the baseline and is not meant to be: ~4,100 statements of
#: `create_ticket` x 129 tickets is the floor the ticket itself calls the honest part,
#: and 5,400 sits just above the measurement with room for the create path to move a
#: little, while staying far below what any per-edge graph walk costs.
COMMIT_PLAN_STATEMENT_CEILING = 5_400

#: The other counter. Bound parameters are what a batched `IN (...)` read spends
#: instead of statements, so a ceiling on statements alone is one a
#: chunked-but-still-quadratic read walks straight through. NOT a tenth of the 70,588
#: baseline: measured per phase on 2026-12-19, `create_items` alone binds 13,796 of
#: them inserting the plan's 121 tickets, and `ticket_service.create_ticket` x 129 is
#: the floor this ticket does not reach past. This is set above that measured floor
#: and far below `write_edges`' 32,847 on its own, so the per-edge cost cannot
#: survive by moving from the statement count into this one.
COMMIT_PLAN_PARAMETER_CEILING = 20_000

#: What it cost before the fix, so a reader can see what the ceiling is a tenth of.
#: Measured in this harness on 2026-12-19 at 1f4bc8dd74, reproducing the plan stage's
#: own figure (evidence 61604b5c) exactly: 40,802 statements / 70,588 bound parameters,
#: of which `write_edges` was 21,444 / 32,847 and `finish` 15,490 / 23,938.
BASELINE_STATEMENTS = 40_802
BASELINE_PARAMETERS = 70_588

#: Twice the edges may cost at most this much more — the criterion's own number.
#: Linear growth puts the doubled draft at about 2x (its 241 tickets are created
#: instead of 121, and `ticket_service.create_ticket` is the floor this ticket does
#: not reach past), which leaves 0.5x of headroom. A graph walked once per edge puts
#: it at 3.74x, measured under the defect on 2026-12-19.
MAX_RATIO_AT_TWICE_THE_EDGES = 2.5

#: What the pair costs today, with the defect fully present, so a reader can see that
#: the bar is set between the two regimes and not above both.
RATIO_UNDER_THE_DEFECT = 3.74

#: SQLite's own bound-parameter limit is 999; `workflow_service._ID_CHUNK` sets the
#: precedent for staying well inside it. A batched read that binds more than this in
#: one statement is one `OperationalError` away from failing on exactly the plans
#: this ticket is for.
MAX_PARAMETERS_IN_ONE_STATEMENT = 400


@dataclass(frozen=True)
class Reading:
    statements: int
    #: Values bound across all of them, and the widest single statement's share.
    parameters: int
    widest_statement: int

    def __str__(self) -> str:
        return (
            f"{self.statements} statements, {self.parameters} bound parameters "
            f"(widest single statement: {self.widest_statement})"
        )


@contextmanager
def recording(engine: Engine) -> Iterator[list[int]]:
    """Collect the bound-parameter count of every statement run on ``engine``."""
    seen: list[int] = []

    def record(_conn, _cursor, _statement, params, _context, _many) -> None:
        seen.append(len(params) if params is not None else 0)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


def _reading(seen: list[int]) -> Reading:
    return Reading(
        statements=len(seen), parameters=sum(seen), widest_statement=max(seen, default=0)
    )


def _studio_session_over(session: Session, draft) -> tuple[TicketStudioService, str]:
    """A Ticket Studio session carrying ``draft``, ready to commit."""
    for slug in PLAN_WORKSPACES:
        # With a workflow template: a workspace that cannot hold an executable work
        # item cannot hold a plan's tickets either. Idempotent, and the seeded
        # workspaces are among these slugs without one.
        make_workspace_with_workflow(session, slug=slug)
    service = TicketStudioService(session)
    created = service.create_session(
        TicketStudioSessionCreate(workspace_slug="loregarden", title="TinkerCG plan")
    )
    service.update_plan_workspaces(created.id, list(PLAN_WORKSPACES))
    service.update_draft(created.id, draft)
    return service, created.id


def commit_cost(
    monkeypatch: pytest.MonkeyPatch, engine: Engine, session: Session, draft
) -> Reading:
    """What one `commit_plan` costs, driven all the way through `commit_session`.

    The count is taken AROUND `commit_plan` rather than around `commit_session`, so
    the ceiling it feeds covers `ticket_plans.commit_ticket_plan` — the other caller —
    and excludes the session bookkeeping neither of them shares.
    """
    service, session_id = _studio_session_over(session, draft)
    readings: list[Reading] = []
    real = studio_plan_commit.commit_plan

    def counted(*args, **kwargs):
        with recording(engine) as seen:
            result = real(*args, **kwargs)
        readings.append(_reading(seen))
        return result

    monkeypatch.setattr(ticket_studio_service, "commit_plan", counted)
    service.commit_session(session_id)
    assert len(readings) == 1, f"commit_plan ran {len(readings)} times, not once"
    return readings[0]


@contextmanager
def fresh_plan_database(tmp_path_factory, seeded_template, monkeypatch) -> Iterator[Session]:
    """An independent copy of the database every test here starts from, with every
    module-global engine binding pointed at it.

    `isolated_db` is autouse and gives a test exactly one, and C2 needs two
    INDEPENDENT ones: running the doubled draft into the database the reference draft
    already filled would measure growth in rows as well as growth in edges, which is
    the one thing that comparison is for. Copied from the same `seeded_template`
    `isolated_db` copies, so the two commits in C2 begin byte-identical and the only
    difference between them is the draft.
    """
    database = tmp_path_factory.mktemp("plan-cost-db") / "plan-cost.db"
    copy_database(seeded_template.database, database)
    engine = create_engine(
        f"sqlite:///{database}", connect_args={"check_same_thread": False, "timeout": 30}
    )
    without_fsync(engine)
    open_wal(engine, database)
    try:
        with monkeypatch.context() as patched:
            for target in _ENGINE_BINDINGS:
                patched.setattr(target, engine)
            with Session(engine) as session:
                yield session
    finally:
        engine.dispose()


# --- C1: the ceiling ----------------------------------------------------------


def test_committing_the_reference_plan_stays_under_the_statement_ceiling(
    db_session: Session, isolated_db: Engine, monkeypatch: pytest.MonkeyPatch
):
    """C1. 40,802 statements is what an operator waits 6-14 seconds for."""
    reading = commit_cost(monkeypatch, isolated_db, db_session, reference_shaped_draft())

    assert reading.statements <= COMMIT_PLAN_STATEMENT_CEILING, (
        f"commit_plan ran {reading} over the reference plan; the ceiling is "
        f"{COMMIT_PLAN_STATEMENT_CEILING} statements against a {BASELINE_STATEMENTS} baseline"
    )
    assert reading.parameters <= COMMIT_PLAN_PARAMETER_CEILING, (
        f"commit_plan bound {reading.parameters} parameters over the reference plan "
        f"(ceiling {COMMIT_PLAN_PARAMETER_CEILING}): the cost moved out of the statement "
        "count and into the parameter count rather than going away"
    )


def test_no_single_batched_read_binds_more_than_one_chunk(
    db_session: Session, isolated_db: Engine, monkeypatch: pytest.MonkeyPatch
):
    """C1's other half: the batched reads chunk, so a larger plan cannot hit SQLite's
    999-parameter limit. A single `IN (...)` over every id in a 121-item plan passes
    the statement ceiling and raises OperationalError on the next plan up."""
    reading = commit_cost(monkeypatch, isolated_db, db_session, reference_shaped_draft())

    assert reading.widest_statement <= MAX_PARAMETERS_IN_ONE_STATEMENT, (
        f"one statement bound {reading.widest_statement} parameters; batched IN(...) reads "
        f"chunk at {MAX_PARAMETERS_IN_ONE_STATEMENT} (SQLite's limit is 999)"
    )


# --- C2: the growth curve -----------------------------------------------------


@pytest.mark.slow(
    reason="it commits two whole plans — the 121-item reference and its 241-item double, "
    "362 tickets through ticket_service.create_ticket, which this ticket scopes out of "
    "further reduction as the honest part. Measured 2026-12-21 on this tree: 1.41s and "
    "2.95s for the two commits against 0.04s for everything else in the test, so there is "
    "no harness cost to trim; one reference commit alone is 1.41s, so no pair of commits "
    "fits a 2s budget. Committing smaller plans instead would be the fixture that cannot "
    "see the defect: the quadratic is edges x reachable graph, and shrinking the plan "
    "shrinks both factors (same-items-twice-the-edges measures 1.47x under the defect and "
    "passes this test's own 2.5x bar)."
)
def test_statements_grow_linearly_in_the_plans_edges(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory,
    seeded_template,
):
    """C2. The criterion a ceiling alone would not catch, because a per-edge graph
    walk reintroduced on a smaller fixture passes a ceiling.

    The second draft carries twice the first's dependency edges, 343 against 167,
    and each is committed into its own byte-identical copy of the same database.

    It reaches twice the edges by doubling the PLAN rather than by hanging twice as
    many edges off the same 121 items, and that is not an accident of fixture
    convenience: `wait_path`'s per-edge BFS explores the reachable set, which in a
    121-item plan is already the whole subtree, so its per-edge cost is capped at
    ~O(items) no matter how many edges exist. Measured under the defect on
    2026-12-19, same-items-twice-the-edges costs 1.47x — it passes a 2.5x bar with
    the defect fully present. The quadratic is edges x reachable graph; a fixture
    that grows one factor and pins the other cannot see it.
    """
    readings = []
    for milestones in (None, DOUBLED_MILESTONES):
        draft = (
            reference_shaped_draft() if milestones is None else reference_shaped_draft(milestones)
        )
        with fresh_plan_database(tmp_path_factory, seeded_template, monkeypatch) as session:
            readings.append(commit_cost(monkeypatch, session.get_bind(), session, draft))
    reference, doubled = readings

    statement_ratio = doubled.statements / reference.statements
    assert statement_ratio < MAX_RATIO_AT_TWICE_THE_EDGES, (
        f"twice the edges cost {statement_ratio:.2f}x the statements ({reference} -> "
        f"{doubled}); linear growth lands near 2x, and {RATIO_UNDER_THE_DEFECT}x is "
        "what a graph walked once per edge costs"
    )
    parameter_ratio = doubled.parameters / reference.parameters
    assert parameter_ratio < MAX_RATIO_AT_TWICE_THE_EDGES, (
        f"twice the edges bound {parameter_ratio:.2f}x the parameters ({reference} -> "
        f"{doubled}): a batched read that binds every id in the plan on every edge "
        "costs the same quadratic in a counter the statement count cannot see"
    )


# --- C9: the write-free path ---------------------------------------------------

#: What constructing a `PlanCommit` over the reference draft and calling `violations()`
#: cost on the code BEFORE this change, measured by
#: `test_the_violations_ceiling_is_the_pre_change_measurement`'s own harness on
#: 2026-12-19 at 1f4bc8dd74. Measuring it after the change would prove nothing: the
#: point is that this path did not get more expensive.
VIOLATIONS_STATEMENT_CEILING = 1
VIOLATIONS_PARAMETER_CEILING = 4


def violations_cost(engine: Engine, session: Session, draft) -> Reading:
    """What `propose_plan` and `update_plan_draft` spend asking for violations."""
    for slug in PLAN_WORKSPACES:
        # With a workflow template: a workspace that cannot hold an executable work
        # item cannot hold a plan's tickets either. Idempotent, and the seeded
        # workspaces are among these slugs without one.
        make_workspace_with_workflow(session, slug=slug)
    home = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    service = TicketStudioService(session)
    created = service.create_session(
        TicketStudioSessionCreate(workspace_slug="loregarden", title="TinkerCG plan")
    )
    service.update_plan_workspaces(created.id, list(PLAN_WORKSPACES))
    service.update_draft(created.id, draft)
    session_row = session.get(TicketStudioSession, created.id)
    assert session_row is not None
    with recording(engine) as seen:
        PlanCommit(
            session,
            session_row,
            home_workspace=home,
            parent_ticket=None,
            selected=draft,
            full_draft=draft,
            plan_workspaces=list(PLAN_WORKSPACES),
            documents=[],
        ).violations()
    return _reading(seen)


def test_building_a_plan_commit_and_asking_for_violations_runs_no_more_sql(
    db_session: Session, isolated_db: Engine
):
    """C9. The proposal path writes nothing and must stay as cheap as it was."""
    reading = violations_cost(isolated_db, db_session, reference_shaped_draft())

    assert reading.statements <= VIOLATIONS_STATEMENT_CEILING, (
        f"constructing a PlanCommit and calling violations() ran {reading}; before this "
        f"change it ran {VIOLATIONS_STATEMENT_CEILING} statements. propose_plan and "
        "update_plan_draft take this path on every proposal and every draft edit and "
        "write nothing — the wait graph belongs in write_edges, not in __init__"
    )
    assert reading.parameters <= VIOLATIONS_PARAMETER_CEILING, (
        f"the violations path bound {reading.parameters} parameters against "
        f"{VIOLATIONS_PARAMETER_CEILING} before this change"
    )
