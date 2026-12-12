"""Settling a run by the stage report it emitted: held passes, rework, blocks and waits.

The verdict side of run completion: a claimed pass the derived verdict does
not earn, a fail or needs_rework that reroutes upstream (or pauses at the loop
cap), a `blocked` report that blocks, holds on prerequisites or becomes a
decision, and a report whose stage the tool path already settled.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from loregarden.agents.registry import SPEC_AGENT_ID
from loregarden.models.domain import (
    AgentRun,
    BlockKind,
    ReworkStopReason,
    RunStatus,
    StageReportStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
)
from loregarden.services.agent_group_runs import judged_stage_def
from loregarden.services.criterion_split import split_instead_of_pausing
from loregarden.services.dependency_hold import (
    holding_prerequisites,
    link_reported_prerequisites,
    record_hold,
)
from loregarden.services.exit_actions import attest_assigned_actions
from loregarden.services.operation_criteria import (
    OPERATION_DECISION_OPTIONS,
    operation_criteria_message,
    pending_operation_criteria,
)
from loregarden.services.provider_fallback import (
    clear_tried,
    harness_refusal,
)
from loregarden.services.requeue import superseded_by_requeue
from loregarden.services.rework_brief import rework_context
from loregarden.services.rework_feedback import (
    record_reroute_exhausts_budget,
    rework_reroute_count,
)
from loregarden.services.rework_pause import file_rework_pause
from loregarden.services.rework_routing import handoff_target, owner_of_finding, same_stage_agent
from loregarden.services.stages.stage_report import (
    StageReport,
)
from loregarden.services.stages.stage_transient_retry import (
    clear_transient_retries,
)
from loregarden.services.stages.stage_verdict import (
    collect_signals,
    derive_verdict,
    handoff_expected_for,
    report_with_verdict,
)
from loregarden.services.tickets.ticket_state_service import choose
from loregarden.services.unresolved_ledger import LedgerActor, settle_unresolved
from loregarden.services.workflow_routing import apply_stage_route, reject_fallback_key
from loregarden.services.workflow_state import parse_stage_map, set_stage_status

if TYPE_CHECKING:
    from loregarden.services.orchestration import OrchestrationService
from loregarden.services.runs.run_provider_recovery import settled_by_provider_fallback
from loregarden.services.runs.run_stage_block import run_blocking_issue, settle_run_block

logger = logging.getLogger(__name__)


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
        ticket.blocking_issues = run_blocking_issue(orch.session, ticket, run, reason)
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
        settle_run_block(orch, ticket, run, instance, stages, message=reason, repairable=False)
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
            blocking_issues=run_blocking_issue(orch.session, ticket, run, full_context),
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
        ticket.blocking_issues = run_blocking_issue(orch.session, ticket, run, full_context)
        set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.BLOCKED)
        settle_run_block(orch, ticket, run, instance, stages, message=full_context)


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
    if report is None or report.status != StageReportStatus.PASS or run.agent_id != SPEC_AGENT_ID:
        return False
    pending = pending_operation_criteria(orch.session, ticket)
    if not pending:
        return False
    clear_transient_retries(orch.session, ticket.id, run.stage_key)
    clear_tried(orch.session, ticket.id, run.stage_key)
    attest_assigned_actions(run, report_status=report.status)
    orch.session.add(run)
    message = operation_criteria_message(pending)
    ticket.blocking_issues = run_blocking_issue(orch.session, ticket, run, message)
    set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.BLOCKED)
    settle_run_block(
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


def pass_held(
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
    if harness is not None and settled_by_provider_fallback(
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
    ticket.blocking_issues = run_blocking_issue(orch.session, ticket, run, message)
    set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.BLOCKED)
    # Who can unblock it — the agent's own word, or the message's (749). A
    # `decision` becomes an inbox question here rather than a dead ticket. A
    # `tickets` wait that could not be held is classified from its message.
    settle_run_block(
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


_FINISHED_STAGE_STATUSES = frozenset(
    {
        StageStatus.DONE,
        StageStatus.BLOCKED,
        StageStatus.AWAITING,
        StageStatus.WONT_DO,
    }
)


def stop_if_already_settled(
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


def settled_pessimistic_report(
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
