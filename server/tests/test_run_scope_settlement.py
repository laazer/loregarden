"""A stage run that changed another implementer's files hands the stage to that implementer.

Every test drives the real stage path: the orchestrator dispatches the stage, and
a shell script standing in for the agent writes files the way Bash does, so no
Edit call or permission request exists for anything to check.
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path

import pytest
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ClassifyRoute,
    OrchestrationRun,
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
from loregarden.services.builtin_orchestrator import BuiltinOrchestrator
from loregarden.services.git.git_automation_config import serialize_override
from loregarden.services.orchestration import ApprovalService, OrchestrationService
from loregarden.services.rework_cap_checks import pauses_on_uncharged_rounds
from loregarden.services.rework_feedback import MAX_REWORK_REROUTES, render_rework_feedback
from loregarden.services.workflow_state import initial_stages_json, parse_stage_map
from sqlmodel import Session, col, select
from tests.worktree_helpers import git, make_repo

BACKEND = "backend_implementer"
FRONTEND = "frontend_implementer"
PASS = (
    '<<<LOREGARDEN_STAGE_REPORT>>>\n{"status": "pass", "confidence": 0.9}\n<<<END_STAGE_REPORT>>>\n'
)


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="agents")
def agents_fixture(tmp_path: Path, monkeypatch):
    """``agents(BACKEND, "server/a.py")``: that agent's runs append to those files and pass."""

    def write(agent_id: str, *paths: str) -> None:
        script = tmp_path / f"{agent_id}.sh"
        lines = [
            f"mkdir -p {shlex.quote(str(Path(path).parent))} && echo x >> {shlex.quote(path)}"
            for path in paths
        ]
        script.write_text("\n".join(["set -e", *lines, f"cat <<'E'\n{PASS}E", ""]))
        monkeypatch.setenv(f"LOREGARDEN_AGENT_{agent_id.upper()}_CMD", f"sh {script}")

    return write


def _stage(*agent_ids: str) -> WorkflowStageDef:
    if len(agent_ids) == 1:
        return WorkflowStageDef(
            key="implement", name="Implement", order=1, stage_type="agent", agent_id=agent_ids[0]
        )
    return WorkflowStageDef(
        key="implement",
        name="Implement",
        order=1,
        stage_type="classify",
        classify_routes=[
            ClassifyRoute(specialties=[agent], agent_id=agent, default=index == 0)
            for index, agent in enumerate(agent_ids)
        ],
    )


def _ticket(
    session: Session, tmp_path: Path, stage: WorkflowStageDef, *, trees: tuple[str, ...]
) -> tuple[Ticket, OrchestrationRun]:
    repo = make_repo(tmp_path)
    for tree in trees:
        (repo / tree).mkdir()
        (repo / tree / "seed").write_text("seed\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "layout")
    workspace = Workspace(slug="scoped", name="scoped", repo_path=str(repo))
    stages = [
        stage,
        WorkflowStageDef(
            key="verify", name="Verify", order=2, stage_type="agent", agent_id="verifier"
        ),
        WorkflowStageDef(key="done", name="Done", order=3, terminal=True, stage_type="agent"),
    ]
    template = WorkflowTemplate(
        slug="scoped",
        name="scoped",
        stages_json=json.dumps([s.model_dump(mode="json") for s in stages]),
        transitions_json=json.dumps(
            [
                {"from": "implement", "to": "verify", "when": "pass"},
                {"from": "verify", "to": "done", "when": "pass"},
            ]
        ),
    )
    session.add_all([workspace, template])
    session.commit()
    ticket = Ticket(
        external_id="scoped-1",
        workspace_id=workspace.id,
        title="Add a thing",
        branch="loregarden/scoped-1",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key="implement",
        workflow_stage_status=StageStatus.PENDING,
        git_automation_json=serialize_override({"commit": True}),
    )
    session.add(ticket)
    session.commit()
    session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            current_stage_key="implement",
            stages_json=initial_stages_json(stages),
        )
    )
    orch_run = OrchestrationRun(
        run_code="orch_scoped",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        current_stage_key="implement",
        auto_repair=False,
    )
    session.add(orch_run)
    session.commit()
    return ticket, orch_run


def _run_stage(session: Session, ticket: Ticket, orch_run: OrchestrationRun) -> AgentRun:
    """Dispatch the current stage once, as the orchestrator's loop does."""
    BuiltinOrchestrator(session)._run_sequential_stage(
        ticket, orch_run, "implement", auto_approve=True, stop_at_stage_key=None
    )
    session.refresh(ticket)
    run = session.exec(
        select(AgentRun)
        .where(AgentRun.ticket_id == ticket.id)
        .order_by(col(AgentRun.created_at).desc())
    ).first()
    assert run is not None
    assert run.status is RunStatus.SUCCEEDED, run.stderr
    return run


def _implement_status(session: Session, ticket: Ticket) -> StageStatus:
    """The stage's own status: a passed stage is DONE here, and the loop moves the cursor later."""
    session.expire_all()
    instance, stages = OrchestrationService(session)._resolve_stages(ticket)
    assert instance is not None
    return parse_stage_map(instance, stages)["implement"]


def test_a_write_through_bash_hands_the_stage_to_the_files_owner(session, tmp_path, agents):
    ticket, orch_run = _ticket(
        session, tmp_path, _stage(BACKEND, FRONTEND), trees=("server", "client")
    )
    agents(BACKEND, "server/a.py", "client/a.tsx")
    agents(FRONTEND, "client/a.tsx")

    first = _run_stage(session, ticket, orch_run)
    assert first.agent_id == BACKEND
    assert _implement_status(session, ticket) is StageStatus.PENDING
    told = render_rework_feedback(session, ticket, "implement")
    assert "client/a.tsx" in told
    assert "server/a.py" not in told

    second = _run_stage(session, ticket, orch_run)
    assert second.agent_id == FRONTEND
    # Only its own change counts: the backend's files were committed before it ran.
    assert json.loads(second.changed_paths_json) == ["client/a.tsx"]
    assert ticket.scope_reroute_agent == ""
    assert _implement_status(session, ticket) is StageStatus.DONE


@pytest.mark.parametrize(
    ("trees", "written"),
    [
        (("server", "client"), "server/a.py"),
        (("server", "client"), "docs/a.txt"),
        (("server", "client"), "client/src/test/fixtures/prod-shape/a.json"),
        # No `server/`: the implementers are not split that way here.
        (("python", "client"), "client/a.tsx"),
    ],
)
def test_a_run_that_crossed_nothing_passes(session, tmp_path, agents, trees, written):
    ticket, orch_run = _ticket(session, tmp_path, _stage(BACKEND, FRONTEND), trees=trees)
    agents(BACKEND, written)
    run = _run_stage(session, ticket, orch_run)
    assert json.loads(run.changed_paths_json) == [written]
    assert _implement_status(session, ticket) is StageStatus.DONE


def _pause_cards(session: Session, ticket: Ticket) -> list[Approval]:
    return list(
        session.exec(
            select(Approval).where(
                Approval.ticket_id == ticket.id, Approval.kind == ApprovalKind.REWORK_PAUSE
            )
        ).all()
    )


def test_two_implementers_who_keep_crossing_are_stopped_for_a_person(session, tmp_path, agents):
    """Each hand-off moves the tree, so the rework budget alone would never charge one."""
    ticket, orch_run = _ticket(
        session, tmp_path, _stage(BACKEND, FRONTEND), trees=("server", "client")
    )
    agents(BACKEND, "client/a.tsx")
    agents(FRONTEND, "server/a.py")
    for _ in range(MAX_REWORK_REROUTES):
        _run_stage(session, ticket, orch_run)
        assert ticket.state is not TicketState.BLOCKED
    _run_stage(session, ticket, orch_run)
    assert ticket.state is TicketState.BLOCKED
    assert ticket.scope_reroute_agent == ""
    (card,) = _pause_cards(session, ticket)
    assert pauses_on_uncharged_rounds(session) == []

    # The card promises the budget back, so the next crossing is a hand-off again.
    ApprovalService(session).resolve(card.id, approved=False, response_text="Try once more.")
    session.refresh(ticket)
    _run_stage(session, ticket, orch_run)
    assert ticket.state is not TicketState.BLOCKED
    assert ticket.scope_reroute_agent != ""


def test_a_stage_that_cannot_run_the_owner_asks_a_person(session, tmp_path, agents):
    ticket, orch_run = _ticket(session, tmp_path, _stage(BACKEND), trees=("server", "client"))
    agents(BACKEND, "client/a.tsx")
    _run_stage(session, ticket, orch_run)
    assert ticket.state is TicketState.BLOCKED
    assert FRONTEND in ticket.blocking_issues
    assert len(_pause_cards(session, ticket)) == 1
    # Not a defect: the pause rests on the crossing, not on charged rounds.
    assert pauses_on_uncharged_rounds(session) == []
