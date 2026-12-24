"""What a person sees of the nightly canary: a doctor finding and one inbox card per workspace.

A failed canary is reported twice, on purpose. The doctor finding
(`check_nightly_canary`) is the standing answer to "can this workspace run a
ticket tonight?", read by `loregarden_doctor` and the Doctor page. The card is
the one thing that reaches the inbox, so somebody is told without having to
ask. Both name where it stopped and why, in the words of whatever stopped it.

The card is keyed by its title, one per workspace: a canary that fails again
refreshes it rather than stacking a second, and the next one to pass closes it
(`close_failure_card`), so it never outlives the problem it reports.
"""

from __future__ import annotations

import logging
from pathlib import Path

from loregarden.core.event_bus import event_bus
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    CanaryFailurePoint,
    CanaryStatus,
    DoctorCheck,
    DoctorFinding,
    DoctorStatus,
    EventType,
    Workspace,
    WorkspaceCanaryRun,
)
from loregarden.services import approval_state
from loregarden.services.canary_marker import MARKER_FIX, marker_ignored
from loregarden.services.canary_purge import unpurged_note
from loregarden.services.canary_transient import check_transient_canary
from loregarden.services.orchestration_profile import resolve_orchestration_profile
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: `Approval.tool_name` on a canary card, so the inbox and a query can tell it apart.
CANARY_CARD_TOOL = "nightly_canary"
#: `Approval.resolved_by` for a card a passing canary closed.
RESOLVED_BY_CANARY = "automation"
CARD_TITLE_PREFIX = "Nightly canary failed: "

_POINT_WORDS = {
    CanaryFailurePoint.READINESS: "the workspace readiness preflight, before any ticket was made",
    CanaryFailurePoint.SETUP: "setup, before its ticket was queued",
    CanaryFailurePoint.DISPATCH: "dispatch: its ticket could not be queued",
}


def card_title(workspace: Workspace) -> str:
    return f"{CARD_TITLE_PREFIX}{workspace.slug}"


def where_it_stopped(run: WorkspaceCanaryRun) -> str:
    """The stage, or the step before any stage, the canary stopped at."""
    if run.failed_at is CanaryFailurePoint.STAGE:
        return f"stage `{run.failed_stage}`"
    if run.failed_at is CanaryFailurePoint.TIMEOUT:
        return f"stage `{run.failed_stage}` (timed out)"
    return _POINT_WORDS.get(run.failed_at, run.failed_at.value or "an unrecorded point")


def describe_cost(run: WorkspaceCanaryRun) -> str:
    """Runs, tokens and wall time, saying so when a figure was never measured."""
    tokens = (
        f"{run.total_tokens:,} tokens over {run.measured_runs} measured run(s)"
        if run.total_tokens is not None
        else "tokens unmeasured"
    )
    wall = (
        f"{run.wall_seconds / 60:.0f} min" if run.wall_seconds is not None else "wall time unknown"
    )
    return f"{run.runs} run(s), {tokens}, {wall}"


def _impact(run: WorkspaceCanaryRun, workspace: Workspace) -> str:
    if not run.canary_ticket_external_id:
        ticket = "No ticket was made."
    elif run.diagnosis:
        ticket = (
            f"Its ticket {run.canary_ticket_external_id} is removed now that this is recorded, "
            f"with its checkout, branches and pending cards. What it showed:\n\n{run.diagnosis}"
        )
    else:
        ticket = (
            f"Its ticket {run.canary_ticket_external_id} is removed now that this is recorded, "
            "with its checkout, branches and pending cards; it had no runs to quote."
        )
    return (
        f"The nightly canary for {workspace.slug} ({run.night}) stopped at "
        f"{where_it_stopped(run)}:\n\n{run.cause}\n\n"
        f"A real ticket in {workspace.slug} would stop at the same place. {ticket}\n\n"
        f"Cost: {describe_cost(run)}.\n\n"
        "This card closes itself when a later canary passes. To stop the canary for this "
        "workspace, set `canary: {enabled: false}` in its orchestration profile."
    )


def _pending_cards(session: Session, workspace: Workspace) -> list[Approval]:
    return list(
        session.exec(
            select(Approval).where(
                Approval.workspace_id == workspace.id,
                col(Approval.ticket_id).is_(None),
                Approval.kind == ApprovalKind.HUMAN_ACTION,
                Approval.status == ApprovalStatus.PENDING,
                Approval.title == card_title(workspace),
            )
        ).all()
    )


def file_failure_card(session: Session, run: WorkspaceCanaryRun, workspace: Workspace) -> Approval:
    """File the workspace's card for ``run``, or refresh the one already pending."""
    impact = _impact(run, workspace)
    logger.warning(
        "Nightly canary for %s (%s) failed at %s: %s",
        workspace.slug,
        run.night,
        where_it_stopped(run),
        run.cause,
    )
    pending = _pending_cards(session, workspace)
    if pending:
        card = pending[0]
        card.impact = impact
        session.add(card)
        session.commit()
        return card
    card = Approval(
        ticket_id=None,
        workspace_id=workspace.id,
        kind=ApprovalKind.HUMAN_ACTION,
        title=card_title(workspace),
        level="high",
        impact=impact,
        tool_name=CANARY_CARD_TOOL,
        status=ApprovalStatus.PENDING,
    )
    session.add(card)
    session.commit()
    session.refresh(card)
    event_bus.publish(
        session,
        EventType.APPROVAL_REQUESTED,
        workspace_id=workspace.id,
        payload={"approval_id": card.id, "source": CANARY_CARD_TOOL, "canary_run_id": run.id},
    )
    return card


def close_failure_card(session: Session, workspace: Workspace) -> int:
    """Close the workspace's pending card, if any, because a canary passed."""
    cards = _pending_cards(session, workspace)
    for card in cards:
        approval_state.transition(
            card, ApprovalStatus.APPROVED, caller="canary_findings.close_failure_card"
        )
        card.resolved_by = RESOLVED_BY_CANARY
        session.add(card)
    if not cards:
        return 0
    session.commit()
    for card in cards:
        event_bus.publish(
            session,
            EventType.APPROVAL_RESOLVED,
            workspace_id=workspace.id,
            payload={"approval_id": card.id, "source": CANARY_CARD_TOOL},
        )
    return len(cards)


def latest_finished(session: Session, workspace_id: str) -> WorkspaceCanaryRun | None:
    return session.exec(
        select(WorkspaceCanaryRun)
        .where(
            WorkspaceCanaryRun.workspace_id == workspace_id,
            WorkspaceCanaryRun.status != CanaryStatus.RUNNING,
        )
        # By night, not start time: a missed night is stamped with its night's
        # start, and a late canary starts hours after its night does.
        .order_by(col(WorkspaceCanaryRun.night).desc())
    ).first()


def _marker_finding(workspace: Workspace, repo_root: Path) -> DoctorFinding | None:
    """WARN when tonight's canary would stop at setup on an ignored marker, else None."""
    try:
        cause = marker_ignored(repo_root)
    except ValueError as exc:
        cause, fix = f"whether git ignores the canary's marker could not be asked: {exc}", ""
    else:
        fix = MARKER_FIX
    if cause is None:
        return None
    return DoctorFinding(
        check=DoctorCheck.NIGHTLY_CANARY,
        status=DoctorStatus.WARN,
        finding=f"The next canary for {workspace.slug} will stop at setup: {cause}",
        remediation=fix or "Check that git runs in the workspace's repository.",
    )


def check_nightly_canary(session: Session, workspace: Workspace, repo_root: Path) -> DoctorFinding:
    """The doctor's half: the last finished canary, named by where it stopped and what it cost.

    FAIL when it failed (the same stage and cause the card carries), WARN when
    infrastructure stopped it (`canary_transient`: one finding naming every
    workspace the same cause stopped), when its night was missed (no canary started, so the last pass is not current),
    when git ignores the marker the next one asks for (`canary_marker`), or
    when it passed but its tickets could not be purged, PASS otherwise (a
    skipped night included: it rests on a recent pass with the same inputs).
    """
    profile = resolve_orchestration_profile(workspace)
    if not profile.canary.enabled:
        return DoctorFinding(
            check=DoctorCheck.NIGHTLY_CANARY,
            finding=f"The nightly canary is off for {workspace.slug} (profile `canary.enabled: false`).",
        )
    run = latest_finished(session, workspace.id)
    if run is None:
        return _marker_finding(workspace, repo_root) or DoctorFinding(
            check=DoctorCheck.NIGHTLY_CANARY,
            finding=f"No nightly canary has finished for {workspace.slug} yet.",
        )
    if run.status is CanaryStatus.MISSED:
        return DoctorFinding(
            check=DoctorCheck.NIGHTLY_CANARY,
            status=DoctorStatus.WARN,
            finding=f"The {run.night} canary for {workspace.slug} never started. {run.cause}",
            remediation=(
                "Keep the server running, and the machine awake, for part of each day: a night "
                "the server is back for starts late. This clears when the next canary finishes."
            ),
        )
    if run.status is CanaryStatus.TRANSIENT:
        return check_transient_canary(session, run, workspace)
    if run.status is CanaryStatus.FAILED:
        return DoctorFinding(
            check=DoctorCheck.NIGHTLY_CANARY,
            status=DoctorStatus.FAIL,
            finding=(
                f"The {run.night} canary for {workspace.slug} stopped at {where_it_stopped(run)}: "
                f"{run.cause} (cost: {describe_cost(run)}){unpurged_note(run)}"
            ),
            remediation=(
                "Fix what stopped it before a real ticket meets it; the inbox card "
                f"'{card_title(workspace)}' has the detail and closes when a canary passes."
            ),
        )
    marker = _marker_finding(workspace, repo_root)
    if marker is not None:
        return marker
    if run.status is CanaryStatus.SKIPPED:
        return DoctorFinding(
            check=DoctorCheck.NIGHTLY_CANARY,
            finding=f"The {run.night} canary for {workspace.slug} was skipped. {run.cause}",
        )
    if run.purge_error:
        return DoctorFinding(
            check=DoctorCheck.NIGHTLY_CANARY,
            status=DoctorStatus.WARN,
            finding=(
                f"The {run.night} canary for {workspace.slug} passed, but its tickets are not "
                f"removed yet: {run.purge_error}"
            ),
            remediation="The reconciliation pass retries the removal; this clears when it lands.",
        )
    return DoctorFinding(
        check=DoctorCheck.NIGHTLY_CANARY,
        finding=f"The {run.night} canary for {workspace.slug} passed ({describe_cost(run)}).",
    )
