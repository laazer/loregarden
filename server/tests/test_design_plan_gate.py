"""The orchestrator signs off a design plan by default; a person can take it back.

Before 746 a plan flowed from `plan-synthesis` / `ui-design` straight into
`implement`: no live template gated a design stage. Migration 0133 makes the
review point exist; the run's `approve_design_plans` dial (on by default,
off from the run modal) decides whether the run or a person sits at it.
`auto_approve` still signs off every gate, as it always has.
"""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from loregarden.db.migrations_design_plan_gate import (
    DESIGN_PLAN_STAGES,
    m_design_plan_gates,
)
from loregarden.mcp.ux_answers_tools import HANDLERS as UX_ANSWERS_HANDLERS
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    ExitActionResolution,
    OrchestrationRun,
    OrchestrationRunStatus,
    ParallelAgentSpec,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowExitAction,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
)
from loregarden.services.design_plan_gate import is_design_plan_stage, orchestrator_may_sign_off
from loregarden.services.exit_actions import resolve_exit_actions
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.subtree_auto_run import resolve_gate_if_permitted
from loregarden.services.workflow_state import initial_stages_json
from sqlalchemy import text
from sqlmodel import Session, select
from tests.history_helpers import decision_kinds

record_ux_answers = UX_ANSWERS_HANDLERS["loregarden_record_ux_answers"]

DESIGN = WorkflowStageDef.model_validate(
    {
        "key": "ui-design",
        "name": "UI design",
        "order": 1,
        "agent_id": "ui-design-decision",
        "exit_actions_enabled": True,
        "exit_actions": [
            {
                "key": "legacy-stage-sign-off",
                "label": "Approve UI design completion",
                "requirement": {
                    "kind": "operator_judgment",
                    "decision_prompt": "Approve completion of stage 'UI design'.",
                },
            }
        ],
    }
)
PLAN = WorkflowStageDef(
    key="plan",
    name="Plan",
    order=2,
    stage_type="parallel",
    parallel_agents=[ParallelAgentSpec(agent_id="planner", skill_name="plan-simplest")],
)
IMPLEMENT = WorkflowStageDef.model_validate(
    {
        "key": "implement",
        "name": "Implement",
        "order": 3,
        "agent_id": "backend_implementer",
        "exit_actions_enabled": True,
        "exit_actions": [
            {
                "key": "legacy-stage-sign-off",
                "label": "Approve Implement completion",
                "requirement": {
                    "kind": "operator_judgment",
                    "decision_prompt": "Approve completion of stage 'Implement'.",
                },
            }
        ],
    }
)
STAGES = [
    DESIGN,
    PLAN,
    IMPLEMENT,
    WorkflowStageDef(key="done", name="Done", order=4, terminal=True),
]


def _run(approve_design_plans: bool, *, auto_approve: bool = False) -> OrchestrationRun:
    return OrchestrationRun(
        run_code=f"orch_{uuid4().hex[:6]}",
        ticket_id="t",
        workspace_id="w",
        approve_design_plans=approve_design_plans,
        auto_approve=auto_approve,
        status=OrchestrationRunStatus.RUNNING,
    )


def test_which_stages_are_design_plans():
    assert is_design_plan_stage(DESIGN)
    assert is_design_plan_stage(PLAN)  # the planner as a parallel member
    assert not is_design_plan_stage(IMPLEMENT)


@pytest.mark.parametrize(
    ("stage", "flag", "auto", "expected"),
    [
        (DESIGN, True, False, True),
        (DESIGN, False, False, False),
        (IMPLEMENT, True, False, False),
        (IMPLEMENT, False, True, False),  # auto_approve never bypasses human gates
    ],
)
def test_who_may_sign_off(stage, flag, auto, expected):
    assert (
        orchestrator_may_sign_off(_run(flag, auto_approve=auto), stage, auto_approve=auto)
        is expected
    )


@pytest.fixture(name="gated")
def gated_fixture(db_session: Session, tmp_path):
    """A ticket parked at the design stage's sign-off gate under a live run."""
    workspace = Workspace(slug=f"dpg-{uuid4()}", name="DPG", repo_path=str(tmp_path))
    db_session.add(workspace)
    db_session.commit()
    db_session.refresh(workspace)
    template = WorkflowTemplate(
        slug=f"dpg-tpl-{uuid4()}",
        name="DPG",
        stages_json=json.dumps([s.model_dump(mode="json") for s in STAGES]),
        transitions_json="[]",
    )
    db_session.add(template)
    db_session.commit()
    db_session.refresh(template)
    ticket = Ticket(
        external_id=f"dpg-{uuid4()}",
        workspace_id=workspace.id,
        title="Plan it",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key=DESIGN.key,
        workflow_stage_status=StageStatus.AWAITING,
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)
    db_session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            current_stage_key=DESIGN.key,
            stages_json=initial_stages_json(STAGES),
        )
    )
    db_session.commit()

    def park(stage_key: str, *, approve_design_plans: bool) -> tuple[OrchestrationRun, Approval]:
        run = OrchestrationRun(
            run_code=f"orch_{uuid4().hex[:6]}",
            ticket_id=ticket.id,
            workspace_id=workspace.id,
            approve_design_plans=approve_design_plans,
            status=OrchestrationRunStatus.RUNNING,
        )
        # Design-plan sign-off is raised after the stage agent has already
        # succeeded (run_completion → exit-action gate). Seed that run so
        # ApprovalService.resolve does not refuse the gate as skipping work.
        agent_run = AgentRun(
            run_code=f"run_{uuid4().hex[:6]}",
            ticket_id=ticket.id,
            workspace_id=workspace.id,
            agent_id="ui-design-decision",
            stage_key=stage_key,
            status=RunStatus.SUCCEEDED,
        )
        approval = Approval(
            ticket_id=ticket.id,
            workspace_id=workspace.id,
            kind=ApprovalKind.WORKFLOW_GATE,
            stage_key=stage_key,
            status=ApprovalStatus.PENDING,
            title="sign off",
            tool_input_json=json.dumps(
                {
                    "human_required_actions": [
                        {
                            "action_key": "legacy-stage-sign-off",
                            "action_label": "Approve completion",
                            "requirement": {
                                "kind": "operator_judgment",
                                "decision_prompt": "Approve completion of stage.",
                            },
                            "reason_code": "operator_judgment_required",
                            "reason": "Operator judgment required.",
                            "resolution_mode": "approve",
                        }
                    ],
                    "allowed_actions": ["approve", "reject"],
                }
            ),
        )
        db_session.add_all([run, agent_run, approval])
        db_session.commit()
        db_session.refresh(run)
        db_session.refresh(approval)
        return run, approval

    return ticket, park


def test_the_run_signs_off_a_design_plan_and_says_so(db_session, gated):
    ticket, park = gated
    run, approval = park(DESIGN.key, approve_design_plans=True)

    assert resolve_gate_if_permitted(db_session, ticket, run, DESIGN, auto_approve=False)

    db_session.refresh(approval)
    assert approval.status is ApprovalStatus.APPROVED
    assert approval.resolved_by == "automation"
    assert approval.resolving_orchestration_run_id == run.id
    assert decision_kinds(db_session, ticket.id) == ["approved_design_plan"]
    # Nothing is left pending, so a second pass resolves nothing.
    assert resolve_gate_if_permitted(db_session, ticket, run, DESIGN, auto_approve=False) is False


def test_unticked_the_gate_waits_for_a_person(db_session, gated):
    ticket, park = gated
    run, approval = park(DESIGN.key, approve_design_plans=False)

    assert resolve_gate_if_permitted(db_session, ticket, run, DESIGN, auto_approve=False) is False

    db_session.refresh(approval)
    assert approval.status is ApprovalStatus.PENDING
    assert decision_kinds(db_session, ticket.id) == []


def test_the_flag_never_touches_another_gate(db_session, gated):
    ticket, park = gated
    run, approval = park(IMPLEMENT.key, approve_design_plans=True)

    assert not resolve_gate_if_permitted(db_session, ticket, run, IMPLEMENT, auto_approve=False)

    db_session.refresh(approval)
    assert approval.status is ApprovalStatus.PENDING


def test_auto_approve_does_not_bypass_a_non_design_gate(db_session, gated):
    """AC-6: auto_approve never resolves human-required exit actions."""
    ticket, park = gated
    run, approval = park(IMPLEMENT.key, approve_design_plans=True)

    assert not resolve_gate_if_permitted(db_session, ticket, run, IMPLEMENT, auto_approve=True)

    db_session.refresh(approval)
    assert approval.status is ApprovalStatus.PENDING
    assert decision_kinds(db_session, ticket.id) == []


_PASS_REPORT = (
    "done\n<<<LOREGARDEN_STAGE_REPORT>>>\n"
    + json.dumps({"status": "pass", "confidence": 0.9})
    + "\n<<<END_STAGE_REPORT>>>\n"
)


@pytest.mark.parametrize("flag", [True, False])
def test_the_post_run_gate_follows_the_flag(db_session, gated, flag):
    """The path a real exit_actions_enabled stage takes: the run succeeds,
    run_completion raises the sign-off, and the parent run's dial decides."""
    ticket, _ = gated
    ticket.workflow_stage_status = StageStatus.RUNNING
    parent = OrchestrationRun(
        run_code=f"orch_{uuid4().hex[:6]}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        approve_design_plans=flag,
        status=OrchestrationRunStatus.RUNNING,
    )
    db_session.add_all([ticket, parent])
    db_session.commit()
    db_session.refresh(parent)
    run = AgentRun(
        run_code=f"r_{uuid4().hex[:6]}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id=DESIGN.agent_id,
        stage_key=DESIGN.key,
        status=RunStatus.RUNNING,
        orchestration_run_id=parent.id,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    # A design pass carries the UX answers its PR needs; one without them is
    # rework, not a pass to sign off (`ux_answers.missing_ux_answers`).
    record_ux_answers(
        db_session,
        {
            "ticket_id": ticket.external_id,
            "no_change_reason": "Design-plan gate fixture; no surface is changed here",
        },
    )

    OrchestrationService(db_session).complete_run(
        run, status=RunStatus.SUCCEEDED, stdout=_PASS_REPORT
    )

    gate = db_session.exec(
        select(Approval).where(Approval.ticket_id == ticket.id, Approval.stage_key == DESIGN.key)
    ).one()
    expected = ApprovalStatus.APPROVED if flag else ApprovalStatus.PENDING
    assert gate.status is expected
    assert decision_kinds(db_session, ticket.id) == (["approved_design_plan"] if flag else [])
    # The run signed it, so the row says so: an unnamed resolver reads as a
    # person in the inbox, and the intervention metric would count it as one.
    assert gate.resolved_by == ("automation" if flag else "")
    assert gate.resolving_orchestration_run_id == (parent.id if flag else None)


def _live_shapes() -> list[dict]:
    """The stage keys 0133 targets, as the live templates spell them."""
    return [
        {"key": "plan-synthesis", "name": "Plan synthesis", "order": 1, "agent_id": "planner"},
        {"key": "ui-design", "name": "UI Design", "order": 2, "agent_id": "ui-design-decision"},
        {"key": "implement", "name": "Implement", "order": 3, "agent_id": "backend_implementer"},
    ]


def test_migration_gates_the_live_templates_and_their_drafts(isolated_db):
    slug = "studio-loregarden-tdd-v3"
    with Session(isolated_db) as session:
        session.add(
            WorkflowTemplate(
                id="tpl", slug=slug, name="v3", stages_json=json.dumps(_live_shapes()), version=3
            )
        )
        session.execute(
            text(
                "INSERT INTO studio_workflows (id, slug, name, description, stages_json, "
                "transitions_json, created_at, updated_at) VALUES ('d', :s, 'v3', '', :st, '[]', "
                "'2026-01-01', '2026-01-01')"
            ),
            {"s": slug, "st": json.dumps(_live_shapes())},
        )
        session.commit()

    with isolated_db.begin() as conn:
        m_design_plan_gates(conn)
        m_design_plan_gates(conn)  # append-only migrations are re-runnable

    with Session(isolated_db) as session:
        live = session.exec(select(WorkflowTemplate).where(WorkflowTemplate.slug == slug)).one()
        gated = {s["key"] for s in json.loads(live.stages_json) if s.get("exit_actions_enabled")}
        assert gated == set(DESIGN_PLAN_STAGES[slug])
        assert live.version == 4  # bumped once, not twice
        draft = session.execute(
            text("SELECT stages_json FROM studio_workflows WHERE slug=:s"), {"s": slug}
        ).scalar_one()
        assert {s["key"] for s in json.loads(draft) if s.get("exit_actions_enabled")} == gated


_AUTHORITY = {"kind": "authority", "authority_scope": "git.force_push"}
_RECHECK = {"kind": "runtime_capability", "capability_id": "ci.status"}


@pytest.mark.parametrize("requirement", [_AUTHORITY, _RECHECK], ids=["authority", "recheck"])
def test_a_design_plan_gate_that_asks_more_than_a_decision_waits_for_a_person(
    db_session, gated, requirement
):
    """The design-plan flag answers operator judgment only, never a grant or a recheck."""
    ticket, park = gated
    run, approval = park(DESIGN.key, approve_design_plans=True)
    stage = DESIGN.model_copy(
        update={
            "exit_actions": [
                *DESIGN.exit_actions,
                WorkflowExitAction.model_validate(
                    {"key": "more", "label": "More", "requirement": requirement}
                ),
            ]
        }
    )
    resolution = resolve_exit_actions(stage, None)
    approval.tool_input_json = ExitActionResolution(
        human_required_actions=resolution.human_required_actions,
        allowed_actions=resolution.allowed_actions,
    ).model_dump_json()
    db_session.add(approval)
    db_session.commit()

    assert not resolve_gate_if_permitted(db_session, ticket, run, DESIGN, auto_approve=False)

    db_session.refresh(approval)
    assert approval.status is ApprovalStatus.PENDING
    assert decision_kinds(db_session, ticket.id) == []
