"""Workflow-gate approvals: raising them, and what approving one may complete.

Approving a `WORKFLOW_GATE` marks its stage DONE. That is the right answer for
a human gate (exit actions that need a person) and for a sign-off raised after
an agent stage ran with unresolved exit actions. It is the wrong answer for an
agent stage nothing has run: the approval then records review work that never
happened, and the workflow carries on as if it had.

The built-in driver already refuses to open a human gate on a stage that has an
agent (`OrchestrationService.enter_human_gate`). The MCP `request_approval` path
did not, and on blobert ticket 26 an external driver raised a gate on the
three-reviewer `script_review` stage, a person approved it, and the ticket
reached `ac_gate` with zero reviewer runs. Same rule, every path.
"""

from __future__ import annotations

import json

from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    ExitActionGateLedger,
    RunStatus,
    StageStatus,
    Ticket,
    WorkflowStageDef,
)
from loregarden.services.approval_requests import raise_card
from loregarden.services.criteria_sign_off import held_gate_note, latest_criteria_check
from loregarden.services.criterion_review import gate_criteria_lines
from loregarden.services.exit_action_ledger import outstanding_exit_actions
from loregarden.services.exit_actions import (
    allowed_resolution_actions,
    resolve_exit_actions,
)
from loregarden.services.gates.gate_checklist import expand_gate_checklist_for_ticket
from loregarden.services.named_test_ids import unrerun_lines, unrerun_note
from loregarden.services.studio_routing import is_agentless_stage, ticket_stage_definition
from loregarden.services.workflow_service import resolve_ticket_stages, workflow_instance_for
from loregarden.services.workflow_state import set_stage_status
from sqlmodel import Session, col, select


def build_gate_impact(session: Session, ticket: Ticket, stage_name: str, *, stage_key: str) -> str:
    """The card a person signs this gate from.

    Everything a person must read goes **above** `gate_criteria_lines`' output:
    `impactWithoutCriteria` (client/src/utils/approvalCriteria.ts) cuts the
    impact at the "Acceptance criteria:" heading for the Approvals tab, which
    is the surface the gate is signed from, so a block appended after it is
    invisible on exactly the surface it is for. That is why the unrerun gap and
    the held-gate note both come first.
    """
    lines = [f"Stage '{stage_name}' requires human sign-off before completion."]
    lines.append(f"What's being tested: {ticket.title}")
    if ticket.description.strip():
        lines.append(ticket.description.strip())
    lines.extend(_unrerun_block(session, ticket, stage_key))
    lines.extend(_held_note_block(session, ticket))
    lines.extend(gate_criteria_lines(session, ticket))
    return "\n".join(lines)


def _unrerun_block(session: Session, ticket: Ticket, stage_key: str) -> list[str]:
    """The tests this stage's criteria check never reran, named by file, or nothing.

    Read straight off the newest `CRITERIA_CHECKED` decision rather than
    through `criteria_basis`, which returns None in precisely the cases a
    *person* signs the gate (see `latest_criteria_check`). Nothing at all when
    the check left nothing unrerun, and nothing for a gate stage that has no
    check of its own: a report of no gap must not read as a gap report.
    """
    basis = latest_criteria_check(session, ticket, stage_key)
    if basis is None or not basis.not_rerun_ids:
        return []
    return ["", unrerun_note(basis.not_rerun_ids), "", *unrerun_lines(basis.not_rerun_ids)]


def _held_note_block(session: Session, ticket: Ticket) -> list[str]:
    """The decisions that kept this gate from signing itself, or nothing."""
    note = held_gate_note(session, ticket)
    return ["", note] if note else []


def create_workflow_gate_approval(
    session: Session,
    ticket: Ticket,
    stage_key: str,
    stage_name: str,
    *,
    stage_def: WorkflowStageDef | None = None,
    snapshot: dict | None = None,
    human_required_actions: list | None = None,
    settled_action_keys: list[str] | None = None,
    run_id: str | None = None,
    title: str = "",
    impact: str = "",
) -> Approval | None:
    """Create one pending gate for unresolved exit actions, or None when none remain.

    ``settled_action_keys`` is what the run that raised the gate (and its
    continuation chain) already settled; it rides on the gate so the
    continuation this gate may schedule does not re-run or re-ask it.
    """
    if human_required_actions is None:
        resolution = resolve_exit_actions(stage_def, snapshot)
        human_required_actions = resolution.human_required_actions
    if not human_required_actions:
        return None
    # At most one pending workflow-gate approval per stage.
    existing = session.exec(
        select(Approval).where(
            Approval.ticket_id == ticket.id,
            Approval.stage_key == stage_key,
            Approval.status == ApprovalStatus.PENDING,
            Approval.kind == ApprovalKind.WORKFLOW_GATE,
        )
    ).first()
    if existing:
        return existing
    checklist = expand_gate_checklist_for_ticket(
        session, ticket, list(stage_def.checklist) if stage_def else []
    )
    allowed = allowed_resolution_actions(list(human_required_actions))
    approval = Approval(
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        kind=ApprovalKind.WORKFLOW_GATE,
        run_id=run_id,
        title=title or f"Resolve {stage_name} exit actions",
        level="high" if ticket.priority == 1 else "medium",
        stage_key=stage_key,
        impact=impact or build_gate_impact(session, ticket, stage_name, stage_key=stage_key),
        checklist_json=json.dumps(checklist),
        tool_input_json=json.dumps(
            {
                "human_required_actions": [
                    action.model_dump(mode="json") for action in human_required_actions
                ],
                "allowed_actions": [action.value for action in allowed],
            }
        ),
        response_json=ExitActionGateLedger(
            settled_action_keys=list(settled_action_keys or [])
        ).model_dump_json(),
        status=ApprovalStatus.PENDING,
    )
    return raise_card(session, approval)


#: Where an agent goes for what this tool is not: a person's go-ahead on an
#: irreversible or outward action. Four implement rounds on 782 asked here for a
#: force-push, were refused, and blocked again on a spec that named this tool.
OPERATION_AUTHORIZATION_ROUTE = (
    "To ask a person to authorize an action (a force-push, publishing a ref, opening "
    "or closing a pull request), end the run blocked with blocked_kind 'decision' and "
    "put the exact command in an option; the person's pick comes back as the "
    "'Decision — <stage>' artifact and is the authorization."
)


def gate_would_skip_work(session: Session, ticket: Ticket, stage: WorkflowStageDef) -> str:
    """Why approving a gate on `stage` would complete work nothing did, or "".

    A stage is safe to sign off when it has no agent (a person is the stage) or
    when an agent run for it has already succeeded on this ticket (the sign-off
    comes after the work, as unresolved exit actions raise it). Otherwise the approval
    would stand in for the run, and the message names the two honest moves.
    """
    if is_agentless_stage(stage):
        return ""
    ran = session.exec(
        select(AgentRun.id).where(
            AgentRun.ticket_id == ticket.id,
            AgentRun.stage_key == stage.key,
            AgentRun.status == RunStatus.SUCCEEDED,
        )
    ).first()
    if ran:
        return ""
    return (
        f"Stage '{stage.key}' has agents and none has succeeded on this ticket; "
        "approving a gate here would mark the stage done with no work behind it. "
        "Run it (start_stage; begin_external_stage from an external driver, which "
        "fans out a parallel stage's members) or waive it with a reason (skip_stage). "
        + OPERATION_AUTHORIZATION_ROUTE
    )


def _latest_succeeded_run(session: Session, ticket: Ticket, stage_key: str) -> AgentRun | None:
    return session.exec(
        select(AgentRun)
        .where(
            AgentRun.ticket_id == ticket.id,
            AgentRun.stage_key == stage_key,
            AgentRun.status == RunStatus.SUCCEEDED,
        )
        .order_by(col(AgentRun.created_at).desc())
    ).first()


def gate_on_orchestrator_pass(
    session: Session, ticket: Ticket, stage: WorkflowStageDef
) -> Approval | None:
    """The gate an orchestrator's ``complete_stage`` pass must raise, or None.

    An orchestrator can pass a stage that no agent run of its own completed —
    an external driver advancing a gate stage directly. Advancing then skipped
    every exit action, so an operator-judgment stage finished with nobody
    asked. The stage's outstanding actions are resolved here exactly as
    `request_exit_action_gate` resolves them; a pending gate already raised
    for the stage is returned rather than duplicated.
    """
    run = _latest_succeeded_run(session, ticket, stage.key)
    outstanding, settled = outstanding_exit_actions(session, run, stage)
    if not outstanding:
        return None
    # A person's approval would finish an agent stage no agent ran; refuse the
    # pass rather than open a gate nobody may approve.
    reason = gate_would_skip_work(session, ticket, stage)
    if reason:
        raise ValueError(reason)
    return create_workflow_gate_approval(
        session,
        ticket,
        stage.key,
        stage.name,
        stage_def=stage,
        human_required_actions=outstanding,
        settled_action_keys=settled,
        run_id=run.id if run is not None else None,
    )


def _assigned_but_unattested(run: AgentRun | None, settled: list[str]) -> list[str]:
    """Actions the run's agent was given that no passing report has confirmed."""
    if run is None:
        return []
    assigned = json.loads(run.assigned_exit_action_keys_json or "[]")
    completed = set(json.loads(run.completed_exit_action_keys_json or "[]")) | set(settled)
    return [key for key in assigned if key not in completed]


def request_exit_action_gate(
    session: Session,
    ticket: Ticket,
    stage_key: str,
    *,
    title: str = "",
    impact: str = "",
) -> Approval:
    """A gate asked for over MCP, raised from the stage's exit actions — never blank.

    An agent may ask a person to look at a stage, but what the person may do is
    the resolver's call, not the caller's: the gate lists the stage's
    outstanding exit actions against the latest successful run, and is refused
    while that run's assigned actions lack a passing report — run completion
    raises a gate only after one. A stage with nothing outstanding has
    nothing to approve, and a blank gate is refused rather than opened, because
    approving one would mark the stage done on no one's evidence.
    """
    stage = ticket_stage_definition(session, ticket, stage_key)
    if stage is None:
        raise ValueError(f"Unknown stage key: {stage_key}")
    reason = gate_would_skip_work(session, ticket, stage)
    if reason:
        raise ValueError(reason)
    run = _latest_succeeded_run(session, ticket, stage.key)
    outstanding, settled = outstanding_exit_actions(session, run, stage)
    unattested = _assigned_but_unattested(run, settled)
    if unattested:
        # Run completion opens a gate only after a passing report; asking for one
        # after a run that did not pass would let a person's approval finish the
        # stage over actions its agent was given and never confirmed.
        raise ValueError(
            f"Stage '{stage.key}' assigned {', '.join(unattested)} to its agent, and no "
            "passing report attests them. A gate cannot stand in for that work: re-run "
            "the stage."
        )
    if not outstanding:
        raise ValueError(
            f"Stage '{stage.key}' has no unresolved exit actions, so there is nothing for a "
            "person to approve. Finish it with complete_stage; a gate lists the exit actions "
            "a person must resolve. " + OPERATION_AUTHORIZATION_ROUTE
        )
    approval = create_workflow_gate_approval(
        session,
        ticket,
        stage.key,
        stage.name,
        stage_def=stage,
        human_required_actions=outstanding,
        settled_action_keys=settled,
        run_id=run.id if run is not None else None,
        title=title,
        impact=impact,
    )
    if approval is None:
        raise ValueError(f"Stage '{stage.key}' raised no gate")
    instance = workflow_instance_for(session, ticket.id)
    _, stages = resolve_ticket_stages(session, ticket)
    if instance is not None and stages:
        set_stage_status(ticket, instance, stages, stage.key, StageStatus.AWAITING)
        session.add(instance)
        session.add(ticket)
        session.commit()
    return approval
