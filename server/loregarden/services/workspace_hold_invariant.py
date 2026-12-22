"""Invariant: a ticket held by the workspace readiness check is held for a gap that still exists.

`readiness_gate` blocks a ticket, unspawned, on what its workspace is missing,
and only a person resumes it. When the gap closes (a file is committed, or the
check stops owing it), nothing re-asks, so the ticket waits on a card whose fix
is already in. lg-work-model-2925, lg-reference-sources-358 and
lg-reference-sources-1912 were held on 2026-12-06 for a review.yaml the visual
lane never used (lg-intervention-guards-3027); this reports any such hold.

A second invariant here reports the loop the hold exists to stop: a ticket's
stage dispatched again into a repo path that is not there (29 runs on
tin-slice-card-6, -7 and -51, lg-workflow-integrity-3261).

Kept apart from `readiness_gate` (the writer), which reaches the orchestrator
through `orchestration_callbacks`; the invariant machinery imports this module.
"""

from __future__ import annotations

from datetime import date

from loregarden.models.domain import AgentRun, InvariantReentry, RunStatus, Ticket, TicketState
from loregarden.models.domain.block_kinds import BlockKind
from loregarden.models.domain.status_groups import SETTLED_TICKET_STATES
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.readiness_gate import workspace_hold_lead
from loregarden.services.runs.run_failure import WORKSPACE_MISSING_PREFIX
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.workflow_service import resolve_ticket_stages, workflow_instance_for
from loregarden.services.workflow_state import parse_stage_map
from loregarden.services.workspace_paths import resolve_workspace_root
from loregarden.services.workspace_readiness import ticket_gaps
from sqlmodel import Session, col, select


def stale_workspace_holds(session: Session) -> list[Violation]:
    """Blocked tickets whose workspace readiness hold no longer finds a gap.

    `entered_at` is the ticket's `updated_at`: the gap closes outside the
    database (a commit to the workspace's repository), so no row dates it.
    """
    held = session.exec(
        select(Ticket)
        .where(Ticket.state == TicketState.BLOCKED)
        .where(Ticket.block_kind == BlockKind.HUMAN_ACTION)
        .where(col(Ticket.blocking_issues).startswith("Workspace "))
    ).all()
    found: list[Violation] = []
    for ticket in held:
        workspace = workspace_for_ticket(session, ticket)
        if workspace is None or not ticket.blocking_issues.startswith(
            workspace_hold_lead(workspace.slug)
        ):
            continue
        # The held stage is BLOCKED, which the dispatcher's next-stage choice
        # skips; the gaps are asked over the same map the hold read.
        instance = workflow_instance_for(session, ticket.id)
        _, stages = resolve_ticket_stages(session, ticket)
        if instance is None or not stages:
            continue
        gaps = ticket_gaps(
            session,
            workspace,
            resolve_workspace_root(workspace),
            ticket,
            stages,
            parse_stage_map(instance, stages),
        )
        if gaps:
            continue
        found.append(
            Violation(
                subject_id=ticket.id,
                ticket_id=ticket.id,
                entered_at=ticket.updated_at,
                detail=(
                    f"{ticket.external_id} is held at '{ticket.workflow_stage_key}' for what "
                    f"{workspace.slug} was missing, and the readiness check now finds nothing"
                ),
            )
        )
    return found


WORKSPACE_HOLDS_NAME_A_LIVE_GAP = Invariant(
    name="workspace_holds_name_a_live_gap",
    ticket="lg-intervention-guards-3027",
    statement=(
        "a ticket blocked by the workspace readiness check is blocked for a gap the "
        "check still finds"
    ),
    detect=stale_workspace_holds,
    # Resuming starts agent work, which a reconcile pass must not spend on its own.
    repair=None,
    unrepaired_action=(
        "Resume the ticket: requeue its stage (loregarden_requeue_ticket) and start "
        "orchestration. The report clears once it is no longer held."
    ),
    reentry=InvariantReentry.EXPECTED,
    expected_because=(
        "the gap usually closes by a person committing the missing file, outside the "
        "database, and the hold waits for them to resume the ticket"
    ),
    since=date(2026, 12, 7),
)


def _missing_repo_runs(session: Session, ticket: Ticket) -> list[AgentRun]:
    """The ticket's current stage's runs, newest first, while the newest failed on the repo."""
    runs = list(
        session.exec(
            select(AgentRun)
            .where(AgentRun.ticket_id == ticket.id)
            .where(AgentRun.stage_key == ticket.workflow_stage_key)
            .order_by(col(AgentRun.created_at).desc())
        ).all()
    )
    if not runs or not _failed_on_missing_repo(runs[0]):
        return []
    return [run for run in runs if _failed_on_missing_repo(run)]


def _failed_on_missing_repo(run: AgentRun) -> bool:
    return run.status is RunStatus.FAILED and (run.stderr or "").startswith(
        WORKSPACE_MISSING_PREFIX
    )


def redispatched_into_missing_repos(session: Session) -> list[Violation]:
    """Open tickets whose stage was dispatched again after its repo path was found missing.

    One such run is the race the hold cannot close (the path vanished between
    the hold's check and the spawn); a second on the same stage means a dispatch
    went past the hold. `entered_at` is the second run's start.
    """
    open_tickets = session.exec(
        select(Ticket)
        .where(col(Ticket.state).not_in(list(SETTLED_TICKET_STATES)))
        .where(Ticket.workflow_stage_key != "")
    ).all()
    found: list[Violation] = []
    for ticket in open_tickets:
        runs = _missing_repo_runs(session, ticket)
        if len(runs) < 2:
            continue
        found.append(
            Violation(
                subject_id=ticket.id,
                ticket_id=ticket.id,
                entered_at=runs[-2].created_at,
                detail=(
                    f"{ticket.external_id}'s '{ticket.workflow_stage_key}' was dispatched "
                    f"{len(runs)} times into a missing repo path: "
                    f"{runs[0].stderr.removeprefix(WORKSPACE_MISSING_PREFIX)[:200]}"
                ),
            )
        )
    return found


NO_STAGE_IS_REDISPATCHED_INTO_A_MISSING_REPO = Invariant(
    name="no_stage_is_redispatched_into_a_missing_repo",
    ticket="lg-workflow-integrity-3261",
    statement=(
        "no open ticket's stage is dispatched again after a run found its workspace "
        "repo path missing"
    ),
    detect=redispatched_into_missing_repos,
    # Only a person can point the workspace at its checkout.
    repair=None,
    unrepaired_action=(
        "Fix the workspace's repo path in workspace settings, then requeue the stage "
        "(loregarden_requeue_ticket); the readiness hold refuses it until the path exists."
    ),
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 12),
    prevented_by=(
        "server/tests/test_workspace_readiness.py"
        "::test_a_repo_path_that_vanishes_mid_ticket_holds_the_next_stage_once"
    ),
)
