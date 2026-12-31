"""One implement stage, run for real by the orchestrator with a shell script for an agent."""

from __future__ import annotations

import json
import shlex
from collections.abc import Callable
from pathlib import Path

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
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.workflow_state import initial_stages_json, parse_stage_map
from sqlmodel import Session, col, select
from tests.worktree_helpers import git, make_repo

PASS = (
    '<<<LOREGARDEN_STAGE_REPORT>>>\n{"status": "pass", "confidence": 0.9}\n<<<END_STAGE_REPORT>>>\n'
)


def stub_agents(tmp_path: Path, monkeypatch) -> Callable[..., None]:
    """``agents(BACKEND, "server/a.py")``: that agent's runs append to those files and pass.

    ``script`` is shell run instead, for a run that does something else.
    """

    def write(agent_id: str, *paths: str, script: str = "") -> None:
        stub = tmp_path / f"{agent_id}.sh"
        lines = [
            f"mkdir -p {shlex.quote(str(Path(path).parent))} && echo x >> {shlex.quote(path)}"
            for path in paths
        ]
        stub.write_text("\n".join(["set -e", *lines, script, f"cat <<'E'\n{PASS}E", ""]))
        monkeypatch.setenv(f"LOREGARDEN_AGENT_{agent_id.upper()}_CMD", f"sh {stub}")

    return write


def implement_stage(*agent_ids: str) -> WorkflowStageDef:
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


def staged_ticket(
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


def run_stage(session: Session, ticket: Ticket, orch_run: OrchestrationRun) -> AgentRun:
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


def implement_status(session: Session, ticket: Ticket) -> StageStatus:
    """The stage's own status: a passed stage is DONE here, and the loop moves the cursor later."""
    session.expire_all()
    instance, stages = OrchestrationService(session)._resolve_stages(ticket)
    assert instance is not None
    return parse_stage_map(instance, stages)["implement"]


def pause_cards(session: Session, ticket: Ticket) -> list[Approval]:
    return list(
        session.exec(
            select(Approval).where(
                Approval.ticket_id == ticket.id, Approval.kind == ApprovalKind.REWORK_PAUSE
            )
        ).all()
    )
