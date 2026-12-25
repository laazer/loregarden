"""The active-runs feed promises an order and carries liveness.

`lg-hive-workplace-900`, requirements **R1** and **R2**. The Floor draws one
character per entry of this feed and keeps a character at the desk it was first
given, so the *feed* has to promise the order — a client-side sort over a list
whose order changes every read would reshuffle the office on every poll, and the
`AgentSlot` read behind it has no `order_by` at all (slot numbers are reused, so
slot 1 may hold a run newer than slot 4's).

Both `GET /active-runs` and `GET /parallel/status` read through
`ParallelQueueService.get_active_runs`, so one order and one liveness stamp
serve every consumer.

These tests are written before the behaviour exists; each fails on its
assertion, naming the value it got.
"""

from datetime import datetime, timedelta, timezone

import pytest
from loregarden.models.domain import (
    AgentRun,
    AgentSlot,
    OrchestrationRun,
    OrchestrationRunStatus,
    RunStatus,
    Ticket,
    Workspace,
)
from loregarden.services.parallel_queue import ParallelQueueService
from loregarden.services.queue_cards import orchestration_card, run_card
from loregarden.services.queue_lanes import QueueLaneService
from sqlmodel import Session, select

NOW = datetime(2026, 11, 27, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="workspace")
def workspace_fixture(session):
    ws = Workspace(slug="proj", name="proj", repo_path=".")
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


@pytest.fixture(name="lanes")
def lanes_fixture(session):
    """Six slots, the live `lane_count`."""
    service = QueueLaneService(session, max_concurrent=6)
    service.slots.initialize_slots()
    return service


def _ticket(session: Session, workspace_id: str, code: str) -> Ticket:
    ticket = Ticket(external_id=code, workspace_id=workspace_id, title=f"Ticket {code}")
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def _run(session: Session, ticket: Ticket, run_id: str, **kwargs) -> AgentRun:
    run = AgentRun(
        id=run_id,
        run_code=run_id,
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="backend_implementer",
        stage_key="implement",
        status=kwargs.pop("status", RunStatus.RUNNING),
        **kwargs,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def _occupy(session: Session, slot_number: int, *, assigned_at, **held) -> AgentSlot:
    slot = session.exec(select(AgentSlot).where(AgentSlot.slot_number == slot_number)).one()
    slot.is_available = False
    slot.assigned_at = assigned_at
    for field, value in held.items():
        setattr(slot, field, value)
    session.add(slot)
    session.commit()
    return slot


# --------------------------------------------------------------------------
# R1 — the order
# --------------------------------------------------------------------------


def test_cards_out_of_slot_order_come_back_in_assigned_at_order(session, workspace, lanes):
    """R1-a. Slot number is not the order: slot 3 was claimed first here."""
    ticket = _ticket(session, workspace.id, "T-1")
    _run(session, ticket, "run-late")
    _run(session, ticket, "run-middle")
    _run(session, ticket, "run-early")
    _occupy(session, 1, assigned_at=NOW - timedelta(minutes=1), current_run_id="run-late")
    _occupy(session, 2, assigned_at=NOW - timedelta(minutes=5), current_run_id="run-middle")
    _occupy(session, 3, assigned_at=NOW - timedelta(minutes=9), current_run_id="run-early")

    cards = ParallelQueueService(session).get_active_runs()

    assert [card["run_id"] for card in cards] == ["run-early", "run-middle", "run-late"]


def test_a_tie_on_assigned_at_breaks_on_run_id(session, workspace, lanes):
    """R1-b. Two claims in the same instant must still have one answer, or the
    office reshuffles between two reads that saw identical data."""
    ticket = _ticket(session, workspace.id, "T-1")
    same = NOW - timedelta(minutes=3)
    _run(session, ticket, "run-bbb")
    _run(session, ticket, "run-aaa")
    _occupy(session, 1, assigned_at=same, current_run_id="run-bbb")
    _occupy(session, 2, assigned_at=same, current_run_id="run-aaa")

    cards = ParallelQueueService(session).get_active_runs()

    assert [card["run_id"] for card in cards] == ["run-aaa", "run-bbb"]


def test_a_card_with_no_assigned_at_sorts_last(session, workspace, lanes):
    """R1-c. A claim with no time on it is not the oldest claim — sorting `None`
    first (what a naive key does) would put it at desk zero on every read."""
    ticket = _ticket(session, workspace.id, "T-1")
    _run(session, ticket, "run-timed")
    _run(session, ticket, "run-untimed")
    _occupy(session, 1, assigned_at=None, current_run_id="run-untimed")
    _occupy(session, 2, assigned_at=NOW - timedelta(minutes=2), current_run_id="run-timed")

    cards = ParallelQueueService(session).get_active_runs()

    assert [card["run_id"] for card in cards] == ["run-timed", "run-untimed"]


def test_two_cards_with_no_assigned_at_still_order_on_run_id(session, workspace, lanes):
    """Mutation guard for R1-c: appending the null-claim cards in slot order
    passes the test above. Two of them pin that the tail is ordered too."""
    ticket = _ticket(session, workspace.id, "T-1")
    _run(session, ticket, "run-zzz")
    _run(session, ticket, "run-mmm")
    _occupy(session, 1, assigned_at=None, current_run_id="run-zzz")
    _occupy(session, 2, assigned_at=None, current_run_id="run-mmm")

    cards = ParallelQueueService(session).get_active_runs()

    assert [card["run_id"] for card in cards] == ["run-mmm", "run-zzz"]


def test_the_sort_survives_a_naive_assigned_at_read_back_from_sqlite(session, workspace, lanes):
    """R1's named risk: `assigned_at` reads back naive. Sorting the raw column
    beside a normalised one raises `TypeError: can't compare offset-naive and
    offset-aware datetimes`, which is a 500 on the board rather than a shuffle.

    Written naive on purpose — this is how every row in the live table looks.
    """
    ticket = _ticket(session, workspace.id, "T-1")
    _run(session, ticket, "run-naive-b")
    _run(session, ticket, "run-naive-a")
    _occupy(
        session,
        1,
        assigned_at=(NOW - timedelta(minutes=1)).replace(tzinfo=None),
        current_run_id="run-naive-b",
    )
    _occupy(
        session,
        2,
        assigned_at=(NOW - timedelta(minutes=4)).replace(tzinfo=None),
        current_run_id="run-naive-a",
    )

    cards = ParallelQueueService(session).get_active_runs()

    assert [card["run_id"] for card in cards] == ["run-naive-a", "run-naive-b"]


def test_a_lane_and_a_single_stage_run_are_ordered_against_each_other(session, workspace, lanes):
    """The sort is on the returned list, after `_occupant_card`, so it covers
    both occupant kinds. Sorting inside one builder would leave the two kinds
    interleaved by slot.
    """
    ticket = _ticket(session, workspace.id, "T-1")
    run = _run(session, ticket, "run-stage")
    orch = OrchestrationRun(
        id="orch-1",
        run_code="orch-1",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        status=OrchestrationRunStatus.RUNNING,
    )
    session.add(orch)
    session.commit()
    _run(session, ticket, "run-under-lane", orchestration_run_id="orch-1")

    _occupy(session, 1, assigned_at=NOW - timedelta(minutes=1), current_run_id=run.id)
    _occupy(
        session, 2, assigned_at=NOW - timedelta(minutes=8), current_orchestration_run_id="orch-1"
    )

    cards = ParallelQueueService(session).get_active_runs()

    assert [card["run_id"] for card in cards] == ["run-under-lane", "run-stage"]


def test_the_order_is_the_same_on_a_second_read(session, workspace, lanes):
    """Determinism, which is the whole point: the Floor keeps a desk while the
    run id is in the feed, so two reads over unchanged data must agree."""
    ticket = _ticket(session, workspace.id, "T-1")
    # Slot order deliberately reversed against claim order, so a read that is
    # merely *repeatable* (slot order already is) does not pass this.
    for n, minutes_ago in enumerate([2, 4, 6, 8]):
        _run(session, ticket, f"run-{n}")
        _occupy(
            session,
            n + 1,
            assigned_at=NOW - timedelta(minutes=minutes_ago),
            current_run_id=f"run-{n}",
        )

    service = ParallelQueueService(session)
    first = [card["run_id"] for card in service.get_active_runs()]
    second = [card["run_id"] for card in service.get_active_runs()]

    assert first == second
    assert first == ["run-3", "run-2", "run-1", "run-0"]


# --------------------------------------------------------------------------
# R2 — liveness
# --------------------------------------------------------------------------


def test_run_card_returns_last_seen_at_when_it_is_set(session, workspace):
    """R2-a."""
    ticket = _ticket(session, workspace.id, "T-1")
    seen = NOW - timedelta(seconds=30)
    run = _run(session, ticket, "run-seen", last_seen_at=seen)

    card = run_card(run)

    assert card["last_seen_at"] is not None
    assert datetime.fromisoformat(card["last_seen_at"]).replace(tzinfo=timezone.utc) == seen


def test_run_card_returns_none_when_last_seen_at_is_unset(session, workspace):
    """R2-a's other half, and R2's constraint: `null` means the feed has no
    value. Coalescing it to `assigned_at`, `now` or `""` is the defect the
    client's three-way unknown/stale/idle rendering exists to prevent — 2 of
    561 live runs have no stamp.
    """
    ticket = _ticket(session, workspace.id, "T-1")
    run = _run(session, ticket, "run-unseen", last_seen_at=None)

    card = run_card(run)

    assert "last_seen_at" in card, "the key must be present even when the value is null"
    assert card["last_seen_at"] is None


def test_orchestration_card_reports_the_last_seen_at_of_the_run_it_names(session, workspace):
    """R2-b. A lane spans many runs; the card already names one in `run_id`, and
    the stamp has to be *that* run's — reporting the newest stamp on the
    orchestration while naming an older run is a card that contradicts itself.
    """
    ticket = _ticket(session, workspace.id, "T-1")
    orch = OrchestrationRun(
        id="orch-1",
        run_code="orch-1",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        status=OrchestrationRunStatus.RUNNING,
    )
    session.add(orch)
    session.commit()

    older_seen = NOW - timedelta(minutes=20)
    newer_seen = NOW - timedelta(seconds=10)
    _run(
        session,
        ticket,
        "run-first",
        orchestration_run_id="orch-1",
        started_at=NOW - timedelta(minutes=30),
        last_seen_at=older_seen,
        status=RunStatus.SUCCEEDED,
    )
    _run(
        session,
        ticket,
        "run-second",
        orchestration_run_id="orch-1",
        started_at=NOW - timedelta(minutes=5),
        last_seen_at=newer_seen,
    )

    card = orchestration_card(session, "orch-1")

    assert card is not None
    assert card["run_id"] == "run-second"
    assert datetime.fromisoformat(card["last_seen_at"]).replace(tzinfo=timezone.utc) == newer_seen


def test_orchestration_card_with_no_runs_returns_none_without_raising(session, workspace):
    """R2-c. A lane claimed but not yet dispatched has no `AgentRun` at all;
    the card already tolerates that for `run_id` and `agent_id`.
    """
    ticket = _ticket(session, workspace.id, "T-1")
    orch = OrchestrationRun(
        id="orch-empty",
        run_code="orch-empty",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        status=OrchestrationRunStatus.QUEUED,
    )
    session.add(orch)
    session.commit()

    card = orchestration_card(session, "orch-empty")

    assert card is not None
    assert card["run_id"] == ""
    assert card["last_seen_at"] is None


def test_orchestration_card_whose_named_run_has_no_stamp_reports_none(session, workspace):
    """Mutation guard: falling back to *any* run's stamp, or to the newest
    non-null one, passes the two tests above. Here the named (newest) run has
    no stamp and an older sibling does — the answer is still `None`.
    """
    ticket = _ticket(session, workspace.id, "T-1")
    orch = OrchestrationRun(
        id="orch-1",
        run_code="orch-1",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        status=OrchestrationRunStatus.RUNNING,
    )
    session.add(orch)
    session.commit()
    _run(
        session,
        ticket,
        "run-old-but-stamped",
        orchestration_run_id="orch-1",
        started_at=NOW - timedelta(minutes=30),
        last_seen_at=NOW - timedelta(minutes=25),
        status=RunStatus.SUCCEEDED,
    )
    _run(
        session,
        ticket,
        "run-new-unstamped",
        orchestration_run_id="orch-1",
        started_at=NOW - timedelta(minutes=2),
        last_seen_at=None,
    )

    card = orchestration_card(session, "orch-1")

    assert card is not None
    assert card["run_id"] == "run-new-unstamped"
    assert card["last_seen_at"] is None


def test_every_active_run_card_carries_both_keys(session, workspace, lanes):
    """R2 over the whole feed, which is what the client type (R3) declares: both
    keys present on every entry, whatever the occupant kind.
    """
    ticket = _ticket(session, workspace.id, "T-1")
    run = _run(session, ticket, "run-stage", last_seen_at=NOW - timedelta(seconds=5))
    orch = OrchestrationRun(
        id="orch-1",
        run_code="orch-1",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        status=OrchestrationRunStatus.RUNNING,
    )
    session.add(orch)
    session.commit()
    _run(session, ticket, "run-under-lane", orchestration_run_id="orch-1", last_seen_at=None)
    _occupy(session, 1, assigned_at=NOW - timedelta(minutes=2), current_run_id=run.id)
    _occupy(
        session, 2, assigned_at=NOW - timedelta(minutes=6), current_orchestration_run_id="orch-1"
    )

    cards = ParallelQueueService(session).get_active_runs()

    assert len(cards) == 2
    for card in cards:
        assert "assigned_at" in card
        assert "last_seen_at" in card
    assert [card["last_seen_at"] is None for card in cards] == [True, False]


def test_both_builders_stamp_last_seen_at_as_an_unambiguous_instant(session, workspace):
    """R2's constraint, at the boundary the client actually reads.

    `lg-hive-workplace-900` architecture review. `_stamp` returns
    `run.last_seen_at.isoformat()`, and the column reads back **naive** from
    SQLite (`models/domain/enums.utcnow`'s own docblock says so), so the feed
    serialises `"2026-11-27T11:59:30"` with no offset. The client's
    `livenessAt` (`client/src/lib/hive/runBodies.ts:91`) does `Date.parse` on
    it, and ECMA-262 reads a date-time form with no offset as **local time** —
    so a run that renewed 30 seconds ago is 1h "old" in Europe/Berlin and 9h
    old in Asia/Tokyo, which C12 renders as `no current activity`, while in
    America/New_York a run quiet for four hours reads `live`.

    Neither existing arm can see it: the unit tests build stamps with
    `new Date(...).toISOString()`, and the prod-shape recorder substitutes
    `_PINNED = "2026-09-28T00:00:00Z"` for `last_seen_at`. Both supply the
    offset the real feed omits.

    Asserted over *both* builders, because the defect is in the shared `_stamp`
    and a fix on one card leaves the other wrong.
    """
    seen = NOW - timedelta(seconds=30)
    ticket = _ticket(session, workspace.id, "T-1")
    staged = _run(session, ticket, "run-stage", last_seen_at=seen)
    orch = OrchestrationRun(
        id="orch-1",
        run_code="orch-1",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        status=OrchestrationRunStatus.RUNNING,
        current_stage_key="implement",
    )
    session.add(orch)
    session.commit()
    _run(session, ticket, "run-lane", orchestration_run_id="orch-1", last_seen_at=seen)

    cards = {
        "run_card": run_card(session.get(AgentRun, staged.id)),
        "orchestration_card": orchestration_card(session, "orch-1"),
    }

    for builder, card in cards.items():
        stamp = card["last_seen_at"]
        assert stamp is not None, builder
        parsed = datetime.fromisoformat(stamp)
        assert parsed.tzinfo is not None, (
            f"{builder} serialised {stamp!r} with no UTC offset; "
            "Date.parse reads that as the browser's local time"
        )
        assert parsed == seen, builder
