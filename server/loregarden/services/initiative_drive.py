"""Drive: an initiative's triage thread wakes itself when the initiative stalls.

Stage 1 (`agents.initiative_drive_prompt`) told a thread focused on an
initiative to finish it, but the thread still moved only when the operator
spoke. Overnight the autopilot's breaker would trip, a ticket would block, or
a landing would sit off main, and nothing looked until morning.

With Drive on for an initiative (off by default, per initiative), each
autopilot tick checks it for a stall condition it has not woken for yet:

- the autopilot's circuit breaker paused it;
- a plan item went blocked;
- a done item's work has sat off main past `DRIVE_LANDING_STALL_SECONDS`;
- a done item's carrying PR fails a required check on its current head;
- the autopilot is on, nothing is in flight, and every ready item it tried was refused;
- the thread's own commits sit unpushed in a workspace that pushes (a publish failed),
  in its run's worktree or in a checkout it added on a branch a done item ships in;
- the thread's latest turn failed, and the operator did not stop it.

A new condition starts an unprompted turn on the initiative's triage thread
(the newest one focused on it), through the same unprompted-turn path a chat
wait's continuation takes (`baxter_chat_run_service.mint_unprompted_turn`).
Each condition wakes the thread once, when it appears.

It holds rather than wakes while a turn on the thread is running, a chat wait is
outstanding, an earlier wake's turn is still running, or the last wake was less
than `DRIVE_WAKE_MIN_INTERVAL_SECONDS` ago. A held condition stays pending and
wakes the thread at the first tick that may.

It turns itself off, and says why on the thread, when the ledger reads finished,
when the last `DRIVE_NO_PROGRESS_WAKES` wakes moved nothing on the ledger, or when
the initiative has no triage thread left. Every wake and stop is a row in
`initiative_drive_wakes`.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from enum import StrEnum

from loregarden.core.background import InlineSwitch, runs_inline
from loregarden.core.timestamps import as_utc
from loregarden.models.domain import (
    AutopilotAction,
    AutopilotEvent,
    BaxterChatMessage,
    BaxterChatSession,
    ChatSurface,
    DriveCondition,
    DriveLedgerCounts,
    DriveTrigger,
    DriveWakeOutcome,
    InitiativeDriveWake,
    InitiativePlan,
    NodeStatus,
    ShipViolation,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.initiative_schemas import DoneLedgerView
from loregarden.services.baxter_chat_run_service import (
    CANCELLED_TURN_MESSAGE,
    mint_unprompted_turn,
    schedule_baxter_chat_turn,
)
from loregarden.services.baxter_chat_service import latest_pending_turn, touch_chat_session
from loregarden.services.chat_publish import unpushed_thread_work
from loregarden.services.chat_wait import outstanding_for
from loregarden.services.done_ticket_ship import carrying_candidates, failing_ships
from loregarden.services.drive_side_worktrees import unpushed_side_work
from loregarden.services.drive_thread_work import abandoned_wait, unlanded_thread_work
from loregarden.services.git.git_automation_config import base_branch, resolve_git_automation
from loregarden.services.initiative_done_ledger import done_ledger
from loregarden.services.initiative_drive_wakes import (
    ledger_counts,
    settle_drive_wake,
    triage_thread,
)
from loregarden.services.initiative_graph import PlanContext, build_plan
from loregarden.services.initiative_service import load_initiative
from loregarden.services.publish_ref import publish_ref_for
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: Least time between two wakes of one initiative's thread.
DRIVE_WAKE_MIN_INTERVAL_SECONDS = 600
#: How long a done item's work may sit off main before it wakes the thread.
DRIVE_LANDING_STALL_SECONDS = 3600
#: Wakes in a row that move nothing on the ledger before Drive stops itself.
DRIVE_NO_PROGRESS_WAKES = 3

#: Wakes that ran a turn, as opposed to a stop row.
_TURN_OUTCOMES = (
    DriveWakeOutcome.RUNNING,
    DriveWakeOutcome.PROGRESS,
    DriveWakeOutcome.NO_PROGRESS,
    DriveWakeOutcome.FAILED,
)


#: Stall conditions a stop message names before "and N more".
_STOP_NAMED = 8


class DriveTick(StrEnum):
    """What one tick did for one initiative."""

    OFF = "off"
    QUIET = "quiet"
    HELD = "held"
    WOKE = "woke"
    STOPPED = "stopped"


def _latest_event(
    session: Session, initiative_id: str, action: AutopilotAction | None = None
) -> AutopilotEvent | None:
    query = select(AutopilotEvent).where(
        AutopilotEvent.initiative_id == initiative_id,
        col(AutopilotEvent.ticket_id).is_(None),
    )
    if action is not None:
        query = query.where(AutopilotEvent.action == action)
    return session.exec(query.order_by(col(AutopilotEvent.created_at).desc()).limit(1)).first()


def _off_main_conditions(
    ctx: PlanContext, ledger: DoneLedgerView, now: datetime
) -> list[DriveCondition]:
    stall = timedelta(seconds=DRIVE_LANDING_STALL_SECONDS)
    found: list[DriveCondition] = []
    gaps = (
        ("landed, not on main", ledger.landed_not_on_base),
        ("done, no landing recorded", ledger.done_not_landed),
    )
    for where, items in gaps:
        for item in items:
            node = ctx.graph.nodes.get(item.id)
            resolved = node.ticket.resolved_at if node else None
            if resolved is None or now - as_utc(resolved) < stall:
                continue
            hours = int((now - as_utc(resolved)).total_seconds() // 3600)
            found.append(
                DriveCondition(
                    key=f"{DriveTrigger.LANDING_STALLED}:{item.id}",
                    trigger=DriveTrigger.LANDING_STALLED,
                    label=f"{item.external_id} is {where}, {hours}h after it was done",
                )
            )
    return found


#: Failing checks a red-CI condition names before "and N more".
_CHECKS_NAMED = 5


def _ci_failing_conditions(session: Session, ledger: DoneLedgerView) -> list[DriveCondition]:
    """One condition per done item's carrying PR whose required checks fail on its head.

    Keyed on the head commit, so each push that is still red wakes the thread once,
    with the checks it failed. Before this the thread learned a push was red only
    if it had registered a wait on CI itself; on PR #1393 (2026-12-15) the run
    went red with 17 new failures while the thread's waits sat capped.
    """
    done_ids = {item.id for item in (*ledger.landed_not_on_base, *ledger.done_not_landed)}
    by_pr: dict[str, list[ShipViolation]] = {}
    for violation in failing_ships(session, done_ids):
        by_pr.setdefault(violation.pr_url or violation.carrying_branch, []).append(violation)
    found: list[DriveCondition] = []
    for pr_key, violations in sorted(by_pr.items()):
        first = violations[0]
        checks = first.check_names[:_CHECKS_NAMED]
        more = len(first.check_names) - len(checks)
        named = ", ".join(checks) + (f" and {more} more" if more > 0 else "")
        items = "1 done item" if len(violations) == 1 else f"{len(violations)} done items"
        found.append(
            DriveCondition(
                key=f"{DriveTrigger.CI_FAILING}:{pr_key}:{first.head_sha or named}",
                trigger=DriveTrigger.CI_FAILING,
                label=(
                    f"PR #{first.pr_number} (`{first.carrying_branch}`, carrying {items}) "
                    f"fails CI on its head{f' {first.head_sha[:9]}' if first.head_sha else ''}: "
                    f"{named or 'a required check'}"
                ),
            )
        )
    return found


def _side_work_condition(
    session: Session, ctx: PlanContext, ledger: DoneLedgerView
) -> DriveCondition | None:
    """Unpushed commits in a checkout outside the thread's run, on a branch a done item ships in.

    See `drive_side_worktrees`: the thread fixed a tree's PR in a worktree it
    added itself, committed, and never pushed.
    """
    by_workspace: dict[str, set[str]] = {}
    for item in (*ledger.landed_not_on_base, *ledger.done_not_landed):
        node = ctx.graph.nodes.get(item.id)
        if node is None:
            continue
        branches = by_workspace.setdefault(node.ticket.workspace_id, set())
        for branch in carrying_candidates(session, node.ticket):
            branches.update((branch, publish_ref_for(branch)))
    for workspace_id, branches in sorted(by_workspace.items()):
        workspace = session.get(Workspace, workspace_id)
        if workspace is None or not resolve_git_automation(workspace).push:
            continue
        side = unpushed_side_work(
            resolve_workspace_root(workspace), base_branch(workspace), branches
        )
        if side is None:
            continue
        commits = "1 commit" if side.commits == 1 else f"{side.commits} commits"
        return DriveCondition(
            key=f"{DriveTrigger.THREAD_UNPUSHED}:{side.path}:{side.head}",
            trigger=DriveTrigger.THREAD_UNPUSHED,
            label=(
                f"{commits} in `{side.path}` on top of `{side.onto}` were never pushed "
                f"(HEAD {side.head[:9]})"
            ),
        )
    return None


#: How much of a failed turn's reply a condition label quotes.
_FAILED_REPLY_QUOTE = 160


def _failed_turn_condition(session: Session, thread: BaxterChatSession) -> DriveCondition | None:
    """The thread's latest turn, when it failed and the operator did not stop it.

    Each failed reply is its own condition, so a wake whose turn fails too wakes
    again (after the minimum interval), and `DRIVE_NO_PROGRESS_WAKES` bounds the
    retries. Without it a thread whose turn died on a restart, and then on its
    checkout being removed, sat quiet for hours with Drive on (2026-12-12).
    """
    last = session.exec(
        select(BaxterChatMessage)
        .where(
            BaxterChatMessage.session_id == thread.id,
            BaxterChatMessage.role == "assistant",
            BaxterChatMessage.status != "pending",
        )
        .order_by(col(BaxterChatMessage.created_at).desc())
        .limit(1)
    ).first()
    if last is None or last.content == CANCELLED_TURN_MESSAGE:
        return None
    # A chat reply's status, which has no enum; not DriveWakeOutcome's "failed".
    if last.status != "failed":  # py-org: allow-string
        return None
    reason = next((line for line in last.content.splitlines() if line.strip()), "no reason given")
    return DriveCondition(
        key=f"{DriveTrigger.TURN_FAILED}:{last.id}",
        trigger=DriveTrigger.TURN_FAILED,
        label=f"This thread's last turn failed: {reason[:_FAILED_REPLY_QUOTE]}",
    )


#: How much of a waited command a condition label quotes.
_WAIT_COMMAND_QUOTE = 80


def _unlanded_condition(
    session: Session, thread: BaxterChatSession, now: datetime
) -> DriveCondition | None:
    """The thread's pushed work, when its content is not in base and nothing is landing it."""
    stall = timedelta(seconds=DRIVE_LANDING_STALL_SECONDS)
    unlanded = unlanded_thread_work(session, thread, now, stall)
    if unlanded is None:
        return None
    return DriveCondition(
        key=f"{DriveTrigger.THREAD_UNLANDED}:{unlanded.branch}:{unlanded.tip}",
        trigger=DriveTrigger.THREAD_UNLANDED,
        label=(
            f"This thread's work on `{unlanded.branch}` is pushed but not on main, "
            "and nothing is landing it"
        ),
    )


def _abandoned_wait_condition(session: Session, thread: BaxterChatSession) -> DriveCondition | None:
    """Background work the thread waited on that ended, with no turn since."""
    wait = abandoned_wait(session, thread)
    if wait is None:
        return None
    return DriveCondition(
        key=f"{DriveTrigger.WAIT_ABANDONED}:{wait.id}",
        trigger=DriveTrigger.WAIT_ABANDONED,
        label=(
            f"Background work `{wait.command[:_WAIT_COMMAND_QUOTE]}` ended "
            f"({wait.status}) and no turn picked it up"
        ),
    )


def drive_conditions(
    session: Session,
    plan: InitiativePlan,
    ctx: PlanContext,
    ledger: DoneLedgerView,
    now: datetime,
    thread: BaxterChatSession,
) -> list[DriveCondition]:
    """Every stall condition present now, headline trigger first."""
    found: list[DriveCondition] = []
    if not plan.autopilot and plan.paused_reason:
        paused = _latest_event(session, plan.initiative_id, AutopilotAction.PAUSED)
        found.append(
            DriveCondition(
                key=f"{DriveTrigger.AUTOPILOT_PAUSED}:{paused.id if paused else plan.paused_reason}",
                trigger=DriveTrigger.AUTOPILOT_PAUSED,
                label=f"The autopilot's breaker paused it: {plan.paused_reason}",
            )
        )
    for item in ledger.open_by_status.get(NodeStatus.BLOCKED, []):
        found.append(
            DriveCondition(
                key=f"{DriveTrigger.MEMBER_BLOCKED}:{item.id}",
                trigger=DriveTrigger.MEMBER_BLOCKED,
                label=f"{item.external_id} is blocked ({item.title})",
            )
        )
    found.extend(_off_main_conditions(ctx, ledger, now))
    found.extend(_ci_failing_conditions(session, ledger))
    ready = ledger.open_by_status.get(NodeStatus.READY, [])
    latest = _latest_event(session, plan.initiative_id)
    if plan.autopilot and ready and latest is not None and latest.action == AutopilotAction.IDLE:
        found.append(
            DriveCondition(
                key=f"{DriveTrigger.AUTOPILOT_IDLE}:{latest.id}",
                trigger=DriveTrigger.AUTOPILOT_IDLE,
                label=f"The autopilot is idle with {len(ready)} ready: {latest.detail}",
            )
        )
    unpushed = unpushed_thread_work(session, thread)
    if unpushed is not None:
        commits = "1 commit" if unpushed.commits == 1 else f"{unpushed.commits} commits"
        found.append(
            DriveCondition(
                key=f"{DriveTrigger.THREAD_UNPUSHED}:{unpushed.branch}:{unpushed.commits}",
                trigger=DriveTrigger.THREAD_UNPUSHED,
                label=f"This thread's {commits} on `{unpushed.branch}` were never pushed",
            )
        )
    if unpushed is None:
        side = _side_work_condition(session, ctx, ledger)
        if side is not None:
            found.append(side)
    unlanded = None if unpushed is not None else _unlanded_condition(session, thread, now)
    for condition in (
        _failed_turn_condition(session, thread),
        unlanded,
        _abandoned_wait_condition(session, thread),
    ):
        if condition is not None:
            found.append(condition)
    return found


def settle_orphaned_wakes(session: Session, initiative_id: str) -> None:
    """Settle a running wake whose reply is no longer pending.

    `initiative_drive_wakes.settle_wake_for_reply` settles a wake with its
    turn; when that fails (logged there), the wake would hold Drive forever.
    """
    running = session.exec(
        select(InitiativeDriveWake).where(
            InitiativeDriveWake.initiative_id == initiative_id,
            InitiativeDriveWake.outcome == DriveWakeOutcome.RUNNING,
        )
    ).all()
    for wake in running:
        reply = (
            session.get(BaxterChatMessage, wake.assistant_message_id)
            if wake.assistant_message_id
            else None
        )
        if reply is not None and reply.status == "pending":
            continue
        logger.warning("Drive wake %s outlived its turn; settling it now", wake.id)
        settle_drive_wake(session, wake, failed=reply is None or reply.status != "complete")


def _hold_reason(
    session: Session, initiative_id: str, thread: BaxterChatSession, now: datetime
) -> str:
    """Why the thread may not be woken this tick, or "" when it may."""
    if latest_pending_turn(session, thread.id) is not None:
        return "a turn is running on the thread"
    if outstanding_for(session, ChatSurface.HOME, thread.id) is not None:
        return "the thread is waiting on background work it started"
    # A stop row is not a wake: turning Drive back on right after one may wake at once.
    last = session.exec(
        select(InitiativeDriveWake)
        .where(
            InitiativeDriveWake.initiative_id == initiative_id,
            col(InitiativeDriveWake.outcome).in_(_TURN_OUTCOMES),
        )
        .order_by(col(InitiativeDriveWake.created_at).desc())
        .limit(1)
    ).first()
    if last is None:
        return ""
    if last.outcome is DriveWakeOutcome.RUNNING:
        return "the last wake's turn is still running"
    if now - as_utc(last.created_at) < timedelta(seconds=DRIVE_WAKE_MIN_INTERVAL_SECONDS):
        return "the last wake was too recent"
    return ""


def _recent_turn_wakes(session: Session, plan: InitiativePlan) -> list[InitiativeDriveWake]:
    query = select(InitiativeDriveWake).where(
        InitiativeDriveWake.initiative_id == plan.initiative_id,
        col(InitiativeDriveWake.outcome).in_(_TURN_OUTCOMES),
    )
    if plan.drive_since is not None:
        query = query.where(InitiativeDriveWake.created_at >= plan.drive_since)
    return list(
        session.exec(
            query.order_by(col(InitiativeDriveWake.created_at).desc()).limit(
                DRIVE_NO_PROGRESS_WAKES
            )
        ).all()
    )


def stalled_without_progress(
    session: Session, plan: InitiativePlan, now_counts: DriveLedgerCounts
) -> bool:
    """The last `DRIVE_NO_PROGRESS_WAKES` wakes since Drive went on moved nothing.

    Judged against the oldest of them: the ledger now is no better than when
    the first of those wakes started. A wake's own turn often starts work that
    lands later, so each wake is judged by where the ledger stands at the next.
    """
    recent = _recent_turn_wakes(session, plan)
    if len(recent) < DRIVE_NO_PROGRESS_WAKES:
        return False
    oldest = recent[-1]
    try:
        before = DriveLedgerCounts.model_validate_json(oldest.ledger_before_json)
    except ValueError:
        logger.warning("Drive wake %s has no readable starting ledger", oldest.id)
        return False
    return not now_counts.improved_on(before)


def _post(session: Session, thread: BaxterChatSession, content: str) -> None:
    session.add(
        BaxterChatMessage(session_id=thread.id, role="system", content=content, status="complete")
    )


def _stop(
    session: Session,
    plan: InitiativePlan,
    thread: BaxterChatSession | None,
    outcome: DriveWakeOutcome,
    reason: str,
    message: str,
    counts: DriveLedgerCounts,
) -> DriveTick:
    """Turn Drive off, say why on the thread, and record it."""
    plan.drive = False
    plan.drive_stopped_reason = reason
    plan.updated_at = utcnow()
    session.add(plan)
    session.add(
        InitiativeDriveWake(
            initiative_id=plan.initiative_id,
            chat_session_id=thread.id if thread else None,
            outcome=outcome,
            ledger_before_json=counts.model_dump_json(),
            ledger_after_json=counts.model_dump_json(),
            note=message,
            settled_at=utcnow(),
        )
    )
    if thread is not None:
        _post(session, thread, message)
    session.commit()
    if thread is not None:
        touch_chat_session(session, thread)
    logger.warning("Drive stopped for %s: %s", plan.initiative_id, reason)
    return DriveTick.STOPPED


def _no_progress_message(
    title: str, counts: DriveLedgerCounts, pending: list[DriveCondition]
) -> str:
    lines = [
        f"I stopped waking for {title}: the last {DRIVE_NO_PROGRESS_WAKES} times I woke on this "
        "thread, nothing moved on the done ledger.",
        f"The ledger: {counts.settled} of {counts.total} settled on main; {counts.off_main} done "
        f"but not on main; {counts.stuck} blocked or waiting on you.",
    ]
    if pending:
        lines.append("Still stalled on:")
        lines.extend(f"- {c.label}" for c in pending[:_STOP_NAMED])
        if len(pending) > _STOP_NAMED:
            lines.append(f"- and {len(pending) - _STOP_NAMED} more")
    lines.append(
        "What I need from you: read the last few activity rows above for what was tried, clear "
        "what only you can (a decision, a credential, a scope call), then turn “Wake Baxter when "
        "work stalls” back on above."
    )
    return "\n".join(lines)


def _start_wake(
    session: Session,
    plan: InitiativePlan,
    thread: BaxterChatSession,
    fresh: list[DriveCondition],
    counts: DriveLedgerCounts,
) -> InitiativeDriveWake:
    run, assistant = mint_unprompted_turn(session, thread, auto_approve=False, worktree_id=None)
    # The wake references both rows; nothing relates the models, so order the inserts here.
    session.flush()
    wake = InitiativeDriveWake(
        initiative_id=plan.initiative_id,
        chat_session_id=thread.id,
        assistant_message_id=assistant.id,
        run_id=run.id,
        trigger=fresh[0].trigger,
        conditions_json=json.dumps([c.model_dump(mode="json") for c in fresh]),
        ledger_before_json=counts.model_dump_json(),
    )
    session.add(wake)
    session.commit()
    session.refresh(wake)
    touch_chat_session(session, thread)
    if not runs_inline(InlineSwitch.RUNS):
        schedule_baxter_chat_turn(assistant.id)
    return wake


def _record_failed_start(
    session: Session,
    plan: InitiativePlan,
    thread: BaxterChatSession,
    fresh: list[DriveCondition],
    counts: DriveLedgerCounts,
    exc: Exception,
) -> None:
    """A wake that could not start still counts toward the no-progress stop, and says so."""
    note = f"Baxter could not wake on this thread: {exc}"
    session.add(
        InitiativeDriveWake(
            initiative_id=plan.initiative_id,
            chat_session_id=thread.id,
            trigger=fresh[0].trigger,
            conditions_json=json.dumps([c.model_dump(mode="json") for c in fresh]),
            outcome=DriveWakeOutcome.FAILED,
            ledger_before_json=counts.model_dump_json(),
            ledger_after_json=counts.model_dump_json(),
            note=note,
            settled_at=utcnow(),
        )
    )
    _post(session, thread, note)
    session.commit()


def _remember(session: Session, plan: InitiativePlan, keys: set[str]) -> None:
    plan.drive_seen_json = json.dumps(sorted(keys))
    session.add(plan)
    session.commit()


def run_drive(session: Session, initiative_id: str, *, now: datetime | None = None) -> DriveTick:
    """One drive tick for one initiative: wake its thread, hold, or stop."""
    plan = session.get(InitiativePlan, initiative_id)
    if plan is None or not plan.drive:
        return DriveTick.OFF
    now = now or utcnow()
    initiative = load_initiative(session, initiative_id)
    settle_orphaned_wakes(session, initiative_id)
    ctx = build_plan(session, initiative, now=now)
    ledger = done_ledger(session, ctx)
    counts = ledger_counts(ledger)
    thread = triage_thread(session, initiative_id)
    if thread is None:
        return _stop(
            session,
            plan,
            None,
            DriveWakeOutcome.STOPPED_NO_THREAD,
            "no triage thread to wake",
            f"Baxter stopped waking for {initiative.title}: no chat is focused on it, so there is "
            "no thread to wake. Send a message on its Baxter tab, then turn waking back on there.",
            counts,
        )
    if ledger.finished:
        return _stop(
            session,
            plan,
            thread,
            DriveWakeOutcome.STOPPED_FINISHED,
            "finished",
            f"{initiative.title} is finished: all {counts.total} work items are settled on "
            "main. I have stopped waking for it, and nothing is needed from you.",
            counts,
        )
    present = drive_conditions(session, plan, ctx, ledger, now, thread)
    keys = {c.key for c in present}
    seen = set(json.loads(plan.drive_seen_json or "[]"))
    fresh = [c for c in present if c.key not in seen]
    if not fresh:
        _remember(session, plan, seen & keys)
        return DriveTick.QUIET
    hold = _hold_reason(session, initiative_id, thread, now)
    if hold:
        # Forget what cleared; keep the new ones pending so a later tick wakes for them.
        _remember(session, plan, seen & keys)
        logger.info("Drive held for %s: %s", initiative.external_id, hold)
        return DriveTick.HELD
    if stalled_without_progress(session, plan, counts):
        return _stop(
            session,
            plan,
            thread,
            DriveWakeOutcome.STOPPED_NO_PROGRESS,
            f"the last {DRIVE_NO_PROGRESS_WAKES} wakes moved nothing on the ledger",
            _no_progress_message(initiative.title, counts, present),
            counts,
        )
    try:
        _start_wake(session, plan, thread, fresh, counts)
    except Exception as exc:
        session.rollback()
        logger.exception("Drive could not wake the thread for %s", initiative.external_id)
        _record_failed_start(session, plan, thread, fresh, counts, exc)
    _remember(session, plan, keys)
    return DriveTick.WOKE


def drive_ids(session: Session) -> list[str]:
    return list(
        session.exec(
            select(InitiativePlan.initiative_id).where(col(InitiativePlan.drive).is_(True))
        ).all()
    )


def set_drive(session: Session, initiative_id: str, *, enabled: bool) -> InitiativePlan:
    """The operator's switch. On clears the last stop and forgets what was seen,
    so a stall already present wakes the thread at the next tick."""
    initiative = load_initiative(session, initiative_id)
    plan = session.get(InitiativePlan, initiative.id)
    if plan is None:
        plan = InitiativePlan(initiative_id=initiative.id)
    if enabled and not plan.drive:
        plan.drive_since = utcnow()
        plan.drive_stopped_reason = ""
        plan.drive_seen_json = "[]"
    plan.drive = enabled
    plan.updated_at = utcnow()
    session.add(plan)
    session.commit()
    session.refresh(plan)
    return plan
