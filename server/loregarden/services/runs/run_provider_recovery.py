"""Settling a run that never got to attempt the work: the provider or the machine failed it.

A provider refusal moves the stage along the workspace's fallback chain, or
parks or blocks it on a usage limit; an infrastructure death re-arms the stage
for a transient retry, parks it until the network is back, or blocks it once
the retries are spent. None of these judges the agent's work, which is
`run_report_settlement`'s.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from loregarden.config import settings
from loregarden.models.domain import (
    AgentRun,
    BlockKind,
    ProviderUnavailableCause,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
)
from loregarden.services.cli_settings import (
    adapter_for_command,
    adapter_label,
    get_ticket_orchestration_runtime,
)
from loregarden.services.exit_action_ledger import (
    stored_run_adapter,
)
from loregarden.services.network_wait import (
    is_network_unreachable,
    network_wait_message,
    network_waits_enabled,
    provider_reachable,
    record_network_wait,
)
from loregarden.services.orchestration_profile import resolve_orchestration_profile
from loregarden.services.provider_errors import model_unavailable
from loregarden.services.provider_fallback import (
    Refusal,
    classify_refusal,
    exhausted_message,
    plan_switch,
)
from loregarden.services.stages.stage_report import (
    StageReport,
)
from loregarden.services.stages.stage_transient_retry import (
    clear_transient_retries,
    count_transient_retries,
    record_transient_retry,
    retry_exhausted_message,
    retrying_message,
    transient_failure_reason,
)
from loregarden.services.tickets.ticket_state_service import choose
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.usage_limit_wait import record_usage_limit_wait, resume_note
from loregarden.services.usage_limits import (
    UsageLimit,
    run_usage_limit,
    usage_limit_blocking_issue,
)
from loregarden.services.workflow_state import set_stage_status

if TYPE_CHECKING:
    from loregarden.services.orchestration import OrchestrationService
from loregarden.services.runs.run_stage_block import run_blocking_issue, settle_run_block

logger = logging.getLogger(__name__)


def settled_by_provider_fallback(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    instance,
    stages,
    *,
    status: RunStatus,
    stdout: str,
    stderr: str,
    refusal: Refusal | None = None,
    block_when_exhausted: bool = True,  # False: an exhausted chain leaves the caller's block
) -> bool:
    """Move the stage to the next provider in the workspace's chain; True if it settled the run.

    False hands the run back to the branches that existed before the chain: no
    chain, a forced provider, or a failure that is not the provider's. When the
    chain is exhausted the run is settled here, parked until the earliest reset
    any provider named or blocked naming each provider and why, because only
    this module knows which providers it tried.

    Re-arming clears `blocking_issues` with the PENDING, for the reason
    `rearmed_for_transient_retry` gives: stale blocking prose re-blocks the
    ticket on the next reconcile and the switch would run nothing.
    """
    adapter = stored_run_adapter(run) or adapter_for_command(run.command)
    if refusal is None:
        refusal = classify_refusal(
            run, adapter=adapter, status=status, stdout=stdout, stderr=stderr, report=None
        )
    if refusal is None:
        return False
    workspace = workspace_for_ticket(orch.session, ticket)
    if workspace is None:
        return False
    plan = plan_switch(
        orch.session,
        workspace=workspace,
        ticket_id=ticket.id,
        ticket_adapter=get_ticket_orchestration_runtime(ticket).cli_adapter,
        run=run,
        from_adapter=adapter,
        refusal=refusal,
    )
    if plan is None:
        return False
    if plan.next_adapter:
        # A new provider starts with a fresh transient budget: the retries spent
        # were spent against the provider it is leaving.
        clear_transient_retries(orch.session, ticket.id, run.stage_key)
        ticket.blocking_issues = ""
        set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.PENDING)
        logger.warning(
            "Stage %r on ticket %s moves from %s to %s (%s)",
            run.stage_key,
            ticket.external_id,
            plan.from_adapter,
            plan.next_adapter,
            refusal.cause.value,
        )
        return True
    if not block_when_exhausted:
        return False
    message = exhausted_message(plan, run.stage_key)
    ticket.blocking_issues = run_blocking_issue(orch.session, ticket, run, message)
    set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.BLOCKED)
    choose(orch.session, ticket, TicketState.BLOCKED, actor="orchestrator", emit=False)
    no_repair_reason = ""
    if plan.earliest_reset is not None:
        record_usage_limit_wait(
            orch.session, ticket.id, run.stage_key, run_id=run.id, reset_at=plan.earliest_reset
        )
        no_repair_reason = (
            f"Every provider for '{run.stage_key}' is unavailable; the stage resumes "
            "automatically at the earliest reset, so no repair turn and no person is needed."
        )
    settle_run_block(
        orch,
        ticket,
        run,
        instance,
        stages,
        message=message,
        declared=BlockKind.HARNESS,
        repairable=False,
        no_repair_reason=no_repair_reason,
    )
    return True


def _block_for_usage_limit(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    instance,
    stages,
    status: RunStatus,
    limit: UsageLimit,
) -> None:
    """Block on the provider's limit rather than on a symptom of it.

    Same stage disposition as the failure branches this displaces — only the
    operator-facing reason changes, from a raw provider dump (or the thoroughly
    misleading "emitted no stage report") to the actual cause. The ticket itself
    is halted only on the clean-exit path, matching the fail-closed branch a
    quota-killed exit-0 run used to land in.
    """
    ticket.blocking_issues = run_blocking_issue(
        orch.session, ticket, run, usage_limit_blocking_issue(limit, resumes=True)
    )
    set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.BLOCKED)
    if status == RunStatus.SUCCEEDED:
        choose(orch.session, ticket, TicketState.BLOCKED, actor="orchestrator", emit=False)
    # Harness, but not one a repair turn can clear — the fix is the quota
    # window passing. With the reset time known, the stage is parked and the
    # reconcile pass resumes it then; without one, a person decides when.
    no_repair_reason = ""
    if limit.reset_at is not None:
        record_usage_limit_wait(
            orch.session, ticket.id, run.stage_key, run_id=run.id, reset_at=limit.reset_at
        )
        no_repair_reason = resume_note(run.stage_key, limit)
    settle_run_block(
        orch,
        ticket,
        run,
        instance,
        stages,
        message=ticket.blocking_issues,
        declared=BlockKind.HARNESS,
        repairable=False,
        no_repair_reason=no_repair_reason,
    )


def rearmed_for_transient_retry(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    instance,
    stages,
    status: RunStatus,
    stderr: str,
    *,
    stdout: str,
) -> bool:
    """Settle a run that never got to attempt the work; True if it did settle it.

    Returns False when the failure is not an infrastructure death, so the
    caller's chain carries on to the branches that judge the work — including a
    clean exit with no stage report, which keeps its fail-closed block. When it
    does own the failure, both outcomes are terminal here: the stage is re-armed
    to PENDING for the driver still holding it, or — with the retries spent —
    blocked with a reason that names the environment rather than the agent.

    The stage is re-armed by clearing `blocking_issues` as well as setting
    PENDING: `reconcile_workflow_state` reads that text to decide a ticket is
    blocked, so a stage left PENDING with stale blocking prose is reported as
    BLOCKED by the very next reconcile and the retry never happens.
    """
    reason = transient_failure_reason(
        status, stdout=stdout, stderr=stderr, usage_status=run.usage_status
    )
    if not reason:
        return False

    workspace = workspace_for_ticket(orch.session, ticket)
    if workspace is None:
        # No workspace, no profile, no budget to read. Fall through to the
        # ordinary failure branches rather than retrying against a guess.
        logger.warning(
            "Ticket %s has no workspace; not retrying the transient failure on stage %r",
            ticket.id,
            run.stage_key,
        )
        return False
    config = resolve_orchestration_profile(workspace).retry_budget
    if config.max_transient_retries <= 0:
        # Turned off for this workspace. Hand the failure back to the branches
        # that existed before this feature, so a disabled retry reads as the old
        # behaviour — the provider's own stderr in front of a human — and not as
        # "exhausted 0 retries", which would bury the actual error under prose
        # about a budget nobody was spending.
        return False
    detail = stderr[:2000] or stdout[-500:] or "Agent run failed"
    if _parked_for_network(orch, ticket, run, instance, stages, stdout=stdout, detail=detail):
        return True
    spent = count_transient_retries(orch.session, ticket.id, run.stage_key)

    if spent >= config.max_transient_retries:
        if settled_by_provider_fallback(
            orch,
            ticket,
            run,
            instance,
            stages,
            status=status,
            stdout=stdout,
            stderr=stderr,
            refusal=Refusal(ProviderUnavailableCause.TRANSIENT_BUDGET_EXHAUSTED, None, detail),
        ):
            return True
        message = retry_exhausted_message(run.stage_key, spent, detail)
        ticket.blocking_issues = run_blocking_issue(orch.session, ticket, run, message)
        set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.BLOCKED)
        choose(orch.session, ticket, TicketState.BLOCKED, actor="orchestrator", emit=False)
        logger.warning(
            "Stage %r on ticket %s exhausted %d transient retries (%s)",
            run.stage_key,
            ticket.external_id,
            spent,
            reason,
        )
        # The environment had its retries; now one agent turn looks at it (750).
        settle_run_block(
            orch, ticket, run, instance, stages, message=message, declared=BlockKind.HARNESS
        )
        return True

    # The marker is both the charge and the record: see `record_transient_retry`
    # for why the note does not go to `blocking_issues` or an error artifact.
    record_transient_retry(
        orch.session,
        ticket.id,
        run.stage_key,
        run_id=run.id,
        reason=reason,
        message=retrying_message(run.stage_key, spent + 1, config, detail),
    )
    ticket.blocking_issues = ""
    set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.PENDING)
    logger.warning(
        "Stage %r on ticket %s re-armed for transient retry %d of %d (%s)",
        run.stage_key,
        ticket.external_id,
        spent + 1,
        config.max_transient_retries,
        reason,
    )
    return True


def _parked_for_network(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    instance,
    stages,
    *,
    stdout: str,
    detail: str,
) -> bool:
    """Park the stage when the provider is unreachable from this machine too.

    No retry is spent and no repair turn is offered — neither can reach the
    provider either. The reconcile pass resumes it (`network_wait_resume`).
    """
    if not network_waits_enabled() or not is_network_unreachable(stdout, detail):
        return False
    if provider_reachable():
        return False
    message = network_wait_message(run.stage_key, detail)
    ticket.blocking_issues = run_blocking_issue(orch.session, ticket, run, message)
    set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.BLOCKED)
    choose(orch.session, ticket, TicketState.BLOCKED, actor="orchestrator", emit=False)
    record_network_wait(orch.session, ticket.id, run.stage_key, run_id=run.id)
    logger.warning(
        "Stage %r on ticket %s parked until %s is reachable",
        run.stage_key,
        ticket.external_id,
        settings.network_probe_host,
    )
    settle_run_block(
        orch,
        ticket,
        run,
        instance,
        stages,
        message=message,
        declared=BlockKind.HARNESS,
        repairable=False,
    )
    return True


def settled_by_provider_refusal(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    report: StageReport | None,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    *,
    status: RunStatus,
    stdout: str,
    stderr: str,
) -> bool:
    """Settle a run its provider refused: onto the next provider, or parked/blocked.

    Only when the agent produced no outcome of its own: a run that emitted a
    stage report reached a verdict, and that verdict outranks anything the
    provider printed on the way out. The fallback chain is consulted first (a
    quota, a missing CLI, a failed sign-in, with another provider to move to);
    a usage limit with nowhere to go parks or blocks as it always has.
    """
    if report is not None:
        return False
    if settled_by_provider_fallback(
        orch, ticket, run, instance, stages, status=status, stdout=stdout, stderr=stderr
    ):
        return True
    limit = run_usage_limit(status, stdout, stderr)
    if limit is not None:
        _block_for_usage_limit(orch, ticket, run, instance, stages, status, limit)
        return True
    refused_model = model_unavailable(stdout, stderr) if status == RunStatus.FAILED else ""
    if not refused_model:
        return False
    _block_for_refused_model(orch, ticket, run, instance, stages, refused_model)
    return True


def _block_for_refused_model(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    instance,
    stages,
    refused_model: str,
) -> None:
    """Block once, for a person, on a model the account's plan does not include.

    No repair turn: the turn would ask the same provider for the same model.
    """
    adapter = stored_run_adapter(run) or adapter_for_command(run.command)
    message = (
        f"{adapter_label(adapter) if adapter else 'The provider'} refused stage "
        f"'{run.stage_key}': {refused_model}. Re-running cannot change that. Pick a model "
        "the plan includes, or add another provider to the workspace's fallback chain; "
        "then clear the provider in Settings → Agent runtime and resume the stage."
    )
    ticket.blocking_issues = run_blocking_issue(orch.session, ticket, run, message)
    set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.BLOCKED)
    choose(orch.session, ticket, TicketState.BLOCKED, actor="orchestrator", emit=False)
    settle_run_block(
        orch,
        ticket,
        run,
        instance,
        stages,
        message=message,
        declared=BlockKind.HUMAN_ACTION,
        repairable=False,
        no_repair_reason=(
            "The provider refused the model itself; an agent turn would ask for it again."
        ),
    )
