"""A builtin orchestration names the stage it is on (lg-workflow-integrity-3072).

`orch_8168ae` began at `spec`, ran test-design and implement, and read `spec`
the whole time: the builtin driver dispatched through `start_run`, which never
wrote the parent's `current_stage_key`.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.models.domain import (
    AgentRun,
    BlockKind,
    BlockOrigin,
    OrchestrationDriver,
    OrchestrationRun,
    OrchestrationRunStatus,
    RunStatus,
    Ticket,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.block_settlement import RepairPolicy
from loregarden.services.builtin_orchestrator import BuiltinOrchestrator
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.orchestration_stage_invariant import (
    follow_the_latest_run,
    orchestrations_behind_their_runs,
)
from sqlmodel import Session
from tests.agent_group_harness import GROUP_KEYS as GROUP_STEP_KEYS
from tests.agent_group_harness import (
    ScriptedGroupAgent,
    build_ticket,
    gated_profile,
    group_stages,
    recording_gate,
    repo_workspace,
    seed_group_agents,
)
from tests.test_auto_mode_subtree import _STAGES, _make_ticket, _make_workspace, _profile

#: `review` is agentless and waits on a person, so the run parks there.
_HUMAN_GATE_STAGES = [
    _STAGES[0],
    _STAGES[1],
    {
        **_STAGES[2],
        "exit_actions_enabled": True,
        "exit_actions": [
            {
                "key": "accept-risk",
                "label": "Accept residual risk",
                "requirement": {"kind": "operator_judgment", "decision_prompt": "Acceptable?"},
            }
        ],
    },
    _STAGES[3],
]


def test_the_builtin_driver_names_each_stage_it_dispatches(
    db_session: Session, tmp_path: Path, monkeypatch
):
    ws = _make_workspace(db_session, tmp_path, "stage-cursor")
    ticket = _make_ticket(db_session, ws, external_id="stage-cursor-1", title="Cursor")
    seen: dict[str, str] = {}
    real_execute = CliAgentExecutor.execute

    def recording_execute(executor, run: AgentRun, worker_ticket: Ticket, **kwargs):
        orch = executor.session.get(OrchestrationRun, run.orchestration_run_id)
        executor.session.refresh(orch)
        seen[run.stage_key] = orch.current_stage_key
        return real_execute(executor, run, worker_ticket, **kwargs)

    monkeypatch.setattr(CliAgentExecutor, "execute", recording_execute)

    orch_run = BuiltinOrchestrator(db_session).execute(ticket, _profile(), auto_approve=True)

    assert seen == {"work": "work", "signoff": "signoff"}
    db_session.refresh(orch_run)
    assert orch_run.current_stage_key == "done"


def test_a_run_parked_on_a_human_gate_names_the_gate(db_session: Session, tmp_path: Path):
    ws = _make_workspace(db_session, tmp_path, "stage-cursor-human", stages=_HUMAN_GATE_STAGES)
    ticket = _make_ticket(db_session, ws, external_id="stage-cursor-4", title="Gate")

    orch_run = BuiltinOrchestrator(db_session).execute(ticket, _profile(), auto_approve=False)

    db_session.refresh(orch_run)
    assert orch_run.current_stage_key == "review"


@pytest.fixture
def grouped_ticket(db_session: Session, tmp_path: Path) -> Ticket:
    seed_group_agents(db_session)
    gate_log = tmp_path / "gates.log"
    stages = group_stages(
        gate_commands={key: [recording_gate(f"gate-{key}", gate_log)] for key in GROUP_STEP_KEYS}
    )
    return build_ticket(db_session, repo_workspace(db_session, tmp_path / "repo"), stages)


def test_a_group_runs_orchestration_follows_it_onto_each_step(
    db_session: Session, grouped_ticket: Ticket, tmp_path: Path, monkeypatch
):
    ScriptedGroupAgent(monkeypatch, tmp_path / "gates.log")
    after_step: dict[str, str] = {}
    real_complete = OrchestrationCallbackService.complete_stage

    def recording_complete(callbacks, orch_run, ticket, *, stage_key, **kwargs):
        result = real_complete(callbacks, orch_run, ticket, stage_key=stage_key, **kwargs)
        callbacks.session.refresh(orch_run)
        after_step[stage_key] = orch_run.current_stage_key
        return result

    monkeypatch.setattr(OrchestrationCallbackService, "complete_stage", recording_complete)

    BuiltinOrchestrator(db_session).execute(grouped_ticket, gated_profile(), max_stages=1)

    first, second, third = GROUP_STEP_KEYS
    assert after_step[first] == second
    assert after_step[second] == third


def _orchestration_with_run(
    session: Session, ticket: Ticket, *, cursor: str, run_stage: str
) -> OrchestrationRun:
    orch = OrchestrationRun(
        run_code="orch_cursor",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        driver=OrchestrationDriver.BUILTIN_AUTOPILOT,
        status=OrchestrationRunStatus.RUNNING,
        current_stage_key=cursor,
    )
    session.add(orch)
    session.commit()
    started = utcnow()
    for offset, stage in enumerate((cursor, run_stage)):
        session.add(
            AgentRun(
                run_code=f"run_cursor_{offset}",
                ticket_id=ticket.id,
                workspace_id=ticket.workspace_id,
                orchestration_run_id=orch.id,
                agent_id="planner",
                stage_key=stage,
                status=RunStatus.SUCCEEDED,
                started_at=started + timedelta(seconds=offset),
            )
        )
    session.commit()
    return orch


def test_the_invariant_points_a_stale_orchestration_at_its_latest_run(
    db_session: Session, tmp_path: Path
):
    ws = _make_workspace(db_session, tmp_path, "stage-cursor-stale")
    ticket = _make_ticket(db_session, ws, external_id="stage-cursor-2", title="Stale")
    orch = _orchestration_with_run(db_session, ticket, cursor="work", run_stage="signoff")

    violations = orchestrations_behind_their_runs(db_session)

    assert [v.subject_id for v in violations] == [orch.id]
    assert follow_the_latest_run(db_session, violations) == 1
    db_session.refresh(orch)
    assert orch.current_stage_key == "signoff"
    assert orchestrations_behind_their_runs(db_session) == []


def test_the_invariant_leaves_an_orchestration_on_an_agentless_stage(
    db_session: Session, tmp_path: Path
):
    ws = _make_workspace(db_session, tmp_path, "stage-cursor-gate")
    ticket = _make_ticket(db_session, ws, external_id="stage-cursor-3", title="Gate")
    orch = _orchestration_with_run(db_session, ticket, cursor="work", run_stage="signoff")
    orch.current_stage_key = "review"
    db_session.add(orch)
    db_session.commit()

    assert orchestrations_behind_their_runs(db_session) == []


def test_the_invariant_leaves_an_orchestration_held_before_its_next_stage(
    db_session: Session, tmp_path: Path
):
    """A readiness hold blocks the next stage before any run starts on it.

    `block_ticket` stamps that stage; the repair used to point the
    orchestration back at the previous stage's run.
    """
    ws = _make_workspace(db_session, tmp_path, "stage-cursor-held")
    ticket = _make_ticket(db_session, ws, external_id="stage-cursor-4", title="Held")
    orch = _orchestration_with_run(db_session, ticket, cursor="work", run_stage="work")
    OrchestrationCallbackService(db_session).block_ticket(
        orch,
        ticket,
        origin=BlockOrigin.CONTROL_PLANE,
        repair=RepairPolicy.withheld("An agent turn on this stage cannot supply its own input."),
        stage_key="signoff",
        message="'signoff' was not started: missing diff",
        declared=BlockKind.DECISION,
    )
    db_session.refresh(orch)
    assert orch.current_stage_key == "signoff"

    assert orchestrations_behind_their_runs(db_session) == []


def test_the_invariant_leaves_a_held_stage_that_was_requeued(db_session: Session, tmp_path: Path):
    """Requeueing the held stage clears the block; the orchestration is still there."""
    ws = _make_workspace(db_session, tmp_path, "stage-cursor-requeued")
    ticket = _make_ticket(db_session, ws, external_id="stage-cursor-5", title="Requeued")
    orch = _orchestration_with_run(db_session, ticket, cursor="work", run_stage="work")
    orch.current_stage_key = "signoff"
    db_session.add(orch)
    db_session.commit()

    assert orchestrations_behind_their_runs(db_session) == []
