"""Keep a plan's lanes busy: start ready work as its prerequisites land.

A plan is rooted at an initiative or at any parent ticket — a milestone, a
feature (`load_plan_root`); a parent's plan is its subtree as one phase. The
same engine, settings and log serve both, so a milestone can run its features
in parallel without an initiative around it. Plans may nest: each one's
`max_parallel` counts the running work in its own subtree, whoever started it,
so an inner plan never pushes an outer one past its cap. A ticket parked on a
person's gate is in flight but spends no slot (`_spending_a_slot`).

Deterministic, not an agent turn: choosing the next ticket is mechanical once
the plan is a graph, and a model deciding it every minute would cost money to
reproduce a sort. The planner agent decides the *plan* — order, dates, what
needs a person; this executes it.

Each tick, per plan with autopilot on:

1. Build the plan graph (`initiative_graph`).
2. Pick `READY` tickets in schedule order, at most `max_parallel` running
   across the initiative. Lanes do not limit it: each ticket gets its own
   worktree, and the machine's capacity queue meters the load. `NEEDS_PERSON`
   tickets are never picked, nor a prerequisite outside the initiative, which
   belongs to someone else's plan. A `BLOCKED` one is picked only when a re-run
   can still clear its block, once per switch-on (`autopilot_retry`).
3. Re-check each pick against git (`unmet_prerequisites_for_start`): a
   prerequisite can be `done` with its work never landed, and the queue does
   not check prerequisites at all — a queued ticket starts when its slot frees.
   Nor does it check ancestors: a ticket whose parent (or the plan's root) has
   its own orchestration running waits, since that run works through it. A
   parent is checked over its whole subtree (`subtree_start_hold`): it carries
   no stages of its own, so one whose every child is held has nothing to run
   and must not spend a slot discovering that.
4. Queue it the way Machine's Lanes tab's "Add ticket" does
   (`QueueLaneService.add_to_lane`), into the least loaded agent slot, with
   `auto_approve` on: tool prompts do not stop it. Legacy stage sign-offs on
   what it started are answered by `autopilot_sign_off`; any other
   human-required exit action still goes to the inbox (AC-6).

**Circuit breaker.** When `BREAKER_LIMIT` tickets it started since it was last
turned on are blocked, it turns itself off and says why: something is wrong
with the work or the harness, and starting more only makes more of it. A block
it has yet to retry does not count; one it retried that blocked again does.

**Timer and schedule.** A run ends on its own when one of its stops is
reached (`autopilot_timing`): the tick checks them before it starts anything.
The clock (`autopilot_schedule`) turns a plan on at its scheduled start or
window, and off when a window it opened closes.

Everything it does is an `AutopilotEvent`, shown on the page and returned to the
planner, so "why did this start?" always has an answer.
"""

from __future__ import annotations

import logging
from datetime import datetime

from loregarden.config import settings
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    AutopilotAction,
    AutopilotEvent,
    AutopilotEventView,
    AutopilotUpdate,
    AutopilotView,
    InitiativePlan,
    NodeStatus,
    StartHold,
    StartWorkOutcome,
    StartWorkStatus,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
    comparable_utc,
    utcnow,
)
from loregarden.services.autopilot_hold import hold_queued_work, release_held_work
from loregarden.services.autopilot_retry import retried_since, retry_reason
from loregarden.services.autopilot_sign_off import (
    autopilot_may_sign_off,
    record_autopilot_sign_off,
    self_and_ancestors,
)
from loregarden.services.autopilot_timing import (
    AutopilotTimingError,
    apply_timing,
    drop_spent_stops,
    load_schedule,
    load_stops,
    next_start,
    stop_reason,
    stops_at,
)
from loregarden.services.child_readiness import subtree_start_hold
from loregarden.services.deferral_state import is_deferred
from loregarden.services.deferred_sweep import sweep_deferred
from loregarden.services.dependency_readiness import unmet_prerequisites_for_start
from loregarden.services.discovered_work import has_owned_children, undecided
from loregarden.services.initiative_graph import (
    NEEDS_PERSON_TAG,
    PlanContext,
    PlanNode,
    build_plan,
)
from loregarden.services.initiative_service import load_plan_root
from loregarden.services.integration_conflict_hold import surface, tree_conflict_hold
from loregarden.services.orchestration import ApprovalService
from loregarden.services.queue_lanes import QueueLaneService, least_busy_lane
from loregarden.services.queue_repair import prepare_rerun
from loregarden.services.runnable_readiness import held_sentence
from loregarden.services.runs.run_concurrency import (
    find_active_orchestration_run,
    find_driving_ancestor,
)
from loregarden.services.tickets.ticket_tags import load_tags, serialize_tags
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: Tickets it started, now blocked, before it stops itself.
BREAKER_LIMIT = 3

#: Events shown on the page and to the planner.
RECENT_EVENTS = 8

#: Picks one tick tries and fails before it stops looking. Each refusal costs
#: git calls (prerequisites landed, the subtree startable).
MAX_REFUSALS_PER_TICK = 12


def select_next(
    ctx: PlanContext, max_parallel: int, retryable: frozenset[str] = frozenset()
) -> list[PlanNode]:
    """The tickets it would start now, in order: ready ones, and the blocked ones
    in `retryable` (see `autopilot_retry`) once nothing they depend on is open.

    A preview: the tick itself walks `_candidates` past a pick it cannot start.
    """
    in_flight, candidates = _candidates(ctx, retryable)
    # A parent's run works through its children, so a ticket whose parent or
    # child is running, or picked this tick, would run twice.
    taken = {n.id for n in in_flight}
    picked: list[PlanNode] = []
    for node in candidates:
        if len(picked) >= max_parallel - len(_spending_a_slot(in_flight)):
            break
        if _related(ctx.graph.nodes, node) & taken:
            continue
        picked.append(node)
        taken.add(node.id)
    return picked


def _candidates(
    ctx: PlanContext, retryable: frozenset[str]
) -> tuple[list[PlanNode], list[PlanNode]]:
    """What holds a lane now, and every ticket it may start, best first."""
    graph = ctx.graph
    # A parent's plan never starts the parent itself: a childless one would be
    # its own only node, and running it is the Run button's job.
    own = [n for n in graph.nodes.values() if not n.external and n.id != ctx.initiative.id]
    in_flight = [n for n in own if n.holds_lane]
    candidates = sorted(
        (
            n
            # A held leaf is not a pick: refusing it only in `_dispatch` leaves it
            # sitting in `next_up` on the page forever, which is the silent
            # never-picked symptom the hold exists to end (lg-work-model-2853 AC1).
            for n in own
            if n.start_hold is None
            and (
                n.status == NodeStatus.READY
                or (n.status == NodeStatus.BLOCKED and n.id in retryable and not n.waiting_on)
            )
        ),
        # The critical path first — only work there brings the end date in —
        # then earlier phases (a prerequisite takes the earliest one waiting on
        # it, `initiative_graph._inherit_phases`), then whatever the schedule starts soonest.
        key=lambda n: (
            not n.critical,
            n.phase,
            n.start or graph.now,
            -n.rank,
            n.ticket.external_id,
        ),
    )
    return in_flight, candidates


def _spending_a_slot(in_flight: list[PlanNode]) -> list[PlanNode]:
    """The in-flight tickets that occupy an agent, out of those holding a lane.

    A ticket parked on a workflow gate holds its lane — it is mid-workflow, and
    starting it again would run it twice — but it occupies no agent and no
    capacity while it waits for a person. Counting it against `max_parallel`
    idled this plan behind five unanswered gates with 142 ready tickets
    (2026-12-13), so the budget counts running work only. The cost is a
    transient overshoot when several gates are answered at once: those stages
    resume beside the work started meanwhile, and the machine's capacity queue
    meters the load.
    """
    return [n for n in in_flight if n.status is not NodeStatus.NEEDS_PERSON]


def _related(nodes: dict[str, PlanNode], node: PlanNode) -> set[str]:
    """Plan nodes above or below this one in the ticket tree, itself excluded."""
    below = {other.id for other in nodes.values() if node.id in _ancestor_ids(nodes, other)}
    return _ancestor_ids(nodes, node) | below


def _ancestor_ids(nodes: dict[str, PlanNode], node: PlanNode) -> set[str]:
    """The ids of its ancestors that are plan nodes; a cycle stops the walk."""
    seen: set[str] = set()
    parent_id = node.ticket.parent_ticket_id
    while parent_id in nodes and parent_id not in seen:
        seen.add(parent_id)
        parent_id = nodes[parent_id].ticket.parent_ticket_id
    return seen


def _record(
    session: Session,
    initiative_id: str,
    action: AutopilotAction,
    *,
    ticket_id: str | None = None,
    detail: str = "",
) -> AutopilotEvent:
    event = AutopilotEvent(
        initiative_id=initiative_id, action=action, ticket_id=ticket_id, detail=detail
    )
    session.add(event)
    return event


def _last_event_for(session: Session, initiative_id: str, ticket_id: str) -> AutopilotEvent | None:
    return session.exec(
        select(AutopilotEvent)
        .where(AutopilotEvent.initiative_id == initiative_id, AutopilotEvent.ticket_id == ticket_id)
        .order_by(col(AutopilotEvent.created_at).desc())
    ).first()


def held_detail(hold: StartHold) -> str:
    """One wording for a start hold, shared by the autopilot log and Start now.

    Both read the same `StartHold`, so a second hand-written sentence here would
    be the drift `refuse_held_start` was written to prevent.
    """
    return f"not runnable: {held_sentence(hold)}"


def _record_once(session: Session, plan_id: str, ticket_id: str, detail: str) -> None:
    """Record a refusal once, not every minute it stays true."""
    last = _last_event_for(session, plan_id, ticket_id)
    if last is None or last.detail != detail:
        _record(session, plan_id, AutopilotAction.REFUSED, ticket_id=ticket_id, detail=detail)


def _blocked_since_enabled(session: Session, plan: InitiativePlan) -> list[Ticket]:
    """Tickets it started since it was turned on that are now blocked, less the
    ones it has yet to retry: a block a re-run may clear is not yet evidence
    that something is wrong. One it retried that blocked again is."""
    since = plan.autopilot_since
    query = select(AutopilotEvent.ticket_id).where(
        AutopilotEvent.initiative_id == plan.initiative_id,
        col(AutopilotEvent.action).in_((AutopilotAction.DISPATCHED, AutopilotAction.RETRIED)),
    )
    if since is not None:
        query = query.where(AutopilotEvent.created_at >= since)
    ids = {tid for tid in session.exec(query).all() if tid}
    if not ids:
        return []
    retried = retried_since(session, plan.initiative_id, since)
    return [
        ticket
        for ticket in session.exec(
            select(Ticket).where(col(Ticket.id).in_(ids), Ticket.state == TicketState.BLOCKED)
        ).all()
        if ticket.id in retried or retry_reason(session, ticket) is None
    ]


def pause_reason_now(session: Session, plan: InitiativePlan | None) -> str:
    """Why it stopped itself, as of now: "" when it did not.

    The reason is written once, when the breaker trips, and names the tickets
    blocked then. Those get unblocked, requeued or finished while it stays
    off, and the stored words went on naming 782 and 1607 days after both were
    done. So the breaker's own question is asked again here, and the answer
    follows the stored words.
    """
    if plan is None or not plan.paused_reason:
        return ""
    still = _blocked_since_enabled(session, plan)
    if len(still) >= BREAKER_LIMIT:
        return plan.paused_reason
    if not still:
        now = "none of the tickets it started is blocked any more; turn it back on"
    else:
        now = (
            f"only {', '.join(t.external_id for t in still)} still blocked, under the "
            f"{BREAKER_LIMIT} that stop it; turn it back on once that is looked at"
        )
    return f"It stopped itself: {plan.paused_reason}. Since then {now}."


def _pause(session: Session, plan: InitiativePlan, reason: str) -> None:
    plan.autopilot = False
    plan.autopilot_window_owns = False
    plan.paused_reason = reason
    plan.updated_at = utcnow()
    session.add(plan)
    _record(session, plan.initiative_id, AutopilotAction.PAUSED, detail=reason)
    session.commit()
    logger.warning("Autopilot paused for initiative %s: %s", plan.initiative_id, reason)
    # Stopping itself is turning off: what it queued and has not started waits.
    hold_queued_work(session, plan)


def _dispatch(
    session: Session,
    plan: InitiativePlan,
    node: PlanNode,
    lanes: QueueLaneService,
    *,
    retry: str | None = None,
    retried_as: AutopilotAction = AutopilotAction.RETRIED,
) -> bool:
    """Queue one pick, or record why not. True when it was queued.

    `retry` is why a blocked pick may clear on a re-run; it is un-blocked first
    (`prepare_rerun`), since an orchestration started on a blocked ticket runs
    nothing. An interrupted stage is left as it is: the orchestrator resumes it.
    """
    ticket = node.ticket
    # `_candidates` already drops a held leaf, but a named start (Start now,
    # a retry) reaches here without passing through the sort.
    if node.start_hold is not None:
        _record_once(session, plan.initiative_id, ticket.id, held_detail(node.start_hold))
        return False
    if settings.sandbox:
        # A sandbox runs on a copy of the database, but a queued run works in
        # the real repositories: it would cut worktrees and commit for real.
        _record(
            session,
            plan.initiative_id,
            AutopilotAction.REFUSED,
            ticket_id=ticket.id,
            detail="sandbox server: no agent runs are started here",
        )
        return False
    workspace = workspace_for_ticket(session, ticket)
    if workspace is None:
        _record(
            session,
            plan.initiative_id,
            AutopilotAction.REFUSED,
            ticket_id=ticket.id,
            detail="ticket has no workspace",
        )
        return False
    waiting = _why_waiting(session, ticket, workspace)
    if waiting:
        _record_once(session, plan.initiative_id, ticket.id, waiting)
        return False
    try:
        if retry is not None:
            refused = prepare_rerun(session, ticket)
            if refused:
                raise ValueError(refused)
        slot = least_busy_lane(lanes)
        result = lanes.add_to_lane(
            ticket_id=ticket.id,
            slot_number=slot,
            auto_approve=True,
            lane_chosen=False,
        )
    except ValueError as exc:
        logger.warning("Autopilot could not queue %s: %s", ticket.external_id, exc)
        _record(
            session,
            plan.initiative_id,
            AutopilotAction.REFUSED,
            ticket_id=ticket.id,
            detail=str(exc),
        )
        return False
    queued = f"lane {node.lane} → agent slot {slot} ({result.get('status', 'queued')})"
    _record(
        session,
        plan.initiative_id,
        AutopilotAction.DISPATCHED if retry is None else retried_as,
        ticket_id=ticket.id,
        detail=queued if retry is None else f"blocked, but {retry}; {queued}",
    )
    return True


def _why_waiting(session: Session, ticket: Ticket, workspace: Workspace) -> str:
    """Why a pick must wait for something else to move first; "" when nothing holds it."""
    if undecided(session, ticket.id) is not None:
        return (
            "waiting for its scope decision: a run filed it as a finding, and its source's "
            "spec decides it"
        )
    running_above = find_driving_ancestor(session, ticket)
    if running_above is not None:
        return f"waiting: {running_above.external_id} is running and works through its children"
    unmet = unmet_prerequisites_for_start(session, ticket, workspace)
    if unmet:
        return "waiting for prerequisite work to land: " + ", ".join(
            f"{u.ticket.external_id} ({u.reason.value}{' on ' + u.target if u.target else ''})"
            for u in unmet
        )
    # A parent carries no stages of its own: its run works through its children.
    # Checking only the picked row's prerequisites passes a parent whose every
    # child is held, which then cuts a lane, finds nothing to run, and pauses —
    # and the pause is a success, so the same pick wins the next tick forever.
    # Reading the subtree here costs the same git calls one layer earlier.
    subtree_hold = subtree_start_hold(session, ticket, workspace)
    if subtree_hold:
        return f"waiting: nothing under it can start yet — {subtree_hold}"
    return _tree_conflict_wait(session, ticket)


def _tree_conflict_wait(session: Session, ticket: Ticket) -> str:
    """Why the pick's tree cannot start: its branch cannot take its base and no merge turn may try.

    Its run, and every other in the tree, would fail at the checkout in under a
    second: lor-shared-groundwork-189 and -190 were started 22 times in 74
    minutes that way (`integration_conflict_hold`). The tree's conflict card is
    the one surface, filed here in case the sweep has not reached it yet.
    """
    hold = tree_conflict_hold(session, ticket)
    if hold is None:
        return ""
    surface(session, hold)
    return hold.sentence()


def _sign_off_parked_gates(session: Session, plan: InitiativePlan) -> set[str]:
    """Answer the legacy gates left waiting on work it started.

    Returns the ids not to queue this tick: each answered ticket and its ancestors.

    Run completion signs these as they are raised. This catches one raised while
    the autopilot was off, or before it could sign: nothing else re-enters the
    workflow for a parked ticket. Approving resumes the workflow on its own.
    """
    # Every pending gate, not only those on tickets it queued: it queues a
    # parent and the gate opens on a child. The inbox is small, and
    # `autopilot_may_sign_off` decides which of these are this plan's.
    rows = session.exec(
        select(Approval, Ticket)
        .join(Ticket, col(Ticket.id) == col(Approval.ticket_id))
        .where(
            Approval.status == ApprovalStatus.PENDING,
            Approval.kind == ApprovalKind.WORKFLOW_GATE,
        )
    ).all()
    answered: set[str] = set()
    for approval, ticket in rows:
        # A live orchestration answers its own gate in its loop; resolving it
        # here too races that resolve into "already resolved".
        if find_active_orchestration_run(session, ticket.id) is not None:
            continue
        driver = autopilot_may_sign_off(session, ticket, approval)
        if driver is None or driver.initiative_id != plan.initiative_id:
            continue
        try:
            ApprovalService(session).resolve(approval.id, approved=True)
        except ValueError as exc:
            # The gate stays in the inbox for a person, and the log says why —
            # once, not every tick it stays true.
            detail = f"could not approve the '{approval.stage_key}' gate: {exc}"
            last = _last_event_for(session, plan.initiative_id, ticket.id)
            if last is None or last.detail != detail:
                logger.warning("Autopilot could not sign off gate %s: %s", approval.id, exc)
                _record(
                    session,
                    plan.initiative_id,
                    AutopilotAction.REFUSED,
                    ticket_id=ticket.id,
                    detail=detail,
                )
                session.commit()
            continue
        session.refresh(approval)
        record_autopilot_sign_off(session, ticket, driver, approval)
        # Its parents too: their orchestration would run it a second time.
        answered.update(self_and_ancestors(session, ticket))
    return answered


def stop_autopilot(session: Session, plan: InitiativePlan, reason: str, now: datetime) -> None:
    """Turn it off because its timer or schedule says so — not a fault, so no
    `paused_reason`. Off is off however it is reached: what it queued and has
    not started is held, exactly as a person's "Turn off" holds it."""
    plan.autopilot = False
    plan.autopilot_window_owns = False
    drop_spent_stops(plan, now)
    plan.updated_at = now
    session.add(plan)
    _record(session, plan.initiative_id, AutopilotAction.STOPPED, detail=reason)
    session.commit()
    logger.info("Autopilot stopped for %s: %s", plan.initiative_id, reason)
    hold_queued_work(session, plan)


def run_autopilot(session: Session, initiative_id: str, *, now: datetime | None = None) -> int:
    """One tick for one initiative. Returns how many tickets it queued."""
    plan = session.get(InitiativePlan, initiative_id)
    if plan is None or not plan.autopilot:
        return 0
    at = now or utcnow()
    reason = stop_reason(plan, at)
    if reason is not None:
        stop_autopilot(session, plan, reason, at)
        return 0
    blocked = _blocked_since_enabled(session, plan)
    if len(blocked) >= BREAKER_LIMIT:
        _pause(
            session,
            plan,
            f"{len(blocked)} tickets it started are blocked "
            f"({', '.join(t.external_id for t in blocked[:5])}); look at them, then turn it back on",
        )
        return 0
    # The resume a sign-off schedules starts on another thread, so this tick
    # would read those tickets idle and queue them a second time.
    resuming = _sign_off_parked_gates(session, plan)
    ctx = build_plan(session, load_plan_root(session, initiative_id), now=now or utcnow())
    lanes = QueueLaneService(session)
    retry = _retryable(session, plan, ctx)
    in_flight, candidates = _candidates(ctx, frozenset(retry))
    dispatched, refused = _dispatch_candidates(
        session,
        plan,
        ctx,
        lanes,
        retry,
        resuming=resuming,
        in_flight=in_flight,
        candidates=candidates,
    )
    if dispatched == 0:
        # Nothing else could start: the plan's deferred tickets get their sweep.
        dispatched = sweep_deferred(
            session,
            plan,
            ctx,
            lambda node, why: _dispatch(
                session, plan, node, lanes, retry=why, retried_as=AutopilotAction.SWEEP_RETRIED
            ),
        )
    if dispatched == 0 and refused and not in_flight:
        _record_stalled(session, plan, refused)
    return dispatched


def _dispatch_candidates(
    session: Session,
    plan: InitiativePlan,
    ctx: PlanContext,
    lanes: QueueLaneService,
    retry: dict[str, str],
    *,
    resuming: set[str],
    in_flight: list[PlanNode],
    candidates: list[PlanNode],
) -> tuple[int, list[PlanNode]]:
    """Queue candidates until the budget is spent; returns how many, and the refused.

    A pick it cannot start does not spend a slot: the next one is tried. One
    refused pick at the head of the order used to fill the budget every tick,
    and the refusal is logged once, so the page read "on, idle" for hours
    with ready work behind it.
    """
    budget = plan.max_parallel - len(_spending_a_slot(in_flight))
    taken = {n.id for n in in_flight}
    dispatched = 0
    refused: list[PlanNode] = []
    for node in candidates:
        if len(taken) - len(in_flight) >= budget or len(refused) >= MAX_REFUSALS_PER_TICK:
            break
        if _related(ctx.graph.nodes, node) & taken:
            continue
        if node.ticket.id in resuming:
            # Its sign-off resumes it on another thread: it holds a slot now.
            taken.add(node.id)
            continue
        if _dispatch(session, plan, node, lanes, retry=retry.get(node.id)):
            dispatched += 1
            taken.add(node.id)
        else:
            refused.append(node)
        session.commit()
    return dispatched, refused


def _record_stalled(session: Session, plan: InitiativePlan, refused: list[PlanNode]) -> None:
    """Say, once while it stays true, why an autopilot that is on starts nothing.

    Each refusal is logged once against its ticket, so a stall that lasts
    hours leaves those lines behind the newer events the page shows.
    """
    first = refused[0].ticket
    last = _last_event_for(session, plan.initiative_id, first.id)
    why = last.detail if last is not None else "refused"
    more = len(refused) - 1
    detail = f"on, but nothing it may start can start: {first.external_id}: {why}" + (
        f"; {more} more refused this tick" if more else ""
    )
    previous = session.exec(
        select(AutopilotEvent)
        .where(
            AutopilotEvent.initiative_id == plan.initiative_id,
            col(AutopilotEvent.ticket_id).is_(None),
        )
        .order_by(col(AutopilotEvent.created_at).desc())
    ).first()
    if previous is None or previous.detail != detail:
        _record(session, plan.initiative_id, AutopilotAction.IDLE, detail=detail)
        session.commit()


def _retryable(session: Session, plan: InitiativePlan, ctx: PlanContext) -> dict[str, str]:
    """Blocked tickets of its own it may retry this tick, with why."""
    retried = retried_since(session, plan.initiative_id, plan.autopilot_since)
    reasons: dict[str, str] = {}
    for node in ctx.graph.nodes.values():
        if node.external or node.status != NodeStatus.BLOCKED or node.id in retried:
            continue
        if is_deferred(node.ticket):
            # Deferred tickets are retried by the sweeps, once other work settles.
            continue
        reason = retry_reason(session, node.ticket)
        if reason is not None:
            reasons[node.id] = reason
    return reasons


class AutopilotRefusedError(ValueError):
    """The autopilot cannot be turned on for this plan, and why."""


#: The actor a person's own switch is recorded under ("by human").
OPERATOR_ACTOR = "human"


def off_by_operator_or_clock(session: Session, initiative_id: str) -> AutopilotEvent | None:
    """The event that turned it off, when only the operator may turn it back on.

    That is the operator's own "Turn off", or its timer or schedule stopping it
    (`stop_autopilot`). The breaker's pause and an agent's own turn-off are not:
    an agent may clear those. None when it was last turned off by either of
    those, or never.

    Read while it is off: every writer of `autopilot = False` records one of
    DISABLED, STOPPED or PAUSED as it does, so the newest of them is the reason
    it is off now. (The STOPPED that `set_autopilot` writes for a stop already
    past is written as it turns on, so a later turn-off always outdates it.)
    """
    latest = session.exec(
        select(AutopilotEvent)
        .where(
            AutopilotEvent.initiative_id == initiative_id,
            col(AutopilotEvent.action).in_(
                (AutopilotAction.DISABLED, AutopilotAction.STOPPED, AutopilotAction.PAUSED)
            ),
        )
        .order_by(col(AutopilotEvent.created_at).desc())
        .limit(1)
    ).first()
    if latest is None:
        return None
    if latest.action == AutopilotAction.STOPPED:
        return latest
    if latest.action == AutopilotAction.DISABLED and latest.detail == f"by {OPERATOR_ACTOR}":
        return latest
    return None


def _has_children(session: Session, root: Ticket) -> bool:
    if root.work_item_type == WorkItemType.INITIATIVE:
        return True  # members count too; an empty initiative just has nothing ready
    return has_owned_children(session, root.id)


def set_autopilot(
    session: Session, initiative_id: str, update: AutopilotUpdate, *, actor: str
) -> InitiativePlan:
    root = load_plan_root(session, initiative_id)
    if update.enabled and not _has_children(session, root):
        # A childless parent's plan is the parent itself: "autopilot" would just
        # run it, which the Run button already does — and says so.
        raise AutopilotRefusedError(
            f"{root.external_id} has no sub-items for the autopilot to run; add some first"
        )
    plan = session.get(InitiativePlan, initiative_id) or InitiativePlan(initiative_id=initiative_id)
    now = utcnow()
    if update.max_parallel is not None:
        plan.max_parallel = update.max_parallel
    try:
        apply_timing(plan, update, now)
    except AutopilotTimingError as exc:
        raise AutopilotRefusedError(str(exc)) from exc
    switched = update.enabled is not None and update.enabled != plan.autopilot
    # When it was last turned on: every hold its turn-off made since then is
    # one this turn-on releases.
    previous_since = plan.autopilot_since
    if switched:
        plan.autopilot = bool(update.enabled)
        # Whoever switched it now owns the run; the clock re-claims it after.
        plan.autopilot_window_owns = False
        if update.enabled:
            plan.autopilot_since = now
            plan.paused_reason = ""
        _record(
            session,
            initiative_id,
            AutopilotAction.ENABLED if update.enabled else AutopilotAction.DISABLED,
            detail=f"by {actor}",
        )
        if update.enabled:
            # A stop time that passed while it was off would end this run on
            # its first tick; say it went rather than drop it quietly.
            for spent in drop_spent_stops(plan, now):
                _record(
                    session,
                    initiative_id,
                    AutopilotAction.STOPPED,
                    detail=f"dropped a stop already past when turned on: {spent}",
                )
    plan.updated_at = now
    session.add(plan)
    session.commit()
    if switched and plan.autopilot:
        release_held_work(session, initiative_id, previous_since)
    elif switched:
        # Off is "finish what is running, then stop", so what it queued and
        # has not started is held rather than left for its lane to start.
        hold_queued_work(session, plan)
    session.refresh(plan)
    return plan


def autopilot_view(
    session: Session, ctx: PlanContext, plan: InitiativePlan | None
) -> AutopilotView:
    timing_plan = plan if plan is not None else InitiativePlan(initiative_id=ctx.initiative.id)
    max_parallel = timing_plan.max_parallel
    now = utcnow()
    events = session.exec(
        select(AutopilotEvent)
        .where(AutopilotEvent.initiative_id == ctx.initiative.id)
        .order_by(col(AutopilotEvent.created_at).desc())
        .limit(RECENT_EVENTS)
    ).all()
    ids = {e.ticket_id for e in events if e.ticket_id}
    external = (
        dict(
            session.exec(select(Ticket.id, Ticket.external_id).where(col(Ticket.id).in_(ids))).all()
        )
        if ids
        else {}
    )
    return AutopilotView(
        enabled=bool(plan and plan.autopilot),
        max_parallel=max_parallel,
        paused_reason=pause_reason_now(session, plan),
        in_flight=len(
            _spending_a_slot(
                [n for n in ctx.graph.nodes.values() if n.holds_lane and not n.external]
            )
        ),
        next_up=[n.id for n in select_next(ctx, max_parallel)],
        available=not settings.sandbox,
        recent=[
            AutopilotEventView(
                action=e.action,
                ticket_id=e.ticket_id,
                ticket_external_id=external.get(e.ticket_id or ""),
                detail=e.detail,
                created_at=comparable_utc(e.created_at),
            )
            for e in events
        ],
        stops=load_stops(timing_plan),
        schedule=load_schedule(timing_plan),
        stops_at=stops_at(timing_plan, now),
        next_start=next_start(timing_plan, now),
    )


# ---- what the planner agent can do directly ------------------------------


def _plan_nodes(session: Session, initiative_id: str) -> tuple[PlanContext, InitiativePlan]:
    ctx = build_plan(session, load_plan_root(session, initiative_id), now=utcnow())
    plan = session.get(InitiativePlan, initiative_id) or InitiativePlan(initiative_id=initiative_id)
    return ctx, plan


def start_ready_work(
    session: Session, initiative_id: str, ticket_ids: list[str], *, actor: str
) -> dict[str, StartWorkOutcome]:
    """Queue named tickets now, if — and only if — the plan says they are ready.

    The same checks and the same queue path as the autopilot, so an agent asking
    for a ticket by name cannot start one that is waiting on a person or on
    unfinished prerequisites. Returns ticket id -> what happened to it.

    It answered `dict[str, str]`, which collapsed every refusal to "refused —
    see the autopilot log": the reason was built here and thrown away before the
    operator saw it. A `StartWorkOutcome` carries the hold itself, and
    `start_hold` is set ONLY for a not-runnable refusal — that is how the board
    tells "this control clears it" from "nothing here clears it".
    """
    ctx, plan = _plan_nodes(session, initiative_id)
    lanes = QueueLaneService(session)
    outcome: dict[str, StartWorkOutcome] = {}
    # The autopilot's budget, so a start by name cannot run past `max_parallel`:
    # the Drive chat names ready tickets in batches, and nothing counted them.
    in_flight, _ = _candidates(ctx, frozenset())
    running = len(_spending_a_slot(in_flight))
    for ticket_id in ticket_ids:
        node = ctx.graph.nodes.get(ticket_id)
        if node is None or node.external:
            outcome[ticket_id] = StartWorkOutcome(
                status=StartWorkStatus.NOT_IN_PLAN,
                detail="not part of this initiative's plan",
            )
        elif node.start_hold is not None:
            # Before the readiness check: a held leaf is `WAITING` or `READY`
            # depending on its edges, and either way the answer the operator
            # needs is the hold and its clear action, not "not ready".
            _dispatch(session, plan, node, lanes)
            outcome[ticket_id] = StartWorkOutcome(
                status=StartWorkStatus.REFUSED,
                detail=held_detail(node.start_hold),
                start_hold=node.start_hold,
            )
        elif node.status != NodeStatus.READY:
            waiting = ", ".join(ctx.graph.nodes[d].ticket.external_id for d in node.waiting_on)
            outcome[ticket_id] = StartWorkOutcome(
                status=StartWorkStatus.NOT_READY,
                detail=f"not ready: {node.status.value}"
                + (f" (waiting on {waiting})" if waiting else ""),
            )
        elif running >= plan.max_parallel:
            outcome[ticket_id] = StartWorkOutcome(
                status=StartWorkStatus.REFUSED,
                detail=(
                    f"every slot is taken ({running} running of max_parallel "
                    f"{plan.max_parallel}); start it when one frees up, or raise max_parallel"
                ),
            )
        else:
            queued = _dispatch(session, plan, node, lanes)
            running += int(queued)
            outcome[ticket_id] = StartWorkOutcome(
                status=StartWorkStatus.QUEUED if queued else StartWorkStatus.REFUSED,
                detail="queued" if queued else "refused — see the autopilot log",
            )
        session.commit()
    logger.info("start_ready_work by %s on %s: %s", actor, initiative_id, outcome)
    return outcome


def mark_needs_person(
    session: Session, initiative_id: str, ticket_ids: list[str], *, needs_person: bool
) -> list[str]:
    """Tag (or untag) plan tickets as needing a person, so autopilot leaves them alone."""
    ctx, _ = _plan_nodes(session, initiative_id)
    unknown = [tid for tid in ticket_ids if tid not in ctx.graph.nodes]
    if unknown:
        raise ValueError(f"Not in this initiative's plan: {', '.join(unknown)}")
    changed: list[str] = []
    for ticket_id in ticket_ids:
        ticket = ctx.graph.nodes[ticket_id].ticket
        tags = load_tags(ticket.tags_json)
        has = NEEDS_PERSON_TAG in tags
        if needs_person == has:
            continue
        tags = (
            [*tags, NEEDS_PERSON_TAG]
            if needs_person
            else [t for t in tags if t != NEEDS_PERSON_TAG]
        )
        ticket.tags_json = serialize_tags(tags)
        ticket.revision += 1
        ticket.updated_at = utcnow()
        session.add(ticket)
        changed.append(ticket.external_id)
    session.commit()
    return changed
