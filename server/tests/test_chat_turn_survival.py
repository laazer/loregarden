"""A chat turn whose agent outlived the restart keeps its row (3340).

`./scripts/reload-backend.sh` replaces the server process; it does not kill the
chat turn's CLI, which is reparented and keeps making tool calls. The boot
reapers settled every `pending` row anyway, so the operator was shown "Baxter
was interrupted by a server restart" for a turn that was still working, and
`loregarden_register_chat_wait` refused `no_in_flight_turn` for the rest of it —
a push started in that turn became unwatchable.

The identity check is the point, not the liveness check: a pid alone is not
evidence, because pids are recycled. The fail-closed direction is the reaper's,
and the opposite of `run_reattach`'s: spare what you cannot prove is dead, and
let the invariant ask again.
"""

from __future__ import annotations

import io
import os
import threading
from datetime import timedelta
from pathlib import Path

import pytest
from loregarden.agents.cli_claude import build_interactive_invocation
from loregarden.agents.executors.permission_bridge import PermissionBridgeRunner
from loregarden.models.domain import (
    AgentRun,
    BaxterChatMessage,
    BaxterChatSession,
    BranchTriageMessage,
    ChatSurface,
    RunStatus,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.baxter_chat_run_service import fail_interrupted_baxter_chat_turns
from loregarden.services.branch_triage_run_service import fail_interrupted_branch_triage_turns
from loregarden.services.chat_turn_liveness_invariant import (
    pending_chat_turns_whose_agent_exited,
    settle_chat_turns_whose_agent_exited,
)
from loregarden.services.chat_turn_survival import (
    PID_RECORD_WINDOW_SECONDS,
    turn_agent_is_gone,
    work_turn_here,
)
from loregarden.services.chat_wait import _running_origin
from loregarden.services.runs.run_reattach import surviving_runs
from loregarden.services.tickets.ticket_service import TicketService
from loregarden.services.triage_run_service import fail_interrupted_triage_turns
from sqlmodel import Session
from tests.process_probe import stamp_of

#: A pid no process on a sane machine holds. The point is that it is gone, not
#: which process it was.
_DEAD_PID = 2147483646


def _home_turn(session: Session, *, pid: int | None, identity: str) -> BaxterChatMessage:
    workspace = Workspace(slug="proj", name="proj", repo_path="/nonexistent/proj")
    session.add(workspace)
    session.commit()
    chat = BaxterChatSession(workspace_id=workspace.id, title="Drive it")
    run = AgentRun(
        run_code="r_home",
        ticket_id=None,
        workspace_id=workspace.id,
        agent_id="triage",
        stage_key="home-chat",
        status=RunStatus.RUNNING,
        agent_pid=pid,
        agent_pid_identity=identity,
    )
    session.add(chat)
    session.add(run)
    session.commit()
    reply = BaxterChatMessage(session_id=chat.id, role="assistant", status="pending", run_id=run.id)
    session.add(reply)
    session.commit()
    session.refresh(reply)
    return reply


def _branch_turn(session: Session, *, pid: int | None, identity: str) -> BranchTriageMessage:
    workspace = Workspace(slug="branchy", name="branchy", repo_path="/nonexistent/branchy")
    session.add(workspace)
    session.commit()
    run = AgentRun(
        run_code="r_branch",
        ticket_id=None,
        workspace_id=workspace.id,
        agent_id="triage",
        stage_key="branch-triage",
        status=RunStatus.RUNNING,
        agent_pid=pid,
        agent_pid_identity=identity,
    )
    session.add(run)
    session.commit()
    reply = BranchTriageMessage(
        workspace_id=workspace.id,
        branch="fix/thing",
        role="assistant",
        status="pending",
        run_id=run.id,
    )
    session.add(reply)
    session.commit()
    session.refresh(reply)
    return reply


def _began(session: Session, reply, *, seconds_ago: int) -> None:
    """Age the turn's run, which is what the spawn window measures."""
    run = session.get(AgentRun, reply.run_id)
    run.started_at = utcnow() - timedelta(seconds=seconds_ago)
    session.add(run)
    session.commit()


@pytest.fixture
def live_home_turn(isolated_db) -> tuple[Session, BaxterChatMessage]:
    """A pending Home turn whose agent is this very process, so it is provably alive."""
    session = Session(isolated_db)
    reply = _home_turn(session, pid=os.getpid(), identity=stamp_of(os.getpid()))
    return session, reply


def test_a_restart_leaves_a_live_home_turn_pending(live_home_turn) -> None:
    session, reply = live_home_turn

    settled = fail_interrupted_baxter_chat_turns(session)

    assert settled == []
    session.refresh(reply)
    assert reply.status == "pending"
    run = session.get(AgentRun, reply.run_id)
    assert run.status is RunStatus.RUNNING


def test_a_restart_still_settles_a_home_turn_whose_agent_is_gone(isolated_db) -> None:
    with Session(isolated_db) as session:
        reply = _home_turn(session, pid=_DEAD_PID, identity="Wed Jan  1 00:00:00 2020")

        settled = fail_interrupted_baxter_chat_turns(session)

        assert [m.id for m in settled] == [reply.id]
        session.refresh(reply)
        assert reply.status == "failed"
        assert "restart" in reply.content
        assert session.get(AgentRun, reply.run_id).status is RunStatus.FAILED


def test_a_turn_that_recorded_no_process_is_still_settled(isolated_db) -> None:
    """Every turn from before the pid was recorded, and every read-only one-shot."""
    with Session(isolated_db) as session:
        reply = _home_turn(session, pid=None, identity="")
        _began(session, reply, seconds_ago=PID_RECORD_WINDOW_SECONDS + 1)

        assert [m.id for m in fail_interrupted_baxter_chat_turns(session)] == [reply.id]


def test_a_turn_whose_cli_is_still_spawning_is_spared(isolated_db) -> None:
    """The wake turn of 3340's second cause: RUNNING at .395, reaped at .399, pid at .50.

    The run goes RUNNING before the CLI exists, so inside the spawn window an
    absent pid is not evidence of death.
    """
    with Session(isolated_db) as session:
        reply = _home_turn(session, pid=None, identity="")
        _began(session, reply, seconds_ago=1)

        assert fail_interrupted_baxter_chat_turns(session) == []
        session.refresh(reply)
        assert reply.status == "pending"
        assert session.get(AgentRun, reply.run_id).status is RunStatus.RUNNING


def test_a_spared_mid_spawn_turn_can_still_register_a_wait(isolated_db) -> None:
    """What the refusal cost: `_running_origin` is what register_chat_wait reads."""
    with Session(isolated_db) as session:
        reply = _home_turn(session, pid=None, identity="")
        _began(session, reply, seconds_ago=1)
        chat_session_id = reply.session_id

        fail_interrupted_baxter_chat_turns(session)
        origin = _running_origin(
            session,
            ChatSurface.HOME,
            ticket_id=None,
            chat_session_id=chat_session_id,
            workspace_slug=None,
            branch=None,
        )

        assert origin is not None and origin.id == reply.run_id


def test_a_queued_turn_is_never_reaped(isolated_db) -> None:
    """Nothing ran, so nothing was cut off: `start_queued` starts it instead.

    run_2d1f2e (2026-12-25) was failed as "interrupted by a server restart" while
    QUEUED, 1 ms before its thread claimed it. Its agent then worked, and the reply
    was dropped as late.
    """
    with Session(isolated_db) as session:
        reply = _home_turn(session, pid=None, identity="")
        run = session.get(AgentRun, reply.run_id)
        run.status = RunStatus.QUEUED
        session.add(run)
        session.commit()
        _began(session, reply, seconds_ago=PID_RECORD_WINDOW_SECONDS + 1)

        assert fail_interrupted_baxter_chat_turns(session) == []
        assert fail_interrupted_triage_turns(session) == []


def test_a_turn_a_thread_here_is_running_is_never_reaped(isolated_db) -> None:
    """A one-shot records no pid, and a reply settles after its agent exits."""
    with Session(isolated_db) as session:
        reply = _home_turn(session, pid=_DEAD_PID, identity="whoever held it")
        _began(session, reply, seconds_ago=PID_RECORD_WINDOW_SECONDS + 1)
        release = threading.Event()
        recorded = threading.Event()

        def work() -> None:
            work_turn_here(reply.run_id)
            recorded.set()
            release.wait(10)

        worker = threading.Thread(target=work)
        run_id = reply.run_id
        worker.start()
        try:
            assert recorded.wait(10)
            assert not turn_agent_is_gone(session, run_id)
            assert fail_interrupted_baxter_chat_turns(session) == []
        finally:
            release.set()
            worker.join(10)

        assert turn_agent_is_gone(session, run_id)


def test_the_triage_reaper_spares_a_live_home_turns_run(live_home_turn) -> None:
    """The hole the Home reaper's liveness test could not close (lg-carry-product-3523).

    `fail_interrupted_triage_turns` selects every `agent_id=triage` run, Home
    chat's included, and took no liveness test at all. At boot it ran first and
    failed the live Home run outright; the Home reaper then read a FAILED run
    with no pid, called the turn gone, and `register_chat_wait` refused
    `no_in_flight_turn` for the rest of it — so nothing that turn started could
    wake the thread.
    """
    session, reply = live_home_turn

    assert fail_interrupted_triage_turns(session) == []
    session.refresh(reply)
    assert reply.status == "pending"
    assert session.get(AgentRun, reply.run_id).status is RunStatus.RUNNING
    assert fail_interrupted_baxter_chat_turns(session) == []
    session.close()


def test_the_triage_reaper_still_settles_a_home_turn_whose_agent_is_gone(isolated_db) -> None:
    with Session(isolated_db) as session:
        reply = _home_turn(session, pid=_DEAD_PID, identity="whoever held it")

        assert [run.id for run in fail_interrupted_triage_turns(session)] == [reply.run_id]


def test_the_branch_sweep_takes_the_same_liveness_test(isolated_db) -> None:
    session = Session(isolated_db)
    live = _branch_turn(session, pid=os.getpid(), identity=stamp_of(os.getpid()))

    assert fail_interrupted_branch_triage_turns(session) == []
    session.refresh(live)
    assert live.status == "pending"
    session.close()


def test_the_branch_sweep_settles_a_dead_turn(isolated_db) -> None:
    with Session(isolated_db) as session:
        reply = _branch_turn(session, pid=_DEAD_PID, identity="Wed Jan  1 00:00:00 2020")

        assert [m.id for m in fail_interrupted_branch_triage_turns(session)] == [reply.id]
        session.refresh(reply)
        assert reply.status == "failed"


def test_register_chat_wait_finds_the_turn_that_survived(live_home_turn) -> None:
    """AC4: `_running_origin` is what `register_chat_wait` refuses on when it is empty."""
    session, reply = live_home_turn
    chat = session.get(BaxterChatSession, session.get(BaxterChatMessage, reply.id).session_id)

    fail_interrupted_baxter_chat_turns(session)
    origin = _running_origin(
        session,
        ChatSurface.HOME,
        ticket_id=None,
        chat_session_id=chat.id,
        workspace_slug=None,
        branch=None,
    )

    assert origin is not None
    assert origin.id == reply.run_id


def test_a_spared_home_turn_is_not_adopted_by_the_new_server(live_home_turn) -> None:
    """Recording the pid must not make `run_reattach` resume a conversation it cannot read."""
    session, reply = live_home_turn

    assert reply.run_id not in {run.id for run in surviving_runs(session)}


def test_the_invariant_settles_a_spared_turn_once_its_agent_exits(isolated_db) -> None:
    with Session(isolated_db) as session:
        reply = _home_turn(session, pid=_DEAD_PID, identity="Wed Jan  1 00:00:00 2020")

        violations = pending_chat_turns_whose_agent_exited(session)
        assert [v.subject_id for v in violations] == [reply.id]

        assert settle_chat_turns_whose_agent_exited(session, violations) == 1
        session.refresh(reply)
        assert reply.status == "failed"


def test_the_invariant_is_silent_while_the_agent_is_alive(live_home_turn) -> None:
    session, _reply = live_home_turn

    assert pending_chat_turns_whose_agent_exited(session) == []


class _ExitedProc:
    """A CLI that produces nothing and has already exited."""

    returncode = 0

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.stdin = io.BytesIO()
        self.stderr = None
        self.stdout = self

    def readline(self) -> str:
        return ""

    def poll(self) -> int | None:
        return 0

    def wait(self, timeout: float | None = None) -> int:
        return 0

    def kill(self) -> None:
        self.returncode = 1


def test_the_bridge_records_the_pid_it_spawned(db_session: Session, tmp_path: Path) -> None:
    """AC1: without this there is nothing for the reapers above to test."""
    ticket = TicketService(db_session).create_ticket(
        workspace_slug="loregarden", title="bridge pid", work_item_type=WorkItemType.MILESTONE
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    run = AgentRun(
        run_code="run_bridge_pid",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="triage",
        stage_key="home-chat",
        status=RunStatus.RUNNING,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    prompt = tmp_path / "prompt.md"
    prompt.write_text("do work", encoding="utf-8")
    invocation = build_interactive_invocation(
        adapter="claude", prompt_file=prompt, workspace_root=repo
    )

    PermissionBridgeRunner(db_session).run(
        run_id=run.id,
        ticket=ticket,
        invocation=invocation,
        prompt="do work",
        timeout_seconds=5,
        spawn_process=lambda *args, **kwargs: _ExitedProc(os.getpid()),
    )

    db_session.expire_all()
    stored = db_session.get(AgentRun, run.id)
    assert stored.agent_pid == os.getpid()
    assert stored.agent_pid_identity == stamp_of(os.getpid())
