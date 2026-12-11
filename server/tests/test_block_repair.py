"""The orchestrator's one repair turn on a block an agent can clear (750).

Before this, a `harness` or `work` block stopped the ticket until a person
asked what happened, asked for a fix, and requeued by hand. Now the blocked
stage is re-armed with the `repair` agent pinned and the loop re-runs it
inline; the rerun passing is the fix. A decision never gets a repair turn —
the agent that hit it already knows the options — and a repair that blocks
goes to a person with the kind it named. Never a second repair.
"""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.agents.registry import REPAIR_AGENT_ID
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    BlockKind,
    OrchestrationRun,
    OrchestrationRunStatus,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
)
from loregarden.services.block_settlement import settle_block
from loregarden.services.builtin_orchestrator import BuiltinOrchestrator
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_profile import OrchestrationProfile
from loregarden.services.pre_spawn_failure_invariant import BLOCKS_TAKE_THEIR_FAILED_RUNS_KIND
from loregarden.services.runs.run_failure import (
    CHECKOUT_FAILED_PREFIX,
    SPAWN_FAILED_PREFIX,
    WORKSPACE_MISSING_PREFIX,
)
from loregarden.services.workflow_state import initial_stages_json
from loregarden.testing.factories import DEFAULT_CRITERIA, serialize_criteria
from sqlmodel import Session, select
from tests.history_helpers import decision_kinds, decision_payloads
from tests.source_ast import parse_path

IMPLEMENT = "implement"
REVIEW = "review"
WORKER = "implementation_frontend"
REVIEWER = "architecture_reviewer"


def _report(status: str, *, kind: str | None = None, options: list[str] | None = None) -> str:
    payload: dict = {"status": status, "confidence": 0.9, "reroute_context": "the block text"}
    if kind:
        payload["blocked_kind"] = kind
    if options:
        payload["options"] = options
    return f"<<<LOREGARDEN_STAGE_REPORT>>>\n{json.dumps(payload)}\n<<<END_STAGE_REPORT>>>\n"


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session) -> Ticket:
    ws = Workspace(slug=f"repair-{uuid4()}", name="Repair", repo_path="/nonexistent/repair-repo")
    db_session.add(ws)
    db_session.commit()
    db_session.refresh(ws)
    stages = [
        WorkflowStageDef(key=IMPLEMENT, name="Implement", order=1, agent_id=WORKER),
        # A non-terminal stage after implement, so implement has an exit gate.
        WorkflowStageDef(key=REVIEW, name="Review", order=2, agent_id=REVIEWER),
        WorkflowStageDef(key="done", name="Done", order=3, terminal=True),
    ]
    template = WorkflowTemplate(
        slug=f"repair-tpl-{uuid4()}",
        name="Repair",
        stages_json=json.dumps([s.model_dump(mode="json") for s in stages]),
        transitions_json=json.dumps(
            [
                {"from": IMPLEMENT, "to": REVIEW, "when": "pass"},
                {"from": REVIEW, "to": "done", "when": "pass"},
            ]
        ),
    )
    db_session.add(template)
    db_session.commit()
    db_session.refresh(template)
    ticket = Ticket(
        external_id=f"repair-{uuid4()}",
        workspace_id=ws.id,
        title="Repair me",
        state=TicketState.BACKLOG,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key=IMPLEMENT,
        # A leaf with no acceptance criteria is held at every work driver
        # (lg-work-model-2853 AC1), and the lane suites that reuse these
        # fixtures are about repairing a held lane, not about the start hold, so
        # the ticket says it is runnable work.
        acceptance_criteria_json=serialize_criteria(DEFAULT_CRITERIA),
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)
    db_session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            current_stage_key=IMPLEMENT,
            stages_json=initial_stages_json(stages),
        )
    )
    db_session.commit()
    return ticket


Outcome = tuple[RunStatus, str, str]


def _script(monkeypatch, outcomes: dict[str, Outcome | list[Outcome]]) -> list[str]:
    """Fake the executor: each agent id gets (status, stdout, stderr), or a list
    consumed in order (the last repeats). Records who ran."""
    dispatched: list[str] = []
    queues: dict[str, list[Outcome]] = {
        agent: list(o) if isinstance(o, list) else [o] for agent, o in outcomes.items()
    }
    queues.setdefault(REVIEWER, [(RunStatus.SUCCEEDED, _report("pass"), "")])

    def fake_execute(self, run: AgentRun, worker_ticket: Ticket, **kwargs):
        dispatched.append(run.agent_id)
        queue = queues[run.agent_id]
        status, stdout, stderr = queue.pop(0) if len(queue) > 1 else queue[0]
        # The real executor settles the run itself; so must the fake.
        return OrchestrationService(self.session).complete_run(
            run, status=status, stdout=stdout, stderr=stderr
        )

    monkeypatch.setattr(CliAgentExecutor, "execute", fake_execute)
    return dispatched


def _runs(session: Session, ticket: Ticket) -> list[AgentRun]:
    return list(
        session.exec(
            select(AgentRun).where(AgentRun.ticket_id == ticket.id).order_by(AgentRun.created_at)
        ).all()
    )


def test_a_work_block_gets_one_repair_turn_and_the_rerun_passing_is_the_fix(
    db_session, ticket, monkeypatch
):
    dispatched = _script(
        monkeypatch,
        {
            WORKER: (RunStatus.SUCCEEDED, _report("blocked", kind="work"), ""),
            REPAIR_AGENT_ID: (RunStatus.SUCCEEDED, _report("pass"), ""),
        },
    )

    orch_run = BuiltinOrchestrator(db_session).execute(
        ticket, OrchestrationProfile(slug="repair-test"), max_stages=10
    )

    db_session.refresh(ticket)
    assert dispatched == [WORKER, REPAIR_AGENT_ID, REVIEWER]
    assert ticket.state is not TicketState.BLOCKED
    assert ticket.blocking_issues == ""
    assert ticket.block_kind is None
    assert orch_run.status is OrchestrationRunStatus.SUCCEEDED
    kinds = decision_kinds(db_session, ticket.id)
    assert "dispatched_repair" in kinds
    assert "repaired" in kinds
    # The repair run saw the block in its brief.
    repair_run = [r for r in _runs(db_session, ticket) if r.agent_id == REPAIR_AGENT_ID][0]
    assert repair_run.stage_key == IMPLEMENT


def test_the_history_says_what_blocked_and_what_the_repair_changed(db_session, ticket, monkeypatch):
    """A repair that worked used to read "the repair turn cleared the block" and
    nothing else: neither the block nor the fix reached the history rail."""
    fix = "Cause: stale lockfile. Evidence: npm ci failed. Fix: regenerated it in abc123."
    _script(
        monkeypatch,
        {
            WORKER: (RunStatus.SUCCEEDED, _report("blocked", kind="work"), ""),
            REPAIR_AGENT_ID: (
                RunStatus.SUCCEEDED,
                "<<<LOREGARDEN_STAGE_REPORT>>>\n"
                + json.dumps({"status": "pass", "confidence": 0.9, "reroute_context": fix})
                + "\n<<<END_STAGE_REPORT>>>\n",
                "",
            ),
        },
    )

    BuiltinOrchestrator(db_session).execute(
        ticket, OrchestrationProfile(slug="repair-test"), max_stages=10
    )

    payloads = {p["decision"]: p for p in decision_payloads(db_session, ticket.id)}
    assert "the block text" in payloads["dispatched_repair"]["block_message"]
    repaired = payloads["repaired"]
    assert repaired["repair_summary"] == fix
    repair_run = [r for r in _runs(db_session, ticket) if r.agent_id == REPAIR_AGENT_ID][0]
    assert repaired["run_code"] == repair_run.run_code


def test_an_escalation_carries_the_block_it_escalates(db_session, ticket, monkeypatch):
    _script(
        monkeypatch,
        {
            WORKER: (RunStatus.SUCCEEDED, _report("blocked", kind="work"), ""),
            REPAIR_AGENT_ID: (RunStatus.SUCCEEDED, _report("blocked", kind="work"), ""),
        },
    )

    BuiltinOrchestrator(db_session).execute(
        ticket, OrchestrationProfile(slug="repair-test"), max_stages=10
    )

    escalations = [
        p for p in decision_payloads(db_session, ticket.id) if p["decision"] == "repair_escalated"
    ]
    assert escalations
    assert all("the block text" in p["block_message"] for p in escalations)


def test_a_harness_failure_gets_the_environment_retries_first_then_one_repair_turn(
    db_session, ticket, monkeypatch
):
    """The control plane's own retries run first — a lease expiry is usually
    gone by the second try — and only once they are spent does an agent look."""
    dispatched = _script(
        monkeypatch,
        {
            WORKER: (RunStatus.FAILED, "", "Error: 503 service unavailable"),
            REPAIR_AGENT_ID: (RunStatus.SUCCEEDED, _report("pass"), ""),
        },
    )
    profile = OrchestrationProfile(slug="repair-test")

    BuiltinOrchestrator(db_session).execute(ticket, profile, max_stages=20)

    db_session.refresh(ticket)
    retries = profile.retry_budget.max_transient_retries
    assert dispatched == [WORKER] * (retries + 1) + [REPAIR_AGENT_ID, REVIEWER]
    assert ticket.state is not TicketState.BLOCKED
    assert ticket.block_kind is None
    kinds = decision_kinds(db_session, ticket.id)
    assert "dispatched_repair" in kinds and "repaired" in kinds


def test_with_auto_repair_off_the_block_waits_for_a_person(db_session, ticket, monkeypatch):
    dispatched = _script(
        monkeypatch, {WORKER: (RunStatus.SUCCEEDED, _report("blocked", kind="work"), "")}
    )

    BuiltinOrchestrator(db_session).execute(
        ticket, OrchestrationProfile(slug="repair-test"), max_stages=10, auto_repair=False
    )

    db_session.refresh(ticket)
    assert dispatched == [WORKER]
    assert ticket.state is TicketState.BLOCKED
    assert ticket.block_kind is BlockKind.WORK
    assert "dispatched_repair" not in decision_kinds(db_session, ticket.id)


def test_a_decision_never_gets_a_repair_turn(db_session, ticket, monkeypatch):
    """The agent that hit it already knows the options; spending a run to
    re-derive them is the waste this removes. It goes straight to the inbox."""
    dispatched = _script(
        monkeypatch,
        {
            WORKER: (
                RunStatus.SUCCEEDED,
                _report("blocked", kind="decision", options=["a", "b"]),
                "",
            )
        },
    )

    BuiltinOrchestrator(db_session).execute(
        ticket, OrchestrationProfile(slug="repair-test"), max_stages=10
    )

    db_session.refresh(ticket)
    assert dispatched == [WORKER]
    assert ticket.block_kind is BlockKind.DECISION
    assert (
        db_session.exec(
            select(Approval).where(
                Approval.ticket_id == ticket.id, Approval.kind == ApprovalKind.BLOCK_DECISION
            )
        ).first()
        is not None
    )


def test_a_repair_that_blocks_escalates_and_is_never_repaired_again(
    db_session, ticket, monkeypatch
):
    dispatched = _script(
        monkeypatch,
        {
            WORKER: (RunStatus.SUCCEEDED, _report("blocked", kind="work"), ""),
            REPAIR_AGENT_ID: (
                RunStatus.SUCCEEDED,
                _report("blocked", kind="decision", options=["relax", "rethink"]),
                "",
            ),
        },
    )

    BuiltinOrchestrator(db_session).execute(
        ticket, OrchestrationProfile(slug="repair-test"), max_stages=10
    )

    db_session.refresh(ticket)
    assert dispatched == [WORKER, REPAIR_AGENT_ID]  # and no third
    assert ticket.state is TicketState.BLOCKED
    assert ticket.block_kind is BlockKind.DECISION
    kinds = decision_kinds(db_session, ticket.id)
    assert kinds.count("dispatched_repair") == 1
    assert "repair_escalated" in kinds


def test_a_stage_never_gets_a_second_repair_until_a_person_requeues(
    db_session, ticket, monkeypatch
):
    """Repair passes the stage back as rework; the worker blocks again on the
    same stage. The cap holds: no second repair, the block goes to a person."""
    dispatched = _script(
        monkeypatch,
        {
            WORKER: (RunStatus.SUCCEEDED, _report("blocked", kind="work"), ""),
            REPAIR_AGENT_ID: (
                RunStatus.SUCCEEDED,
                "<<<LOREGARDEN_STAGE_REPORT>>>\n"
                + json.dumps(
                    {
                        "status": "needs_rework",
                        "confidence": 0.9,
                        "reroute_to_stage": IMPLEMENT,
                        "reroute_context": "cause found; the worker should redo it",
                        "unmet_criteria": ["AC1"],
                    }
                )
                + "\n<<<END_STAGE_REPORT>>>\n",
                "",
            ),
        },
    )

    BuiltinOrchestrator(db_session).execute(
        ticket, OrchestrationProfile(slug="repair-test"), max_stages=20
    )

    db_session.refresh(ticket)
    assert dispatched == [WORKER, REPAIR_AGENT_ID, WORKER]
    assert ticket.state is TicketState.BLOCKED
    kinds = decision_kinds(db_session, ticket.id)
    assert kinds.count("dispatched_repair") == 1
    assert "repair_escalated" in kinds


def test_the_exit_gate_does_not_run_on_an_unrepaired_stage(db_session, ticket, monkeypatch):
    """Between the block and the repair turn the stage is PENDING; advancing
    past it would run its exit gate on a tree nobody has fixed yet."""
    from loregarden.services.gates import gate_recovery

    _script(
        monkeypatch,
        {
            WORKER: (RunStatus.SUCCEEDED, _report("blocked", kind="work"), ""),
            REPAIR_AGENT_ID: (RunStatus.SUCCEEDED, _report("pass"), ""),
        },
    )
    gated_after: list[str] = []
    original = gate_recovery.GateRecovery.run_gates_with_autofix

    def spy(self, ticket_, profile, stage_def, instance, stages, orch_run, **kwargs):
        if kwargs.get("from_stage") != IMPLEMENT:
            return original(self, ticket_, profile, stage_def, instance, stages, orch_run, **kwargs)
        gated_after.append(
            db_session.exec(
                select(AgentRun)
                .where(AgentRun.ticket_id == ticket_.id)
                .order_by(AgentRun.created_at.desc())
            )
            .first()
            .agent_id
        )
        return original(self, ticket_, profile, stage_def, instance, stages, orch_run, **kwargs)

    monkeypatch.setattr(gate_recovery.GateRecovery, "run_gates_with_autofix", spy)

    BuiltinOrchestrator(db_session).execute(
        ticket, OrchestrationProfile(slug="repair-test"), max_stages=10
    )

    # The only exit-gate evaluation of `implement` happens after the repair ran.
    assert gated_after == [REPAIR_AGENT_ID]


def test_a_control_plane_death_is_left_to_the_resume_not_repaired(db_session, ticket, monkeypatch):
    """A server reload killing the run is `harness`, but the startup resume
    already owns it. A repair turn here would re-arm the stage under the dead
    orchestration and hide the interruption from the resume."""
    from loregarden.services.interruption_messages import INTERRUPTED_RUN_MESSAGE

    dispatched = _script(
        monkeypatch,
        {
            WORKER: (RunStatus.FAILED, "", INTERRUPTED_RUN_MESSAGE),
            REPAIR_AGENT_ID: (RunStatus.SUCCEEDED, _report("pass"), ""),
        },
    )

    BuiltinOrchestrator(db_session).execute(
        ticket, OrchestrationProfile(slug="repair-test"), max_stages=10
    )

    db_session.refresh(ticket)
    assert REPAIR_AGENT_ID not in dispatched
    assert ticket.block_kind is BlockKind.HARNESS
    assert "dispatched_repair" not in decision_kinds(db_session, ticket.id)


def test_a_gate_stage_is_not_offered_a_repair_turn(db_session, monkeypatch, tmp_path):
    """A gate runs its own checker, so the pin cannot take it over: the stage
    would re-arm with the gatekeeper and the pin never be consumed. The live
    case was a `gate` blocked on a missing handoff check
    (lg-initiatives-cross-747). A parallel stage *is* offered one as of 802 —
    the driver dispatches it sequentially under the pin."""

    ws = Workspace(slug=f"gate-{uuid4()}", name="G", repo_path=str(tmp_path))
    db_session.add(ws)
    db_session.commit()
    db_session.refresh(ws)
    stages = [
        WorkflowStageDef(
            key="gate", name="Gate", order=1, stage_type="gate", agent_id="gatekeeper"
        ),
        WorkflowStageDef(key="done", name="Done", order=2, terminal=True),
    ]
    template = WorkflowTemplate(
        slug=f"gate-tpl-{uuid4()}",
        name="G",
        stages_json=json.dumps([s.model_dump(mode="json") for s in stages]),
        transitions_json="[]",
    )
    db_session.add(template)
    db_session.commit()
    db_session.refresh(template)
    ticket = Ticket(
        external_id=f"gate-{uuid4()}",
        workspace_id=ws.id,
        title="gated",
        state=TicketState.BLOCKED,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key="gate",
        workflow_stage_status=StageStatus.BLOCKED,
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)
    instance = WorkflowInstance(
        ticket_id=ticket.id,
        template_id=template.id,
        current_stage_key="gate",
        stages_json=initial_stages_json(stages),
    )
    parent = OrchestrationRun(
        run_code="orch_gate",
        ticket_id=ticket.id,
        workspace_id=ws.id,
        status=OrchestrationRunStatus.RUNNING,
    )
    db_session.add_all([instance, parent])
    db_session.commit()
    db_session.refresh(instance)
    db_session.refresh(parent)

    settlement = settle_block(
        db_session,
        ticket,
        parent,
        instance=instance,
        stages=stages,
        transitions=[],
        stage_key="gate",
        message="no handoff gate",
        failed_agent="gatekeeper",
        declared=BlockKind.WORK,
    )

    assert settlement.repair_armed is False
    assert "gate" in settlement.reason
    assert ticket.next_agent != REPAIR_AGENT_ID
    assert "repair_escalated" in decision_kinds(db_session, ticket.id)


def test_a_classify_stage_gets_its_repair_turn_and_never_spins(db_session, monkeypatch, tmp_path):
    """The live shape that spent 12 dispatches in a minute: `implement` is a
    classify stage, classify routing ran before the pin was consulted, the
    worker reran, the pin was never consumed, and every failure re-armed it.
    Now: worker fails → one repair turn → repair fails → a person."""
    from loregarden.models.domain import ClassifyRoute

    ws = Workspace(slug=f"cls-{uuid4()}", name="C", repo_path=str(tmp_path))
    db_session.add(ws)
    db_session.commit()
    db_session.refresh(ws)
    stages = [
        WorkflowStageDef(
            key=IMPLEMENT,
            name="Implement",
            order=1,
            stage_type="classify",
            agent_id=WORKER,
            classify_routes=[ClassifyRoute(agent_id=WORKER, default=True)],
        ),
        WorkflowStageDef(key="done", name="Done", order=2, terminal=True),
    ]
    template = WorkflowTemplate(
        slug=f"cls-tpl-{uuid4()}",
        name="C",
        stages_json=json.dumps([s.model_dump(mode="json") for s in stages]),
        transitions_json=json.dumps([{"from": IMPLEMENT, "to": "done", "when": "pass"}]),
    )
    db_session.add(template)
    db_session.commit()
    db_session.refresh(template)
    ticket = Ticket(
        external_id=f"cls-{uuid4()}",
        workspace_id=ws.id,
        title="classified",
        state=TicketState.BACKLOG,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key=IMPLEMENT,
        # A leaf with no acceptance criteria is held at every work driver
        # (lg-work-model-2853 AC1), and the lane suites that reuse these
        # fixtures are about repairing a held lane, not about the start hold, so
        # the ticket says it is runnable work.
        acceptance_criteria_json=serialize_criteria(DEFAULT_CRITERIA),
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)
    db_session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            current_stage_key=IMPLEMENT,
            stages_json=initial_stages_json(stages),
        )
    )
    db_session.commit()
    dispatched = _script(
        monkeypatch,
        {
            WORKER: (RunStatus.FAILED, "", "the tests are red and I could not see why"),
            REPAIR_AGENT_ID: (RunStatus.FAILED, "", "still red; the fixture is wrong"),
        },
    )

    BuiltinOrchestrator(db_session).execute(
        ticket, OrchestrationProfile(slug="repair-test"), max_stages=20
    )

    db_session.refresh(ticket)
    assert dispatched == [WORKER, REPAIR_AGENT_ID]
    assert ticket.state is TicketState.BLOCKED
    kinds = decision_kinds(db_session, ticket.id)
    assert kinds.count("dispatched_repair") == 1
    assert "repair_escalated" in kinds


def test_the_repair_turn_is_told_what_blocked(db_session, ticket, monkeypatch):
    """The brief has to reach the repair agent's prompt, not only the ticket row.

    Dispatch blanks `blocking_issues` before the executor renders the prompt, and
    the brief lived only there, so every repair turn ran without knowing why
    (lg-milestone-that-929). The block's own words must be in what it reads.
    """
    from loregarden.agents.stage_context import build_orchestration_context

    rendered: dict[str, str] = {}
    outcomes = {
        WORKER: (RunStatus.SUCCEEDED, _report("blocked", kind="work"), ""),
        REPAIR_AGENT_ID: (RunStatus.SUCCEEDED, _report("pass"), ""),
        REVIEWER: (RunStatus.SUCCEEDED, _report("pass"), ""),
    }

    def fake_execute(self, run: AgentRun, worker_ticket: Ticket, **kwargs):
        rendered[run.agent_id] = build_orchestration_context(
            ticket=worker_ticket, run=run, stage_def=None, session=self.session
        )
        status, stdout, stderr = outcomes[run.agent_id]
        return OrchestrationService(self.session).complete_run(
            run, status=status, stdout=stdout, stderr=stderr
        )

    monkeypatch.setattr(CliAgentExecutor, "execute", fake_execute)

    BuiltinOrchestrator(db_session).execute(
        ticket, OrchestrationProfile(slug="repair-test"), max_stages=10
    )

    assert REPAIR_AGENT_ID in rendered, "the repair turn must have been dispatched"
    assert "the block text" in rendered[REPAIR_AGENT_ID]


@pytest.mark.usefixtures("package_trees")
def test_only_arm_repair_turn_pins_the_repair_agent():
    """A repair turn armed anywhere else would run without its brief (929).

    `arm_repair_turn` writes the brief the prompt reads; pinning the repair
    agent by any other call skips that, which is the bug this replaced. Asserted
    over the AST so a new caller fails here rather than in production.
    """
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "loregarden"
    pinning: list[str] = []
    for path in root.rglob("*.py"):
        for node in ast.walk(parse_path(path)):
            if not isinstance(node, ast.Call):  # py-org: allow-isinstance — AST node dispatch
                continue
            for keyword in node.keywords:
                if (
                    keyword.arg == "next_agent"
                    and getattr(keyword.value, "id", "") == "REPAIR_AGENT_ID"
                ):
                    pinning.append(str(path.relative_to(root)))
    assert pinning == ["services/repair_brief.py"], pinning


# lg-workflow-integrity-3044: the run already says what failed; the block used to
# re-read the text with the block classifier alone, which does not know these
# run-only signatures, and settled each as WORK with a repair turn.
@pytest.mark.parametrize(
    ("failure", "kind"),
    [
        (
            f"{CHECKOUT_FAILED_PREFIX}Nothing was deleted; the branch is still held by another "
            "checkout. Kept the checkout",
            BlockKind.HARNESS,
        ),
        (
            f"{CHECKOUT_FAILED_PREFIX}'integration/lor-shared-groundwork-52' cannot take 'main': "
            "merge conflicts in python/lore_eden/instances/manager.py",
            BlockKind.CONFLICT,
        ),
        (f"{WORKSPACE_MISSING_PREFIX}/Users/x/workspace/tinkercg", BlockKind.HARNESS),
        (f"{SPAWN_FAILED_PREFIX}[Errno 63] File name too long: '/x'", BlockKind.HARNESS),
    ],
)
def test_a_run_that_failed_before_its_agent_started_takes_the_runs_kind_and_no_repair(
    db_session, ticket, monkeypatch, failure, kind
):
    dispatched = _script(
        monkeypatch,
        {
            WORKER: (RunStatus.FAILED, "", failure),
            REPAIR_AGENT_ID: (RunStatus.SUCCEEDED, _report("pass"), ""),
        },
    )

    BuiltinOrchestrator(db_session).execute(
        ticket, OrchestrationProfile(slug="repair-test"), max_stages=20
    )

    db_session.refresh(ticket)
    assert REPAIR_AGENT_ID not in dispatched
    assert ticket.state is TicketState.BLOCKED
    assert ticket.block_kind is kind
    assert "dispatched_repair" not in decision_kinds(db_session, ticket.id)


def test_the_invariant_gives_a_work_block_its_failed_runs_kind(db_session, ticket, monkeypatch):
    """Backlog the old settlement left: blocked as work over a run that failed as harness."""
    _script(monkeypatch, {WORKER: (RunStatus.FAILED, "", f"{WORKSPACE_MISSING_PREFIX}/x")})
    BuiltinOrchestrator(db_session).execute(
        ticket, OrchestrationProfile(slug="repair-test"), max_stages=20
    )
    db_session.refresh(ticket)
    ticket.block_kind = BlockKind.WORK
    db_session.add(ticket)
    db_session.commit()

    violations = BLOCKS_TAKE_THEIR_FAILED_RUNS_KIND.detect(db_session)
    assert [v.subject_id for v in violations] == [ticket.id]
    assert BLOCKS_TAKE_THEIR_FAILED_RUNS_KIND.repair(db_session, violations) == 1

    db_session.refresh(ticket)
    assert ticket.block_kind is BlockKind.HARNESS
    assert BLOCKS_TAKE_THEIR_FAILED_RUNS_KIND.detect(db_session) == []
