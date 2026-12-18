"""Cancelling an orchestration stops the agent of its in-flight stage.

On 2026-12-17 `loregarden_complete_orchestration status=cancelled` ended
orch_491039, and its planner (`sh -c` wrapper pid 80082, `claude -p` child pid
80100) ran on for minutes. The cancel wrote the orchestration row and nothing
else: the run's own `cancel_requested_at` was never set, so neither its cancel
poll nor the detached stop ever fired, and `fail_in_flight_children` spares a
live process by design (757).

The processes here are real, because what is under test is a signal reaching a
wrapper *and* the CLI it started, exactly as `agent_spawn` lays them out: a
session leader running a shell that runs a long-lived child.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import (
    AgentRun,
    OrchestrationRun,
    OrchestrationRunStatus,
    ProcessState,
    RunStatus,
    Ticket,
    WorkItemType,
)
from loregarden.models.domain.process_enums import DetachedStopOutcome
from loregarden.services import process_identity
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.process_identity import identify
from loregarden.services.runs import run_detached_stop
from loregarden.services.runs.run_detached_stop import stop_detached_process
from loregarden.services.tickets.ticket_service import TicketService
from sqlmodel import Session
from tests.process_probe import decided_reading, stamp_of

#: Attempts, not seconds: how many times to look for a written pid file or a
#: departed grandchild before the test gives up on observing it.
_LOOKS = 400


def _ticket(session: Session) -> Ticket:
    return TicketService(session).create_ticket(
        workspace_slug="loregarden",
        title="cancel stops its agent",
        work_item_type=WorkItemType.MILESTONE,
    )


def _orch(session: Session, ticket: Ticket) -> OrchestrationRun:
    run = OrchestrationRun(
        run_code="orch-cancel",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        status=OrchestrationRunStatus.RUNNING,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def _stage_run(
    session: Session, ticket: Ticket, orch: OrchestrationRun, *, pid: int, identity: str
) -> AgentRun:
    run = AgentRun(
        run_code="run-cancel-stage",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="planner",
        stage_key="plan",
        status=RunStatus.RUNNING,
        orchestration_run_id=orch.id,
        agent_pid=pid,
        agent_pid_identity=identity,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


class _Wrapped:
    """A detached `sh -c` wrapper and the long-lived child it started."""

    def __init__(self, tmp_path: Path) -> None:
        pid_file = tmp_path / "child.pid"
        # `sleep` stands in for `claude -p`: started by the wrapper, which waits on it.
        self.wrapper = subprocess.Popen(
            ["/bin/sh", "-c", 'sleep 60 & echo $! > "$1"; wait', "sh", str(pid_file)],
            start_new_session=True,
        )
        for _ in range(_LOOKS):
            text = pid_file.read_text().strip() if pid_file.exists() else ""
            if text:
                self.child_pid = int(text)
                break
            time.sleep(0.01)
        else:
            self.close()
            pytest.fail("the wrapper never reported its child's pid")

    def close(self) -> None:
        if self.wrapper.poll() is None:
            os.killpg(self.wrapper.pid, 9)
            self.wrapper.wait(timeout=5)
        child = getattr(self, "child_pid", None)
        if child is not None and identify(child).state is ProcessState.ALIVE:
            os.kill(child, 9)


@pytest.fixture(name="wrapped")
def wrapped_fixture(tmp_path):
    proc = _Wrapped(tmp_path)
    yield proc
    proc.close()


def _child_left(pid: int) -> ProcessState:
    """The child's state once it has had its looks at leaving; never UNKNOWN."""
    for _ in range(_LOOKS):
        if identify(pid).state is ProcessState.GONE:
            break
        time.sleep(0.01)
    return decided_reading(pid).state


def test_cancelling_an_orchestration_kills_the_wrapper_and_its_child_and_settles_the_run(
    db_session, wrapped
):
    ticket = _ticket(db_session)
    orch = _orch(db_session, ticket)
    pid = wrapped.wrapper.pid
    run = _stage_run(db_session, ticket, orch, pid=pid, identity=stamp_of(pid))

    OrchestrationCallbackService(db_session).complete_orchestration(
        orch, ticket, status=OrchestrationRunStatus.CANCELLED, message="operator cancel"
    )

    # The wrapper is ours to reap; reaping it here cannot make it die.
    wrapped.wrapper.wait(timeout=30)
    assert _child_left(wrapped.child_pid) is ProcessState.GONE, "the CLI child outlived the cancel"
    db_session.refresh(run)
    db_session.refresh(orch)
    assert run.status is RunStatus.CANCELLED
    assert run.cancel_requested_at is not None
    assert orch.run_code in run.stderr
    assert orch.status is OrchestrationRunStatus.CANCELLED
    # The driver, if still waiting on the stage, reads the end as a cancel.
    assert orch.cancel_requested_at is not None


def test_the_supervisors_transcript_survives_a_cancel_that_settled_the_run_first(
    db_session, wrapped
):
    """The race left by the fix above: the cancel settles the row, then the
    supervisor that owned the agent's pipe completes it with the whole stream."""
    ticket = _ticket(db_session)
    orch = _orch(db_session, ticket)
    pid = wrapped.wrapper.pid
    run = _stage_run(db_session, ticket, orch, pid=pid, identity=stamp_of(pid))

    OrchestrationCallbackService(db_session).complete_orchestration(
        orch, ticket, status=OrchestrationRunStatus.CANCELLED, message="operator cancel"
    )
    wrapped.wrapper.wait(timeout=30)
    # What `CliAgentExecutor` does once its child exits: complete with what it read.
    OrchestrationService(db_session).complete_run(
        db_session.get(AgentRun, run.id),
        status=RunStatus.CANCELLED,
        stdout='{"type": "assistant", "text": "drafting the plan"}',
        stderr="Cancelled by operator",
    )

    db_session.expire_all()
    row = db_session.get(AgentRun, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.stdout == '{"type": "assistant", "text": "drafting the plan"}'
    assert row.stderr.startswith(f"Cancelled with its orchestration {orch.run_code}")


def test_a_recorded_pid_whose_identity_no_longer_matches_is_not_signalled(db_session, wrapped):
    """A reused pid: alive, a session leader, but not the process the run recorded."""
    ticket = _ticket(db_session)
    orch = _orch(db_session, ticket)
    run = _stage_run(
        db_session, ticket, orch, pid=wrapped.wrapper.pid, identity="Thu Jan  1 00:00:00 1970"
    )

    with mock.patch.object(run_detached_stop.os, "killpg") as killpg:
        OrchestrationCallbackService(db_session).complete_orchestration(
            orch, ticket, status=OrchestrationRunStatus.CANCELLED, message="operator cancel"
        )

    killpg.assert_not_called()
    assert wrapped.wrapper.poll() is None, "a stranger's process was killed"
    db_session.refresh(run)
    # The run's own process is gone (a stranger holds its pid), so it settles.
    assert run.status is RunStatus.CANCELLED


def _ps_times_out(args, *rest, **kwargs):
    raise subprocess.TimeoutExpired(args, kwargs.get("timeout", 5))


def test_a_pid_ps_cannot_answer_about_is_not_signalled_and_the_run_stays_in_flight(
    db_session, wrapped
):
    ticket = _ticket(db_session)
    orch = _orch(db_session, ticket)
    pid = wrapped.wrapper.pid
    run = _stage_run(db_session, ticket, orch, pid=pid, identity=stamp_of(pid))

    with (
        mock.patch.object(process_identity.subprocess, "run", _ps_times_out),
        mock.patch.object(run_detached_stop.os, "killpg") as killpg,
    ):
        OrchestrationCallbackService(db_session).complete_orchestration(
            orch, ticket, status=OrchestrationRunStatus.CANCELLED, message="operator cancel"
        )

    killpg.assert_not_called()
    db_session.refresh(run)
    db_session.refresh(orch)
    # Nothing knows whether this run's agent is gone. Its stop flag is set, so
    # `stopped_runs_do_not_stay_in_flight` owns it, and the reply says so.
    assert run.status is RunStatus.RUNNING
    assert run.cancel_requested_at is not None
    assert f"{run.run_code} (pid {pid}) was not stopped: not_ours" in orch.error_message


def test_a_signal_the_kernel_refuses_is_reported_failed_not_stopped(db_session, wrapped):
    ticket = _ticket(db_session)
    orch = _orch(db_session, ticket)
    pid = wrapped.wrapper.pid
    run = _stage_run(db_session, ticket, orch, pid=pid, identity=stamp_of(pid))

    with mock.patch.object(
        run_detached_stop.os, "killpg", side_effect=PermissionError(1, "Operation not permitted")
    ):
        assert stop_detached_process(run) is DetachedStopOutcome.FAILED
        OrchestrationCallbackService(db_session).complete_orchestration(
            orch, ticket, status=OrchestrationRunStatus.CANCELLED, message="operator cancel"
        )

    db_session.refresh(run)
    db_session.refresh(orch)
    assert run.status is RunStatus.RUNNING
    assert "was not stopped: failed" in orch.error_message


def test_a_finish_that_is_not_a_cancel_still_leaves_a_live_agent_alone(db_session, wrapped):
    """757 stands: a FAILED or SUCCEEDED parent is not an order to stop."""
    ticket = _ticket(db_session)
    orch = _orch(db_session, ticket)
    pid = wrapped.wrapper.pid
    run = _stage_run(db_session, ticket, orch, pid=pid, identity=stamp_of(pid))

    with mock.patch.object(run_detached_stop.os, "killpg") as killpg:
        OrchestrationCallbackService(db_session).complete_orchestration(
            orch, ticket, status=OrchestrationRunStatus.FAILED, message="failed"
        )

    killpg.assert_not_called()
    db_session.refresh(run)
    assert run.status is RunStatus.RUNNING
    assert run.cancel_requested_at is None
