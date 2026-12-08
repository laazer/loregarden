"""A run waiting on a person is ended by the approval's deadline, not the idle one.

An agent blocked on a `can_use_tool` request prints nothing, and the idle
deadline only moves on output. So it used to fire mid-wait and report the wait
as "Agent timed out", which the transient retry then re-ran four times on
lg-work-model-2945 (lg-intervention-guards-3115). Driven on a fake clock: the
wait outlasts the idle budget several times over without taking any real time.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest import mock

import pytest
from loregarden.agents.executors import permission_bridge
from loregarden.agents.executors.permission_bridge import (
    ApprovalResolution,
    PermissionBridgeRunner,
)
from loregarden.models.domain import AgentRun, RunStatus, Ticket
from loregarden.services.seed import seed_database
from loregarden.services.subprocess_lines import SubprocessLineReader
from sqlmodel import Session, SQLModel, create_engine, select
from sqlmodel.pool import StaticPool
from tests.test_permission_bridge import _FakeClock, _ScriptedProc, proc_factory

IDLE_BUDGET = 10

QUESTION = json.dumps(
    {
        "type": "control_request",
        "request_id": "q_wait",
        "request": {
            "subtype": "can_use_tool",
            "tool_name": "AskUserQuestion",
            "tool_input": {
                "questions": [
                    {
                        "question": "Which runner?",
                        "header": "Runner",
                        "options": [
                            {"label": "pytest", "description": "Python"},
                            {"label": "jest", "description": "Client"},
                        ],
                        "multiSelect": False,
                    }
                ]
            },
        },
    }
).encode()
RESULT = json.dumps({"type": "result", "is_error": False, "session_id": "s"}).encode()


@pytest.fixture(name="seeded")
def seeded_fixture():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        seed_database(session)
        ticket = session.exec(
            select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
        ).one()
        run = AgentRun(
            run_code="run_approval_wait",
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            agent_id="planner",
            stage_key="plan",
            status=RunStatus.RUNNING,
        )
        session.add(run)
        session.commit()
        session.refresh(run)
        yield session, ticket, run


def _drive(seeded, tmp_path, *, answer_after: float | None, approval_timeout: float = 3600.0):
    """Run the bridge over a question the person answers ``answer_after`` seconds in."""
    session, ticket, run = seeded
    proc = _ScriptedProc([QUESTION + b"\n", RESULT + b"\n"])
    clock = _FakeClock(50_000.0)
    asked_at: list[float] = []
    real_readline = SubprocessLineReader.readline

    def readline(reader, timeout=0.5):  # noqa: ARG001 - parity with the real one
        if not asked_at:
            proc.emit_next()
            asked_at.append(clock.now)
            return real_readline(reader, timeout=timeout)
        if answered(clock.now) is None:
            return None  # the agent is silent while it waits
        if proc.emit_next():
            return real_readline(reader, timeout=timeout)
        proc.finish()
        return None

    def answered(now: float) -> ApprovalResolution | None:
        if answer_after is None or now - asked_at[0] < answer_after:
            return None
        return ApprovalResolution(approved=True, updated_input={"answers": {"Which runner?": "x"}})

    def poll(_approval_id: str) -> ApprovalResolution | None:
        clock.advance(IDLE_BUDGET / 2)
        return answered(clock.now)

    invocation = SimpleNamespace(
        argv=["unused"], cwd=str(tmp_path), adapter="claude", resume_session_id="", env={}
    )
    with (
        mock.patch.object(permission_bridge, "_now", clock),
        mock.patch.object(permission_bridge, "poll_approval_resolution", poll),
        mock.patch.object(SubprocessLineReader, "readline", readline),
        mock.patch.object(
            permission_bridge.settings, "permission_approval_timeout_seconds", approval_timeout
        ),
    ):
        result = PermissionBridgeRunner(session).run(
            run_id=run.id,
            ticket=ticket,
            invocation=invocation,
            prompt="do work",
            timeout_seconds=IDLE_BUDGET,
            spawn_process=proc_factory(proc),
        )
    return result, proc


def test_a_slow_answer_does_not_time_the_agent_out(seeded, tmp_path):
    """Answered at three idle budgets: the run carries on and finishes."""
    result, proc = _drive(seeded, tmp_path, answer_after=IDLE_BUDGET * 3)

    assert result.status == RunStatus.SUCCEEDED, result.stderr
    assert proc.killed is False


def test_an_unanswered_wait_ends_on_the_approval_deadline(seeded, tmp_path):
    """Never answered: the approval's own deadline ends it, and says so."""
    result, proc = _drive(seeded, tmp_path, answer_after=None, approval_timeout=IDLE_BUDGET * 2.5)

    assert result.status == RunStatus.FAILED
    assert result.stderr.startswith("Timed out waiting for approval "), result.stderr
    assert proc.killed is True
