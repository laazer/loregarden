"""Who answers a stage gate when a person need not: one rule, keyed on risk.

`signer_for_gate` is the only place that decides it. A gate needs a person when
what it asks, or what the ticket carries, is a person's to judge:

- the gate asks something beyond "may it proceed" (an authored question, an
  authority grant, a recheck), or a criterion settles at it as a person's
  judgment (`is_a_persons_gate`);
- the stage is one a person does (agentless, such as a playtest or an approval
  review), or the ticket's final gate, and neither the ticket's criteria check
  at HEAD nor its review kit answered for it;
- the stage produced a design plan and the run's `approve_design_plans` box
  was unticked: the operator asked to see the plan;
- something under the ticket was decided in a person's place
  (`decided_in_a_persons_place`), so a person reviews it before it proceeds.

Otherwise automation signs it. **How the ticket was run is not an input**
(lg-tickets-reach-2981): an initiative autopilot or an `auto_approve` run used to
sign "may it proceed" gates that a builtin run parked for a person. Over the 30
days to 2026-12-05, a person approved 120 such gates on agent stages and
rejected none; the 3 rejected gates were authored questions, which still wait.
The run mode now only decides how the sign-off is recorded.

`legacy-stage-sign-off` is what a pre-exit-actions `gate_required: true` became
(`migrations_exit_actions`): an operator-judgment "approve this stage" with no
particular question behind it. `operator-sign-off` is the same action under the
name the product-TDD template gave it (`versions/product_tdd_template`), so it
is read the same way: keying on one spelling parked every loremaker ticket's
Quality Gate for a person even when its criteria check had answered, and failed
that workspace's nightly canary at the timeout.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from loregarden.models.domain import (
    Approval,
    AutopilotAction,
    AutopilotEvent,
    InitiativePlan,
    OrchestrationRun,
    OrchestratorDecision,
    Ticket,
)
from loregarden.services.criteria_sign_off import (
    CriteriaBasis,
    criteria_basis,
    decided_in_a_persons_place,
    record_criteria_sign_off,
)
from loregarden.services.criterion_gate_stages import gate_of
from loregarden.services.design_plan_stages import is_design_plan_stage
from loregarden.services.exit_action_ledger import (
    gate_is_operator_judgment_only,
    read_gate_resolution,
)
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.person_gate import is_a_persons_gate
from loregarden.services.studio_routing import is_agentless_stage
from loregarden.services.unjudged_gates import nothing_to_judge, record_unjudged_sign_off
from loregarden.services.workflow_service import resolve_ticket_stages
from sqlmodel import Session, col, select

#: The action key `migrations_exit_actions.legacy_sign_off_action` writes.
LEGACY_SIGN_OFF_KEY = "legacy-stage-sign-off"
#: The same "approve this stage" action, as the product-TDD template names it.
TEMPLATE_SIGN_OFF_KEY = "operator-sign-off"
#: Every key that asks only "may this stage proceed".
STAGE_SIGN_OFF_KEYS = frozenset({LEGACY_SIGN_OFF_KEY, TEMPLATE_SIGN_OFF_KEY})

#: `Approval.resolved_by` for a gate the autopilot signed.
RESOLVED_BY_AUTOPILOT = "autopilot"

#: `Approval.resolved_by` for a gate an orchestration run signed.
RESOLVED_BY_AUTOMATION = "automation"

#: `Approval.resolved_by` for an agent stage's "may it proceed" gate that no run
#: mode signed: the gate policy, with nothing on the ticket a person must judge.
RESOLVED_BY_GATE_POLICY = "gate_policy"


def _gate_is_stage_sign_off_only(approval: Approval) -> bool:
    # The judgment-only check first: it reports an unreadable gate rather than raising.
    if not gate_is_operator_judgment_only(approval):
        return False
    actions = read_gate_resolution(approval).human_required_actions
    return all(action.action_key in STAGE_SIGN_OFF_KEYS for action in actions)


def automation_may_sign(session: Session, ticket: Ticket, approval: Approval) -> bool:
    """Whether this gate asks only "may it proceed", with no criterion waiting on a person.

    A criterion settled as a person's judgment is answered at this gate; a
    signature in their place would record an answer nobody gave.
    """
    return _gate_is_stage_sign_off_only(approval) and not is_a_persons_gate(
        session, ticket, approval.stage_key
    )


def self_and_ancestors(session: Session, ticket: Ticket) -> list[str]:
    """This ticket's id and its ancestors', nearest first; a cycle stops the walk."""
    ids = [ticket.id]
    parent_id = ticket.parent_ticket_id
    while parent_id and parent_id not in ids:
        ids.append(parent_id)
        parent = session.get(Ticket, parent_id)
        parent_id = parent.parent_ticket_id if parent else None
    return ids


def autopilot_driving(session: Session, ticket: Ticket) -> InitiativePlan | None:
    """The plan whose autopilot is on and dispatched this ticket or an ancestor of it.

    An ancestor counts because the autopilot dispatches a parent and its
    orchestration runs the children: lg-run-durability-679 ran test-design
    under its parent 469, which was the ticket the autopilot queued.
    """
    return session.exec(
        select(InitiativePlan)
        .join(
            AutopilotEvent, col(AutopilotEvent.initiative_id) == col(InitiativePlan.initiative_id)
        )
        .where(
            col(AutopilotEvent.ticket_id).in_(self_and_ancestors(session, ticket)),
            AutopilotEvent.action == AutopilotAction.DISPATCHED,
            col(InitiativePlan.autopilot).is_(True),
        )
    ).first()


def autopilot_may_sign_off(
    session: Session, ticket: Ticket, approval: Approval
) -> InitiativePlan | None:
    """The plan that signs this parked gate off, or None when it waits for a person.

    Whether it may be signed is `signer_for_gate`'s answer, the same one a run
    gets at the park; the plan only says this autopilot is the one to record it.
    """
    if signer_for_gate(session, ticket, None, approval) is None:
        return None
    return autopilot_driving(session, ticket)


class GateSignerKind(StrEnum):
    """Who, other than a person, may answer a stage gate."""

    #: An initiative autopilot that dispatched this ticket or an ancestor.
    AUTOPILOT = "autopilot"
    #: An orchestration run started with `auto_approve`.
    AUTO_APPROVE_RUN = "auto_approve_run"
    #: The ticket's criteria check, which answered for every criterion at the
    #: commit the ticket is at (`criteria_sign_off`).
    CRITERIA_CHECKED = "criteria_checked"
    #: The ticket's review kit, which says nothing in the change is a person's
    #: to judge and what proved it instead (`unjudged_gates`).
    NOTHING_TO_JUDGE = "nothing_to_judge"
    #: The gate policy itself: an agent stage's "may it proceed", with nothing
    #: on the ticket a person must judge, and no run mode to record it under.
    GATE_POLICY = "gate_policy"


@dataclass(frozen=True)
class GateSigner:
    """The automation that owns a gate, and the plan the record needs.

    `plan` rides along because `record_autopilot_sign_off` cannot write its
    `AutopilotEvent` without the initiative id; `basis` because
    `record_criteria_sign_off` names the check it signed on. Each is None for
    the other signers. `proof` is the kit's ``nothing_to_judge``, which
    `record_unjudged_sign_off` quotes, and "" for the others.
    """

    kind: GateSignerKind
    plan: InitiativePlan | None = None
    basis: CriteriaBasis | None = None
    proof: str = ""


def _held_for_a_person(
    session: Session, ticket: Ticket, orch_run: OrchestrationRun | None, stage_key: str
) -> bool:
    """Whether this stage's gate, with no evidence behind it, is a person's to sign.

    Two kinds of stage need evidence, never the bare policy: one a person does
    (agentless: a playtest, an approval review), and the ticket's final gate,
    which `criteria_sign_off` signs only on a criteria check at HEAD. A design
    plan is held when the run's `approve_design_plans` box was unticked: the
    operator asked to see the plan, which is a question, not a run mode.
    """
    _, stages = resolve_ticket_stages(session, ticket)
    stage = next((s for s in stages if s.key == stage_key), None)
    if stage is None:
        return False
    final_gate = gate_of(stages)
    if is_agentless_stage(stage) or (final_gate is not None and final_gate.key == stage_key):
        return True
    return (
        orch_run is not None and not orch_run.approve_design_plans and is_design_plan_stage(stage)
    )


def _evidence_signer(session: Session, ticket: Ticket, approval: Approval) -> GateSigner | None:
    """A signer whose evidence answers for the stage: the criteria check, or the kit."""
    basis = criteria_basis(session, ticket, approval)
    if basis is not None:
        return GateSigner(kind=GateSignerKind.CRITERIA_CHECKED, basis=basis)
    proof = nothing_to_judge(session, ticket)
    if proof:
        return GateSigner(kind=GateSignerKind.NOTHING_TO_JUDGE, proof=proof)
    return None


def _run_mode_signer(
    session: Session, ticket: Ticket, orch_run: OrchestrationRun | None
) -> GateSigner:
    """How a sign-off the policy allowed is recorded; never whether it is allowed."""
    plan = autopilot_driving(session, ticket)
    if plan is not None:
        return GateSigner(kind=GateSignerKind.AUTOPILOT, plan=plan)
    if orch_run is not None and orch_run.auto_approve:
        return GateSigner(kind=GateSignerKind.AUTO_APPROVE_RUN)
    return GateSigner(kind=GateSignerKind.GATE_POLICY)


def signer_for_gate(
    session: Session, ticket: Ticket, orch_run: OrchestrationRun | None, approval: Approval
) -> GateSigner | None:
    """The one rule deciding who may sign *this* approval, or None for a person.

    The single place that question is answered, because two copies of it drift
    and the drift is invisible: one call site would sign a gate the other parks
    on. `run_completion`, `subtree_auto_run` and `orchestration_capacity` all
    read this rather than recomputing it. The module docstring states the rule.

    ``orch_run`` and the initiative autopilot only choose how an allowed
    sign-off is recorded (`_run_mode_signer`): the same ticket at the same gate
    gets the same answer however it was dispatched. The answer is still per
    park, which is what lets the run-scoped capacity lease be held across the
    parks automation will resolve and given back at the ones it will not
    (lg-machine-resource-1923).
    """
    if not automation_may_sign(session, ticket, approval):
        return None
    evidence = _evidence_signer(session, ticket, approval)
    if evidence is not None:
        return evidence
    if _held_for_a_person(session, ticket, orch_run, approval.stage_key):
        return None
    if decided_in_a_persons_place(session, ticket):
        return None
    return _run_mode_signer(session, ticket, orch_run)


def record_sign_off(
    session: Session,
    ticket: Ticket,
    orch_run: OrchestrationRun | None,
    approval: Approval,
    signer: GateSigner,
) -> None:
    """Record, on the history, which signer approved ``approval`` in a person's place."""
    if signer.plan is not None:
        record_autopilot_sign_off(session, ticket, signer.plan, approval)
    elif signer.basis is not None:
        record_criteria_sign_off(session, ticket, approval, signer.basis)
    elif signer.proof:
        record_unjudged_sign_off(session, ticket, approval, signer.proof)
    elif signer.kind is GateSignerKind.AUTO_APPROVE_RUN and orch_run is not None:
        record_auto_approve_sign_off(session, ticket, orch_run, approval)
    else:
        record_gate_policy_sign_off(session, ticket, approval)


def record_gate_policy_sign_off(session: Session, ticket: Ticket, approval: Approval) -> None:
    """Say in the ticket history that the gate policy, not a person, approved."""
    approval.resolved_by = RESOLVED_BY_GATE_POLICY
    session.add(approval)
    record_orchestrator_decision(
        session,
        ticket,
        decision=OrchestratorDecision.APPROVED_LEGACY_SIGN_OFF,
        stage_key=approval.stage_key,
        reason=(
            f"Approved the '{approval.stage_key}' stage gate: it asks only whether the "
            "agent's stage may proceed, no criterion waits on a person there, and nothing "
            "under this ticket was decided in a person's place."
        ),
        evidence={"approval_id": approval.id},
    )
    session.commit()


def record_auto_approve_sign_off(
    session: Session, ticket: Ticket, orch_run: OrchestrationRun, approval: Approval
) -> None:
    """Say in the ticket history that the auto-approve run, not a person, approved."""
    approval.resolved_by = RESOLVED_BY_AUTOMATION
    approval.resolving_orchestration_run_id = orch_run.id
    session.add(approval)
    record_orchestrator_decision(
        session,
        ticket,
        decision=OrchestratorDecision.APPROVED_LEGACY_SIGN_OFF,
        stage_key=approval.stage_key,
        reason=(
            f"Approved the '{approval.stage_key}' stage gate on the run's behalf: it asks "
            "only whether the stage may proceed and nothing on the ticket is a person's to "
            "judge. Author a question on the gate to have it asked."
        ),
        evidence={"orchestration_run_code": orch_run.run_code, "approval_id": approval.id},
    )
    session.commit()


def record_autopilot_sign_off(
    session: Session, ticket: Ticket, plan: InitiativePlan, approval: Approval
) -> None:
    """Say on the ticket and in the autopilot log that the autopilot, not a person, approved."""
    approval.resolved_by = RESOLVED_BY_AUTOPILOT
    session.add(approval)
    session.add(
        AutopilotEvent(
            initiative_id=plan.initiative_id,
            action=AutopilotAction.SIGNED_OFF,
            ticket_id=ticket.id,
            detail=f"approved the '{approval.stage_key}' stage gate",
        )
    )
    record_orchestrator_decision(
        session,
        ticket,
        decision=OrchestratorDecision.APPROVED_LEGACY_SIGN_OFF,
        stage_key=approval.stage_key,
        reason=(
            f"The autopilot approved the '{approval.stage_key}' stage gate on work it "
            "started: it asks only whether the stage may proceed and nothing on the ticket "
            "is a person's to judge. Author a question on the gate to have it asked."
        ),
        evidence={"initiative_id": plan.initiative_id, "approval_id": approval.id},
    )
    session.commit()
