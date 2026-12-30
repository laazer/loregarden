"""Settling a finished agent run: stage advance, artifacts, and failure recovery.

Split out of ``OrchestrationService``, which was at its size cap. The seam is real
rather than cosmetic — this is the whole "a run just ended, now what" path, and it
has one property worth stating in one place: it runs *after* the run's terminal
status is already committed. Everything here is therefore best-effort with respect
to that status, and its failure modes are about not stranding the ticket.

``OrchestrationService.complete_run`` remains the entry point; these take the
service so they can reach the workflow resolution that still lives on it.

This module keeps the dispatch (`advance_stage_after_run`, `complete_run_tail`,
`persist_run_artifacts`) and the clean-exit path. The settlements it dispatches
to live beside it: `run_provider_recovery` (the provider or machine failed the
run), `run_report_settlement` (the stage report decides), and `run_stage_block`
(the block primitives all three share).
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING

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
    RunStatus,
    StageReportStatus,
    StageStatus,
    StageVerdictChannel,
    Ticket,
    WorkflowInstance,
    WorkflowStageDef,
)
from loregarden.services.artifact_service import (
    refresh_execution_artifacts,
)
from loregarden.services.autopilot_sign_off import (
    record_sign_off,
    signer_for_gate,
)
from loregarden.services.block_repair import conflict_refusal, record_repair_outcome
from loregarden.services.design_plan_gate import (
    orchestrator_may_sign_off,
    record_design_plan_sign_off,
)
from loregarden.services.exit_action_ledger import (
    gate_is_operator_judgment_only,
    outstanding_exit_actions,
)
from loregarden.services.exit_actions import attest_assigned_actions
from loregarden.services.fanout_attempt_settle import is_fanout_attempt, settle_fanout_attempt
from loregarden.services.finding_bar import admit_run_report
from loregarden.services.gates.gate_approvals import create_workflow_gate_approval
from loregarden.services.integration_merge_budget import INTEGRATION_MERGE_STAGE
from loregarden.services.operator_questions import apply_queued_overrides
from loregarden.services.orchestration_resume import resume_orchestration
from loregarden.services.provider_fallback import (
    clear_tried,
)
from loregarden.services.read_evidence import record_read_evidence
from loregarden.services.recheck_round import prior_findings
from loregarden.services.repair_pass_clearing import clear_what_the_block_left
from loregarden.services.runs.run_failure import classify_run_failure
from loregarden.services.runs.run_log_stream import finalize_run_log_artifact
from loregarden.services.runs.run_provider_recovery import (
    rearmed_for_transient_retry,
    settled_by_provider_refusal,
)
from loregarden.services.runs.run_report_settlement import (
    pass_held,
    settled_pessimistic_report,
    stop_if_already_settled,
)
from loregarden.services.runs.run_rule_check_settlement import (
    rule_checks_held,
    tell_owner_of_breaks,
    tool_pass_held,
)
from loregarden.services.runs.run_scope_settlement import scope_crossing_held
from loregarden.services.runs.run_stage_block import (
    block_run_stage,
    settle_run_block,
)
from loregarden.services.runs.run_worktree_commit import commit_succeeded_run_worktree
from loregarden.services.spec_snapshot import record_spec_drift
from loregarden.services.stage_block_decisions import stage_has_an_outstanding_block
from loregarden.services.stages.stage_report import (
    StageReport,
    final_agent_message,
    parse_stage_report,
    stage_report_artifact_content,
)
from loregarden.services.stages.stage_transient_retry import (
    clear_transient_retries,
)
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.usage_limits import (
    format_usage_limit_hint,
    run_usage_limit,
)
from loregarden.services.workflow_state import set_stage_status
from sqlmodel import select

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


def _note_repair_if_it_was_one(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    report,
    *,
    answered_a_block: bool,
) -> None:
    """The repair turn passed: the block is gone; settle it everywhere (750).

    Called from the end of `_advance_clean_exit`, inside the branch that
    actually passed — not beside it in `advance_stage_after_run`, where it used
    to run after that function had already returned early on a *new* failure.
    lg-carry-product-831 is that: the pass cleared the block, the commit hooks
    then failed and re-blocked the stage, and this still recorded a repaired
    decision over the fresh refusal.

    `record_repair_outcome` judges the pass (a `pass` naming unmet criteria or
    carrying a `blocked_kind` is not one) and says whether it accepted it; only
    then is there a settled block whose leftovers to clear.

    `answered_a_block` is read at the top of `_advance_clean_exit`, before
    `set_stage_status` clears `block_kind` and the `blocking_issues` clear below
    it: a repair turn armed behind no block — the landing resolver's and the
    CI-fix dispatch's, which pin the same agent through the same
    `arm_repair_turn` — has repaired nobody's block and settles nothing.
    """
    if record_repair_outcome(orch.session, ticket, run, report, answered_a_block=answered_a_block):
        clear_what_the_block_left(orch.session, ticket, run)


def _classify_raw_failure(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    failure: str,
) -> None:
    """A failed run wrote no report, so its own failure decides the kind (749).

    The run already carries that kind: `run_state` classified it from the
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
    settle_run_block(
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
    # A fan-out attempt never owns its stage, whichever caller completes it (the
    # boot reaper passes the default True); `fanout_attempt_settle` says why.
    advance_workflow = advance_workflow and not is_fanout_attempt(orch.session, run.id)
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

    # Before the event, so a recorded completion means a finalized log: a process
    # killed between the two left the event's absence as the one sign, and
    # `final_runs_record_their_completion` repairs both from it (lg-workflow-integrity-3273).
    finalize_run_log_artifact(run, status=status, stderr=stderr)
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
    settle_fanout_attempt(orch.session, run, status=status, stdout=stdout, stderr=stderr)
    return run


def _apply_overrides_queued_behind(orch: OrchestrationService, ticket: Ticket) -> None:
    """The operator answered while this run held the ticket; their override waited for now."""
    if apply_queued_overrides(orch.session, orch, ticket):
        resume_orchestration(orch.session, ticket)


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
        message = f"Run completion failed: {exc}"
        block_run_stage(orch, ticket, run, instance, stages, message, halt_ticket=False)
        orch.session.add(ticket)
        orch.session.add(instance)
        orch.session.commit()
        # The tail of `complete_run` itself failed, so this is the last-ditch
        # settle; a repair turn re-armed from inside a broken completion would
        # run under a state nobody has finished writing. Recorded, not offered.
        settle_run_block(orch, ticket, run, instance, stages, message=message, repairable=False)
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


def _advance_clean_exit(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    report,
    instance,
    stages,
) -> Approval | None:
    """Settle a run whose CLI exited 0, returning any gate approval it created."""
    # Read before anything below clears what recorded the block: `set_stage_status`
    # clears `block_kind` as the cursor stage leaves BLOCKED and the
    # `blocking_issues` clear follows it, so by the time the repair arm runs the
    # ticket no longer says whether this turn was answering anything.
    answered_a_block = stage_has_an_outstanding_block(orch.session, ticket, run.stage_key)
    if report is None:
        # Fail closed: a clean CLI exit without a stage report used to advance
        # as pass (exit-code-only fallback). Gatekeepers that rejected in prose
        # but never emitted the sentinel — or whose MCP complete_stage call was
        # cancelled — then silently promoted bad work. Require an explicit
        # report before any agent stage can leave RUNNING.
        block_run_stage(
            orch, ticket, run, instance, stages, _MISSING_STAGE_REPORT, halt_ticket=True
        )
        # The most common non-work block there is, and until 802 the only block
        # branch that called neither half of the pair — it blocked and stopped.
        # The repair turn does not weaken the rule above: the stage is re-armed
        # to run AGAIN under the repair agent, which must emit its own report
        # like anyone else. Nothing here advances a missing report as a pass.
        settle_run_block(orch, ticket, run, instance, stages, message=_missing_report_evidence(run))
        return None

    # Commit the files land would refuse before this stage is marked done; a git failure blocks
    # *this* stage. Its hooks take minutes: no write lock may be held across them (849 s held).
    orch.session.commit()
    commit = commit_succeeded_run_worktree(orch.session, ticket, run)
    if commit.error:
        block_run_stage(orch, ticket, run, instance, stages, commit.error, halt_ticket=False)
        settle_run_block(orch, ticket, run, instance, stages, message=commit.error)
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
    # Last, with the stage's new status written and the block's fields clear:
    # the card closer reads the stage as it is now, and the rollup reads a child
    # that is no longer blocked.
    _note_repair_if_it_was_one(orch, ticket, run, report, answered_a_block=answered_a_block)
    return gate_approval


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


def _clean_exit_held(
    orch: OrchestrationService,
    ticket: Ticket,
    run: AgentRun,
    report: StageReport | None,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    stderr: str,
) -> StageReport | None:
    """The report to persist when a clean exit does not finish the stage, else None.

    The verdict on the work comes first; only a pass that stands is then judged by
    which files the run changed, and last by the checks the operator turned on.
    """
    held = pass_held(orch, ticket, run, report, instance, stages, stderr)
    if held is not None:
        return held
    held = scope_crossing_held(orch, ticket, run, report, instance, stages)
    if held is not None:
        tell_owner_of_breaks(orch.session, ticket, run)
        return held
    return rule_checks_held(orch, ticket, run, report, instance, stages)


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
    stop, report = stop_if_already_settled(orch, ticket, run, report, instance, stages, status)
    if stop:
        tool_pass_held(orch, ticket, run, instance, stages, status)
        return report

    gate_approval: Approval | None = None
    if settled_by_provider_refusal(
        orch, ticket, run, report, instance, stages, status=status, stdout=stdout, stderr=stderr
    ):
        pass
    elif settled_pessimistic_report(orch, ticket, run, report, instance, stages, stderr):
        pass
    elif report is None and rearmed_for_transient_retry(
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
        and (held := _clean_exit_held(orch, ticket, run, report, instance, stages, stderr))
        is not None
    ):
        report = held
    elif status == RunStatus.SUCCEEDED:
        gate_approval = _advance_clean_exit(orch, ticket, run, report, instance, stages)
    elif status == RunStatus.CANCELLED:
        # A stop is not a failure — leave the stage re-runnable with no inbox noise.
        ticket.blocking_issues = ""
        set_stage_status(ticket, instance, stages, run.stage_key, StageStatus.PENDING)
    else:
        failure = stderr[:2000] or "Agent run failed"
        block_run_stage(orch, ticket, run, instance, stages, failure, halt_ticket=False)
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
