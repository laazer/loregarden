"""An empty free lane takes work the server queued behind a busy one.

lmkr-muse-build-93, 2026-12-23: queued behind lane 2 while every lane was full, it
stayed there after lane 5 came free with nothing waiting in it.
"""

import pytest
from loregarden.models.domain import (
    AgentSlot,
    OrchestrationRun,
    QueuedRun,
    QueuePosition,
    Ticket,
    Workspace,
)
from loregarden.services import queue_lanes
from loregarden.services.acceptance_criteria import serialize_criteria
from loregarden.services.queue_admission import QueueAdmissionService
from loregarden.services.queue_lanes import QueueLaneService
from sqlmodel import Session, select
from tests.factories import DEFAULT_CRITERIA


class _Dispatcher:
    def __init__(self, session: Session):
        self.session = session
        self.runs: dict[str, str] = {}

    def dispatch_orchestration(self, ticket, **_terms):
        run = OrchestrationRun(
            run_code=f"orch_{ticket.external_id}",
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
        )
        self.session.add(run)
        self.session.commit()
        self.runs[ticket.external_id] = run.id
        return run

    def dispatch_stage(self, ticket, entry):
        raise AssertionError("these lanes only run orchestrations")


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="lanes")
def lanes_fixture(session):
    return QueueLaneService(session, max_concurrent=2, dispatcher=_Dispatcher(session))


@pytest.fixture(name="add")
def add_fixture(session, lanes):
    workspace = Workspace(slug="proj", name="proj", repo_path=".")
    session.add(workspace)
    session.commit()

    def add(code: str, lane: int, *, chosen: bool, criteria: bool = True) -> Ticket:
        ticket = Ticket(
            external_id=code,
            workspace_id=workspace.id,
            title=code,
            acceptance_criteria_json=serialize_criteria(DEFAULT_CRITERIA if criteria else []),
        )
        session.add(ticket)
        session.commit()
        lanes.add_to_lane(ticket_id=ticket.id, slot_number=lane, lane_chosen=chosen)
        return ticket

    return add


def _entry(session: Session, ticket: Ticket) -> QueuedRun:
    session.expire_all()
    return session.exec(select(QueuedRun).where(QueuedRun.ticket_id == ticket.id)).one()


def _finish(lanes: QueueLaneService, code: str) -> None:
    lanes.on_orchestration_complete(lanes.dispatcher.runs[code])


def test_a_lane_that_comes_free_takes_what_the_server_queued_behind_a_busy_one(session, lanes, add):
    add("busy-1", 1, chosen=True)
    add("busy-2", 2, chosen=True)
    waiting = add("waiting", 1, chosen=False)
    behind = add("behind", 1, chosen=False)

    _finish(lanes, "busy-2")

    taken = _entry(session, waiting)
    assert (taken.slot_number, taken.status) == (2, QueuePosition.ACTIVE)
    left = _entry(session, behind)
    assert (left.slot_number, left.position, left.status) == (1, 1, QueuePosition.QUEUED)


def test_the_reconcile_pass_fills_a_lane_that_was_already_free(session, lanes, add):
    add("busy-1", 1, chosen=True)
    waiting = add("waiting", 1, chosen=False)

    lanes.reconcile_lanes()

    assert _entry(session, waiting).slot_number == 2


def test_an_entry_a_person_placed_keeps_its_lane(session, lanes, add):
    add("busy-1", 1, chosen=True)
    placed = add("placed", 1, chosen=True)

    lanes.reconcile_lanes()

    entry = _entry(session, placed)
    assert (entry.slot_number, entry.status) == (1, QueuePosition.QUEUED)


def test_moving_an_entry_makes_the_lane_a_persons_choice(session, lanes, add):
    add("busy-1", 1, chosen=True)
    add("busy-2", 2, chosen=True)
    waiting = add("waiting", 1, chosen=False)

    assert lanes.move_entry(_entry(session, waiting).id, slot_number=2, position=1)

    assert _entry(session, waiting).lane_chosen is True


def test_a_lane_runs_its_own_queue_before_taking_another_lanes(session, lanes, add):
    add("busy-1", 1, chosen=True)
    add("busy-2", 2, chosen=True)
    other = add("other", 1, chosen=False)
    own = add("own", 2, chosen=True)

    _finish(lanes, "busy-2")

    assert _entry(session, own).status is QueuePosition.ACTIVE
    assert _entry(session, other).slot_number == 1


def test_an_entry_that_would_be_refused_is_passed_over(session, lanes, add):
    """A ticket with no criteria is held; taking it would wedge the free lane."""
    add("busy-1", 1, chosen=True)
    held = add("held", 1, chosen=False, criteria=False)
    runnable = add("runnable", 1, chosen=False)

    lanes.reconcile_lanes()

    assert _entry(session, held).slot_number == 1
    assert _entry(session, held).failure_reason == ""
    assert _entry(session, runnable).slot_number == 2


def test_nothing_moves_while_the_server_is_stopping(session, lanes, add, monkeypatch):
    add("busy-1", 1, chosen=True)
    waiting = add("waiting", 1, chosen=False)
    monkeypatch.setattr(queue_lanes, "server_stopping_reason", lambda: "reloading")

    lanes.reconcile_lanes()

    assert _entry(session, waiting).slot_number == 1


def test_a_start_that_found_every_lane_full_may_run_in_any(session, lanes, add):
    """The writer behind lmkr-muse-build-93's wait."""
    add("busy-1", 1, chosen=True)
    add("busy-2", 2, chosen=True)
    for slot in session.exec(select(AgentSlot)).all():
        assert not slot.is_available
    ticket = Ticket(
        external_id="late",
        workspace_id=session.exec(select(Workspace)).first().id,
        title="late",
        acceptance_criteria_json=serialize_criteria(DEFAULT_CRITERIA),
    )
    session.add(ticket)
    session.commit()
    admission = QueueAdmissionService(session)
    admission.lanes = lanes

    reservation = admission.reserve_orchestration(ticket)

    assert not reservation.admitted
    assert _entry(session, ticket).lane_chosen is False
