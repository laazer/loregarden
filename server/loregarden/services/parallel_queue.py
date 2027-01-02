"""Parallel execution queue service for managing concurrent agent slots.

The slot pool is **global**. A slot models this machine's capacity to run an
agent, and the machine does not have one CPU per workspace — slots used to be
keyed by workspace, so every workspace got its own pool of three and two
workspaces quietly meant six concurrent agents, each pool believing it was the
limit. Migration 0058 collapsed them.

Runs still carry a workspace: `QueuedRun.workspace_id` says which workspace the
work belongs to, and the board tags each card with it. What is no longer
per-workspace is *contention* — one pool, one waiting line, one ordering.
"""

import logging
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from loregarden.models.domain import (
    AgentRun,
    AgentSlot,
    OrchestrationRun,
    OrchestrationRunStatus,
    OrchestratorDecision,
    QueuedRun,
    QueueEntryKind,
    QueuePosition,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
)
from loregarden.models.domain.status_groups import UNFINISHED_RUN_STATUSES
from loregarden.services.lane_count import lane_count
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.queue_cards import orchestration_card, run_card
from loregarden.services.queue_repair import (
    hold_for_repair,
    repair_exhausted,
    resolve_repair_route,
)
from loregarden.services.queue_slot_claims import claim_is_fresh
from loregarden.services.runs.run_concurrency import quiet_since
from loregarden.services.slot_occupancy import SlotOccupancy, orchestration_holds_slot
from loregarden.services.slot_pool import fit_slot_pool
from loregarden.services.studio_routing import ticket_stage_agent
from loregarden.services.workflow_service import (
    prime_workflow_instances,
    stage_resolution_memo,
)
from loregarden.websocket_events import (
    QUEUE_TOPIC,
    emit_error,
    emit_execution_update,
    emit_queue_promoted,
    emit_run_completed,
)
from sqlalchemy import or_
from sqlmodel import Session, col, select, update

logger = logging.getLogger(__name__)


#: Orchestration statuses that hold a lane for a whole ticket. QUEUED counts, as
#: it does in `UNFINISHED_RUN_STATUSES`: a lane is held from the moment it is assigned.
LIVE_ORCHESTRATION_STATUSES = (
    OrchestrationRunStatus.QUEUED,
    OrchestrationRunStatus.RUNNING,
)

#: Sorts ahead of nothing: a claim with no time on it is not the oldest claim,
#: so it takes the tail rather than desk zero.
_NO_CLAIM_TIME = datetime.max.replace(tzinfo=timezone.utc)


def _claim_order(assigned_at: datetime | None, run_id: str) -> tuple[int, datetime, str]:
    """The feed's promised order for one card: claim time, then run id.

    `assigned_at` must already be the UTC-normalised value — the column reads
    back naive from SQLite, and comparing a naive stamp against an aware one
    raises `TypeError` rather than merely sorting oddly. The run id breaks a tie
    so two claims in the same instant still have exactly one answer, including
    among the untimed tail.
    """
    if assigned_at is None:
        return (1, _NO_CLAIM_TIME, run_id)
    return (0, assigned_at, run_id)


#: Statuses that mean "still waiting to start". Lives here rather than in
#: queue_lanes because the queue's own reads need it too, and one of the two
#: reading a narrower set than the other is how the board came to report a
#: queue length of zero while lanes were visibly full.
WAITING_STATUSES = (QueuePosition.QUEUED, QueuePosition.SCHEDULED)

#: Entries a person may still withdraw: the waiting ones, and one held by pausing it.
CANCELLABLE_STATUSES = (*WAITING_STATUSES, QueuePosition.PAUSED)


def run_notify_fields(session: Session, run: AgentRun | None) -> dict[str, str | None]:
    """Ticket / stage / agent labels for queue toast + inbox notifications."""
    if run is None:
        return {
            "ticket_id": None,
            "ticket_title": None,
            "stage_key": None,
            "agent_id": None,
        }
    ticket_title: str | None = None
    if run.ticket_id:
        ticket = session.get(Ticket, run.ticket_id)
        ticket_title = ticket.title if ticket else None
    return {
        "ticket_id": run.ticket_id,
        "ticket_title": ticket_title,
        "stage_key": run.stage_key or None,
        "agent_id": run.agent_id or None,
    }


#: How many times a claimant re-reads the pool before giving up. A loser only
#: needs one more look — the winner has committed by then — but contention
#: between more claimants than slots can cost a couple of passes.
_CLAIM_ATTEMPTS = 4


def _claim_slot_row(session: Session, slot_id: str) -> AgentSlot | None:
    """Take one specific slot, or None because someone else already has it.

    The conditional UPDATE both claim sites are built on: `SET is_available = 0
    WHERE id = ? AND is_available = 1`, so the database decides the winner in a
    single statement and the loser sees `rowcount == 0`.

    Keyed on `id`, never on `slot_number`. A pool initialised concurrently could
    hold two rows numbering themselves 1, at which point an UPDATE keyed on the
    number matched both, `rowcount` was 2, and every candidate was rejected
    while slots sat free.
    """
    result = session.exec(
        update(AgentSlot)
        .where(AgentSlot.id == slot_id)
        .where(AgentSlot.is_available == True)  # noqa: E712
        .values(
            is_available=False,
            assigned_at=datetime.now(timezone.utc),
            current_run_id=None,
            current_orchestration_run_id=None,
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        return None
    session.commit()
    claimed = session.exec(select(AgentSlot).where(AgentSlot.id == slot_id)).first()
    if claimed is not None:
        # The UPDATE went round the identity map; refresh so the caller does not
        # read a stale `is_available` off a cached instance.
        session.refresh(claimed)
    return claimed


def claim_lane_slot(session: Session, slot_number: int) -> AgentSlot | None:
    """Take one named lane, or nothing. No substitution.

    `claim_free_slot`'s `preferred` is a fallback — an operator whose chosen
    lane filled still wants the ticket to run. A lane dispatch cannot use that:
    a lane *is* a slot, one to one, and its queue belongs to that number. Handed
    a different slot it would start lane 2's head while holding lane 3, and both
    lanes would then be wrong about what they contain.

    Callers must release when the work they claimed it for does not start.
    """
    row = session.exec(select(AgentSlot.id).where(AgentSlot.slot_number == slot_number)).first()
    if row is None:
        return None
    return _claim_slot_row(session, row)


def tickets_holding_lanes(
    session: Session, *, exclude_slot: int | None = None
) -> dict[str, list[int]]:
    """Ticket ids mapped to the slot numbers they occupy.

    A lane is claimed two ways and recorded in two columns: an orchestration
    writes ``current_orchestration_run_id``, a dispatched stage writes
    ``current_run_id``. Both are legitimate. Until 645 neither admission path
    could see the other, so one ticket could hold two of the machine's lanes at
    once — observed live, with an external orchestration in one lane and a
    builtin stage run for the same ticket in another, two drivers advancing one
    stage map and a third of capacity gone to a single ticket.

    Reading both columns here rather than at each call site is the point: the
    defect was two admission paths each checking the column it happened to
    write. This also answers "which lanes does this ticket hold" directly, so a
    double claim is something a caller can see rather than infer from two
    tables.

    ``exclude_slot`` is for a caller deciding whether the ticket it is about to
    admit already holds a lane *elsewhere*. Admission claims the slot before it
    resolves the ticket behind the entry, so without this a caller would find
    its own fresh claim and refuse itself.

    A run that gave its lane back to wait for a capacity lease
    (`capacity/lane_yield.py`) answers here with the lane it yielded, not with
    nothing: it is coming back into that lane, and two of the five consumers
    branch on this list being truthy, so mapping it to `[]` would fail *open* —
    one ticket, two drivers, which is 645's defect re-opened. Widened here,
    once, because re-establishing the guard per caller is how that happened the
    first time. Only a LIVE run counts, on the same terms as the two slot
    columns: a driver that died between the yield and the re-claim leaves the
    column set, and counting that forever would refuse the ticket's next run
    permanently. The orphaned lane is `capacity_waiters_hold_no_lane`'s business.
    """
    slots = [
        slot for slot in session.exec(select(AgentSlot)).all() if slot.slot_number != exclude_slot
    ]
    run_ids = {slot.current_run_id for slot in slots if slot.current_run_id}
    orch_ids = {
        slot.current_orchestration_run_id for slot in slots if slot.current_orchestration_run_id
    }

    run_tickets: dict[str, str] = {}
    if run_ids:
        run_tickets = {
            run.id: run.ticket_id
            for run in session.exec(select(AgentRun).where(col(AgentRun.id).in_(run_ids))).all()
        }
    orch_tickets: dict[str, str] = {}
    if orch_ids:
        orch_tickets = {
            run.id: run.ticket_id
            for run in session.exec(
                select(OrchestrationRun).where(col(OrchestrationRun.id).in_(orch_ids))
            ).all()
        }

    held: dict[str, set[int]] = {}
    for slot in slots:
        for ticket_id in (
            run_tickets.get(slot.current_run_id or ""),
            orch_tickets.get(slot.current_orchestration_run_id or ""),
        ):
            if ticket_id:
                held.setdefault(ticket_id, set()).add(slot.slot_number)
    for orch_run in _live_lane_yielders(session):
        held.setdefault(orch_run.ticket_id, set()).add(orch_run.yielded_slot_number or 0)
    return {ticket_id: sorted(numbers) for ticket_id, numbers in held.items()}


def _live_lane_yielders(session: Session) -> list[OrchestrationRun]:
    """Live runs between lanes: their lane is given back and not yet retaken.

    `exclude_slot` is deliberately NOT applied here. It means "ignore the
    AgentSlot claim I myself just wrote", so it is about the two slot columns,
    which only the claimant writes; a yielded run's record is another run's
    `yielded_slot_number`, and dropping it because the numbers coincide removes
    645's guard. The numbers coincide by construction: yielding makes the lane
    `is_available`, and `claim_free_slot` orders by `slot_number`, so the lane a
    fresh admission is handed is usually the one just given back — the very case
    the guard was written for. No `exclude_slot` caller is a re-claim:
    `QueueLaneYielder.reclaim_lane` calls `claim_free_slot` directly and never
    reads `tickets_holding_lanes`.
    """
    return list(
        session.exec(
            select(OrchestrationRun)
            .where(col(OrchestrationRun.yielded_slot_number).is_not(None))
            .where(col(OrchestrationRun.status).in_(LIVE_ORCHESTRATION_STATUSES))
        ).all()
    )


def release_slot(session: Session, slot: AgentSlot) -> None:
    """Give a claimed slot back, for a claim whose work never started."""
    slot.is_available = True
    slot.current_run_id = None
    slot.current_orchestration_run_id = None
    slot.released_at = datetime.now(timezone.utc)
    session.add(slot)
    session.commit()


def last_lane_entry(session: Session, slot_number: int) -> QueuedRun | None:
    """The last entry promoted in this lane, or None if the lane never ran one.

    A slot names no ticket, so this is how anything said about a slot gets
    attributed: the entry whose release most likely stopped short.
    """
    return session.exec(
        select(QueuedRun)
        .where(QueuedRun.slot_number == slot_number)
        .where(col(QueuedRun.promoted_at).is_not(None))
        .order_by(col(QueuedRun.promoted_at).desc())
    ).first()


def record_ghost_reclaim(session: Session, slot: AgentSlot) -> None:
    """Say, where a person reads, that a lane held by nothing was given back.

    The slot names no ticket, so the decision is filed against the last entry
    that ran in that lane, and against nothing when the lane never ran
    anything. Module-level rather than a method because the
    `every_busy_lane_has_an_occupant` invariant's repair is this and the
    release, and must not reach for the whole `reconcile_slots` sweep to get it.
    """
    last = last_lane_entry(session, slot.slot_number)
    ticket = session.get(Ticket, last.ticket_id) if last else None
    record_orchestrator_decision(
        session,
        ticket,
        decision=OrchestratorDecision.RECLAIMED_GHOST_LANE,
        stage_key="",
        reason=(
            f"Reclaimed lane {slot.slot_number}: it read busy with no occupant, "
            "so nothing could ever release it."
        ),
        evidence={
            "slot_number": slot.slot_number,
            "assigned_at": slot.assigned_at.isoformat() if slot.assigned_at else None,
            "last_entry_id": last.id if last else None,
            "last_orchestration_run_id": last.orchestration_run_id if last else None,
        },
    )


def record_driverless_reclaim(
    session: Session, slot: AgentSlot, run: OrchestrationRun, quiet_at: datetime | None
) -> None:
    """Say, where a person reads, that a lane was taken from a run still marked running.

    The ghost reclaim beside this one is about a lane holding nothing. This is
    the harder one to read without being told: the board reported lane
    `slot_number` as running `run.run_code`, and it was — by every column —
    until you ask the one question the columns do not answer, which is whether
    a thread of this process is inside `execute` for it (lg-carry-product-3536).
    Filed against the occupant's own ticket, which a lane holding a run has.
    """
    ticket = session.get(Ticket, run.ticket_id)
    record_orchestrator_decision(
        session,
        ticket,
        decision=OrchestratorDecision.RECLAIMED_DRIVERLESS_LANE,
        stage_key=ticket.workflow_stage_key if ticket else "",
        reason=(
            f"Reclaimed lane {slot.slot_number} from {run.run_code}: it reads "
            f"{run.status.value}, but no driver thread of this process is inside it and "
            "nothing has run under it since it went quiet."
        ),
        evidence={
            "slot_number": slot.slot_number,
            "run_code": run.run_code,
            "orchestration_run_id": run.id,
            "orchestration_status": run.status.value,
            "quiet_since": quiet_at.isoformat() if quiet_at else None,
            "last_seen_at": run.last_seen_at.isoformat() if run.last_seen_at else None,
        },
    )


def claim_free_slot(session: Session, *, preferred: int | None = None) -> AgentSlot | None:
    """Take a slot atomically, or return None because the pool is full.

    Every claim in this file used to be select-then-mutate: read the slots where
    `is_available`, pick one, set it False, commit. Two claimants arriving
    together both read the same row as free and both wrote it, and the second
    write simply won — one slot, two occupants, and a pool that had silently
    admitted past `max_concurrent`. The comment at the admission site asserted
    the opposite, which is the intent the code did not implement.

    The claim itself is a conditional UPDATE — `SET is_available = 0 WHERE id = ?
    AND is_available = 1` — so the database decides the winner in one statement
    and the loser sees `rowcount == 0`.

    The retry around it matters as much as the update. A candidate list is read
    once and goes stale the moment anyone else claims, and after a failed UPDATE
    this session holds a write transaction whose snapshot predates the winner's
    commit — so re-reading inside it returns the same stale list. Rolling back
    and re-reading is what lets a loser find the slot that is actually free.
    Without it a claimant could exhaust a stale list and report a full pool while
    capacity sat idle, which is how CI caught two concurrent tickets where one
    was refused against a pool of three.

    `preferred` is tried first and is a preference, not a demand: a lane that
    filled between opening a dialog and confirming should still run the ticket.
    """
    for _ in range(_CLAIM_ATTEMPTS):
        # id, not slot_number. `slot_number` carries no unique constraint, and a
        # pool initialised concurrently can hold two rows numbering themselves 1
        # — at which point an UPDATE keyed on the number matches both, rowcount
        # is 2, and this rejected every candidate and reported a full pool while
        # slots sat free. Both claimants refused, with four slots available.
        available = list(
            session.exec(
                select(AgentSlot.id, AgentSlot.slot_number)
                .where(AgentSlot.is_available == True)  # noqa: E712
                .order_by(AgentSlot.slot_number)
            ).all()
        )
        if not available:
            return None

        ordered = sorted(available, key=lambda row: (row[1] != preferred, row[1]))

        for slot_id, _number in ordered:
            claimed = _claim_slot_row(session, slot_id)
            if claimed is None:
                # Lost this one between the read and the write, which is exactly
                # what the conditional update exists to detect.
                continue
            return claimed

        # Every candidate was taken. Drop the stale snapshot before looking
        # again, or the next read returns the same list that just failed.
        session.rollback()

    return None


def owned_by_shared_queue():
    """Entries this service may promote: the ones naming a run it can dispatch.

    `queued_runs` holds two kinds of row. A shared-queue entry names an
    `AgentRun` that is waiting for any free slot. A *lane* entry names only a
    ticket — its run does not exist yet, and `QueueLaneService.start_lane_head`
    is what starts it, in its own lane, by dispatching a whole orchestration.

    Without this predicate the promoter took whichever came first: it claimed a
    slot for `run_id=None`, dispatched nothing (`_dispatch` refuses an empty
    id), and left the entry PROMOTED — out of its lane's waiting list forever.
    The lane then showed an occupied slot with no ticket in it, and the ticket
    never ran.
    """
    return col(QueuedRun.run_id).is_not(None)


class ParallelQueueService:
    """Manage queue of agent runs waiting for execution slots."""

    def __init__(self, session: Session, max_concurrent: int | None = None):
        self.session = session
        #: The configured lane count unless a caller pins one (tests, mostly).
        self.max_concurrent = max_concurrent if max_concurrent is not None else lane_count(session)

    def _dispatch(self, run_id: str) -> None:
        """Hand a promoted run to the executor.

        Imported at call time: run_service imports orchestration, which reaches
        this module, so a module-level import here closes the cycle.
        """
        if not run_id:
            logger.warning("Refusing to dispatch an empty run id")
            return

        from loregarden.services.runs.run_service import schedule_agent_run

        try:
            schedule_agent_run(run_id)
        except Exception:
            # A failed hand-off must not leave the slot claimed with nothing in
            # it — but it also must not take down the promotion bookkeeping that
            # already committed. Log and let the run reap as failed.
            logger.error("Failed to dispatch promoted run %s", run_id, exc_info=True)

    def _estimate_start(self, position: int) -> datetime:
        """When a run at this queue position is likely to start.

        From the median run duration across every workspace, not a flat ten
        minutes per position — that ignored both how long runs actually take
        and the fact that `max_concurrent` of them drain at once, so it
        overstated the wait by roughly the slot count. The median is drawn from
        all workspaces because they all wait in the same line now.
        """
        from loregarden.services.runs.run_duration_stats import (
            FALLBACK_KEY,
            median_duration_by_agent,
        )

        medians = median_duration_by_agent(self.session)
        per_run = medians.get(FALLBACK_KEY)
        if not per_run:
            # No history to project from. The caller stores this as a hint, and
            # the dashboard renders a missing estimate as "—".
            return datetime.now(timezone.utc)

        waves = max(0, (position - 1) // max(1, self.max_concurrent))
        return datetime.now(timezone.utc) + timedelta(seconds=per_run * (waves + 1))

    def initialize_slots(self) -> None:
        """Fit the shared pool to `max_concurrent` slots. See `slot_pool`."""
        fit_slot_pool(self.session, self.max_concurrent)

    def queue_run(
        self,
        workspace_id: str,
        ticket_id: str,
        run_id: str,
        preferred_slot: int | None = None,
    ) -> dict:
        """
        Queue a run for execution or start immediately if slot available.

        Args:
            workspace_id: Workspace ID
            ticket_id: Ticket ID
            run_id: Agent run ID
            preferred_slot: Slot number the caller asked for. The queue board
                lets you stage a ticket into a specific slot, and the card
                should start in the slot it was staged in rather than jumping.
                Taken by the time we get here, we fall back to the lowest free
                slot — starting the run is what was asked for; the slot number
                is presentation.

        Returns:
            {
                "status": "queued" | "started",
                "position": 1,  # If queued
                "queue_length": 3,
                "estimated_start_at": "2026-07-06T10:30:00Z" (if queued),
                "message": "Added to queue position 3"
            }
        """
        try:
            # Initialize slots if needed
            self.initialize_slots()

            # One conditional UPDATE decides the winner. "No preference" still
            # means the lowest free slot; the ordering lives in claim_free_slot.
            available_slot = claim_free_slot(self.session, preferred=preferred_slot)

            if available_slot:
                # Start immediately. The slot is already ours; name what is in it.
                available_slot.current_run_id = run_id
                self.session.add(available_slot)
                self.session.commit()

                logger.info(
                    f"Run {run_id} started immediately on slot {available_slot.slot_number}"
                )

                emit_execution_update()

                return {
                    "status": "started",
                    "slot_number": available_slot.slot_number,
                    "message": f"Started immediately on slot {available_slot.slot_number}",
                }

            # No slots available, add to the back of the one shared queue.
            queue_length_stmt = select(QueuedRun).where(
                QueuedRun.status.in_([QueuePosition.QUEUED, QueuePosition.SCHEDULED])
            )
            queued_runs = self.session.exec(queue_length_stmt).all()
            position = len(queued_runs) + 1

            estimated_start = self._estimate_start(position)

            queued_run = QueuedRun(
                id=str(uuid4()),
                workspace_id=workspace_id,
                ticket_id=ticket_id,
                run_id=run_id,
                position=position,
                status=QueuePosition.QUEUED,
                estimated_start_at=estimated_start,
            )

            self.session.add(queued_run)
            self.session.commit()

            logger.info(f"Run {run_id} queued at position {position}")

            emit_execution_update()

            return {
                "status": "queued",
                "position": position,
                "queue_length": len(queued_runs) + 1,
                "estimated_start_at": estimated_start.isoformat(),
                "message": f"Added to queue at position {position}",
            }

        except Exception as e:
            logger.error(f"Error queueing run: {e}", exc_info=True)

            # Emit error event
            try:
                emit_error(
                    target_room=QUEUE_TOPIC,
                    message=f"Failed to queue run: {str(e)}",
                    code="QUEUE_ERROR",
                    context={"run_id": run_id},
                )
            except Exception as emit_err:  # noqa: BLE001 - event bus is best-effort; the caller already gets the error
                logger.warning("Failed to emit error: %s", emit_err)

            return {
                "status": "error",
                "message": str(e),
            }

    def reconcile_slots(self) -> list[int]:
        """Free slots whose occupant already finished. Returns the slot numbers freed.

        Releasing a slot is the last thing a completing run does, and everything
        before it — artifact refresh, log finalisation, the ticket load — can
        fail or be interrupted by a restart. The residue is a slot pinned to a
        run that reached a terminal status hours ago: capacity nothing can
        reclaim, and a board that reports the lane as running whatever that run
        last was, which is how slot 1 came to read "succeeded".

        The same shape as `settle_stranded_stages` in `run_service`, for the
        same reason: a terminal run will never be selected by a reap again, so
        without a sweep over what it left behind the state is permanent.

        Occupancy is whichever id the slot holds — an orchestration for a lane,
        an agent run for a single-stage run. A slot holding neither, or holding
        an id whose row is gone, is not occupied either.
        """
        freed: list[int] = []
        try:
            occupied = self.session.exec(
                select(AgentSlot).where(AgentSlot.is_available == False)
            ).all()
            ghosts: list[AgentSlot] = []
            driverless: list[tuple[AgentSlot, OrchestrationRun]] = []
            holds = self._repair_holds(occupied)
            for slot in occupied:
                occupancy, occupant = self._occupancy(slot, holds.get(slot.id))
                if occupancy is SlotOccupancy.LIVE:
                    continue
                if not (slot.current_orchestration_run_id or slot.current_run_id):
                    # Busy with nothing in it. Not the ordinary residue above —
                    # a release that stopped short, or a reservation that never
                    # bound — and a person needs to see it happened (775).
                    ghosts.append(slot)
                elif occupancy is SlotOccupancy.DRIVERLESS and occupant is not None:
                    # Still marked running, and nothing is driving it. Recorded
                    # rather than logged, for the same reason as the ghost above
                    # and more so: the board reported this lane as running.
                    driverless.append((slot, occupant))
                else:
                    logger.info(
                        "Reclaiming slot %d: its occupant (%s) is no longer running",
                        slot.slot_number,
                        slot.current_orchestration_run_id or slot.current_run_id,
                    )
                slot.is_available = True
                slot.current_run_id = None
                slot.current_orchestration_run_id = None
                slot.released_at = datetime.now(timezone.utc)
                self.session.add(slot)
                freed.append(slot.slot_number)

            if freed:
                self.session.commit()
            for slot in ghosts:
                record_ghost_reclaim(self.session, slot)
            for slot, run in driverless:
                record_driverless_reclaim(self.session, slot, run, quiet_since(self.session, run))
        except Exception:  # noqa: BLE001 - best-effort sweep; a board status read must not die with it
            # Best-effort: a sweep that cannot run must not take the board's
            # status read down with it.
            self.session.rollback()
            logger.warning("Failed to reconcile execution slots", exc_info=True)
            return []

        return freed

    def _occupant_is_live(self, slot: AgentSlot, hold: QueuedRun | None) -> bool:
        """Whether whatever holds this slot still has work in flight.

        A slot naming nothing is usually dead residue, but for a moment it is a
        *fresh reservation*: `QueueAdmissionService` claims a slot with both ids
        null so two requests cannot read it as free, and the caller fills them in
        on `bind`. The two are indistinguishable by id alone, and a status read
        landing in that window — the queue websocket polls every few seconds —
        would reclaim a slot that is about to be bound and let a second
        orchestration into it. A reservation that never binds is still collected,
        just a grace period later.

        ``hold`` is the slot's repair hold, read for every slot at once by
        `_repair_holds`.
        """
        return self._occupancy(slot, hold)[0] is SlotOccupancy.LIVE

    def _occupancy(
        self, slot: AgentSlot, hold: QueuedRun | None
    ) -> tuple[SlotOccupancy, OrchestrationRun | None]:
        """`_occupant_is_live`'s answer with its grounds, and the occupant it read.

        The sweep has to record *why* it took a lane back, and a bool cannot
        say. The occupant comes back with the verdict so the caller does not
        load the row a second time to name it.
        """
        if hold is not None:
            # A repair hold is deliberate occupancy of a lane whose work has
            # already gone terminal, which is the exact shape this sweep exists
            # to reclaim. Without this the first reconciliation would take the
            # lane back and the hold would protect nothing. The hold is bounded
            # by `queue_repair`, and `QueueLaneService._drive_repairing_entries`
            # is what ends it.
            return SlotOccupancy.LIVE, None
        if slot.current_orchestration_run_id:
            orch_run = self.session.get(OrchestrationRun, slot.current_orchestration_run_id)
            if not orch_run or orch_run.status not in LIVE_ORCHESTRATION_STATUSES:
                return SlotOccupancy.FINISHED, orch_run
            # Status alone is a promise only the run's own owner can keep. An
            # external harness that walked away left RUNNING behind and held its
            # lane permanently — not until restart, permanently. Occupancy asks
            # whether unfinished work remains, not whether anyone remembered to
            # say goodbye.
            return orchestration_holds_slot(self.session, orch_run), orch_run
        if slot.current_run_id:
            run = self.session.get(AgentRun, slot.current_run_id)
            live = bool(run) and run.status in UNFINISHED_RUN_STATUSES
            return (SlotOccupancy.LIVE if live else SlotOccupancy.FINISHED), None
        fresh = claim_is_fresh(slot, now=datetime.now(timezone.utc))
        return (SlotOccupancy.LIVE if fresh else SlotOccupancy.FINISHED), None

    def _hold_stage_entry_for_repair(self, run_id: str) -> bool:
        """Hold a lane whose single-stage entry blocked on a repairable block.

        True means the caller must leave the slot claimed. The entry has to be
        an *active lane* entry: a shared-queue entry shares this table and this
        column but holds no lane, and putting one in a hold would leave a row
        nothing drives.
        """
        entry = self.session.exec(
            select(QueuedRun)
            .where(QueuedRun.run_id == run_id)
            .where(QueuedRun.status == QueuePosition.ACTIVE)
            .where(QueuedRun.entry_kind == QueueEntryKind.STAGE)
        ).first()
        if entry is None:
            return False
        ticket = self.session.get(Ticket, entry.ticket_id)
        if ticket is None:
            return False
        if (
            ticket.state != TicketState.BLOCKED
            and ticket.workflow_stage_status != StageStatus.BLOCKED
        ):
            return False

        spent = repair_exhausted(entry)
        if spent:
            logger.warning(
                "Lane %d stops repairing ticket %s: %s", entry.slot_number, entry.ticket_id, spent
            )
            entry.failure_reason = entry.failure_reason or spent
            self.session.add(entry)
            self.session.commit()
            return False

        route = resolve_repair_route(self.session, ticket)
        if route is None:
            return False
        refused = hold_for_repair(self.session, entry, ticket, route)
        if refused:
            logger.warning(
                "Lane %d not held for ticket %s: %s", entry.slot_number, entry.ticket_id, refused
            )
            return False
        logger.info(
            "Lane %d held for repair of ticket %s stage %r via %s",
            entry.slot_number,
            entry.ticket_id,
            entry.stage_key,
            route.value,
        )
        return True

    def _repair_holds(self, slots: list[AgentSlot]) -> dict[str, QueuedRun]:
        """Each slot's lane entry holding it through a provisional block, by slot id.

        One query for every slot, not one per slot per question: the status
        read asks it twice of each occupied lane (is it live, what does its
        card say).
        """
        orchestration_ids = {s.current_orchestration_run_id for s in slots} - {None}
        run_ids = {s.current_run_id for s in slots} - {None}
        if not (orchestration_ids or run_ids):
            return {}
        holds = self.session.exec(
            select(QueuedRun)
            .where(QueuedRun.status == QueuePosition.REPAIRING)
            .where(
                or_(
                    col(QueuedRun.orchestration_run_id).in_(orchestration_ids),
                    col(QueuedRun.run_id).in_(run_ids),
                )
            )
        ).all()
        by_slot: dict[str, QueuedRun] = {}
        for slot in slots:
            hold = next(
                (
                    entry
                    for entry in holds
                    if (
                        slot.current_orchestration_run_id
                        and entry.orchestration_run_id == slot.current_orchestration_run_id
                    )
                    or (slot.current_run_id and entry.run_id == slot.current_run_id)
                ),
                None,
            )
            if hold is not None:
                by_slot[slot.id] = hold
        return by_slot

    def get_active_runs(self) -> list[dict]:
        """
        Get what is executing in each occupied slot, across all workspaces.

        A slot is held by an orchestration (a lane running a whole ticket) or by
        a single agent run, and both have to be reported: keying this on
        `current_run_id` alone left every lane-started ticket invisible, so the
        board drew an occupied lane as "Available" and offered to start another
        ticket in it.

        Returns:
            List of {
                "run_id": "...",
                "slot_number": 1,
                "ticket_id": "...",
                "workspace_id": "...",
                "assigned_at": "2026-07-06T10:00:00Z",
                "elapsed_seconds": 300
            }

        Raises:
            Exception: whatever the read failed with. The callers turn it into
                a 500 or a queue-error frame; none of them may show an empty
                board instead.
        """
        try:
            slot_stmt = select(AgentSlot).where(AgentSlot.is_available == False)
            active_slots = list(self.session.exec(slot_stmt).all())
            holds = self._repair_holds(active_slots)
            # Held for the length of the read so the `session.get` calls in the
            # liveness check and the cards answer from the identity map, which
            # keeps only weak references, instead of re-querying per slot.
            occupants = self._occupant_rows(active_slots)  # noqa: F841

            active_runs = []
            now = datetime.now(timezone.utc)

            for slot in active_slots:
                # The same predicate the reclaim sweep uses, asked here as a
                # question rather than acted on. The board used to be correct
                # only because the status read repaired the pool on its way
                # past; that repair now belongs to the reconciliation timer, and
                # a read must not depend on having written. Between a run
                # finishing and the next sweep the row still says occupied, and
                # drawing that as a running lane is the specific lie this
                # avoids.
                # The lease check under this still reads each slot's subtree on
                # its own, a few queries a lane, bounded by MAX_LANE_COUNT.
                # ceiling: 12 lanes — upgrade: batch orchestration_lease_expired across slots
                if not self._occupant_is_live(slot, holds.get(slot.id)):
                    continue

                card = self._occupant_card(slot, holds.get(slot.id))
                if not card:
                    continue

                assigned_at = slot.assigned_at
                if assigned_at and assigned_at.tzinfo is None:
                    assigned_at = assigned_at.replace(tzinfo=timezone.utc)
                elapsed = (now - assigned_at).total_seconds() if assigned_at else 0
                card.update(
                    {
                        "slot_number": slot.slot_number,
                        # The normalised value, not `slot.assigned_at` raw: the
                        # column reads back naive from SQLite, and an offsetless
                        # ISO date-time is not an instant — a browser reads it as
                        # local time. Same reason as `queue_cards._stamp`.
                        "assigned_at": assigned_at.isoformat() if assigned_at else None,
                        # The slot's own clock, not the current run's: a lane has
                        # been busy since it was claimed, across every stage.
                        "elapsed_seconds": int(elapsed),
                    }
                )
                active_runs.append((_claim_order(assigned_at, card["run_id"]), card))

            # Sorted here, after `_occupant_card`, so one order covers both
            # occupant kinds. Slot number is not the order: slots are reused, so
            # slot 1 may hold a newer claim than slot 4's, and the read itself
            # has no `order_by` to promise anything. The Floor keeps a character
            # at the desk its run was first given, so an order that changes
            # between two reads of unchanged data reshuffles the office on every
            # poll.
            active_runs.sort(key=lambda entry: entry[0])
            return [card for _key, card in active_runs]

        except Exception:
            # Re-raised, not absorbed: `[]` is also what a healthy idle pool
            # returns, so swallowing here made a failing read indistinguishable
            # from "nothing is running" and drew a calm, empty board over a
            # broken query. Logged on the way past because `get_queue_info`
            # calls both readers and its own handler cannot say which one died.
            logger.exception("Error getting active runs")
            raise

    def _occupant_rows(self, slots: list[AgentSlot]) -> list[OrchestrationRun | AgentRun]:
        """The orchestration and agent runs these slots hold, in two queries."""
        orchestration_ids = list({s.current_orchestration_run_id for s in slots} - {None})
        run_ids = list({s.current_run_id for s in slots} - {None})
        rows: list[OrchestrationRun | AgentRun] = []
        if orchestration_ids:
            rows.extend(
                self.session.exec(
                    select(OrchestrationRun).where(col(OrchestrationRun.id).in_(orchestration_ids))
                ).all()
            )
        if run_ids:
            rows.extend(
                self.session.exec(select(AgentRun).where(col(AgentRun.id).in_(run_ids))).all()
            )
        return rows

    def _occupant_card(self, slot: AgentSlot, hold: QueuedRun | None) -> dict | None:
        """What to show for an occupied slot, or None if nothing holds it."""
        card: dict | None = None
        if slot.current_orchestration_run_id:
            card = orchestration_card(self.session, slot.current_orchestration_run_id)
        elif slot.current_run_id:
            run = self.session.get(AgentRun, slot.current_run_id)
            card = run_card(run) if run else None
        if card is None:
            return None

        # A held lane reports the hold, not the blocked run underneath it. The
        # card's status is the *lane's* — and this lane is not finished with the
        # ticket, which is the whole difference a hold makes.
        if hold is not None:
            card["status"] = QueuePosition.REPAIRING.value
            card["repair_route"] = hold.repair_route.value if hold.repair_route else ""
            card["repair_attempts"] = hold.repair_attempts
        return card

    def get_queued_runs(self) -> list[dict]:
        """
        Get everything waiting to start, across all workspaces and lanes.

        A lane entry has no ``run_id`` — nothing runs on a ticket's behalf
        until its lane reaches it — so keying this on the agent run behind the
        entry dropped every one of them, and with it the queue length and the
        clear-time projection the board is built from. The entry itself is the
        record; the agent run is consulted only when one already exists.

        Returns:
            List of {
                "entry_id": "...",
                "run_id": "...",
                "ticket_id": "...",
                "slot_number": 1,
                "position": 2,
                "entry_kind": "orchestration",
                "estimated_start_at": "2026-07-06T10:10:00Z",
                "queued_at": "2026-07-06T10:00:00Z",
                "wait_seconds": 180
            }

        Raises:
            Exception: whatever the read failed with. See get_active_runs.
        """
        try:
            queue_stmt = (
                select(QueuedRun)
                .where(QueuedRun.status.in_(list(WAITING_STATUSES)))
                .order_by(QueuedRun.slot_number, QueuedRun.position)
            )

            queued_runs_records = list(self.session.exec(queue_stmt).all())
            if not queued_runs_records:
                return []

            run_ids = [qr.run_id for qr in queued_runs_records if qr.run_id]
            runs: dict[str, AgentRun] = {}
            if run_ids:
                rows = self.session.exec(
                    select(AgentRun).where(col(AgentRun.id).in_(run_ids))
                ).all()
                runs = {run.id: run for run in rows}

            tickets: dict[str, Ticket] = {}
            ticket_ids = [qr.ticket_id for qr in queued_runs_records if qr.ticket_id]
            if ticket_ids:
                rows = self.session.exec(select(Ticket).where(col(Ticket.id).in_(ticket_ids))).all()
                tickets = {ticket.id: ticket for ticket in rows}

            with stage_resolution_memo():
                # An entry with no run yet prices its agent from its ticket's
                # stages; the read scope resolves each ticket's workflow once
                # for the whole list instead of per entry.
                prime_workflow_instances(self.session, list(tickets))
                return self._queued_cards(queued_runs_records, runs, tickets)

        except Exception:
            # See get_active_runs: an empty list is the success value for an
            # empty queue, so a failure that returns one is invisible.
            logger.exception("Error getting queued runs")
            raise

    def _queued_cards(
        self,
        queued_runs_records: list[QueuedRun],
        runs: dict[str, AgentRun],
        tickets: dict[str, Ticket],
    ) -> list[dict]:
        """`get_queued_runs`' cards, from the entries and the rows they name."""
        queued_runs = []
        now = datetime.now(timezone.utc)

        for qr in queued_runs_records:
            run = runs.get(qr.run_id or "")
            ticket = tickets.get(qr.ticket_id or "")
            created_at = qr.created_at
            if created_at and created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)
            wait = (now - created_at).total_seconds() if created_at else 0

            # An entry that has not started has no agent of its own, so the
            # agent is derived from the stage this entry will actually run.
            # Derived from THAT stage, not from the ticket's cursor and not
            # from `ticket.next_agent`: the pin is empty for most of a
            # ticket's life, so pricing against it returned a real number
            # for an agent of "" — an estimate computed from nothing, which
            # reads exactly like an estimate computed from something.
            #
            # `stage_key` is resolved first and the agent is resolved from
            # it, so the two fields in this dict always describe the same
            # stage. They could disagree before, because one came from the
            # entry and the other from the ticket.
            stage_key = (
                run.stage_key
                if run
                else (qr.stage_key or (ticket.workflow_stage_key if ticket else ""))
            )
            if run:
                agent_id = run.agent_id
            elif ticket:
                agent_id = ticket_stage_agent(self.session, ticket, stage_key)
            else:
                agent_id = ""

            queued_runs.append(
                {
                    "entry_id": qr.id,
                    "run_id": qr.run_id or "",
                    "ticket_id": qr.ticket_id,
                    "workspace_id": qr.workspace_id,
                    "agent_id": agent_id,
                    "stage_key": stage_key,
                    "slot_number": qr.slot_number,
                    "position": qr.position,
                    # "orchestration" costs a whole pipeline, "stage" costs
                    # one run — an estimate that ignores the difference is
                    # wrong by the length of a workflow.
                    "entry_kind": qr.entry_kind,
                    # The lane card shows these, and they are answers from
                    # a dialog that closed long before this entry starts.
                    "auto_approve": qr.auto_approve,
                    "stop_at_stage_key": qr.stop_at_stage_key,
                    "estimated_start_at": qr.estimated_start_at.isoformat()
                    if qr.estimated_start_at
                    else None,
                    "queued_at": created_at.isoformat() if created_at else None,
                    "wait_seconds": int(wait),
                }
            )

        return queued_runs

    def promote_from_queue(self, run_id: str | None = None) -> dict | None:
        """Async wrapper kept for the API layer; the work is sync."""
        return self.promote_from_queue_sync(run_id)

    def promote_from_queue_sync(self, run_id: str | None = None) -> dict | None:
        """
        Check if queue has items and slots available.
        If yes, promote next queued run to active slot.

        The queue is shared, so the head of the line is the head across every
        workspace — a freed slot goes to whoever has waited longest, not to
        whoever freed it.

        Args:
            run_id: Promote this specific queued run instead of the head of the
                queue. Used by the manual-promote endpoint; when None the
                longest-waiting run is promoted.

        Returns:
            {
                "run_id": "...",
                "ticket_id": "...",
                "slot_number": 1,
                "message": "Promoted from queue position 1"
            } or None if no promotion needed
        """
        try:
            # Read what there is to promote before taking a slot for it. The
            # claim is atomic and therefore committed, so claiming first and
            # finding nothing to run would strand a lane nobody is using.
            conditions = [QueuedRun.status == QueuePosition.QUEUED, owned_by_shared_queue()]
            if run_id is not None:
                conditions.append(QueuedRun.run_id == run_id)

            queue_stmt = select(QueuedRun).where(*conditions).order_by(QueuedRun.position)

            queued_run = self.session.exec(queue_stmt).first()

            if not queued_run:
                logger.info("No queued runs to promote")
                return None

            # Claimed atomically: a promotion racing an admission both read the
            # same free slot and both wrote it. The pool is fitted first, so a
            # lane retired by a lowered count is gone before anything can claim it.
            self.initialize_slots()
            available_slot = claim_free_slot(self.session)

            if not available_slot:
                logger.info("No available execution slots")
                return None

            # The slot is already ours; name what is in it.
            available_slot.current_run_id = queued_run.run_id

            queued_run.status = QueuePosition.PROMOTED
            queued_run.promoted_at = datetime.now(timezone.utc)
            queued_run.started_at = datetime.now(timezone.utc)

            self.session.add(available_slot)
            self.session.add(queued_run)
            self.session.commit()

            logger.info(
                f"Promoted run {queued_run.run_id} from position {queued_run.position} "
                f"to slot {available_slot.slot_number}"
            )

            # Actually start it. Promotion used to move DB rows and stop there,
            # so a run that waited for a slot got the slot and then never ran —
            # the queue only ever drained by hand.
            self._dispatch(queued_run.run_id)

            # Emit queue promoted event
            try:
                promoted_run = self.session.get(AgentRun, queued_run.run_id)
                emit_queue_promoted(
                    run_id=queued_run.run_id,
                    slot_number=available_slot.slot_number,
                    **run_notify_fields(self.session, promoted_run),
                )
            except Exception as e:  # noqa: BLE001 - event bus is best-effort; the promotion already committed
                logger.warning("Failed to emit queue_promoted: %s", e)

            # Re-order remaining queue
            self._reorder_queue_sync()

            emit_execution_update()

            return {
                "run_id": queued_run.run_id,
                "ticket_id": queued_run.ticket_id,
                "slot_number": available_slot.slot_number,
                "message": f"Promoted from position {queued_run.position} to slot {available_slot.slot_number}",
            }

        except Exception as e:
            logger.error(f"Error promoting from queue: {e}", exc_info=True)

            # Emit error event
            try:
                emit_error(
                    target_room=QUEUE_TOPIC,
                    message=f"Failed to promote from queue: {str(e)}",
                    code="PROMOTION_ERROR",
                    context={},
                )
            except Exception as emit_err:  # noqa: BLE001 - event bus is best-effort; the caller already gets the error
                logger.warning("Failed to emit error: %s", emit_err)

            return None

    def on_run_complete(self, run_id: str) -> dict | None:
        """Async wrapper kept for existing callers; the work is sync."""
        return self.on_run_complete_sync(run_id)

    def on_run_complete_sync(self, run_id: str) -> dict | None:
        """
        Called when an agent run completes.
        Frees up the slot and promotes next from queue.

        Sync on purpose. Every run reaches its terminal status through
        `complete_run_tail`, which is sync, and that is the only place a slot
        release can be hooked so that it happens however the run was started.
        Nothing here awaits — the session is sync — so the async twin above is
        a signature, not a behaviour.

        Args:
            run_id: Completed agent run ID

        Returns:
            Next run promoted, or None if queue empty
        """
        try:
            # Get run details for event emission
            run = self.session.get(AgentRun, run_id)
            run_status = run.status.value if run else "completed"

            # Emit run completed event
            try:
                emit_run_completed(
                    run_id=run_id,
                    status=run_status,
                    **run_notify_fields(self.session, run),
                )
            except Exception as e:  # noqa: BLE001 - event bus is best-effort; the completion already committed
                logger.warning("Failed to emit run_completed: %s", e)

            # Mark the queue entry FAILED so retry-all-failed / get-failed-runs
            # (api/bulk_queue_operations.py) can actually see and act on it —
            # previously nothing ever set QueuedRun.status to FAILED.
            if run and run.status == RunStatus.FAILED:
                queued_stmt = select(QueuedRun).where(QueuedRun.run_id == run_id)
                queued_run = self.session.exec(queued_stmt).first()
                if queued_run:
                    queued_run.status = QueuePosition.FAILED
                    queued_run.failure_reason = (run.stderr or "Agent run failed")[:2000]
                    queued_run.last_failed_at = datetime.now(timezone.utc)
                    self.session.add(queued_run)
                    self.session.commit()

            # Find slot with this run
            slot_stmt = select(AgentSlot).where(AgentSlot.current_run_id == run_id)
            slot = self.session.exec(slot_stmt).first()

            # A lane entry that ran a single stage holds its lane through this
            # column, so this is where its block would end the occupancy. Offer
            # the same repair hold the orchestration path gets: the lane stays
            # claimed and `QueueLaneService.reconcile_lanes` drives it.
            if slot is not None and self._hold_stage_entry_for_repair(run_id):
                emit_execution_update()
                return {
                    "status": "repairing",
                    "message": f"Lane {slot.slot_number} held while the block is repaired",
                }

            if slot:
                if slot.slot_number > self.max_concurrent:
                    # A lane past the limit — a lowered lane count, or migration
                    # 0058's merged pools — kept running only to finish this
                    # work. Retire it as it frees rather than refilling it, so
                    # the pool converges on the real limit. Keyed on the number,
                    # not the pool's size, so the lanes that remain are 1..N.
                    self.session.delete(slot)
                    logger.info(
                        "Reclaimed surplus slot %d on release of run %s",
                        slot.slot_number,
                        run_id,
                    )
                else:
                    slot.is_available = True
                    slot.current_run_id = None
                    slot.released_at = datetime.now(timezone.utc)
                    self.session.add(slot)
                    logger.info(f"Released run {run_id} from slot {slot.slot_number}")
                self.session.commit()

            # Promote from queue (promote_from_queue already emits events)
            promoted = self.promote_from_queue_sync()

            emit_execution_update()

            if promoted:
                return {
                    "status": "promoted",
                    "next_run": promoted,
                }
            else:
                return {
                    "status": "slot_freed",
                    "message": "Slot freed, no runs in queue",
                }

        except Exception as e:
            logger.error(f"Error on run complete: {e}", exc_info=True)

            # Emit error event
            try:
                emit_error(
                    target_room=QUEUE_TOPIC,
                    message=f"Failed to handle run completion: {str(e)}",
                    code="COMPLETION_HANDLER_ERROR",
                    context={"run_id": run_id},
                )
            except Exception as emit_err:  # noqa: BLE001 - event bus is best-effort; the caller already gets the error
                logger.warning("Failed to emit error: %s", emit_err)

            return None

    def _reorder_queue(self) -> None:
        self._reorder_queue_sync()

    def _reorder_queue_sync(self) -> None:
        """Re-close the gaps in the one shared waiting line after a promotion.

        Only the shared line. A lane entry's position is its place in *its
        lane*, so renumbering every waiting row into one sequence reordered
        lanes that had nothing to do with this promotion.
        """
        try:
            queue_stmt = (
                select(QueuedRun)
                .where(QueuedRun.status == QueuePosition.QUEUED, owned_by_shared_queue())
                .order_by(QueuedRun.position)
            )

            queued_runs = self.session.exec(queue_stmt).all()

            for idx, qr in enumerate(queued_runs, 1):
                qr.position = idx
                # Re-estimate start time
                qr.estimated_start_at = datetime.now(timezone.utc) + timedelta(minutes=10 * idx)
                self.session.add(qr)

            self.session.commit()

        except Exception as e:
            logger.error(f"Error reordering queue: {e}", exc_info=True)

    def cancel_queued_run(self, run_id: str) -> bool:
        """
        Cancel a queued run (remove from queue).

        Only an entry that has not started. A started or settled entry is the
        record of work that happened; deleting it stopped nothing and lost the
        record while answering "cancelled".

        Args:
            run_id: Agent run ID to cancel

        Returns:
            True if cancelled, False if nothing is waiting under that run
        """
        queue_stmt = select(QueuedRun).where(
            QueuedRun.run_id == run_id, col(QueuedRun.status).in_(CANCELLABLE_STATUSES)
        )
        queued_run = self.session.exec(queue_stmt).first()

        if not queued_run:
            logger.warning(f"Queued run not found: {run_id}")
            return False

        self.session.delete(queued_run)
        self.session.commit()

        logger.info(f"Cancelled queued run {run_id}")

        # Re-order remaining queue
        self._reorder_queue_sync()

        return True

    def get_queue_stats(self) -> dict:
        """
        Get statistics for the shared queue.

        Returns:
            {
                "max_concurrent": 3,
                "active_count": 2,
                "available_slots": 1,
                "queued_count": 5,
                "total_slots_occupied": 2,
                "longest_wait_seconds": 900
            }
        """
        try:
            # Count active slots
            active_stmt = select(AgentSlot).where(AgentSlot.is_available == False)
            active_slots = self.session.exec(active_stmt).all()
            active_count = len(active_slots)

            # Everything still waiting, in either regime. Counting only QUEUED
            # left every SCHEDULED lane entry out of the length the board draws
            # its "Queued" figure from.
            queue_stmt = select(QueuedRun).where(QueuedRun.status.in_(list(WAITING_STATUSES)))
            queued_runs = self.session.exec(queue_stmt).all()
            queued_count = len(queued_runs)

            # How long the oldest entry has *already* waited. Backward-looking
            # and measured, unlike the projected wait, which is derived from
            # run history in run_duration_stats — the board shows both and must
            # not confuse them.
            longest_wait_seconds = 0
            if queued_runs:
                oldest_queue = min(queued_runs, key=lambda r: r.created_at)
                oldest_created_at = oldest_queue.created_at
                if oldest_created_at and oldest_created_at.tzinfo is None:
                    oldest_created_at = oldest_created_at.replace(tzinfo=timezone.utc)
                oldest_age = (datetime.now(timezone.utc) - oldest_created_at).total_seconds()
                longest_wait_seconds = int(max(0.0, oldest_age))

            # A pool left over capacity by migration 0058 still has every one of
            # those runs executing. Reporting the nominal limit would draw fewer
            # lanes than there are running agents and hide the overflow, so the
            # reported width is whichever is larger; it converges back down as
            # the surplus slots are reclaimed on release.
            effective_slots = max(self.max_concurrent, active_count)

            return {
                "max_concurrent": effective_slots,
                "active_count": active_count,
                "available_slots": effective_slots - active_count,
                "queued_count": queued_count,
                "total_slots_occupied": active_count,
                # Seconds, because a lane entry that has waited 40 seconds is
                # not "0m" — which is what the board showed for anything under
                # a minute, on the only stat that was supposed to prove the
                # queue was moving.
                "longest_wait_seconds": longest_wait_seconds,
            }

        except Exception:
            # See get_queued_runs: `{}` here made queue_status read a board with
            # every slot free over a query that had failed outright.
            logger.exception("Error getting queue stats")
            raise
