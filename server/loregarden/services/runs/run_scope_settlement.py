"""Holding an implementer's pass when its run changed files another implementer owns.

Judged when the run ends, by `AgentRun.changed_paths_json`. The check used to sit
in the permission bridge, where a run launched with permissions bypassed (520 of
529 Claude implementer runs from 2026-11-29 to 2026-12-29) never asked it, and
where a write through Bash was not seen at all. The record of changed files
covers both, and every adapter (lg-workflow-integrity-3567).

The work is kept: the stage runs again with the implementer that owns the files,
which is told which ones to check.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import TYPE_CHECKING

from loregarden.models.domain import (
    AgentRun,
    ReworkStopReason,
    StageReportStatus,
    Ticket,
    WorkflowInstance,
    WorkflowStageDef,
)
from loregarden.services.agent_scope import AGENT_PATH_SCOPES, crossed_paths, layout_has_scopes
from loregarden.services.provider_fallback import clear_tried
from loregarden.services.rework_feedback import (
    MAX_REWORK_REROUTES,
    record_reroute_exhausts_budget,
    record_rework_feedback,
    scope_handoff_ledger,
)
from loregarden.services.rework_pause import file_rework_pause
from loregarden.services.runs.run_stage_block import (
    block_run_stage,
    run_blocking_issue,
    settle_run_block,
)
from loregarden.services.runs.run_worktree_commit import commit_succeeded_run_worktree
from loregarden.services.stages.stage_report import StageReport
from loregarden.services.stages.stage_transient_retry import clear_transient_retries
from loregarden.services.studio_routing import stage_offers_agent
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.workflow_routing import apply_stage_route
from loregarden.services.workspace_paths import resolve_workspace_root
from pydantic import TypeAdapter, ValidationError

if TYPE_CHECKING:
    from loregarden.services.orchestration import OrchestrationService

logger = logging.getLogger(__name__)
_CHANGED_PATHS = TypeAdapter(list[str])

_SHOWN_PATHS = 20


def _crossing(
    orch: OrchestrationService, ticket: Ticket, run: AgentRun
) -> tuple[str, list[str]] | None:
    """The agent whose files ``run`` changed, and which files, or None."""
    if run.agent_id not in AGENT_PATH_SCOPES:
        return None
    if run.changed_paths_recorded_at is None:
        logger.warning(
            "Run %s has no record of the files it changed; its path scope was not checked",
            run.run_code,
        )
        return None
    try:
        changed = _CHANGED_PATHS.validate_json(run.changed_paths_json or "[]")
    except ValidationError:
        logger.warning("Run %s has unreadable changed_paths_json; scope not checked", run.run_code)
        return None
    crossed = crossed_paths(run.agent_id, changed)
    if not crossed:
        return None
    workspace = workspace_for_ticket(orch.session, ticket)
    if workspace is None or not layout_has_scopes(resolve_workspace_root(workspace)):
        return None
    return next(iter(crossed.items()))


def _listed(paths: list[str]) -> str:
    lines = [f"- `{path}`" for path in paths[:_SHOWN_PATHS]]
    if len(paths) > _SHOWN_PATHS:
        lines.append(f"- and {len(paths) - _SHOWN_PATHS} more")
    return "\n".join(lines)


def scope_crossing_held(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    report: StageReport | None,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
) -> StageReport | None:
    """Hand a passing stage to the implementer whose files the run changed.

    None means the pass stands. Otherwise returns the report to persist: the
    stage is pending under the owner, or waits for a person when the stage cannot
    run the owner or the ticket has spent its hand-offs.
    """
    if report is None or report.status != StageReportStatus.PASS:
        return None
    stage = next((stage for stage in stages if stage.key == run.stage_key), None)
    crossing = _crossing(orch, ticket, run)
    if stage is None or crossing is None:
        return None
    # The owner's run is judged by what it changes after this point, so this
    # run's files must not still be dirty when it starts. `_advance_clean_exit`
    # makes the same commit, so a failure is left for it to report and block on.
    orch.session.commit()
    if commit_succeeded_run_worktree(orch.session, ticket, run).error:
        return None
    clear_transient_retries(orch.session, ticket.id, run.stage_key)
    clear_tried(orch.session, ticket.id, run.stage_key)

    owner, paths = crossing
    context = (
        f"{run.agent_id} passed this stage but changed files that {owner} owns:\n"
        f"{_listed(paths)}\n\n"
        f"{owner}: check those changes against your own rules, fix what does not hold, and "
        "finish what is left on your side. The rest of the stage is done and committed; "
        f"leave files that {run.agent_id} owns alone."
    )
    held = replace(
        report,
        status=StageReportStatus.NEEDS_REWORK.value,
        reroute_to_stage=run.stage_key,
        reroute_to_agent=owner,
        reroute_context=context,
    )
    refusal = _refusal(orch, ticket, run, stage, owner, context)
    if refusal:
        _pause_for_person(orch, ticket, run, instance, stages, f"{refusal}\n\n{context}")
        return held
    record_rework_feedback(
        orch.session,
        ticket,
        target_stage=run.stage_key,
        from_stage=run.stage_key,
        context=context,
        run_id=run.id,
        handoff_to=owner,
    )
    apply_stage_route(
        ticket,
        instance,
        stages,
        orch._resolve_transitions(ticket),
        from_key=run.stage_key,
        outcome="reject",
        next_stage_key=run.stage_key,
        next_agent=owner,
        blocking_issues=run_blocking_issue(orch.session, ticket, run, context),
    )
    return held


def _refusal(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    stage: WorkflowStageDef,
    owner: str,
    context: str,
) -> str:
    """Why the stage cannot go to ``owner``, or "" when it can. Spends one hand-off."""
    if stage_offers_agent(stage, owner) is None:
        return f"Stage '{stage.key}' cannot run {owner}, so nobody can check its files."
    # Convergence is off: a hand-off repeats its message by construction.
    stop = record_reroute_exhausts_budget(
        orch.session,
        ticket,
        target_stage=scope_handoff_ledger(run.stage_key),
        from_stage=run.stage_key,
        context=context,
        run_id=run.id,
        check_convergence=False,
    )
    if stop is ReworkStopReason.NONE:
        return ""
    return (
        f"The implementers have handed '{stage.key}' to each other {MAX_REWORK_REROUTES} times, "
        "each changing the other's files."
    )


def _pause_for_person(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    message: str,
) -> None:
    """Block the stage on a card: approving accepts the work, rejecting sends it back."""
    block_run_stage(orch, ticket, run, instance, stages, message, halt_ticket=True)
    file_rework_pause(
        orch.session,
        ticket,
        stage_key=run.stage_key,
        target_stage=run.stage_key,
        message=message,
        path_crossing=True,
    )
    settle_run_block(orch, ticket, run, instance, stages, message=message, repairable=False)
