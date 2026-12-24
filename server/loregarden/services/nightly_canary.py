"""Each night, a seeded throwaway ticket runs every active workspace's whole workflow.

blob-sprite-studio-226 found blobert's missing instance declaration at its sixth
stage. A canary run that night would have found it the night the declaration
moved onto a branch, at the cost of one throwaway ticket instead of five real
stages. This module starts and settles those canaries; it holds no clock of its
own. The reconciliation pass (`reconciliation.PERIODIC_STEPS`) calls
`settle_canaries` and then `start_due_canaries` on its timer. A night starts at
`settings.nightly_canary_utc_hour` UTC and stays due until the next one starts,
once per workspace (the row's unique night).

**A night the server slept through.** The timer only runs while the server
does, and a machine asleep at the hour used to skip that night without a trace:
nothing was written, and the doctor kept reporting the last pass as current. So
a night is caught up late, whenever the server is back before the next one
starts, and a night that passes with the server down throughout is written as a
`CanaryStatus.MISSED` row when the next canary starts, which the doctor reports.

**What a canary is.** A parentless milestone and one feature under it, created
through `TicketService.create_ticket` with the canary row written in the same
transaction (`on_insert`), so the landing, merge-queue and publish writers can
refuse it from the moment it exists (`canary_guard`). The feature is queued
through the lanes with ``auto_approve``, the same path initiative autopilot
uses, so it runs exactly what a real ticket runs:

- **Under a capacity reservation.** Nothing here bypasses the ledger: the lane's
  orchestration holds its standing host lease (`orchestration_capacity`) and
  each agent run its own (`run_capacity`), waiting in the machine's line like
  any other work.
- **In a throwaway worktree.** The ticket's own checkout, which a passing canary
  removes with its branches (`canary_purge`). A workspace whose profile runs
  tickets in its shared checkout (``git.worktree: false``) is refused at setup
  rather than given a canary that would commit into it.
- **Never landing.** `landing.land_before_done` finishes a canary without
  landing it, and every other writer on that path refuses it.

**Before any ticket.** The workspace readiness preflight (`workspace_readiness`)
runs first; a gap there is the canary's failure, found at zero tokens. So is
a marker file git ignores (`canary_marker`): its change could never reach the
branch, and found at `verify` it read as work not produced.

**Settling.** A canary that reaches done passed: its cost is recorded, the
workspace's failure card closes, and its tickets are purged. So did one parked
at a gate that only a person may answer (`waits_on_a_persons_judgment`): a
real ticket stops there by design, not by defect, and waiting for nobody would
only fail it at the timeout. The stage is recorded on the row, since the
stages after it went unexercised. One that blocks,
parks for a person or closes short of done failed at that stage, and one still
running at `nightly_canary_timeout_hours` failed by timeout. A failure is
recorded on the row and reported as a doctor finding and an inbox card
(`canary_findings`), with a bounded diagnosis of its tickets written onto the
row first (`canary_diagnosis`); then its tickets, checkouts, branches and
pending cards are purged, at once, so nothing waits on a person. A failure from
before that rule, still holding tickets, is diagnosed and purged by the next
settle pass.

**Transient stops.** A canary stopped by infrastructure rather than the
pipeline (a provider's usage limit or error, the network, a server reload) is
restarted once under the same night, and recorded as `CanaryStatus.TRANSIENT`
with no card if it stops that way again (`canary_transient`).

**Cost.** A night whose pipeline inputs equal those of the workspace's last
pass, within `nightly_canary_max_skip_days` of it, is written SKIPPED after
the preflight instead of run (`canary_skip`). A canary that runs does so on the
cheap model and effort its ticket pins (`canary_runtime`).

**Off switches.** `canary_settings.canaries_enabled` for every workspace (the
operator's switch in Settings, else `settings.nightly_canary_enabled`), the
profile's ``canary.enabled`` for one. Never in a sandbox server: it runs on a
copy of the database, but a queued run works in the real repositories.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from pathlib import Path

from loregarden.config import settings
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    CanaryFailurePoint,
    CanaryStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
    WorkspaceCanaryRun,
    comparable_utc,
    utcnow,
)
from loregarden.services.autopilot_sign_off import signer_for_gate
from loregarden.services.canary_diagnosis import capture_diagnosis
from loregarden.services.canary_findings import close_failure_card, file_failure_card
from loregarden.services.canary_marker import CANARY_FILE, MARKER_FIX, marker_ignored
from loregarden.services.canary_prompt_losses import prompt_losses_note
from loregarden.services.canary_purge import canary_tickets, purge_canary
from loregarden.services.canary_runtime import canary_runtime_json
from loregarden.services.canary_settings import canaries_enabled
from loregarden.services.canary_skip import skip_if_unchanged
from loregarden.services.canary_superseded import close_superseded_cards
from loregarden.services.canary_transient import (
    MAX_TRANSIENT_RETRIES,
    TransientStop,
    transient_stop,
)
from loregarden.services.exit_action_ledger import gate_is_operator_judgment_only
from loregarden.services.orchestration_profile import (
    OrchestrationProfile,
    ProfileUnreadableError,
    resolve_orchestration_profile,
)
from loregarden.services.queue_lanes import QueueLaneService, least_busy_lane
from loregarden.services.runs.run_token_usage import totals_for
from loregarden.services.tickets.ticket_service import TicketService
from loregarden.services.workspace_paths import resolve_workspace_root
from loregarden.services.workspace_readiness import workspace_gaps
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: `Ticket.last_updated_by` on the tickets a canary creates.
CANARY_CREATED_BY = "nightly-canary"
#: Ticket states a canary cannot reach done from without a person.
_STOPPED = frozenset({TicketState.BLOCKED, TicketState.PARKED, TicketState.WONT_DO})

#: Outcomes whose tickets go once the outcome is recorded.
_PURGED_WHEN_SETTLED = (CanaryStatus.PASSED, CanaryStatus.FAILED, CanaryStatus.TRANSIENT)

#: Queues a canary's feature. Raises ValueError when it cannot be queued.
Dispatch = Callable[[Session, Ticket], None]


def queue_canary(session: Session, ticket: Ticket) -> None:
    """Queue ``ticket``'s whole workflow on the least busy lane, unattended."""
    lanes = QueueLaneService(session)
    lanes.add_to_lane(
        ticket_id=ticket.id,
        slot_number=least_busy_lane(lanes),
        auto_approve=True,
        lane_chosen=False,
    )


# ---- when ------------------------------------------------------------------


def night_start(night: date) -> datetime:
    """When ``night`` starts: `nightly_canary_utc_hour` UTC on its date (naive UTC)."""
    return datetime.combine(night, time(hour=settings.nightly_canary_utc_hour))


def due_night(now: datetime) -> str:
    """The latest night that has started by ``now``, as `YYYY-MM-DD`.

    It stays due until the next night starts, so a canary the server was not
    up to start at the hour starts late instead of not at all.
    """
    now = comparable_utc(now)
    night = now.date()
    if comparable_utc(night_start(night)) > now:
        night -= timedelta(days=1)
    return night.isoformat()


def active_workspaces(session: Session) -> list[Workspace]:
    """Workspaces a canary runs for: not archived, and pointed at a repository."""
    return [
        workspace
        for workspace in session.exec(
            select(Workspace).where(col(Workspace.archived_at).is_(None)).order_by(Workspace.slug)
        ).all()
        if workspace.repo_path
    ]


# ---- start -----------------------------------------------------------------


def start_due_canaries(
    session: Session, now: datetime | None = None, *, dispatch: Dispatch = queue_canary
) -> list[WorkspaceCanaryRun]:
    """Start tonight's canary in every active workspace that has none yet.

    Returns the rows started this call, failed ones included: a canary refused
    by the preflight is a canary that ran and found something.
    """
    if settings.sandbox or not canaries_enabled(session):
        return []
    night = due_night(now or utcnow())
    started = []
    for workspace in active_workspaces(session):
        run = start_canary(session, workspace, night, dispatch=dispatch)
        if run is not None:
            started.append(run)
    return started


def _has_canary(session: Session, workspace: Workspace, night: str) -> bool:
    return (
        session.exec(
            select(WorkspaceCanaryRun.id).where(
                WorkspaceCanaryRun.workspace_id == workspace.id,
                (WorkspaceCanaryRun.night == night)
                | (WorkspaceCanaryRun.status == CanaryStatus.RUNNING),
            )
        ).first()
        is not None
    )


def record_missed_nights(session: Session, workspace: Workspace, night: str) -> list[str]:
    """Write a MISSED row for every night between the workspace's last one and ``night``.

    Nothing before the workspace's first canary is missed: a workspace with no
    row yet has no nights owed. Returns the nights written.
    """
    last = session.exec(
        select(WorkspaceCanaryRun.night)
        .where(WorkspaceCanaryRun.workspace_id == workspace.id)
        .order_by(col(WorkspaceCanaryRun.night).desc())
    ).first()
    if last is None:
        return []
    missed = []
    day = date.fromisoformat(last) + timedelta(days=1)
    until = date.fromisoformat(night)
    while day < until:
        missed.append(day)
        day += timedelta(days=1)
    if not missed:
        return []
    hour = settings.nightly_canary_utc_hour
    for day in missed:
        start = night_start(day)
        session.add(
            WorkspaceCanaryRun(
                workspace_id=workspace.id,
                night=day.isoformat(),
                status=CanaryStatus.MISSED,
                cause=(
                    f"No canary started for {day.isoformat()}: the server was not running at "
                    f"any point from {hour:02d}:00 UTC that day until the next night's start "
                    f"(or the canary was off for {workspace.slug} then)."
                ),
                started_at=start,
                finished_at=start,
            )
        )
    try:
        session.commit()
    except (
        IntegrityError
    ):  # silent-ok: a concurrent pass wrote these nights first; they are recorded
        session.rollback()
        return []
    nights = [day.isoformat() for day in missed]
    logger.warning(
        "Nightly canary for %s missed %d night(s): %s",
        workspace.slug,
        len(nights),
        ", ".join(nights),
    )
    return nights


def _claim_night(session: Session, workspace: Workspace, night: str) -> WorkspaceCanaryRun | None:
    """The night's row, written first so a second caller cannot start a second canary."""
    if _has_canary(session, workspace, night):
        return None
    run = WorkspaceCanaryRun(workspace_id=workspace.id, night=night)
    session.add(run)
    try:
        session.commit()
    except IntegrityError:  # silent-ok: another pass claimed this night first; it runs the canary
        session.rollback()
        return None
    return run


def start_canary(
    session: Session, workspace: Workspace, night: str, *, dispatch: Dispatch = queue_canary
) -> WorkspaceCanaryRun | None:
    """Start ``workspace``'s canary for ``night``, or None when it needs none.

    None means off for this workspace, or one already ran tonight or is still
    running; every other outcome is a row, RUNNING, FAILED or SKIPPED.
    """
    try:
        profile = resolve_orchestration_profile(workspace)
    except ProfileUnreadableError as exc:
        record_missed_nights(session, workspace, night)
        run = _claim_night(session, workspace, night)
        if run is not None:
            fail(session, run, CanaryFailurePoint.SETUP, f"its orchestration profile: {exc}")
        return run
    if not profile.canary.enabled:
        return None
    record_missed_nights(session, workspace, night)
    run = _claim_night(session, workspace, night)
    if run is None:
        return None

    refusal = _preflight_refusal(workspace, profile)
    if refusal is not None:
        fail(session, run, *refusal)
        return run
    if skip_if_unchanged(session, workspace, profile, run):
        return run

    try:
        feature = _create_tickets(session, workspace, run)
    except ValueError as exc:
        session.rollback()
        fail(session, run, CanaryFailurePoint.SETUP, f"its ticket could not be created: {exc}")
        return run
    try:
        dispatch(session, feature)
    except ValueError as exc:
        session.rollback()
        fail(session, run, CanaryFailurePoint.DISPATCH, str(exc))
        return run
    logger.info("Nightly canary %s started for %s (%s)", feature.external_id, workspace.slug, night)
    return run


def _preflight_refusal(
    workspace: Workspace, profile: OrchestrationProfile
) -> tuple[CanaryFailurePoint, str] | None:
    """Where and why the canary stops before any ticket, or None when it may go on."""
    root = resolve_workspace_root(workspace)
    gaps = workspace_gaps(workspace, root)
    if gaps:
        return CanaryFailurePoint.READINESS, " ".join(gap.line() for gap in gaps)
    unseen = _marker_unseen(root)
    if unseen:
        return CanaryFailurePoint.SETUP, unseen
    if not profile.git.worktree:
        return (
            CanaryFailurePoint.SETUP,
            f"profile {profile.slug} runs tickets in the shared checkout (git.worktree: false), "
            "so there is no throwaway worktree to run a canary in.",
        )
    return None


def _marker_unseen(root: Path) -> str:
    """Why the canary's change could not reach its branch, or "" when it could.

    Asked before any ticket: an ignored marker otherwise costs the whole
    workflow up to `verify` and then reads as work not produced.
    """
    try:
        cause = marker_ignored(root)
    except ValueError as exc:
        return f"whether git ignores `{CANARY_FILE}` could not be asked: {exc}"
    return f"{cause} Fix: {MARKER_FIX}" if cause else ""


def _create_tickets(session: Session, workspace: Workspace, run: WorkspaceCanaryRun) -> Ticket:
    """The canary's milestone and feature, each marked by ``run`` as it is inserted."""
    tickets = TicketService(session)

    def mark_root(ticket: Ticket) -> None:
        run.canary_root_ticket_id = ticket.id
        session.add(run)

    def mark_feature(ticket: Ticket) -> None:
        run.canary_ticket_id = ticket.id
        run.canary_ticket_external_id = ticket.external_id
        session.add(run)
        # The canary's own model pin; no real ticket carries it (`canary_runtime`).
        ticket.orchestration_runtime_json = canary_runtime_json()
        session.add(ticket)

    root = tickets.create_ticket(
        workspace_slug=workspace.slug,
        title=f"Nightly canary {run.night}",
        work_item_type=WorkItemType.MILESTONE,
        description=(
            "Holds tonight's canary feature. Removed when the canary passes; see "
            "the inbox card if it failed."
        ),
        created_by=CANARY_CREATED_BY,
        on_insert=mark_root,
    )
    return tickets.create_ticket(
        workspace_slug=workspace.slug,
        title=f"Canary: confirm the pipeline runs end to end ({run.night})",
        work_item_type=WorkItemType.FEATURE,
        parent_ticket_id=root.id,
        description=(
            "This is the nightly canary: a throwaway ticket loregarden runs through this "
            "workspace's whole workflow to find what would stop a real ticket, before one "
            "does. It never lands, publishes or opens a pull request, and it is deleted "
            "when it passes. Make the smallest real change that meets the criterion, in "
            "this ticket's own worktree. It has no user-facing surface."
        ),
        acceptance_criteria=[
            f"`{CANARY_FILE}` on this ticket's branch contains the line `canary {run.night}`."
        ],
        created_by=CANARY_CREATED_BY,
        on_insert=mark_feature,
    )


# ---- settle ----------------------------------------------------------------


def _record_cost(session: Session, run: WorkspaceCanaryRun, now: datetime) -> None:
    ids = [ticket.id for ticket in canary_tickets(session, run)]
    runs = (
        list(session.exec(select(AgentRun).where(col(AgentRun.ticket_id).in_(ids))).all())
        if ids
        else []
    )
    totals = totals_for(runs, key=run.id)
    run.runs = totals.runs
    run.measured_runs = totals.measured_runs
    run.total_tokens = totals.total_tokens
    run.finished_at = now
    run.wall_seconds = (comparable_utc(now) - comparable_utc(run.started_at)).total_seconds()


def fail(
    session: Session,
    run: WorkspaceCanaryRun,
    point: CanaryFailurePoint,
    cause: str,
    *,
    stage: str = "",
    now: datetime | None = None,
) -> None:
    """Record where ``run`` stopped and why, with its cost and diagnosis, report it, and purge it."""
    now = now or utcnow()
    _record_cost(session, run, now)
    run.status = CanaryStatus.FAILED
    run.failed_at = point
    run.failed_stage = stage
    run.cause = cause
    run.diagnosis = capture_diagnosis(session, run)
    session.add(run)
    session.commit()
    workspace = session.get(Workspace, run.workspace_id)
    if workspace is not None:
        file_failure_card(session, run, workspace)
    purge(session, run, now)


def _record_transient(
    session: Session, run: WorkspaceCanaryRun, stop: TransientStop, stage: str, now: datetime
) -> None:
    """Record a canary infrastructure stopped, with no card, and purge it."""
    _record_cost(session, run, now)
    run.status = CanaryStatus.TRANSIENT
    run.failed_at = CanaryFailurePoint.STAGE
    run.failed_stage = stage
    run.cause = stop.cause
    run.diagnosis = capture_diagnosis(session, run)
    session.add(run)
    session.commit()
    logger.warning(
        "Nightly canary %s (%s) stopped on infrastructure at %s, not the pipeline: %s",
        run.id,
        run.night,
        stage,
        stop.cause,
    )
    purge(session, run, now)


def _retry_transient(
    session: Session,
    run: WorkspaceCanaryRun,
    stop: TransientStop,
    stage: str,
    now: datetime,
    dispatch: Dispatch,
) -> None:
    """Restart a transient stop once under the same night, else record it as transient."""
    workspace = session.get(Workspace, run.workspace_id)
    if not stop.retry or run.transient_retries >= MAX_TRANSIENT_RETRIES or workspace is None:
        _record_transient(session, run, stop, stage, now)
        return
    run_id = run.id
    if not purge(session, run, now):
        # Its tickets would not go, so fresh ones would sit beside them; the
        # purge error is on the row and the next pass retries the purge.
        run = session.get(WorkspaceCanaryRun, run_id) or run
        _record_transient(session, run, stop, stage, now)
        return
    run = session.get(WorkspaceCanaryRun, run_id) or run
    run.transient_retries += 1
    run.purged_at = None
    run.canary_root_ticket_id = run.canary_ticket_id = run.canary_ticket_external_id = ""
    run.cause = f"Restarted once after `{stage}` stopped on infrastructure: {stop.cause}."
    session.add(run)
    session.commit()
    logger.warning("Nightly canary %s restarted: %s", run_id, run.cause)
    try:
        feature = _create_tickets(session, workspace, run)
    except ValueError as exc:
        session.rollback()
        fail(session, run, CanaryFailurePoint.SETUP, f"its retry could not be created: {exc}")
        return
    try:
        dispatch(session, feature)
    except ValueError as exc:
        session.rollback()
        fail(session, run, CanaryFailurePoint.DISPATCH, f"its retry: {exc}")


def _pass(session: Session, run: WorkspaceCanaryRun, now: datetime, *, note: str = "") -> None:
    _record_cost(session, run, now)
    run.status = CanaryStatus.PASSED
    # Read before the purge below deletes the artifacts it is read from.
    losses = prompt_losses_note(session, canary_tickets(session, run))
    if losses:
        logger.warning("Nightly canary %s passed with prompt losses: %s", run.id, losses)
    run.cause = " ".join(part for part in (note, losses) if part)
    session.add(run)
    session.commit()
    workspace = session.get(Workspace, run.workspace_id)
    if workspace is not None:
        close_failure_card(session, workspace)
    close_superseded_cards(session, run)
    purge(session, run, now)


def purge(session: Session, run: WorkspaceCanaryRun, now: datetime) -> bool:
    """Remove a finished canary's tickets; record why not when it cannot. True when gone."""
    run_id = run.id
    try:
        outcome = purge_canary(session, run)
        detail = outcome.detail
    except (SQLAlchemyError, ValueError, OSError) as exc:
        logger.exception("Purging nightly canary %s failed", run_id)
        session.rollback()
        detail = f"{type(exc).__name__}: {exc}"
    run = session.get(WorkspaceCanaryRun, run_id) or run
    if detail:
        logger.warning("Nightly canary %s is not purged yet: %s", run_id, detail)
        run.purge_error = detail
    else:
        run.purged_at = now
        run.purge_error = ""
    session.add(run)
    session.commit()
    return not detail


def purge_diagnosed(session: Session, run: WorkspaceCanaryRun, now: datetime) -> bool:
    """`purge`, writing a stopped canary's diagnosis first if it has none. True when gone.

    A failure recorded before failures were purged has tickets and no diagnosis;
    this is how the settle pass, and the manual purge tool, repair one.
    """
    if run.status is not CanaryStatus.PASSED and not run.diagnosis:
        run.diagnosis = capture_diagnosis(session, run)
        session.add(run)
        session.commit()
    return purge(session, run, now)


def waits_on_a_persons_judgment(session: Session, ticket: Ticket) -> bool:
    """Whether ``ticket`` is parked at a gate only a person may answer.

    The gate asks operator judgment and nothing else, and `signer_for_gate`,
    the one rule for who signs, leaves it to a person. A gate automation will
    sign is not this: the canary waits for the signature. A grant or a recheck
    is not either: it asks for something a passing canary should never need.
    """
    if ticket.workflow_stage_status is not StageStatus.AWAITING:
        return False
    gate = session.exec(
        select(Approval).where(
            Approval.ticket_id == ticket.id,
            Approval.kind == ApprovalKind.WORKFLOW_GATE,
            Approval.status == ApprovalStatus.PENDING,
            Approval.stage_key == ticket.workflow_stage_key,
        )
    ).first()
    return (
        gate is not None
        and gate_is_operator_judgment_only(gate)
        and signer_for_gate(session, ticket, None, gate) is None
    )


def _settle_running(
    session: Session, run: WorkspaceCanaryRun, now: datetime, dispatch: Dispatch = queue_canary
) -> None:
    ticket = session.get(Ticket, run.canary_ticket_id) if run.canary_ticket_id else None
    if ticket is None:
        fail(
            session,
            run,
            CanaryFailurePoint.SETUP,
            f"its ticket {run.canary_ticket_external_id or '(never created)'} no longer exists.",
            now=now,
        )
        return
    if ticket.state is TicketState.DONE:
        _pass(session, run, now)
        return
    stage = ticket.workflow_stage_key
    if waits_on_a_persons_judgment(session, ticket):
        _pass(
            session,
            run,
            now,
            note=f"Reached `{stage}`, whose gate waits on a person's judgment; "
            "the stages after it were not exercised.",
        )
        return
    if ticket.state in _STOPPED or ticket.workflow_stage_status is StageStatus.BLOCKED:
        stop = transient_stop(session, run)
        if stop is not None:
            _retry_transient(session, run, stop, stage, now, dispatch)
            return
        fail(
            session,
            run,
            CanaryFailurePoint.STAGE,
            ticket.blocking_issues
            or f"the ticket is {ticket.state.value} with no reason recorded.",
            stage=stage,
            now=now,
        )
        return
    limit = timedelta(hours=settings.nightly_canary_timeout_hours)
    if comparable_utc(now) - comparable_utc(run.started_at) >= limit:
        fail(
            session,
            run,
            CanaryFailurePoint.TIMEOUT,
            f"still {ticket.workflow_stage_status.value} at `{stage}` after "
            f"{settings.nightly_canary_timeout_hours:g} hours.",
            stage=stage,
            now=now,
        )


def settle_canaries(
    session: Session, now: datetime | None = None, *, dispatch: Dispatch = queue_canary
) -> int:
    """Settle every running canary, and retry every unfinished purge. Returns rows settled."""
    now = now or utcnow()
    running = list(
        session.exec(
            select(WorkspaceCanaryRun).where(WorkspaceCanaryRun.status == CanaryStatus.RUNNING)
        ).all()
    )
    settled = {run.id for run in running}
    for run in running:
        _settle_running(session, run, now, dispatch)
    # A purge that failed, or never ran because the process died after the
    # outcome was recorded, or a failure from before failures were purged. The
    # ones settled just now already had their attempt.
    unpurged = session.exec(
        select(WorkspaceCanaryRun).where(
            col(WorkspaceCanaryRun.status).in_(_PURGED_WHEN_SETTLED),
            col(WorkspaceCanaryRun.purged_at).is_(None),
            col(WorkspaceCanaryRun.id).not_in(settled),
        )
    ).all()
    for run in unpurged:
        purge_diagnosed(session, run, now)
    return sum(1 for run in running if run.status is not CanaryStatus.RUNNING)
