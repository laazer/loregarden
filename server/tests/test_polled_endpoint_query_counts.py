"""The endpoints the UI polls read a fixed number of statements, whatever the row count.

A 120s profile of the live server (2026-12-07) spent 91.5% of its active time in
SQLAlchemy and SQLite, behind these reads, each of which ran queries per row: the
inbox read every card's ticket, workspace, template and review kit one at a time.
Each test here counts the statements one request runs over the production-shaped
scenario, adds rows of the kind the endpoint lists, and counts again: the second
count must equal the first. Rows are added twice (``GROWTH`` then ``2 * GROWTH``),
so the first batch can open every code path a kind of row takes and the
comparison is between equal mixes, not between a code path being reached or not.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from loregarden.db.session import get_session
from loregarden.main import app
from loregarden.models.domain import (
    AgentSlot,
    Approval,
    ApprovalKind,
    MergeQueueEntry,
    MergeQueueState,
    OrchestrationRunStatus,
    QueuedRun,
    QueuePosition,
    RunStatus,
    ShipProbe,
    TicketState,
    Workspace,
)
from loregarden.models.domain.enums import PrListingState, QueueEntryKind, utcnow
from loregarden.services.orchestration import OrchestrationService
from loregarden.testing.factories import (
    make_agent_run,
    make_artifact,
    make_orchestration_run,
    make_ticket,
    make_workspace,
)
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

#: Rows added per step. Large enough that a per-row query would move the count
#: by a dozen statements, small enough to keep the setup quick.
GROWTH = 6


@dataclass(frozen=True)
class Reading:
    statements: int
    #: Values bound across all of them: an `IN (...)` of every open ticket is one
    #: statement whose cost still grows with the table.
    parameters: int


@dataclass
class Counter:
    engine: Engine
    client: TestClient

    def statements(self, path: str) -> int:
        return self.read(path).statements

    def read(self, path: str) -> Reading:
        """What one GET of ``path`` runs, after a warm-up request."""
        assert self.client.get(path).status_code == 200
        seen: list[int] = []

        def record(_conn, _cursor, _statement, params, _context, _many) -> None:
            seen.append(len(params))

        event.listen(self.engine, "before_cursor_execute", record)
        try:
            response = self.client.get(path)
        finally:
            event.remove(self.engine, "before_cursor_execute", record)
        assert response.status_code == 200, response.text
        return Reading(statements=len(seen), parameters=sum(seen))


@pytest.fixture(name="counter")
def counter_fixture(prod_shape_session, isolated_db) -> Iterator[Counter]:
    """The app over the scenario (seeded workspaces, templates and all), no lifespan."""

    def session_override():
        with Session(isolated_db) as session:
            yield session

    app.dependency_overrides[get_session] = session_override
    try:
        yield Counter(isolated_db, TestClient(app))
    finally:
        app.dependency_overrides.pop(get_session, None)


@contextmanager
def _writer(engine: Engine) -> Iterator[Session]:
    with Session(engine) as session:
        yield session
        session.commit()


def _seeded_workspace(session: Session) -> Workspace:
    return session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()


Grow = Callable[[Engine, int, int], None]


def _flat_as_rows_grow(counter: Counter, path: str, grow: Grow) -> tuple[Reading, Reading]:
    grow(counter.engine, 0, GROWTH)
    with_some = counter.read(path)
    grow(counter.engine, GROWTH, GROWTH)
    with_twice_as_many = counter.read(path)
    assert with_twice_as_many.statements == with_some.statements, (
        f"{path} ran {with_some.statements} statements over {GROWTH} added rows and "
        f"{with_twice_as_many.statements} over {2 * GROWTH}: it queries per row"
    )
    return with_some, with_twice_as_many


#: Every kind the inbox renders differently: kit kinds, routable kinds, an agent
#: waiter (with a run), a stage park and a hand-over.
_CARD_KINDS = (
    ApprovalKind.WORKFLOW_GATE,
    ApprovalKind.REWORK_PAUSE,
    ApprovalKind.BLOCK_DECISION,
    ApprovalKind.CLI_QUESTION,
    ApprovalKind.HUMAN_ACTION,
    ApprovalKind.STAGE_PARK,
)


def grow_inbox(engine: Engine, start: int, count: int) -> None:
    with _writer(engine) as session:
        workspace = _seeded_workspace(session)
        for n in range(start, start + count):
            ticket = make_ticket(
                session,
                workspace_id=workspace.id,
                ticket_id=f"inbox-count-{n}",
                state=TicketState.IN_PROGRESS,
            )
            OrchestrationService(session).ensure_workflow_instance(ticket)
            make_artifact(
                session,
                ticket_id=ticket.id,
                kind="evidence",
                title="review kit",
                content={"review": {"steps": [{"action": "Open it", "expect": "It opens"}]}},
            )
            kind = _CARD_KINDS[n % len(_CARD_KINDS)]
            run = (
                make_agent_run(
                    session,
                    workspace_id=workspace.id,
                    ticket_id=ticket.id,
                    status=RunStatus.AWAITING_PERMISSION,
                )
                if kind is ApprovalKind.CLI_QUESTION
                else None
            )
            session.add(
                Approval(
                    ticket_id=ticket.id,
                    workspace_id=workspace.id,
                    run_id=run.id if run else None,
                    kind=kind,
                    title=f"card {n}",
                    stage_key="implement",
                    checklist_json=json.dumps(["Does it work?"]),
                )
            )


def test_the_inbox_reads_a_fixed_number_of_statements(counter):
    _flat_as_rows_grow(counter, "/api/inbox/approvals", grow_inbox)


def grow_running_tickets(engine: Engine, start: int, count: int) -> None:
    with _writer(engine) as session:
        workspace = _seeded_workspace(session)
        for n in range(start, start + count):
            ticket = make_ticket(
                session,
                workspace_id=workspace.id,
                ticket_id=f"summary-count-{n}",
                state=TicketState.IN_PROGRESS,
            )
            orchestration = make_orchestration_run(
                session, workspace_id=workspace.id, ticket_id=ticket.id, run_code=f"O-{n}"
            )
            orchestration.status = OrchestrationRunStatus.RUNNING
            make_agent_run(
                session,
                workspace_id=workspace.id,
                ticket_id=ticket.id,
                orchestration_run_id=orchestration.id,
                status=RunStatus.RUNNING,
            )


def test_the_status_summary_reads_a_fixed_number_of_statements(counter):
    with_some, with_twice_as_many = _flat_as_rows_grow(
        counter, "/api/tickets/status-summary", grow_running_tickets
    )
    # It counts every ticket, so the open ones are most of the table; binding
    # each of their ids into the activity queries cost more than the queries.
    assert with_twice_as_many.parameters == with_some.parameters


def grow_stopped_entries(engine: Engine, start: int, count: int) -> None:
    with _writer(engine) as session:
        workspace = _seeded_workspace(session)
        top = max(session.exec(select(MergeQueueEntry.position)).all(), default=0)
        now = utcnow()
        for n in range(start, start + count):
            ticket = make_ticket(session, workspace_id=workspace.id, ticket_id=f"queue-count-{n}")
            # Stopped entries: each one asks whether a later entry replaced it.
            session.add(
                MergeQueueEntry(
                    workspace_id=workspace.id,
                    ticket_id=ticket.id,
                    pr_number=9000 + n,
                    pr_url=f"https://example.test/pull/{9000 + n}",
                    pr_head_branch=f"b-{n}",
                    source_branch=f"b-{n}",
                    head_sha=f"{n:040x}",
                    position=top + 1 + n,
                    state=MergeQueueState.FAILED,
                    enqueued_at=now - timedelta(minutes=n + 1),
                    state_changed_at=now - timedelta(seconds=n),
                )
            )


def test_the_merge_queue_overview_reads_a_fixed_number_of_statements(counter):
    _flat_as_rows_grow(counter, "/api/merge-queue?limit=100", grow_stopped_entries)


def grow_lane_entries(engine: Engine, start: int, count: int) -> None:
    with _writer(engine) as session:
        workspace = _seeded_workspace(session)
        for n in range(start, start + count):
            ticket = make_ticket(
                session,
                workspace_id=workspace.id,
                ticket_id=f"queued-count-{n}",
                state=TicketState.IN_PROGRESS,
            )
            OrchestrationService(session).ensure_workflow_instance(ticket)
            # A lane entry has no run yet, so its agent is priced from the
            # ticket's stages: the per-entry stage resolution this guards.
            session.add(
                QueuedRun(
                    ticket_id=ticket.id,
                    workspace_id=workspace.id,
                    status=QueuePosition.QUEUED,
                    entry_kind=QueueEntryKind.ORCHESTRATION,
                    slot_number=1,
                    position=n + 1,
                )
            )


def test_the_queued_runs_read_a_fixed_number_of_statements(counter):
    _flat_as_rows_grow(counter, "/api/parallel/queued-runs", grow_lane_entries)


def grow_probed_workspaces(engine: Engine, start: int, count: int) -> None:
    with _writer(engine) as session:
        for n in range(start, start + count):
            workspace = make_workspace(session, slug=f"ship-count-{n}")
            session.add(
                ShipProbe(
                    workspace_id=workspace.id,
                    probed_at=utcnow(),
                    listing_state=PrListingState.COMPLETE,
                )
            )


def test_the_done_ticket_ship_read_is_one_query_for_every_workspace(counter):
    _flat_as_rows_grow(counter, "/api/done-ticket-ship", grow_probed_workspaces)


#: What `orchestration_lease_expired` reads for one lane with no child tickets:
#: the subtree walk, then the in-flight run and the latest finish beneath it.
#: Bounded by `MAX_LANE_COUNT`; see the `ceiling:` marker in `get_active_runs`.
LEASE_STATEMENTS_PER_LANE = 4


def grow_lanes(engine: Engine, start: int, count: int) -> None:
    with _writer(engine) as session:
        workspace = _seeded_workspace(session)
        for n in range(start, start + count):
            ticket = make_ticket(
                session,
                workspace_id=workspace.id,
                ticket_id=f"lane-count-{n}",
                state=TicketState.IN_PROGRESS,
            )
            orchestration = make_orchestration_run(
                session, workspace_id=workspace.id, ticket_id=ticket.id, run_code=f"L-{n}"
            )
            orchestration.status = OrchestrationRunStatus.RUNNING
            orchestration.last_seen_at = utcnow()
            make_agent_run(
                session,
                workspace_id=workspace.id,
                ticket_id=ticket.id,
                orchestration_run_id=orchestration.id,
                status=RunStatus.RUNNING,
                started_at=utcnow(),
            )
            # The seeded pool already holds the first lanes; occupy those.
            slot = session.exec(
                select(AgentSlot).where(AgentSlot.slot_number == n + 1)
            ).first() or AgentSlot(slot_number=n + 1)
            slot.is_available = False
            slot.current_orchestration_run_id = orchestration.id
            slot.assigned_at = utcnow()
            session.add(slot)


def test_the_active_runs_batch_everything_but_the_lease_check(counter):
    """Lanes are capped at twelve, so the per-lane lease check is a ceiling, not a
    leak: every other read (holds, occupants, cards' runs) is shared by all lanes."""

    grow_lanes(counter.engine, 0, 3)
    three = counter.statements("/api/parallel/active-runs")
    grow_lanes(counter.engine, 3, 3)
    six = counter.statements("/api/parallel/active-runs")
    assert len(counter.client.get("/api/parallel/active-runs").json()["active_runs"]) == 6
    assert six - three <= 3 * (LEASE_STATEMENTS_PER_LANE + 1), (
        f"three more lanes cost {six - three} statements; the lease check and each "
        "card's latest run account for at most "
        f"{LEASE_STATEMENTS_PER_LANE + 1} a lane"
    )
