"""Shapes the external-harness lease suites share: a checkout, and a clock to age it.

Three suites read the same two shapes — a single-agent stage checked out to a
harness, and a three-member parallel stage checked out to one — and the parallel
one is forty lines of workflow template nobody wants a third copy of. They are
here rather than in `external_handoff_fixtures` because that module's workspace
builds a real repository with a milestone parent for its integration branch, and
nothing about a lease needs one: these suites judge rows, not trees.

Ageing is done by writing the stamps back, never by waiting: a lease test that
slept past a two-hour lease is not a test.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from loregarden.models.domain import (
    AgentRun,
    ExternalHarness,
    OrchestrationRun,
    ParallelAgentSpec,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
)
from loregarden.services.external_harness import (
    begin_external_stage,
    start_external_orchestration,
)
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.workflow_state import initial_stages_json
from sqlmodel import Session

#: The parallel stage's key and its three lenses, matching the live workflow's
#: shape: the same agent in every lane, so only the skill tells members apart.
PLAN_STAGE = "plan"
PLAN_LANES = ("plan-simplest", "plan-risk")


def _throwaway_repo(root) -> str:
    """A real git repo: rendering a stage prompt resolves a live tree."""
    root.mkdir(parents=True, exist_ok=True)
    run_git(["init", "-b", "main"], cwd=root, check=True, capture_output=True)
    run_git(["config", "user.email", "test@example.com"], cwd=root, check=True, capture_output=True)
    run_git(["config", "user.name", "Test"], cwd=root, check=True, capture_output=True)
    (root / "README.md").write_text("# external lease\n", encoding="utf-8")
    run_git(["add", "."], cwd=root, check=True, capture_output=True)
    run_git(["commit", "-m", "init"], cwd=root, check=True, capture_output=True)
    return str(root)


def make_parallel_ticket(session: Session, tmp_path) -> Ticket:
    """A ticket parked on a two-member parallel `plan` stage.

    Two, not the live workflow's three: checking a member out renders a stage
    prompt against a real tree, so each member is seconds of the test's budget,
    and two is enough to tell "routed the stage off one member" (member one
    lapses, member two is still working) from "reconciled when the last one
    came back".
    """
    workspace = Workspace(
        slug=f"external-lease-{uuid4()}",
        name="External lease",
        repo_path=_throwaway_repo(tmp_path / f"external-lease-repo-{uuid4().hex[:8]}"),
    )
    session.add(workspace)
    session.commit()
    session.refresh(workspace)

    stages = [
        WorkflowStageDef(key="scope", name="Scope", order=1, agent_id="backend_implementer"),
        WorkflowStageDef(
            key=PLAN_STAGE,
            name="Plan",
            order=2,
            stage_type="parallel",
            parallel_agents=[
                ParallelAgentSpec(agent_id="planner", skill_name=skill) for skill in PLAN_LANES
            ],
        ),
        WorkflowStageDef(
            key="implement", name="Implement", order=3, agent_id="backend_implementer"
        ),
        WorkflowStageDef(key="done", name="Done", order=4, terminal=True),
    ]
    transitions = [
        {"from": "scope", "to": PLAN_STAGE, "when": "pass"},
        {"from": PLAN_STAGE, "to": "implement", "when": "pass"},
        {"from": PLAN_STAGE, "to": "scope", "when": "reject"},
    ]
    template = WorkflowTemplate(
        slug=f"external-lease-tpl-{uuid4()}",
        name="External lease template",
        stages_json=json.dumps([s.model_dump(mode="json") for s in stages]),
        transitions_json=json.dumps(transitions),
    )
    session.add(template)
    session.commit()
    session.refresh(template)

    ticket = Ticket(
        external_id=f"external-lease-{uuid4()}",
        workspace_id=workspace.id,
        title="Driven from someone else's terminal, in parallel",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key=PLAN_STAGE,
        workflow_stage_status=StageStatus.PENDING,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)

    session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            current_stage_key=PLAN_STAGE,
            stages_json=initial_stages_json(stages),
        )
    )
    session.commit()
    return ticket


@pytest.fixture(name="single_ticket")
def single_ticket_fixture(db_session: Session) -> Ticket:
    """A ticket on the seeded workspace's own workflow, for a one-run stage."""
    from loregarden.services.tickets.ticket_service import TicketService

    return TicketService(db_session).create_ticket(
        workspace_slug="loregarden",
        title="Driven from someone else's terminal",
        work_item_type=WorkItemType.MILESTONE,
    )


@pytest.fixture(name="parallel_ticket")
def parallel_ticket_fixture(db_session: Session, tmp_path) -> Ticket:
    return make_parallel_ticket(db_session, tmp_path)


def check_out(
    session: Session,
    ticket: Ticket,
    *,
    harness: ExternalHarness = ExternalHarness.CLAUDE_CODE,
    stage_key: str | None = None,
    orch_run: OrchestrationRun | None = None,
) -> tuple[OrchestrationRun, list[AgentRun]]:
    """Check a stage out to a harness, the way the harness itself does.

    Returns the orchestration and every member run it opened, so a caller can
    age one and leave its siblings alone.

    Pass `orch_run` to check a second stage out of a harness that already holds
    one, which is how a harness drives a ticket: one orchestration, a checkout
    per stage. Opening a second orchestration on the same ticket is refused
    (`OrchestrationAlreadyRunning`), and rightly — settling one run does not end
    the session that asked for it, so a caller that checks out twice must say
    whether it is the same harness coming back or a different one.
    """
    if orch_run is None:
        orch_run = start_external_orchestration(session, ticket, harness=harness)
    stage = begin_external_stage(session, orch_run, stage_key=stage_key)
    assert stage.runs, f"no run was checked out for {ticket.external_id}"
    runs = [session.get(AgentRun, view.agent_run_id) for view in stage.runs]
    assert all(run is not None for run in runs)
    return orch_run, [run for run in runs if run is not None]


def go_quiet(session: Session, run: AgentRun, *, ago: timedelta) -> AgentRun:
    """Make this run look checked out `ago` and silent ever since.

    `last_seen_at` is left NULL on purpose: that is what every one of the 446
    settled external-harness rows carries, so the fallback to `started_at` is
    the path the sweep actually walks rather than one a backfill invented.
    """
    stale = datetime.now(timezone.utc) - ago
    run.created_at = stale
    run.started_at = stale
    run.last_seen_at = None
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def quiet_orchestration(session: Session, orch_run: OrchestrationRun, *, ago: timedelta) -> None:
    """Age the orchestration's own lease stamp to the moment of checkout.

    A harness that checked out a stage and vanished renewed its orchestration
    lease exactly once — at the checkout — so the row under test must carry that
    stamp and no later one.
    """
    stale = datetime.now(timezone.utc) - ago
    orch_run.created_at = stale
    orch_run.started_at = stale
    orch_run.last_seen_at = stale
    session.add(orch_run)
    session.commit()
    session.refresh(orch_run)


def stage_status(session: Session, ticket: Ticket, stage_key: str) -> StageStatus:
    return OrchestrationService(session).stage_status(ticket, stage_key)
