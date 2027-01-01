"""Invariants over the lane queue: what an entry says against the work it names.

`invariant_registry` lists them in `INVARIANTS`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import (
    AgentRun,
    AgentSlot,
    InvariantReentry,
    OrchestrationRun,
    QueuedRun,
    QueuePosition,
    Ticket,
)
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.status_groups import IN_PROGRESS_RUN_STATUSES
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.parallel_queue import (
    LIVE_ORCHESTRATION_STATUSES,
    WAITING_STATUSES,
    ParallelQueueService,
    last_lane_entry,
    record_ghost_reclaim,
    release_slot,
)
from loregarden.services.person_wait_close import close_abandoned_person_waits
from loregarden.services.queue_lanes import QueueLaneService
from loregarden.services.queue_repair import escalated_hold, held_but_blocked, rearm_held
from loregarden.services.queue_slot_claims import claim_is_fresh, slot_is_busy_with_nothing
from loregarden.services.settled_hold_checks import (
    reblock_settled_violations,
    settled_hold_violations,
)
from sqlmodel import Session, col, or_, select


def _waiting_with_live_work(session: Session) -> list[QueuedRun]:
    return list(
        session.exec(
            select(QueuedRun)
            .outerjoin(AgentRun, col(AgentRun.id) == col(QueuedRun.run_id))
            .outerjoin(
                OrchestrationRun,
                col(OrchestrationRun.id) == col(QueuedRun.orchestration_run_id),
            )
            .where(col(QueuedRun.status).in_(WAITING_STATUSES))
            .where(
                or_(
                    # A shared-queue run is QUEUED while its entry waits, so only these are running.
                    col(AgentRun.status).in_(IN_PROGRESS_RUN_STATUSES),
                    col(OrchestrationRun.status).in_(LIVE_ORCHESTRATION_STATUSES),
                )
            )
        ).all()
    )


def waiting_entries_with_live_work(session: Session) -> list[Violation]:
    """`entered_at` is unknown: an entry does not date its status changes."""
    return [
        Violation(
            subject_id=entry.id,
            ticket_id=entry.ticket_id,
            entered_at=None,
            detail=(
                f"lane {entry.slot_number} entry {entry.id} waits to start while the run it "
                "already started is live"
            ),
        )
        for entry in _waiting_with_live_work(session)
    ]


def reactivate_entries_with_live_work(session: Session, violations: Sequence[Violation]) -> int:
    """Back to ACTIVE, so its lane does not start it twice. Re-read here: the run
    may have ended since detection, and then the entry's wait is the truth."""
    wanted = {violation.subject_id for violation in violations}
    entries = [entry for entry in _waiting_with_live_work(session) if entry.id in wanted]
    for entry in entries:
        entry.status = QueuePosition.ACTIVE
        session.add(entry)
    session.commit()
    return len(entries)


WAITING_ENTRIES_HAVE_NO_LIVE_WORK = Invariant(
    name="waiting_entries_have_no_live_work",
    ticket="lg-queue-execution-110",
    statement="no queue entry waits to start while the run it already started is live",
    detect=waiting_entries_with_live_work,
    repair=reactivate_entries_with_live_work,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 23),
    prevented_by=(
        "server/tests/test_bulk_queue_operations.py::test_only_a_failed_entry_can_be_retried"
    ),
)


def _held_but_blocked(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=entry.repairing_since,
            detail=f"{ticket.external_id} reads blocked on '{ticket.workflow_stage_key}' while "
            f"lane {entry.slot_number} is held for its {entry.repair_route} repair",
        )
        for entry, ticket in held_but_blocked(session)
    ]


def _rearm_held(session: Session, violations: Sequence[Violation]) -> int:
    tickets = (session.get(Ticket, violation.subject_id) for violation in violations)
    return rearm_held(session, [ticket for ticket in tickets if ticket is not None])


HELD_REPAIRS_READ_IN_PROGRESS = Invariant(
    name="held_repairs_read_in_progress",
    ticket="lg-queue-execution-1656",
    statement=(
        "no ticket whose lane is held for a repair (other than an interruption) reads blocked"
    ),
    detect=_held_but_blocked,
    repair=_rearm_held,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 10, 29),
    prevented_by="server/tests/test_lane_repair_hold.py::test_every_lane_hold_re_arms_its_stage",
)


SETTLED_HOLDS_READ_BLOCKED = Invariant(
    name="settled_holds_read_blocked",
    ticket="lg-milestone-that-1420",
    statement=(
        "no ticket whose lane hold ended without its repair reads in progress with nothing "
        "running it"
    ),
    detect=settled_hold_violations,
    repair=reblock_settled_violations,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 14),
    prevented_by=(
        "server/tests/test_held_repairs_settle_blocked.py::"
        "test_every_way_a_hold_settles_leaves_the_ticket_blocked"
    ),
)


def _escalated_holds(session: Session) -> list[QueuedRun]:
    held = session.exec(select(QueuedRun).where(QueuedRun.status == QueuePosition.REPAIRING)).all()
    return [entry for entry in held if escalated_hold(session, entry)]


def escalated_holds(session: Session) -> list[Violation]:
    """`entered_at` is when the hold began: the moment the escalation was undone."""
    return [
        Violation(
            subject_id=entry.id,
            ticket_id=entry.ticket_id,
            entered_at=entry.repairing_since,
            detail=(
                f"lane {entry.slot_number} is held to re-run a block on ticket {entry.ticket_id} "
                "that its settlement escalated to a person"
            ),
        )
        for entry in _escalated_holds(session)
    ]


def settle_escalated_holds(session: Session, violations: Sequence[Violation]) -> int:
    """Settle each hold as the block it was; the lane service re-checks each entry."""
    lanes = QueueLaneService(session)
    settled = 0
    for violation in violations:
        entry = session.get(QueuedRun, violation.subject_id)
        if entry is not None and entry.status == QueuePosition.REPAIRING:
            settled += int(lanes.settle_escalated_hold(entry))
    return settled


ESCALATED_BLOCKS_HOLD_NO_LANE = Invariant(
    name="escalated_blocks_hold_no_lane",
    ticket="lg-workflow-integrity-3043",
    statement=(
        "no lane is held to re-run a failed stage whose block was settled under auto-repair "
        "and escalated to a person"
    ),
    detect=escalated_holds,
    repair=settle_escalated_holds,
    reentry=InvariantReentry.DEFECT,
    # The day after the guard was written: the live server keeps granting these
    # holds until it reloads on the merged build.
    since=date(2026, 12, 8),
    prevented_by=(
        "server/tests/test_lane_repair_hold.py"
        "::test_a_block_whose_repair_turn_failed_does_not_hold_its_lane"
    ),
)


def _ghost_lanes(session: Session) -> list[AgentSlot]:
    """Slots that read busy, name no occupant, and whose claim may be taken.

    The two legal ways a slot holds no ids are excluded by the same predicate
    the lane and the sweep answer from, which is what makes `DEFECT` an honest
    policy here rather than a guard that cries wolf:

    - a slot just taken by `claim_free_slot` and not yet bound — both ids are
      null on purpose, and it is inside `RESERVATION_GRACE`;
    - a slot held for repair — it names its occupant, so it is not busy with
      *nothing* at all, and the hold `reconcile_slots` recognises by that id
      survives this pass untouched.

    "Busy with an occupant that finished" is deliberately not here: that is the
    ordinary residue `reconcile_slots` has swept since before 775, and a
    detector merging the two would report a DEFECT re-entry every time a run
    exited uncleanly.
    """
    now = utcnow()
    return [
        slot
        for slot in session.exec(
            select(AgentSlot)
            .where(AgentSlot.is_available == False)  # noqa: E712
            .order_by(col(AgentSlot.slot_number))
        ).all()
        if slot_is_busy_with_nothing(slot) and not claim_is_fresh(slot, now=now)
    ]


def _busy_lanes_with_no_occupant(session: Session) -> list[Violation]:
    """`entered_at` is `assigned_at`: when the lane was taken is the only date a
    slot carries, and it is the right one — the claim is what was never undone."""
    violations: list[Violation] = []
    for slot in _ghost_lanes(session):
        last = last_lane_entry(session, slot.slot_number)
        violations.append(
            Violation(
                subject_id=slot.id,
                ticket_id=last.ticket_id if last else None,
                entered_at=slot.assigned_at,
                detail=(
                    f"lane {slot.slot_number} reads busy with no occupant "
                    f"(claimed {slot.assigned_at}); nothing can release it"
                ),
            )
        )
    return violations


def _reclaim_busy_lanes(session: Session, violations: Sequence[Violation]) -> int:
    """Give back exactly the lanes this pass detected, re-reading each first.

    The existing ghost reclaim, narrowed to these subjects — not a call to
    `reconcile_slots`, which would also reclaim rows this pass never detected
    and never reported, while the count said it repaired one. Re-detecting is
    what keeps a reservation that took the lane between the two reads: detect
    and repair are two reads of a world that moves.
    """
    wanted = {v.subject_id for v in violations}
    repaired = 0
    for slot in _ghost_lanes(session):
        if slot.id not in wanted:
            continue
        release_slot(session, slot)
        record_ghost_reclaim(session, slot)
        repaired += 1
    return repaired


#: An entry occupying its lane. A waiting entry beside one of these is normal —
#: the entry that continues a ticket is queued before its run ends, so a crash
#: between the two loses nothing (`reload_hold`) — but only if it was queued
#: *for* that run. One that predates it is the older release, and would run the
#: same stage again when the lane frees.
_HOLDING_STATUSES = (QueuePosition.PROMOTED, QueuePosition.ACTIVE, QueuePosition.REPAIRING)


def _holding_since(session: Session) -> dict[str, object]:
    """When each ticket's lane-holding entry was created, newest first."""
    holding = session.exec(
        select(QueuedRun)
        .where(col(QueuedRun.status).in_(_HOLDING_STATUSES))
        .order_by(col(QueuedRun.created_at))
    ).all()
    return {entry.ticket_id: entry.created_at for entry in holding}


def _duplicate_waiting_entries(session: Session) -> list[QueuedRun]:
    """Waiting entries no release needs: every one but the earliest, per ticket,
    and any that predates the entry now holding that ticket's lane."""
    waiting = list(
        session.exec(
            select(QueuedRun)
            .where(col(QueuedRun.status).in_(WAITING_STATUSES))
            .order_by(col(QueuedRun.created_at))
        ).all()
    )
    started_at = _holding_since(session)
    seen: set[str] = set()
    extras: list[QueuedRun] = []
    for entry in waiting:
        held = started_at.get(entry.ticket_id)
        if entry.ticket_id in seen or (held is not None and entry.created_at < held):
            extras.append(entry)
        else:
            seen.add(entry.ticket_id)
    return extras


def duplicate_waiting_entries(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=entry.id,
            ticket_id=entry.ticket_id,
            entered_at=entry.created_at,
            detail=(
                f"lane {entry.slot_number} entry {entry.id} is a second entry queued to run the "
                "same ticket an earlier waiting entry already carries"
            ),
        )
        for entry in _duplicate_waiting_entries(session)
    ]


def cancel_duplicate_waiting_entries(session: Session, violations: Sequence[Violation]) -> int:
    """Cancel the extras, keeping the earliest. Re-read: a lane may have started one.

    Only a waiting entry is cancelled, so nothing that holds a slot is touched
    and no running work is interrupted.
    """
    wanted = {violation.subject_id for violation in violations}
    extras = [entry for entry in _duplicate_waiting_entries(session) if entry.id in wanted]
    for entry in extras:
        entry.status = QueuePosition.CANCELLED
        entry.failure_reason = "A single entry already carries this ticket's release."
        session.add(entry)
    session.commit()
    return len(extras)


ONE_WAITING_ENTRY_PER_TICKET = Invariant(
    name="one_waiting_entry_per_ticket",
    ticket="lg-carry-product-3297",
    statement="no ticket has more than one lane entry waiting to run it",
    detect=duplicate_waiting_entries,
    repair=cancel_duplicate_waiting_entries,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 13),
    prevented_by=(
        "server/tests/test_dependency_release.py"
        "::test_a_held_ticket_whose_entry_is_already_queued_is_not_released_again"
    ),
)


EVERY_BUSY_LANE_HAS_AN_OCCUPANT = Invariant(
    name="every_busy_lane_has_an_occupant",
    ticket="lg-milestone-that-775",
    statement="no execution slot reads busy with no occupant",
    detect=_busy_lanes_with_no_occupant,
    repair=_reclaim_busy_lanes,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 9, 21),
    prevented_by=(
        "server/tests/test_queue_lanes.py"
        "::test_completion_releases_the_slot_the_entry_names_even_with_its_ids_cleared"
    ),
)


def _dead_orchestration_occupants(session: Session) -> list[Violation]:
    """Occupied slots whose orchestration occupant the occupancy predicate does not call live.

    `entered_at` is `assigned_at`: the claim is what the occupant never released.
    """
    queue = ParallelQueueService(session)
    occupied = list(
        session.exec(
            select(AgentSlot)
            .where(AgentSlot.is_available == False)  # noqa: E712
            .order_by(col(AgentSlot.slot_number))
        ).all()
    )
    holds = queue._repair_holds(occupied)
    violations: list[Violation] = []
    for slot in occupied:
        if not slot.current_orchestration_run_id:
            continue
        if queue._occupant_is_live(slot, holds.get(slot.id)):
            continue
        orch = session.get(OrchestrationRun, slot.current_orchestration_run_id)
        ticket_id = orch.ticket_id if orch is not None else None
        violations.append(
            Violation(
                subject_id=slot.id,
                ticket_id=ticket_id,
                entered_at=slot.assigned_at,
                detail=(
                    f"lane {slot.slot_number} holds orchestration "
                    f"{slot.current_orchestration_run_id} the occupancy predicate does not call live"
                ),
            )
        )
    return violations


def _reclaim_dead_orchestration_occupants(session: Session, violations: Sequence[Violation]) -> int:
    """Close leftover person-wait runs, then free the slots this pass named."""
    wanted = {violation.subject_id for violation in violations}
    close_abandoned_person_waits(session)
    queue = ParallelQueueService(session)
    occupied = [
        slot
        for slot in session.exec(
            select(AgentSlot).where(AgentSlot.is_available == False)  # noqa: E712
        ).all()
        if slot.id in wanted
    ]
    holds = queue._repair_holds(occupied)
    repaired = 0
    for slot in occupied:
        if queue._occupant_is_live(slot, holds.get(slot.id)):
            continue
        release_slot(session, slot)
        repaired += 1
    return repaired


DEAD_ORCHESTRATION_OCCUPANTS_DO_NOT_HOLD_LANES = Invariant(
    name="dead_orchestration_occupants_do_not_hold_lanes",
    ticket="lg-carry-product-3515",
    statement="no occupied slot is held by an orchestration the occupancy predicate does not call live",
    detect=_dead_orchestration_occupants,
    repair=_reclaim_dead_orchestration_occupants,
    reentry=InvariantReentry.EXPECTED,
    since=date(2027, 1, 31),
    prevented_by=(
        "server/tests/test_queue_slot_occupancy.py"
        "::test_person_wait_with_terminal_agents_does_not_hold_a_live_slot"
    ),
    expected_because=(
        "a stage can go AWAITING, or the last agent can finish, before the driver "
        "completes the run; the sweep closes that window"
    ),
)
