"""A run the permission bridge refuses is completed once, by complete_run.

The bridge used to fail the run itself on a rejected permission or a scope
denial, then return FAILED to the executor; `complete_run` then found the row
final and refused the completion: no AgentRunCompleted event, no completion
tail, no slot release (lg-workflow-integrity-3266). The bridge now only reports.
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
from typing import NamedTuple
from unittest.mock import patch

import pytest
from loregarden.agents.cli_claude import build_interactive_invocation
from loregarden.agents.cli_invocation import CliInvocation
from loregarden.agents.executors.approval_resolution import ApprovalResolution
from loregarden.agents.executors.permission_bridge import PermissionBridgeRunner
from loregarden.models.domain import AgentRun, RunStatus, Ticket, WorkItemType, Workspace
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.runs import run_state
from loregarden.services.runs.run_ending_invariants import RUNS_END_THROUGH_THEIR_COMPLETION
from loregarden.services.runs.run_finality import completions
from loregarden.services.tickets.ticket_service import TicketService
from sqlmodel import Session


class _BridgeRun(NamedTuple):
    session: Session
    ticket: Ticket
    run: AgentRun
    invocation: CliInvocation
    repo: Path


class _AskingProc:
    """A CLI that asks for one tool and waits for the answer (stdout closes after)."""

    #: Every `Popen` has one, and the bridge records it so the restart reapers
    #: can test whether this turn's agent is still alive (lg-carry-product-3340).
    pid = os.getpid()

    returncode = 0

    def __init__(self, lines: list[str]) -> None:
        self._lines = list(lines)
        self._closed = False
        self.stdin = io.BytesIO()
        self.stderr = None
        self.stdout = self

    def readline(self) -> str:
        if self._lines:
            return self._lines.pop(0) + "\n"
        self._closed = True
        return ""

    def poll(self) -> int | None:
        return 0 if self._closed else None

    def wait(self, timeout: float | None = None) -> int:
        return 0

    def kill(self) -> None:
        self.returncode = 1


def _ask_for_edit(file_path: str) -> str:
    return json.dumps(
        {
            "type": "control_request",
            "request_id": "perm_1",
            "request": {
                "subtype": "can_use_tool",
                "tool_name": "Edit",
                "tool_input": {"file_path": file_path, "old_string": "a", "new_string": "b"},
            },
        }
    )


def _stage_run(session: Session, tmp_path: Path, *, agent_id: str, stage_key: str) -> _BridgeRun:
    ticket = TicketService(session).create_ticket(
        workspace_slug="loregarden", title="bridge run", work_item_type=WorkItemType.MILESTONE
    )
    repo = tmp_path / "repo"
    (repo / "client" / "src").mkdir(parents=True)
    (repo / "server").mkdir()
    workspace = session.get(Workspace, ticket.workspace_id)
    workspace.repo_path = str(repo)
    session.add(workspace)
    run = AgentRun(
        run_code=f"run_bridge_{agent_id}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id=agent_id,
        stage_key=stage_key,
        status=RunStatus.RUNNING,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    prompt = tmp_path / "prompt.md"
    prompt.write_text("do work", encoding="utf-8")
    invocation = build_interactive_invocation(
        adapter="claude", prompt_file=prompt, workspace_root=repo
    )
    return _BridgeRun(session, ticket, run, invocation, repo)


@pytest.fixture
def planner_asking_for_a_tool(db_session: Session, tmp_path: Path) -> _BridgeRun:
    return _stage_run(db_session, tmp_path, agent_id="planner", stage_key="plan")


@pytest.fixture
def backend_writing_the_client(db_session: Session, tmp_path: Path) -> _BridgeRun:
    """A scoped agent whose edit falls outside its scope, with no sibling to take it."""
    return _stage_run(db_session, tmp_path, agent_id="backend_implementer", stage_key="implement")


def _bridge(fixture: _BridgeRun, line: str):
    def refuse(approval_id, **kwargs):
        return ApprovalResolution(approved=False)

    return PermissionBridgeRunner(fixture.session).run(
        run_id=fixture.run.id,
        ticket=fixture.ticket,
        invocation=fixture.invocation,
        prompt="do work",
        timeout_seconds=30,
        spawn_process=lambda *args, **kwargs: _AskingProc([line]),
        wait_for_approval=refuse,
    )


def _complete_as_the_executor(fixture: _BridgeRun, status: RunStatus, stderr: str):
    """What `spawn_stage_turn`'s caller does with the bridge's result."""
    with patch("loregarden.services.orchestration.release_execution_slot") as release:
        OrchestrationService(fixture.session).complete_run(
            fixture.run, status=status, stderr=stderr
        )
    return release


def test_a_rejected_permission_completes_its_run_once(
    planner_asking_for_a_tool: _BridgeRun,
) -> None:
    fixture = planner_asking_for_a_tool
    result = _bridge(fixture, _ask_for_edit("src/main.py"))
    assert result.status is RunStatus.FAILED
    fixture.session.refresh(fixture.run)
    assert fixture.run.status is not RunStatus.FAILED  # reported, not written

    release = _complete_as_the_executor(fixture, result.status, result.stderr)

    assert len(completions(fixture.session, fixture.run.id)) == 1
    release.assert_called_once()
    fixture.session.refresh(fixture.run)
    assert fixture.run.status is RunStatus.FAILED
    assert fixture.run.stderr == "Permission denied via Loregarden inbox"


def test_a_scope_denial_completes_its_run_once(backend_writing_the_client: _BridgeRun) -> None:
    fixture = backend_writing_the_client
    target = str(fixture.repo / "client" / "src" / "Button.tsx")
    result = _bridge(fixture, _ask_for_edit(target))
    assert result.status is RunStatus.FAILED
    assert "backend_implementer" in result.stderr
    fixture.session.refresh(fixture.run)
    assert fixture.run.status is RunStatus.RUNNING  # reported, not written

    release = _complete_as_the_executor(fixture, result.status, result.stderr)

    assert len(completions(fixture.session, fixture.run.id)) == 1
    release.assert_called_once()
    fixture.session.refresh(fixture.run)
    assert fixture.run.status is RunStatus.FAILED


def test_the_invariant_finds_a_run_whose_only_completion_was_refused(
    planner_asking_for_a_tool: _BridgeRun,
) -> None:
    """The row the old bridge left: ended by the bridge, its completion refused."""
    fixture = planner_asking_for_a_tool
    detect = RUNS_END_THROUGH_THEIR_COMPLETION.detect
    run_state.transition(
        fixture.run, RunStatus.FAILED, failure_text="denied", caller="test: the old bridge"
    )
    fixture.session.add(fixture.run)
    fixture.session.commit()
    assert detect(fixture.session) == []

    _complete_as_the_executor(fixture, RunStatus.FAILED, "denied")

    assert [violation.subject_id for violation in detect(fixture.session)] == [fixture.run.id]
