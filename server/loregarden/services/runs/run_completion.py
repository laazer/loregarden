"""Settling a finished agent run: stage advance, artifacts, and failure recovery.

Split out of ``OrchestrationService``, which was at its size cap. The seam is real
rather than cosmetic — this is the whole "a run just ended, now what" path, and it
has one property worth stating in one place: it runs *after* the run's terminal
status is already committed. Everything here is therefore best-effort with respect
to that status, and its failure modes are about not stranding the ticket.

``OrchestrationService.complete_run`` remains the entry point; these take the
service so they can reach the workflow resolution that still lives on it.
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

from loregarden.agents.registry import REPAIR_AGENT_ID, SPEC_AGENT_ID
from loregarden.config import settings
from loregarden.core.event_bus import event_bus
from loregarden.core.workflow_loader import stage_display_name
from loregarden.core.workflow_terminal import is_terminal_stage
from loregarden.models.domain import (
    AgentRun,
    Approval,
    Artifact,
    BlockKind,
    EventType,
    OrchestrationRun,
    ProviderUnavailableCause,
    ReworkStopReason,
    RunStatus,
    StageReportStatus,
    StageStatus,
    StageVerdictChannel,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
)
from loregarden.services.agent_group_runs import judged_stage_def
from loregarden.services.artifact_service import (
    record_blocking_issue,
    refresh_execution_artifacts,
)
from loregarden.services.autopilot_sign_off import (
    record_sign_off,
    signer_for_gate,
)
from loregarden.services.block_repair import conflict_refusal, record_repair_outcome
from loregarden.services.block_settlement import BlockSettlement, settle_block
from loregarden.services.cli_settings import (
    adapter_for_command,
    get_ticket_orchestration_runtime,
)
from loregarden.services.criterion_split import split_instead_of_pausing
from loregarden.services.dependency_hold import (
    holding_prerequisites,
    link_reported_prerequisites,
    record_hold,
)
from loregarden.services.design_plan_gate import (
    orchestrator_may_sign_off,
    record_design_plan_sign_off,
)
from loregarden.services.exit_action_ledger import (
    gate_is_operator_judgment_only,
    outstanding_exit_actions,
    stored_run_adapter,
)
from loregarden.services.exit_actions import attest_assigned_actions
from loregarden.services.finding_bar import admit_run_report
from loregarden.services.gate_approvals import create_workflow_gate_approval
from loregarden.services.integration_merge_budget import INTEGRATION_MERGE_STAGE
from loregarden.services.network_wait import (
    is_network_unreachable,
    network_wait_message,
    network_waits_enabled,
    provider_reachable,
    record_network_wait,
)
from loregarden.services.operation_criteria import (
    OPERATION_DECISION_OPTIONS,
    operation_criteria_message,
    pending_operation_criteria,
)
from loregarden.services.operator_questions import apply_queued_overrides
from loregarden.services.orchestration_profile import resolve_orchestration_profile
from loregarden.services.orchestration_resume import resume_orchestration
from loregarden.services.provider_fallback import (
    Refusal,
    classify_refusal,
    clear_tried,
    exhausted_message,
    harness_refusal,
    plan_switch,
)
from loregarden.services.read_evidence import record_read_evidence
from loregarden.services.recheck_round import prior_findings
from loregarden.services.requeue import superseded_by_requeue
from loregarden.services.rework_brief import rework_context
from loregarden.services.rework_feedback import (
    record_reroute_exhausts_budget,
    rework_reroute_count,
)
from loregarden.services.rework_pause import file_rework_pause
from loregarden.services.rework_routing import handoff_target, owner_of_finding, same_stage_agent
from loregarden.services.runs.run_failure import classify_run_failure
from loregarden.services.runs.run_log_stream import finalize_run_log_artifact
from loregarden.services.runs.run_worktree_commit import commit_succeeded_run_worktree
from loregarden.services.spec_snapshot import record_spec_drift
from loregarden.services.stage_report import (
    StageReport,
    final_agent_message,
    parse_stage_report,
    stage_report_artifact_content,
)
from loregarden.services.stage_transient_retry import (
    clear_transient_retries,
    count_transient_retries,
    record_transient_retry,
    retry_exhausted_message,
    retrying_message,
    transient_failure_reason,
)
from loregarden.services.stage_verdict import (
    collect_signals,
    derive_verdict,
    handoff_expected_for,
    report_with_verdict,
)
from loregarden.services.ticket_state_service import choose
from loregarden.services.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.unresolved_ledger import LedgerActor, settle_unresolved
from loregarden.services.usage_limit_wait import record_usage_limit_wait, resume_note
from loregarden.services.usage_limits import (
    UsageLimit,
    format_usage_limit_hint,
    run_usage_limit,
    usage_limit_blocking_issue,
)
from loregarden.services.workflow_routing import apply_stage_route, reject_fallback_key
from loregarden.services.workflow_state import parse_stage_map, set_stage_status
from sqlmodel import Session, select

if TYPE_CHECKING:
    from loregarden.services.orchestration import OrchestrationService

logger = logging.getLogger(__name__)


def _stage_report_artifact(stage_key: str, report: StageReport) -> dict:
    """Build a `context`-kind artifact payload from a parsed stage report."""
    return {
        "kind": "context",
        "title": f"Stage report — {stage_key}",
        "content": stage_report_artifact_content(stage_key, report),
    }


def _blocking_issue(session: Session, ticket: Ticket, run: AgentRun, message: str) -> str:
    return record_blocking_issue(
        session, ticket, run_id=run.id, stage_key=run.stage_key, message=message
    )


def _rework_target(stages, from_key: str, reroute_to_stage: str, reroute_to_agent: str) -> str:
    """The stage this rework will re-run, for keying the rework-feedback ledger.

    Mirrors ``apply_stage_route``'s reject resolution for the common cases: an
    explicit, valid ``reroute_to_stage`` wins; otherwise ``reject_fallback_key``
    — the same stage for a hand-off to a sibling agent, else the one before. A template ``reject`` route to a non-adjacent
    stage isn't modelled here, so the ledger key can differ by one in that rare
    case — the feedback is still recorded, just under the fallback key.
    """
    keys = {stage.key for stage in stages}
    if reroute_to_stage and reroute_to_stage in keys:
        return reroute_to_stage
    return reject_fallback_key(stages, from_key, reroute_to_agent) or ""


def _reroute_or_block_for_rework(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    report: StageReport,
    instance,
    stages,
    stderr: str,
) -> None:
    """An agent reported fail/needs_rework. Record the full feedback for the
    re-run agent (in the durable ledger, not the truncated blocking_issues), then
    either reroute upstream or — if this target has already been rerouted to the
    loop cap — block for a human instead of bouncing the work yet again.
    """
    full_context = rework_context([("", report)], stderr[:2000])
    target_stage = _rework_target(
        stages, run.stage_key, report.reroute_to_stage or "", report.reroute_to_agent or ""
    )
    by_key = {stage.key: stage for stage in stages}
    handoff_to = handoff_target(
        by_key.get(run.stage_key),
        agent_id=run.agent_id,
        target_stage=target_stage,
        reroute_to_agent=report.reroute_to_agent or "",
    )
    # A reject that names no agent goes to the implementer owning the files it
    # cites, rather than back through keyword routing (`rework_routing`).
    # A rework back into its own stage stays with the agent that did the work.
    next_agent = report.reroute_to_agent or (
        owner_of_finding(by_key.get(target_stage), full_context)
        if target_stage != run.stage_key
        else same_stage_agent(
            by_key.get(run.stage_key), agent_id=run.agent_id, target_stage=target_stage
        )
    )
    exhausted = record_reroute_exhausts_budget(
        orch.session,
        ticket,
        target_stage=target_stage,
        from_stage=run.stage_key,
        context=full_context,
        run_id=run.id,
        handoff_to=handoff_to,
    )
    if exhausted is not ReworkStopReason.NONE:
        split = split_instead_of_pausing(
            orch.session,
            ticket,
            instance,
            stages,
            stage_key=run.stage_key,
            unmet=report.unmet_criteria,
        )
        if split.split:
            return
        count = rework_reroute_count(orch.session, ticket, target_stage)
        if exhausted is ReworkStopReason.STUCK:
            reason = (
                f"Rework loop is not converging: '{target_stage}' raised the same finding "
                f"against the same commit twice running (round {count}). Re-running cannot "
                f"differ from the last attempt — nothing changed in the request or the code "
                f"it was about. Paused for a human; the repeated finding is in the rework "
                f"feedback."
            )
        else:
            reason = (
                f"Rework loop: '{target_stage}' has been rerouted {count}× without passing "
                f"'{run.stage_key}'. Paused for a human — see the accumulated rework feedback "
                f"before re-running."
            )
        if split.refusal:
            reason = f"{reason} {split.refusal}"
        ticket.blocking_issues = _blocking_issue(orch.session, ticket, run, reason)
        set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.BLOCKED)
        choose(orch.session, ticket, TicketState.BLOCKED, actor="orchestrator", emit=False)
        # The pause is a decision to put in front of a person, not just a stop:
        # file it as a REWORK_PAUSE carrying the rounds that led here, so
        # approving accepts the stage and rejecting sends the work back. Without
        # this the standalone path blocked the ticket and produced no inbox item
        # at all, leaving the accumulated feedback in artifacts nobody was
        # pointed at.
        file_rework_pause(
            orch.session,
            ticket,
            stage_key=run.stage_key,
            target_stage=target_stage,
            message=reason,
        )
        # Not repairable, and for the reason the cap exists: this stage has
        # already been re-run and did not converge, so one more agent turn is
        # the move the pause is there to stop. The settlement records that
        # rather than leaving the block looking like one nobody considered.
        _settle_block(orch, ticket, run, instance, stages, message=reason, repairable=False)
        return

    try:
        apply_stage_route(
            ticket,
            instance,
            stages,
            orch._resolve_transitions(ticket),
            from_key=run.stage_key,
            outcome="reject",
            next_stage_key=report.reroute_to_stage or "",
            # The same channel `loregarden_complete_stage(next_agent=...)` uses,
            # so a reject reported either way dispatches the same agent next.
            next_agent=next_agent,
            blocking_issues=_blocking_issue(orch.session, ticket, run, full_context),
        )
    except ValueError:
        # No reject transition, no agent-specified target, and no preceding
        # stage to fall back to (already first-in-order).
        logger.warning(
            "No rework route from stage %s on ticket %s; blocking in place",
            run.stage_key,
            ticket.external_id,
            exc_info=True,
        )
        ticket.blocking_issues = _blocking_issue(orch.session, ticket, run, full_context)
        set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.BLOCKED)
        _settle_block(orch, ticket, run, instance, stages, message=full_context)


def _settle_block(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    *,
    message: str,
    declared: BlockKind | None = None,
    options: list[str] | None = None,
    kind_as_written: str = "",
    repairable: bool = True,
    no_repair_reason: str = "",
) -> BlockSettlement:
    """Classify this block and spend its one repair turn (749 + 750, paired by 802).

    A standalone run has no orchestrator to spend the turn; `settle_block`
    records that as the reason rather than passing over it in silence, as it
    does for a run started with `auto_repair` off."""
    parent = (
        orch.session.get(OrchestrationRun, run.orchestration_run_id)
        if run.orchestration_run_id
        else None
    )
    return settle_block(
        orch.session,
        ticket,
        parent,
        instance=instance,
        stages=stages,
        transitions=orch._resolve_transitions(ticket),
        stage_key=run.stage_key,
        message=message,
        failed_agent=run.agent_id,
        declared=declared,
        options=options,
        kind_as_written=kind_as_written,
        repairable=repairable,
        no_repair_reason=no_repair_reason,
    )


def _note_repair_if_it_was_one(
    orch: OrchestrationService, ticket: Ticket, run: AgentRun, report
) -> None:
    """The repair turn passed: the block is gone; say so in the history (750)."""
    if run.agent_id == REPAIR_AGENT_ID and report is not None:
        record_repair_outcome(orch.session, ticket, run, summary=report.reroute_context)


def _classify_raw_failure(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    failure: str,
) -> None:
    """A failed run wrote no report, so its own failure decides the kind (749).

    The run already carries that kind: `set_run_status` classified it from the
    same text, with the run-only signatures (a checkout that failed before the
    agent started, a workspace or CLI that was not there) that a block message
    does not read. Reading the text again with `classify_block_message` alone
    turned those harness and conflict failures into WORK blocks, each spending a
    repair turn that could not start either (lg-workflow-integrity-3044: 92
    blocks on ~20 tickets in 30 days). So the run's kind is handed to
    `settle_block` as the declared kind, and the text is only a fallback for a
    row that somehow has none.

    Only a `work` failure gets its repair turn here: a harness message on this
    path is a control-plane death (interruption, orphan, lease) that the
    startup resume and the settlers already own — re-arming the stage under a
    dead orchestration would hide it from them (750). It is still classified,
    and still records why it got no turn (802).
    """
    kind = run.failure_kind or classify_run_failure(failure)
    _settle_block(
        orch,
        ticket,
        run,
        instance,
        stages,
        message=failure,
        declared=kind,
        repairable=kind is BlockKind.WORK,
        no_repair_reason=conflict_refusal(run.stage_key) if kind is BlockKind.CONFLICT else "",
    )


def _sign_off_gate_if_permitted(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    stages: list[WorkflowStageDef],
    gate_approval: Approval,
) -> None:
    """The post-run gate, signed off unattended when something may sign it.

    Four may: the parent orchestration, for a design-plan stage when it was
    started with `approve_design_plans` (746); the initiative autopilot, for a
    legacy stage sign-off on a ticket it started; a parent run started with
    `auto_approve`, for a legacy stage sign-off and nothing else; and the
    ticket's criteria check, for the legacy sign-off on its gate
    (`autopilot_sign_off.signer_for_gate`). Otherwise the gate waits for a person. Recorded in
    the history either way.
    """
    parent = (
        orch.session.get(OrchestrationRun, run.orchestration_run_id)
        if run.orchestration_run_id
        else None
    )
    stage_def = next((s for s in stages if s.key == run.stage_key), None)
    design_plan = (
        parent is not None
        and stage_def is not None
        and orchestrator_may_sign_off(parent, stage_def, auto_approve=False)
    )
    signer = None if design_plan else signer_for_gate(orch.session, ticket, parent, gate_approval)
    if not design_plan and signer is None:
        return
    # A sign-off answers operator judgment and nothing else: a grant or a
    # recheck is a person's to make, and the gate stays in the inbox for them.
    if not gate_is_operator_judgment_only(gate_approval):
        return
    try:
        orch.sign_off_gate_approval(gate_approval)
    except ValueError:
        # Run completion must not raise past here: the run is already settled.
        # The gate stays pending and visible in the inbox, which is the fallback.
        logger.warning(
            "Unattended sign-off of gate %s on %s refused; left for a person",
            gate_approval.id,
            ticket.external_id,
            exc_info=True,
        )
        return
    if signer is not None:
        orch.session.refresh(gate_approval)
        record_sign_off(orch.session, ticket, parent, gate_approval, signer)
    elif parent is not None:
        orch.session.refresh(gate_approval)
        record_design_plan_sign_off(orch.session, ticket, parent, gate_approval)


def complete_run_tail(
    orch: OrchestrationService,
    run: AgentRun,
    *,
    status: RunStatus,
    stdout: str,
    stderr: str,
    artifacts: list[dict] | None,
    advance_workflow: bool,
) -> AgentRun:
    """The ticket-dependent half of ``complete_run``. See that caller for why it splits."""
    ticket = orch.get_ticket(run.ticket_id)
    if not ticket:
        return run

    # A judging stage's reject stands only on a finding that shows its defect.
    report = admit_run_report(
        orch.session,
        ticket,
        run,
        parse_stage_report(stdout),
        priors=prior_findings(orch.session, ticket, run),
    )
    if report is not None and report.notes_for_next_stage:
        run.next_stage_notes = report.notes_for_next_stage
        orch.session.add(run)
    if report is not None and run.verdict_channel is StageVerdictChannel.UNKNOWN:
        # Only when the tool did not already claim it: an agent that called
        # `complete_stage` and also printed the sentinel used the typed channel,
        # and recording the fallback would overstate the sentinel's share
        # (lg-workflow-integrity-95).
        run.verdict_channel = StageVerdictChannel.SENTINEL
        orch.session.add(run)
    if (
        status is RunStatus.SUCCEEDED
        and report is not None
        and report.status == StageReportStatus.PASS
    ):
        record_read_evidence(orch.session, ticket, run)
    if status is RunStatus.SUCCEEDED:
        # Before the verdict, which holds a pass on criteria the run was not given.
        record_spec_drift(orch.session, ticket, run)
    if advance_workflow:
        derived = advance_stage_after_run(orch, ticket, run, report, status, stderr, stdout=stdout)
        if derived is not None:
            report = derived

    persist_run_artifacts(orch, ticket, run, status, stderr, report, artifacts, stdout=stdout)

    event_bus.publish(
        orch.session,
        EventType.AGENT_RUN_COMPLETED,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_id=run.id,
        payload={"status": status.value},
    )
    if advance_workflow:
        _apply_overrides_queued_behind(orch, ticket)
        workspace = workspace_for_ticket(orch.session, ticket)
        if workspace:
            refresh_execution_artifacts(
                orch.session,
                ticket=ticket,
                run=run,
                workspace=workspace,
            )
    finalize_run_log_artifact(run, status=status, stderr=stderr)
    return run


def _apply_overrides_queued_behind(orch: OrchestrationService, ticket: Ticket) -> None:
    """The operator answered while this run held the ticket; their override waited for now."""
    if apply_queued_overrides(orch.session, orch, ticket):
        resume_orchestration(orch.session, ticket)


def release_execution_slot(orch: OrchestrationService, run: AgentRun) -> None:
    """Give back the queue slot this run held, if it held one.

    Called from `complete_run`'s `finally` rather than from the tail above,
    because everything in that tail is best-effort and any of it can raise: a
    ticket that will not load returns early, an artifact refresh that fails
    unwinds the rest. Releasing last *inside* the tail meant each of those
    leaked a slot — the board then showed the lane running a run that had
    finished, which is where a lane reading "succeeded" comes from.

    Hooked at completion because this is the one place every run reaches its
    terminal status, whatever started it. `ParallelRunService` once had an
    `on_parallel_run_complete` written to do this with no callers at all, so a
    run started from the queue claimed a slot and never gave it back — the
    board lost a lane per launch until nothing could start. (That method, and
    the publish half stranded with it, are gone: landing now happens at the
    ticket's terminal stage — see `landing.py`.)

    Best-effort: a run's completion is already durable by the time we get here,
    and failing to release a slot must not undo it. The slot is recoverable
    (it releases on the next completion, or by hand); a lost completion is not.
    """
    from loregarden.services.parallel_queue import ParallelQueueService

    try:
        ParallelQueueService(orch.session).on_run_complete_sync(run.id)
    except Exception:  # noqa: BLE001 - best-effort slot release; a lost completion is worse
        logger.warning("Failed to release the execution slot for run %s", run.id, exc_info=True)


def settle_stage_after_failed_completion(
    orch: OrchestrationService, run: AgentRun, exc: Exception
) -> None:
    """Last-ditch attempt to leave the stage in a state an operator can act on.

    Most failures in the tail are not the ticket's fault — a routing error, a bad
    artifact write — and the ticket loads fine, so the stage can be blocked here and
    shows up in the workflow pane immediately. When the ticket itself is unreadable
    this cannot work by definition; the stage stays RUNNING and
    ``settle_stranded_stages`` picks it up on the next start.
    """
    try:
        ticket = orch.get_ticket(run.ticket_id)
        instance, stages = orch._resolve_stages(ticket) if ticket else (None, None)
        if not ticket or not instance or not stages or not run.stage_key:
            return
        set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.BLOCKED)
        message = f"Run completion failed: {exc}"
        ticket.blocking_issues = _blocking_issue(orch.session, ticket, run, message)
        orch.session.add(ticket)
        orch.session.add(instance)
        orch.session.commit()
        # The tail of `complete_run` itself failed, so this is the last-ditch
        # settle; a repair turn re-armed from inside a broken completion would
        # run under a state nobody has finished writing. Recorded, not offered.
        _settle_block(orch, ticket, run, instance, stages, message=message, repairable=False)
    except Exception:
        orch.session.rollback()
        logger.exception(
            "Could not settle stage %r for ticket %s; leaving it for the reaper",
            run.stage_key,
            run.ticket_id,
        )


#: How much of the run's final message the repair turn is shown.
_LAST_MESSAGE_CHARS = 800

_MISSING_STAGE_REPORT = (
    "Agent run exited successfully but emitted no parseable "
    "<<<LOREGARDEN_STAGE_REPORT>>> block. Stage outcome is unknown — "
    "re-run and emit pass|fail|needs_rework|blocked before this stage can advance."
)


def _missing_report_evidence(run: AgentRun) -> str:
    """The missing-report block as its repair turn needs it: what the run said last.

    The constant alone told the repair agent nothing it could act on, so it
    redid the stage the way the failed run had and ended the same way, waiting
    on a backgrounded full suite (lg-external-harness-951 and -954, 2026-10-13).
    The run's last words name what it was doing when the turn ended.
    """
    last = final_agent_message(run.stdout or "").strip()
    said = (
        f"its final message was:\n\n> {last[-_LAST_MESSAGE_CHARS:]}"
        if last
        else "it left no final message."
    )
    return (
        f"{_MISSING_STAGE_REPORT}\n\nRun {run.run_code} ended its turn without one; {said}\n\n"
        "If it says it is waiting on something it started (a test suite, a background "
        "command), that is the cause: a stage turn ending ends the process, and nothing "
        "reports back. Run only the tests the change reaches, in the foreground "
        "(agent_context/agents/common_assets/test_selection_v1.md), then report."
    )


def _settled_by_provider_fallback(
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
    `_rearmed_for_transient_retry` gives: stale blocking prose re-blocks the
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
    ticket.blocking_issues = _blocking_issue(orch.session, ticket, run, message)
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
    _settle_block(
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
    ticket.blocking_issues = _blocking_issue(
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
    _settle_block(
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


def _advance_clean_exit(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    report,
    instance,
    stages,
) -> Approval | None:
    """Settle a run whose CLI exited 0, returning any gate approval it created."""
    if report is None:
        # Fail closed: a clean CLI exit without a stage report used to advance
        # as pass (exit-code-only fallback). Gatekeepers that rejected in prose
        # but never emitted the sentinel — or whose MCP complete_stage call was
        # cancelled — then silently promoted bad work. Require an explicit
        # report before any agent stage can leave RUNNING.
        ticket.blocking_issues = _blocking_issue(orch.session, ticket, run, _MISSING_STAGE_REPORT)
        set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.BLOCKED)
        choose(orch.session, ticket, TicketState.BLOCKED, actor="orchestrator", emit=False)
        # The most common non-work block there is, and until 802 the only block
        # branch that called neither half of the pair — it blocked and stopped.
        # The repair turn does not weaken the rule above: the stage is re-armed
        # to run AGAIN under the repair agent, which must emit its own report
        # like anyone else. Nothing here advances a missing report as a pass.
        _settle_block(orch, ticket, run, instance, stages, message=_missing_report_evidence(run))
        return None

    # Commit the files land would refuse before this stage is marked done.
    # A git failure blocks *this* stage; skip and success fall through.
    commit = commit_succeeded_run_worktree(orch.session, ticket, run)
    if commit.error:
        ticket.blocking_issues = _blocking_issue(orch.session, ticket, run, commit.error)
        set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.BLOCKED)
        _settle_block(orch, ticket, run, instance, stages, message=commit.error)
        return None

    # The stage produced a verdict, so whatever infrastructure trouble it had on
    # the way is behind it. A rework round or a re-run months later must not
    # inherit retries spent on a server reload that had nothing to do with it.
    # Nor a provider switch: the next episode starts from the workspace provider.
    clear_transient_retries(orch.session, ticket.id, run.stage_key)
    clear_tried(orch.session, ticket.id, run.stage_key)

    gate_approval: Approval | None = None
    stage_status = StageStatus.DONE
    stage_def = next((s for s in stages if s.key == run.stage_key), None)
    attest_assigned_actions(run, report_status=report.status)
    orch.session.add(run)
    if stage_def and is_terminal_stage(stage_def):
        # A terminal stage's DONE is `_finish_workflow`'s to write, and only
        # after the landing: `set_stage_status` on the terminal stage derives
        # `done` on the ticket, so a run marking it here finishes the ticket
        # with its work unlanded — 777's exact failure, from a new direction.
        # Left PENDING, the loop reaches the terminal stage again and finalizes
        # through the landing. Nothing ran here at all until the landing
        # resolver (801); this keeps that door shut.
        stage_status = StageStatus.PENDING
    elif stage_def and stage_def.exit_actions_enabled and stage_def.exit_actions:
        # Only what is still outstanding: a continuation's chain has already
        # settled some actions (attested, or approved as judgment), and asking
        # about them again would gate work that is done.
        outstanding, settled = outstanding_exit_actions(orch.session, run, stage_def)
        if outstanding:
            stage_status = StageStatus.AWAITING
            template = orch.get_template_for_ticket(ticket)
            gate_approval = create_workflow_gate_approval(
                orch.session,
                ticket,
                run.stage_key,
                stage_display_name(template, run.stage_key) if template else stage_def.name,
                stage_def=stage_def,
                human_required_actions=outstanding,
                settled_action_keys=settled,
                run_id=run.id,
            )
    set_stage_status(ticket, instance, stages, run.stage_key, stage_status)
    ticket.blocking_issues = ""
    return gate_approval


def _held_for_operation_criteria(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    report: StageReport | None,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
) -> bool:
    """A passing spec whose criteria include operations becomes a decision (782).

    See `operation_criteria`. Not repairable: the question is a person's, and
    either answer moves the stage on without running the spec again.
    """
    if report is None or report.status != "pass" or run.agent_id != SPEC_AGENT_ID:
        return False
    pending = pending_operation_criteria(orch.session, ticket)
    if not pending:
        return False
    clear_transient_retries(orch.session, ticket.id, run.stage_key)
    clear_tried(orch.session, ticket.id, run.stage_key)
    attest_assigned_actions(run, report_status=report.status)
    orch.session.add(run)
    message = operation_criteria_message(pending)
    ticket.blocking_issues = _blocking_issue(orch.session, ticket, run, message)
    set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.BLOCKED)
    _settle_block(
        orch,
        ticket,
        run,
        instance,
        stages,
        message=message,
        declared=BlockKind.DECISION,
        options=list(OPERATION_DECISION_OPTIONS),
        repairable=False,
    )
    return True


def _pass_held(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    report: StageReport | None,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    stderr: str,
) -> StageReport | None:
    """Settle a claimed pass that did not earn one. None means the pass stands.

    Collect+derive is the verdict; this function is the sentinel call site.
    Returns the derived report to persist when the pass was held.
    """
    if report is None or report.status != StageReportStatus.PASS:
        return None
    stage_def = next((stage for stage in stages if stage.key == run.stage_key), None)
    if stage_def is None:
        return None
    verdict = derive_verdict(
        collect_signals(
            orch.session,
            ticket,
            report=report,
            tool_outcome=None,
            stage_def=judged_stage_def(stages, stage_def, run=run),
            handoff_expected=handoff_expected_for(stage_def),
            agent_id=run.agent_id,
        )
    )
    remaining = settle_unresolved(
        orch.session,
        ticket,
        verdict.unresolved,
        LedgerActor(agent_id=run.agent_id, stage_key=run.stage_key),
        waivers=tuple(report.waivers),
        current_stage_key=run.stage_key,
        stage_keys_in_order=[stage.key for stage in stages],
        run_id=run.id,
    )
    verdict = verdict.after_settle(remaining)
    if verdict.status is StageReportStatus.PASS:
        return None
    derived = report_with_verdict(report, verdict, current_stage=run.stage_key)
    if verdict.status is StageReportStatus.BLOCKED:
        if not _held_for_operation_criteria(orch, ticket, run, report, instance, stages):
            _block_on_report(orch, ticket, run, instance, stages, derived, stderr)
        return derived
    _reroute_or_block_for_rework(orch, ticket, run, derived, instance, stages, stderr)
    return derived


def _rearmed_for_transient_retry(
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
        if _settled_by_provider_fallback(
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
        ticket.blocking_issues = _blocking_issue(orch.session, ticket, run, message)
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
        _settle_block(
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
    ticket.blocking_issues = _blocking_issue(orch.session, ticket, run, message)
    set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.BLOCKED)
    choose(orch.session, ticket, TicketState.BLOCKED, actor="orchestrator", emit=False)
    record_network_wait(orch.session, ticket.id, run.stage_key, run_id=run.id)
    logger.warning(
        "Stage %r on ticket %s parked until %s is reachable",
        run.stage_key,
        ticket.external_id,
        settings.network_probe_host,
    )
    _settle_block(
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


def _outside_the_workflow(ticket: Ticket, run: AgentRun, stages: list[WorkflowStageDef]) -> bool:
    """Whether ``run`` names no stage of the ticket's workflow, so there is none to move.

    An integration merge turn is the expected one: it is filed on the ticket whose
    branch it merges, and settling it by its lease raised "Unknown stage key" (954,
    2026-10-16). Anything else is said out loud.
    """
    if run.stage_key in {stage.key for stage in stages}:
        return False
    if run.stage_key != INTEGRATION_MERGE_STAGE:
        logger.warning(
            "Run %s names stage %r, which %s's workflow does not have; nothing to advance",
            run.run_code,
            run.stage_key,
            ticket.external_id,
        )
    return True


def _block_on_report(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    report: StageReport,
    stderr: str,
    *,
    unlinked: str = "",
) -> None:
    """Block the stage on the agent's own `blocked` verdict.

    Distinct from fail/needs_rework: the agent isn't reporting bad work to redo
    upstream, it's reporting it cannot proceed at all (e.g. needs a human
    decision) — reroute-for-rework would just waste a cycle, so this halts the
    ticket directly instead. ``unlinked`` says why a `tickets` wait fell back here.
    """
    harness = None if unlinked else harness_refusal(report)
    if harness is not None and _settled_by_provider_fallback(
        orch,
        ticket,
        run,
        instance,
        stages,
        status=run.status,
        stdout="",
        stderr=stderr,
        refusal=harness,
        block_when_exhausted=False,
    ):
        return
    fallback = "Agent reported this stage as blocked"
    message = report.reroute_context or stderr[:2000] or fallback
    if unlinked:
        message = f"{message}\n\n{unlinked}"
    ticket.blocking_issues = _blocking_issue(orch.session, ticket, run, message)
    set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.BLOCKED)
    # Who can unblock it — the agent's own word, or the message's (749). A
    # `decision` becomes an inbox question here rather than a dead ticket. A
    # `tickets` wait that could not be held is classified from its message.
    _settle_block(
        orch,
        ticket,
        run,
        instance,
        stages,
        message=message,
        declared=None if unlinked else report.blocked_kind,
        options=report.options,
        kind_as_written="" if unlinked else report.kind_as_written,
    )


def _settle_reported_block(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    report: StageReport,
    stderr: str,
) -> None:
    """A wait on other tickets is held; any other `blocked` verdict blocks."""
    if report.blocked_kind is BlockKind.TICKETS:
        _hold_on_reported_prerequisites(orch, ticket, run, instance, stages, report, stderr)
    else:
        _block_on_report(orch, ticket, run, instance, stages, report, stderr)


def _hold_on_reported_prerequisites(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    report: StageReport,
    stderr: str,
) -> None:
    """The agent says this ticket waits on others: link them and hold it.

    The stage goes back to PENDING rather than BLOCKED. Nothing on this ticket
    failed, no repair turn could shorten the wait, and `release_held_tickets`
    re-runs the stage when they land. lg-milestone-that-1315's triage reported
    the same wait as `work` twice and was given a repair turn to say it again.

    Falls back to an ordinary block, saying why, when a named ticket cannot be
    linked, or when nothing named still holds it: a wait on work already landed
    would re-run the stage into the same report forever.
    """
    session = orch.session
    problems = link_reported_prerequisites(session, ticket, report.waiting_on)
    unmet = [] if problems else holding_prerequisites(session, ticket)
    if not unmet:
        unlinked = (
            "It named prerequisites that could not be linked: " + "; ".join(problems)
            if problems
            else "It named prerequisites that are already done and landed: "
            + ", ".join(report.waiting_on)
        )
        _block_on_report(orch, ticket, run, instance, stages, report, stderr, unlinked=unlinked)
        return
    ticket.blocking_issues = ""
    ticket.block_kind = None
    set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.PENDING)
    record_hold(session, ticket, unmet, stage_key=run.stage_key)


def advance_stage_after_run(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    report,
    status: RunStatus,
    stderr: str,
    *,
    stdout: str = "",
) -> StageReport | None:
    instance, stages = orch._resolve_stages(ticket)
    if not instance or not stages or _outside_the_workflow(ticket, run, stages):
        return report
    stop, report = _stop_if_already_settled(orch, ticket, run, report, instance, stages, status)
    if stop:
        return report

    gate_approval: Approval | None = None
    if _settled_by_provider_refusal(
        orch, ticket, run, report, instance, stages, status=status, stdout=stdout, stderr=stderr
    ):
        pass
    elif _settled_pessimistic_report(orch, ticket, run, report, instance, stages, stderr):
        pass
    elif report is None and _rearmed_for_transient_retry(
        orch, ticket, run, instance, stages, status, stderr, stdout=stdout
    ):
        # The run died of infrastructure, so it said nothing about the work. The
        # helper has already re-armed the stage or blocked it for having spent
        # its retries, so there is nothing left here to advance or block. A
        # clean exit that *finished its turn* and printed no stage report
        # deliberately does NOT come through here — see `stage_transient_retry`'s
        # docstring — it falls to `_advance_clean_exit` below and keeps its
        # fail-closed block. One that exited part-way through its turn does come
        # through here: there is no prose verdict on it to fail closed over.
        pass
    elif (
        status == RunStatus.SUCCEEDED
        and (held := _pass_held(orch, ticket, run, report, instance, stages, stderr)) is not None
    ):
        report = held
    elif status == RunStatus.SUCCEEDED:
        gate_approval = _advance_clean_exit(orch, ticket, run, report, instance, stages)
        _note_repair_if_it_was_one(orch, ticket, run, report)
    elif status == RunStatus.CANCELLED:
        # A stop is not a failure — leave the stage re-runnable with no inbox noise.
        ticket.blocking_issues = ""
        set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.PENDING)
    else:
        failure = stderr[:2000] or "Agent run failed"
        ticket.blocking_issues = _blocking_issue(orch.session, ticket, run, failure)
        set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.BLOCKED)
        # A failed run wrote no report, so the message decides the kind (749).
        # Only a `work` failure gets its repair turn here: a harness message on
        # this path is a control-plane death (interruption, orphan, lease) that
        # the startup resume and the settlers already own — re-arming the stage
        # under a dead orchestration would hide it from them (750).
        _classify_raw_failure(orch, ticket, run, instance, stages, failure)
    orch.session.add(ticket)
    orch.session.add(instance)
    orch.session.commit()

    # Human-required exit actions never auto-resolve under auto_approve (AC-6).
    # Design-plan stages may still be signed off when approve_design_plans is on,
    # and legacy sign-offs when the initiative autopilot started the ticket.
    if gate_approval is not None:
        _sign_off_gate_if_permitted(orch, ticket, run, stages, gate_approval)
        orch.session.refresh(ticket)
    return report


def _settled_by_provider_refusal(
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
    if _settled_by_provider_fallback(
        orch, ticket, run, instance, stages, status=status, stdout=stdout, stderr=stderr
    ):
        return True
    limit = run_usage_limit(status, stdout, stderr)
    if limit is None:
        return False
    _block_for_usage_limit(orch, ticket, run, instance, stages, status, limit)
    return True


_FINISHED_STAGE_STATUSES = frozenset(
    {
        StageStatus.DONE,
        StageStatus.BLOCKED,
        StageStatus.AWAITING,
        StageStatus.WONT_DO,
    }
)


def _stop_if_already_settled(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    report: StageReport | None,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    status: RunStatus,
) -> tuple[bool, StageReport | None]:
    """Skip a second settlement when the tool path already finished this stage.

    Only a verdict can be settled twice, so this guards a run that reached one:
    one that emitted a report, or one that exited cleanly. A run that *died*
    reported nothing for the tool path to have already settled, and blocking its
    stage is the only way the operator learns it died — the guard used to swallow
    that too, leaving an unknown-agent failure reading as work still moving.

    A requeue of the stage after the run started settled it too: a person's
    answer, which outranks the run's verdict (`superseded_by_requeue`).
    """
    if report is None and status is not RunStatus.SUCCEEDED:
        return False, report
    if status is RunStatus.SUCCEEDED and superseded_by_requeue(orch.session, ticket, run):
        return True, report
    stage_map = parse_stage_map(instance, stages)
    if stage_map.get(run.stage_key) not in _FINISHED_STAGE_STATUSES:
        return False, report
    if report is None:
        return True, None
    return True, _stamp_derived_report(orch, ticket, run, report, stages)


def _settled_pessimistic_report(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    report: StageReport | None,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    stderr: str,
) -> bool:
    """Handle a claimed fail/needs_rework/blocked report. True if it settled."""
    if report is None:
        return False
    stage_def = next((stage for stage in stages if stage.key == run.stage_key), None)
    if stage_def is not None:
        live = derive_verdict(
            collect_signals(
                orch.session,
                ticket,
                report=report,
                tool_outcome=None,
                stage_def=judged_stage_def(stages, stage_def, run=run),
                handoff_expected=handoff_expected_for(stage_def),
                agent_id=run.agent_id,
            )
        ).unresolved
        settle_unresolved(
            orch.session,
            ticket,
            live,
            LedgerActor(agent_id=run.agent_id, stage_key=run.stage_key),
            waivers=tuple(report.waivers),
            current_stage_key=run.stage_key,
            stage_keys_in_order=[stage.key for stage in stages],
            run_id=run.id,
        )
    if report.status == StageReportStatus.BLOCKED:
        _settle_reported_block(orch, ticket, run, instance, stages, report, stderr)
        return True
    if report.status in (StageReportStatus.FAIL, StageReportStatus.NEEDS_REWORK):
        clear_transient_retries(orch.session, ticket.id, run.stage_key)
        clear_tried(orch.session, ticket.id, run.stage_key)
        _reroute_or_block_for_rework(orch, ticket, run, report, instance, stages, stderr)
        return True
    return False


def _stamp_derived_report(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    report: StageReport,
    stages: list[WorkflowStageDef],
) -> StageReport:
    """Re-derive for persist when this run's write path already settled."""
    stage_def = next((stage for stage in stages if stage.key == run.stage_key), None)
    if stage_def is None:
        return report
    verdict = derive_verdict(
        collect_signals(
            orch.session,
            ticket,
            report=report,
            tool_outcome=None,
            stage_def=judged_stage_def(stages, stage_def, run=run),
            handoff_expected=handoff_expected_for(stage_def),
            agent_id=run.agent_id,
        )
    )
    remaining = settle_unresolved(
        orch.session,
        ticket,
        verdict.unresolved,
        LedgerActor(agent_id=run.agent_id, stage_key=run.stage_key),
        waivers=tuple(report.waivers),
        current_stage_key=run.stage_key,
        stage_keys_in_order=[stage.key for stage in stages],
        run_id=run.id,
    )
    verdict = verdict.after_settle(remaining)
    return report_with_verdict(report, verdict, current_stage=run.stage_key)


def persist_run_artifacts(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    status: RunStatus,
    stderr: str,
    report,
    artifacts: list[dict] | None,
    *,
    stdout: str = "",
) -> None:
    artifacts = list(artifacts or [])
    if status not in (RunStatus.SUCCEEDED, RunStatus.CANCELLED):
        limit = run_usage_limit(status, stdout, stderr) if report is None else None
        message = format_usage_limit_hint(limit) if limit else ""
        artifacts.append(
            {
                "kind": "error",
                "title": (
                    f"Run {run.run_code} — usage limit" if limit else f"Run {run.run_code} failed"
                ),
                "content": {
                    "message": message
                    or stderr[:4000]
                    or ticket.blocking_issues
                    or "Agent run failed",
                    "run_code": run.run_code,
                    "agent_id": run.agent_id,
                    "stage_key": run.stage_key,
                    "command": run.command or "",
                },
            }
        )
    if report:
        artifacts.append(_stage_report_artifact(run.stage_key, report))

    for item in artifacts:
        if item.get("kind") == "log":
            existing = orch.session.exec(
                select(Artifact).where(
                    Artifact.run_id == run.id,
                    Artifact.kind == "log",
                )
            ).first()
            if existing:
                continue
        artifact = Artifact(
            ticket_id=ticket.id,
            run_id=run.id,
            kind=item.get("kind", "log"),
            title=item.get("title", ""),
            content_json=json.dumps(item.get("content", {})),
        )
        orch.session.add(artifact)
        orch.session.commit()
        event_bus.publish(
            orch.session,
            EventType.ARTIFACT_CREATED,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            run_id=run.id,
            artifact_id=artifact.id,
            payload={"kind": artifact.kind},
        )
