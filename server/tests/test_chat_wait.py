"""Chat wait/resume: one table, one tool, one poller. Spec R2–R7.

A chat turn that backgrounds work registers a pid; process exit starts a new
AgentRun on the same thread; Stop/timeout/cap/boot-UNKNOWN write a Loregarden
system message. Never drop. The named regression is
``test_triage_register_then_child_exit_starts_second_agent_run``.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import time
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from loregarden.agents.chat_wait_recipe import DETACH_RECIPE
from loregarden.agents.executors.approval_scope import HOME_CHAT_STAGE_KEY
from loregarden.agents.executors.permission_bridge import BRANCH_TRIAGE_STAGE_KEY
from loregarden.mcp.chat_wait_tool import TOOL_DEFINITIONS
from loregarden.mcp.tool_ids import (
    McpTool,
)
from loregarden.mcp.tools import execute_tool, normalize_tool_arguments
from loregarden.models.domain import (
    AgentRun,
    BaxterChatMessage,
    BaxterChatSession,
    BranchTriageMessage,
    ChatSurface,
    InitiativeDriveWake,
    InitiativePlan,
    ProcessState,
    RunStatus,
    Ticket,
    TriageMessage,
    Workspace,
)
from loregarden.models.domain.chat_wait_enums import (
    ChatWaitRefuseReason,
    ChatWaitStatus,
    ChatWaitUnknownPolicy,
)
from loregarden.models.domain.chat_wait_tables import ChatWait
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.process_enums import AgentTransport
from loregarden.services.baxter_chat_run_service import (
    cancel_baxter_chat_turn,
    start_baxter_chat_turn,
)
from loregarden.services.baxter_chat_service import (
    baxter_chat_run_status,
)
from loregarden.services.branch_triage_chat_service import branch_triage_run_status
from loregarden.services.branch_triage_run_service import (
    cancel_branch_triage_turn,
    start_branch_triage_run,
)
from loregarden.services.chat_wait import (
    MAX_CHAT_WAIT_CHAIN,
    continuation_blocks,
    continuation_prompt,
    exit_recorded_at,
    held_for_text,
    moved_work,
    outstanding_for,
    read_exit,
    register,
    take_continuation,
    thread_key,
)
from loregarden.services.chat_wait_watch import (
    poll_chat_waits,
    resume_chat_waits,
    wait_exit_code,
)
from loregarden.services.process_identity import identify, session_of
from loregarden.services.runs.run_concurrency import TRIAGE_STAGE_KEY, new_run_code
from loregarden.services.triage_run_service import (
    cancel_triage_turn,
    start_triage_run,
)
from loregarden.services.triage_service import (
    TRIAGE_AGENT_ID,
    build_triage_prompt,
    list_triage_messages,
    triage_run_status,
    triage_snapshot,
)
from sqlmodel import Session, col, select
from tests.factories import make_workspace_ticket
from tests.slow_test_ceiling import load_factor

STOP_COPY = (
    "Stopped waiting for {command} at your request. "
    "The process was not killed — ask again, or watch {log_path}."
)
TIMEOUT_COPY = (
    "Gave up waiting for {command} after 2 hours. "
    "The process was not killed — ask again, or watch {log_path}."
)
CAP_COPY = (
    "This thread has continued 3 times in a row from background work. "
    "{command} finished but another turn was not started — ask again, or watch {log_path}."
)
BOOT_UNKNOWN_COPY = (
    "Lost track of {command} after a server restart. "
    "It may still be running — ask again, or watch {log_path}."
)


COMMAND = "git push origin HEAD"
BRANCH = "chat-wait-branch"


# ---- fixtures -----------------------------------------------------------


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session) -> Ticket:
    return make_workspace_ticket(db_session, "chat-wait-ticket")


@pytest.fixture(name="workspace")
def workspace_fixture(db_session: Session, ticket: Ticket) -> Workspace:
    workspace = db_session.get(Workspace, ticket.workspace_id)
    assert workspace is not None
    return workspace


@contextmanager
def _child(*, new_session: bool):
    proc = subprocess.Popen(["sleep", "60"], start_new_session=new_session)
    try:
        yield proc
    finally:
        proc.kill()
        proc.wait()


def _log(tmp_path: Path, *, body: str = "ok\n", rc: int | None = 0, name: str = "job.log") -> Path:
    """A log and, by default, an `.rc` beside it.

    The `.rc` is written now, so it predates any wait registered after this call
    and `read_exit` reads it as an earlier child's (lg-carry-product-3370). A
    test that asserts a real exit code must record it with `_record_exit` after
    registering, which is the order the production wrapper writes it in.
    """
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    if rc is not None:
        path.with_name(path.name + ".rc").write_text(str(rc), encoding="utf-8")
    return path


def _record_exit(log_path: Path, rc: int) -> None:
    """What the detach wrapper does when the child exits: write `{log}.rc`."""
    log_path.with_name(log_path.name + ".rc").write_text(str(rc), encoding="utf-8")


def _succeed_run(db_session: Session, run: AgentRun) -> None:
    """Origin turn finished: run SUCCEEDED and its pending assistant settled."""
    run.status = RunStatus.SUCCEEDED
    db_session.add(run)
    home = db_session.exec(
        select(BaxterChatMessage).where(
            BaxterChatMessage.run_id == run.id,
            BaxterChatMessage.status == "pending",
        )
    ).first()
    if home is not None:
        home.status = "complete"
        db_session.add(home)
    branch = db_session.exec(
        select(BranchTriageMessage).where(
            BranchTriageMessage.run_id == run.id,
            BranchTriageMessage.status == "pending",
        )
    ).first()
    if branch is not None:
        branch.status = "complete"
        db_session.add(branch)
    db_session.commit()
    db_session.refresh(run)


def _stamp_agent(run: AgentRun, pid: int, db_session: Session) -> None:
    reading = identify(pid)
    run.agent_pid = pid
    run.agent_pid_identity = reading.stamp
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)


def _running_triage(db_session: Session, ticket: Ticket) -> AgentRun:
    run = AgentRun(
        run_code="run_wait_triage",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id=TRIAGE_AGENT_ID,
        stage_key=TRIAGE_STAGE_KEY,
        status=RunStatus.RUNNING,
        auto_approve=True,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    _stamp_agent(run, os.getpid(), db_session)
    return run


def _home_session(db_session: Session, workspace: Workspace) -> BaxterChatSession:
    chat = BaxterChatSession(workspace_id=workspace.id, title="wait home")
    db_session.add(chat)
    db_session.commit()
    db_session.refresh(chat)
    return chat


def _bind_pending_home(
    db_session: Session, chat: BaxterChatSession, run: AgentRun
) -> BaxterChatMessage:
    message = BaxterChatMessage(
        session_id=chat.id,
        role="assistant",
        content="",
        status="pending",
        run_id=run.id,
    )
    db_session.add(message)
    db_session.commit()
    db_session.refresh(message)
    return message


def _bind_pending_branch(
    db_session: Session, workspace: Workspace, run: AgentRun, *, branch: str
) -> BranchTriageMessage:
    message = BranchTriageMessage(
        workspace_id=workspace.id,
        branch=branch,
        role="assistant",
        content="",
        status="pending",
        run_id=run.id,
    )
    db_session.add(message)
    db_session.commit()
    db_session.refresh(message)
    return message


def _running_home(db_session: Session, workspace: Workspace, chat: BaxterChatSession) -> AgentRun:
    run = AgentRun(
        run_code=new_run_code(),
        ticket_id=None,
        workspace_id=workspace.id,
        agent_id=TRIAGE_AGENT_ID,
        stage_key=HOME_CHAT_STAGE_KEY,
        status=RunStatus.RUNNING,
        auto_approve=True,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    _stamp_agent(run, os.getpid(), db_session)
    _bind_pending_home(db_session, chat, run)
    return run


def _running_branch(db_session: Session, workspace: Workspace, *, branch: str = BRANCH) -> AgentRun:
    run = AgentRun(
        run_code=new_run_code(),
        ticket_id=None,
        workspace_id=workspace.id,
        agent_id=TRIAGE_AGENT_ID,
        stage_key=BRANCH_TRIAGE_STAGE_KEY,
        status=RunStatus.RUNNING,
        auto_approve=True,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    _stamp_agent(run, os.getpid(), db_session)
    _bind_pending_branch(db_session, workspace, run, branch=branch)
    return run


def _payload(raw: str) -> dict:
    return json.loads(raw)


def _mcp(session: Session, arguments: dict, *, orchestrated: bool = False) -> dict:
    return _payload(
        execute_tool(
            session,
            McpTool.REGISTER_CHAT_WAIT,
            normalize_tool_arguments(McpTool.REGISTER_CHAT_WAIT, arguments),
            orchestrated=orchestrated,
        )
    )


def _system_triage(session: Session, ticket_id: str) -> list[TriageMessage]:
    return list(
        session.exec(
            select(TriageMessage).where(
                TriageMessage.ticket_id == ticket_id,
                TriageMessage.role == "system",
            )
        ).all()
    )


def _runs_for_ticket(session: Session, ticket_id: str) -> list[AgentRun]:
    return list(
        session.exec(
            select(AgentRun)
            .where(AgentRun.ticket_id == ticket_id)
            .order_by(col(AgentRun.created_at).asc())
        ).all()
    )


# ---- R2.3 constants -----------------------------------------------------


def test_baxter_chat_message_has_additive_run_id():
    """R2.7. Matches BranchTriageMessage.run_id; origin turns mint AgentRun."""
    assert "run_id" in BaxterChatMessage.model_fields


# ---- R2.2 thread_key ----------------------------------------------------


def test_thread_key_is_session_ticket_or_slug_unit_separator_branch(ticket, workspace):
    chat_id = "sess-wait"
    assert thread_key(ChatSurface.HOME, chat_session_id=chat_id) == chat_id
    assert thread_key(ChatSurface.TICKET_TRIAGE, ticket_id=ticket.id) == ticket.id
    assert (
        thread_key(
            ChatSurface.BRANCH_TRIAGE,
            workspace_slug=workspace.slug,
            branch=BRANCH,
        )
        == f"{workspace.slug}\x1f{BRANCH}"
    )


def test_thread_key_rejects_studio_and_planner():
    with pytest.raises(ValueError):
        thread_key(ChatSurface.TICKET_STUDIO, ticket_id="nope")
    with pytest.raises(ValueError):
        thread_key(ChatSurface.INITIATIVE_PLANNER, ticket_id="nope")


# ---- R2 register contract -----------------------------------------------


def test_detached_alive_pid_registers_an_outstanding_row(db_session, ticket, tmp_path):
    origin = _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    with _child(new_session=True) as child:
        result = register(
            db_session,
            pid=child.pid,
            command=COMMAND,
            log_path=str(log_path),
            ticket_id=ticket.id,
        )
        assert result["ok"] is True
        assert result["wait_id"]
        assert result["deadline"]
        row = db_session.get(ChatWait, result["wait_id"])
        assert row is not None
        assert row.status is ChatWaitStatus.OUTSTANDING
        assert row.surface is ChatSurface.TICKET_TRIAGE
        assert row.thread_key == ticket.id
        assert row.origin_run_id == origin.id
        assert row.pid == child.pid
        assert row.pid_identity
        assert row.command == COMMAND
        assert row.log_path == str(log_path)
        assert row.deadline == row.registered_at + timedelta(seconds=7200)


def test_a_child_spawned_like_the_permission_bridge_is_same_session(db_session, ticket, tmp_path):
    """R2 risk: permission_bridge Popen has no start_new_session."""
    _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    with _child(new_session=False) as child:
        assert session_of(child.pid) == os.getsid(os.getpid())
        result = register(
            db_session,
            pid=child.pid,
            command=COMMAND,
            log_path=str(log_path),
            ticket_id=ticket.id,
        )
        assert result["ok"] is False
        assert result["error_kind"] == ChatWaitRefuseReason.SAME_SESSION.value
        assert outstanding_for(db_session, ChatSurface.TICKET_TRIAGE, ticket.id) is None


def test_a_child_spawned_like_agent_spawn_is_accepted_when_not_the_agent(
    db_session, ticket, tmp_path
):
    """agent_spawn._spawn_detached uses start_new_session=True."""
    _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    with _child(new_session=True) as child:
        assert session_of(child.pid) != os.getsid(os.getpid())
        result = register(
            db_session,
            pid=child.pid,
            command=COMMAND,
            log_path=str(log_path),
            ticket_id=ticket.id,
        )
        assert result["ok"] is True


def test_registering_the_originating_agent_pid_is_same_session(db_session, ticket, tmp_path):
    origin = _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    with _child(new_session=True) as child:
        origin.agent_pid = child.pid
        db_session.add(origin)
        db_session.commit()
        result = register(
            db_session,
            pid=child.pid,
            command=COMMAND,
            log_path=str(log_path),
            ticket_id=ticket.id,
        )
        assert result["ok"] is False
        assert result["error_kind"] == ChatWaitRefuseReason.SAME_SESSION.value


def test_detached_origin_without_agent_pid_cannot_prove_detach(db_session, ticket, tmp_path):
    """A detached agent (it has a transport) whose identity record failed has an
    unknowable session, so a child cannot be proven to be outside it."""
    origin = _running_triage(db_session, ticket)
    origin.agent_pid = None
    origin.agent_transport = AgentTransport.FILE
    db_session.add(origin)
    db_session.commit()
    log_path = _log(tmp_path)
    with _child(new_session=True) as child:
        result = register(
            db_session,
            pid=child.pid,
            command=COMMAND,
            log_path=str(log_path),
            ticket_id=ticket.id,
        )
        assert result["ok"] is False
        assert result["error_kind"] == ChatWaitRefuseReason.SAME_SESSION.value


def _as_bridge_run(db_session: Session, run: AgentRun) -> AgentRun:
    """What `PermissionBridgeRunner` leaves on a chat run: no pid, no transport.

    The fixtures above stamp the test process as the agent, which no chat turn
    ever has. Every home-chat run in the live database has neither field.
    """
    run.agent_pid = None
    run.agent_pid_identity = ""
    run.agent_transport = None
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    return run


def test_home_turn_spawned_by_the_bridge_registers_a_detached_child(
    db_session, workspace, tmp_path
):
    """Regression: every Home registration was refused `same_session`, because
    the bridge records no agent_pid and a missing pid read as "not detached"."""
    chat = _home_session(db_session, workspace)
    _as_bridge_run(db_session, _running_home(db_session, workspace, chat))
    with _child(new_session=True) as child:
        result = register(
            db_session,
            pid=child.pid,
            command=COMMAND,
            log_path=str(_log(tmp_path)),
            chat_session_id=chat.id,
        )
        assert result["ok"] is True, result
        assert outstanding_for(db_session, ChatSurface.HOME, chat.id) is not None


def test_bridge_turn_child_still_in_the_server_session_is_refused(db_session, workspace, tmp_path):
    """`cmd &` and `nohup cmd &` keep the server's session: still refused."""
    chat = _home_session(db_session, workspace)
    _as_bridge_run(db_session, _running_home(db_session, workspace, chat))
    with _child(new_session=False) as child:
        result = register(
            db_session,
            pid=child.pid,
            command=COMMAND,
            log_path=str(_log(tmp_path)),
            chat_session_id=chat.id,
        )
        assert result["ok"] is False
        assert result["error_kind"] == ChatWaitRefuseReason.SAME_SESSION.value


def test_session_of_none_on_the_child_is_same_session(db_session, ticket, tmp_path):
    _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    with _child(new_session=True) as child:
        with patch("loregarden.services.chat_wait.session_of", return_value=None):
            result = register(
                db_session,
                pid=child.pid,
                command=COMMAND,
                log_path=str(log_path),
                ticket_id=ticket.id,
            )
        assert result["ok"] is False
        assert result["error_kind"] == ChatWaitRefuseReason.SAME_SESSION.value


def test_gone_pid_is_not_alive(db_session, ticket, tmp_path):
    _running_triage(db_session, ticket)
    result = register(
        db_session,
        pid=2147483000,
        command=COMMAND,
        log_path=str(_log(tmp_path)),
        ticket_id=ticket.id,
    )
    assert result["ok"] is False
    assert result["error_kind"] == ChatWaitRefuseReason.NOT_ALIVE.value
    assert outstanding_for(db_session, ChatSurface.TICKET_TRIAGE, ticket.id) is None


def test_empty_stamp_from_identify_is_not_a_row(db_session, ticket, tmp_path):
    """R2: do not copy record_process_identity's swallow."""
    _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    with _child(new_session=True) as child:
        fake = type(identify(os.getpid()))(ProcessState.ALIVE, "")
        with patch("loregarden.services.chat_wait.identify", return_value=fake):
            result = register(
                db_session,
                pid=child.pid,
                command=COMMAND,
                log_path=str(log_path),
                ticket_id=ticket.id,
            )
        assert result["ok"] is False
        assert result["error_kind"] == ChatWaitRefuseReason.NOT_ALIVE.value


def test_a_turn_registers_both_children_it_started(db_session, ticket, tmp_path):
    """lg-carry-product-3302 AC1. The usual pair: a push, and a merge-queue wait.
    Two children, so two logs — one file could only hold one of their outputs."""
    _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    queue_log = _log(tmp_path, name="queue.log")
    with _child(new_session=True) as push, _child(new_session=True) as queue_wait:
        first = register(
            db_session,
            pid=push.pid,
            command=COMMAND,
            log_path=str(log_path),
            ticket_id=ticket.id,
        )
        second = register(
            db_session,
            pid=queue_wait.pid,
            command="merge-queue wait abc",
            log_path=str(queue_log),
            ticket_id=ticket.id,
        )
        assert first["ok"] is True
        assert second["ok"] is True, second
        assert first["wait_id"] != second["wait_id"]
        rows = db_session.exec(
            select(ChatWait).where(
                ChatWait.thread_key == ticket.id,
                ChatWait.status == ChatWaitStatus.OUTSTANDING,
            )
        ).all()
        assert {row.pid for row in rows} == {push.pid, queue_wait.pid}


def test_registering_the_same_child_twice_is_already_waiting(db_session, ticket, tmp_path):
    """A repeated call is not a second child; the thread keeps one row for it."""
    _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    with _child(new_session=True) as child:
        assert (
            register(
                db_session,
                pid=child.pid,
                command=COMMAND,
                log_path=str(log_path),
                ticket_id=ticket.id,
            )["ok"]
            is True
        )
        result = register(
            db_session,
            pid=child.pid,
            command=COMMAND,
            log_path=str(log_path),
            ticket_id=ticket.id,
        )
        assert result["ok"] is False
        assert result["error_kind"] == ChatWaitRefuseReason.ALREADY_WAITING.value
        rows = db_session.exec(
            select(ChatWait).where(
                ChatWait.thread_key == ticket.id,
                ChatWait.status == ChatWaitStatus.OUTSTANDING,
            )
        ).all()
        assert len(rows) == 1


def test_a_wait_whose_child_exited_does_not_refuse_the_next_registration(
    db_session, ticket, tmp_path
):
    """lg-carry-product-3302 AC2. A sequential pair works before the watcher reaps."""
    _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    with _child(new_session=True) as first:
        assert (
            register(
                db_session,
                pid=first.pid,
                command=COMMAND,
                log_path=str(log_path),
                ticket_id=ticket.id,
            )["ok"]
            is True
        )
        first.kill()
        first.wait()
    with _child(new_session=True) as second:
        result = register(
            db_session,
            pid=second.pid,
            command="merge-queue wait abc",
            log_path=str(log_path),
            ticket_id=ticket.id,
        )
        assert result["ok"] is True, result


def test_a_second_watch_on_a_live_command_is_refused_and_names_the_existing_wait(
    db_session, ticket, tmp_path
):
    """lg-carry-product-3369 AC1. One child, one wait: a merge-queue entry watched
    twice wakes the thread twice for one merge."""
    _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    with _child(new_session=True) as first, _child(new_session=True) as second:
        opened = register(
            db_session,
            pid=first.pid,
            command=COMMAND,
            log_path=str(log_path),
            ticket_id=ticket.id,
        )
        assert opened["ok"] is True
        result = register(
            db_session,
            pid=second.pid,
            command=COMMAND,
            log_path=str(log_path),
            ticket_id=ticket.id,
        )
        assert result["ok"] is False
        assert result["error_kind"] == ChatWaitRefuseReason.ALREADY_WAITING.value
        assert result["already_watching"] == {
            "wait_id": opened["wait_id"],
            "pid": first.pid,
            "command": COMMAND,
            "log_path": str(log_path),
        }
        rows = db_session.exec(
            select(ChatWait).where(
                ChatWait.thread_key == ticket.id,
                ChatWait.status == ChatWaitStatus.OUTSTANDING,
            )
        ).all()
        assert len(rows) == 1


def test_a_second_watch_on_a_live_log_file_is_refused_however_the_command_is_worded(
    db_session, ticket, tmp_path
):
    """lg-carry-product-3376. The command is free text a later turn annotates; the
    log file is the identity of one child's output. Two live children writing one
    log cannot both be the thing being watched."""
    _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    with _child(new_session=True) as first, _child(new_session=True) as second:
        opened = register(
            db_session,
            pid=first.pid,
            command=f"{COMMAND} (census ceiling fix for PR #1425)",
            log_path=str(log_path),
            ticket_id=ticket.id,
        )
        assert opened["ok"] is True
        result = register(
            db_session,
            pid=second.pid,
            command=COMMAND,
            log_path=str(log_path),
            ticket_id=ticket.id,
        )
        assert result["ok"] is False, result
        assert result["error_kind"] == ChatWaitRefuseReason.ALREADY_WAITING.value
        assert result["already_watching"]["wait_id"] == opened["wait_id"]
        rows = db_session.exec(
            select(ChatWait).where(
                ChatWait.thread_key == ticket.id,
                ChatWait.status == ChatWaitStatus.OUTSTANDING,
            )
        ).all()
        assert len(rows) == 1


def test_the_same_log_file_whose_child_is_gone_is_watched_again(db_session, ticket, tmp_path):
    """lg-carry-product-3376. A retry writing the same log is a new child, not a
    duplicate: nothing is listening for the one that ended."""
    _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    with _child(new_session=True) as first:
        assert (
            register(
                db_session,
                pid=first.pid,
                command="git push origin HEAD:refs/heads/one",
                log_path=str(log_path),
                ticket_id=ticket.id,
            )["ok"]
            is True
        )
        first.kill()
        first.wait()
    with _child(new_session=True) as second:
        result = register(
            db_session,
            pid=second.pid,
            command="git push origin HEAD:refs/heads/one (retry)",
            log_path=str(log_path),
            ticket_id=ticket.id,
        )
        assert result["ok"] is True, result


def test_the_same_command_whose_child_is_gone_is_watched_again(db_session, ticket, tmp_path):
    """lg-carry-product-3369 AC2. A retry of work that ended is a new child."""
    _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    with _child(new_session=True) as first:
        assert (
            register(
                db_session,
                pid=first.pid,
                command=COMMAND,
                log_path=str(log_path),
                ticket_id=ticket.id,
            )["ok"]
            is True
        )
        first.kill()
        first.wait()
    with _child(new_session=True) as second:
        result = register(
            db_session,
            pid=second.pid,
            command=COMMAND,
            log_path=str(log_path),
            ticket_id=ticket.id,
        )
        assert result["ok"] is True, result


def test_register_reports_what_the_thread_is_already_watching(db_session, ticket, tmp_path):
    """lg-carry-product-3369 AC3. A turn can see the thread's children without
    registering a second watch to find out."""
    _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    queue_log = _log(tmp_path, name="queue.log")
    with _child(new_session=True) as push, _child(new_session=True) as queue_wait:
        first = register(
            db_session,
            pid=push.pid,
            command=COMMAND,
            log_path=str(log_path),
            ticket_id=ticket.id,
        )
        assert [entry["command"] for entry in first["watching"]] == [COMMAND]
        second = register(
            db_session,
            pid=queue_wait.pid,
            command="merge-queue wait abc",
            log_path=str(queue_log),
            ticket_id=ticket.id,
        )
        assert [entry["command"] for entry in second["watching"]] == [
            COMMAND,
            "merge-queue wait abc",
        ]
        assert all(entry["alive"] is True for entry in second["watching"])


def test_queued_or_awaiting_permission_is_not_an_in_flight_turn(db_session, ticket, tmp_path):
    for status in (RunStatus.QUEUED, RunStatus.AWAITING_PERMISSION, RunStatus.SUCCEEDED):
        run = AgentRun(
            run_code=f"run_{status.value}",
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            agent_id=TRIAGE_AGENT_ID,
            stage_key=TRIAGE_STAGE_KEY,
            status=status,
        )
        db_session.add(run)
        db_session.commit()
        _stamp_agent(run, os.getpid(), db_session)
        with _child(new_session=True) as child:
            result = register(
                db_session,
                pid=child.pid,
                command=COMMAND,
                log_path=str(_log(tmp_path)),
                ticket_id=ticket.id,
            )
        assert result["ok"] is False, status
        assert result["error_kind"] == ChatWaitRefuseReason.NO_IN_FLIGHT_TURN.value
        db_session.delete(run)
        db_session.commit()


def test_missing_log_path_and_command_and_locator_are_named_refusals(db_session, ticket, tmp_path):
    _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    with _child(new_session=True) as child:
        assert (
            register(
                db_session,
                pid=child.pid,
                command=COMMAND,
                log_path="",
                ticket_id=ticket.id,
            )["error_kind"]
            == ChatWaitRefuseReason.MISSING_LOG_PATH.value
        )
        assert (
            register(
                db_session,
                pid=child.pid,
                command="",
                log_path=str(log_path),
                ticket_id=ticket.id,
            )["error_kind"]
            == ChatWaitRefuseReason.MISSING_COMMAND.value
        )
        assert (
            register(
                db_session,
                pid=child.pid,
                command=COMMAND,
                log_path=str(log_path),
            )["error_kind"]
            == ChatWaitRefuseReason.INVALID_LOCATOR.value
        )
        assert (
            register(
                db_session,
                pid=child.pid,
                command=COMMAND,
                log_path=str(log_path),
                ticket_id=ticket.id,
                chat_session_id="also",
            )["error_kind"]
            == ChatWaitRefuseReason.INVALID_LOCATOR.value
        )


def test_home_and_branch_locators_bind_their_surfaces(db_session, workspace, tmp_path):
    chat = _home_session(db_session, workspace)
    _running_home(db_session, workspace, chat)
    _running_branch(db_session, workspace)
    log_path = _log(tmp_path)
    with _child(new_session=True) as home_child, _child(new_session=True) as branch_child:
        home = register(
            db_session,
            pid=home_child.pid,
            command=COMMAND,
            log_path=str(log_path),
            chat_session_id=chat.id,
        )
        branch = register(
            db_session,
            pid=branch_child.pid,
            command=COMMAND,
            log_path=str(log_path),
            workspace_slug=workspace.slug,
            branch=BRANCH,
        )
        assert home["ok"] is True
        assert branch["ok"] is True
        assert outstanding_for(db_session, ChatSurface.HOME, chat.id).surface is ChatSurface.HOME
        key = thread_key(ChatSurface.BRANCH_TRIAGE, workspace_slug=workspace.slug, branch=BRANCH)
        assert (
            outstanding_for(db_session, ChatSurface.BRANCH_TRIAGE, key).surface
            is ChatSurface.BRANCH_TRIAGE
        )


def test_home_register_on_a_session_without_this_threads_running_turn_is_refused(
    db_session, workspace, tmp_path
):
    session_a = _home_session(db_session, workspace)
    session_b = _home_session(db_session, workspace)
    _running_home(db_session, workspace, session_b)
    log_path = _log(tmp_path)
    with _child(new_session=True) as child:
        result = register(
            db_session,
            pid=child.pid,
            command=COMMAND,
            log_path=str(log_path),
            chat_session_id=session_a.id,
        )
    assert result["ok"] is False
    assert result["error_kind"] == ChatWaitRefuseReason.NO_IN_FLIGHT_TURN.value
    assert outstanding_for(db_session, ChatSurface.HOME, session_a.id) is None


def test_branch_register_on_a_branch_without_this_branchs_running_turn_is_refused(
    db_session, workspace, tmp_path
):
    _running_branch(db_session, workspace, branch="other-branch")
    log_path = _log(tmp_path)
    with _child(new_session=True) as child:
        result = register(
            db_session,
            pid=child.pid,
            command=COMMAND,
            log_path=str(log_path),
            workspace_slug=workspace.slug,
            branch=BRANCH,
        )
    assert result["ok"] is False
    assert result["error_kind"] == ChatWaitRefuseReason.NO_IN_FLIGHT_TURN.value


# An outstanding wait refusing the operator's message, and its hold for their
# turn, are checked on every surface in `test_chat_busy_send_conformance.py`.


def test_start_star_empty_content_is_still_refused_for_operator_turns(
    db_session, ticket, workspace
):
    """R3.5. Continuation must not weaken the operator empty-content guard."""
    chat = _home_session(db_session, workspace)
    with pytest.raises(ValueError, match="empty|required"):
        start_triage_run(db_session, ticket, "   ")
    with pytest.raises(ValueError, match="empty|required"):
        start_baxter_chat_turn(db_session, chat, "   ")
    with pytest.raises(ValueError, match="empty|required"):
        start_branch_triage_run(db_session, workspace, BRANCH, "   ")


# ---- R2.4 / R2.5 MCP tool -----------------------------------------------


def test_orchestrated_execute_is_denied_and_writes_no_row(db_session, ticket, tmp_path):
    _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    with _child(new_session=True) as child:
        with pytest.raises(ValueError, match="orchestrated"):
            execute_tool(
                db_session,
                McpTool.REGISTER_CHAT_WAIT,
                normalize_tool_arguments(
                    McpTool.REGISTER_CHAT_WAIT,
                    {
                        "pid": child.pid,
                        "command": COMMAND,
                        "log_path": str(log_path),
                        "ticket_id": ticket.id,
                    },
                ),
                orchestrated=True,
            )
    assert outstanding_for(db_session, ChatSurface.TICKET_TRIAGE, ticket.id) is None


def test_chat_orchestrated_false_auto_approves_and_does_not_spawn(db_session, ticket, tmp_path):
    _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    with _child(new_session=True) as child:
        body = _mcp(
            db_session,
            {
                "pid": child.pid,
                "command": COMMAND,
                "log_path": str(log_path),
                "ticket_id": ticket.id,
            },
        )
        assert body["ok"] is True


def test_mcp_tool_description_documents_the_detach_recipe():
    description = TOOL_DEFINITIONS[0]["description"]
    assert DETACH_RECIPE in description
    assert "setsid sh" not in description
    assert "inbox" in description.lower()


def test_the_documented_detach_recipe_runs_and_registers(db_session, workspace, tmp_path):
    """Run the recipe exactly as agents are told to, on this host.

    The wrap it replaced was `setsid sh -c …`, and macOS has no `setsid`
    binary, so the documented recipe could not start a child at all here.
    """
    chat = _home_session(db_session, workspace)
    _as_bridge_run(db_session, _running_home(db_session, workspace, chat))
    log_path = tmp_path / "push.log"
    # The child waits for the test rather than for a clock: with `sleep 1` it
    # exited before `session_of` asked about it whenever the recipe's python
    # took longer than a second to print and exit, which a loaded box does
    # (load factor 21, lg-carry-product-817's publish cut).
    release = tmp_path / "release"
    command = f'echo started; while [ ! -e "{release}" ]; do sleep 0.05; done; exit 3'
    script = DETACH_RECIPE.replace("<command>", command)
    started = subprocess.run(
        ["sh", "-c", script],
        env={**os.environ, "LOG": str(log_path)},
        capture_output=True,
        text=True,
        timeout=10 * load_factor(),
        check=True,
    )
    pid = int(started.stdout.strip())
    try:
        assert session_of(pid) == pid
        result = register(
            db_session,
            pid=pid,
            command=command,
            log_path=str(log_path),
            chat_session_id=chat.id,
        )
        assert result["ok"] is True, result
        release.touch()
        rc_path = log_path.with_name(log_path.name + ".rc")
        deadline = time.monotonic() + 10 * load_factor()
        while not rc_path.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert rc_path.read_text(encoding="utf-8").strip() == "3"
        assert log_path.read_text(encoding="utf-8") == "started\n"
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


# ---- R3 continuation_blocks ---------------------------------------------


def test_continuation_blocks_state_exit_code_command_and_no_operator_message():
    zero = "\n".join(
        continuation_blocks(0, "passed\n", COMMAND, "/tmp/job.log", registered_at=utcnow())
    )
    assert "0" in zero
    assert COMMAND in zero
    assert "/tmp/job.log" in zero
    assert "passed" in zero
    assert "operator did not send a message" in zero.lower()
    missing = "\n".join(
        continuation_blocks(None, "", COMMAND, "/tmp/job.log", registered_at=utcnow())
    )
    assert "unknown — no .rc file" in missing


def test_a_wake_names_when_the_child_exited_and_how_long_it_was_held(tmp_path):
    """lg-carry-product-3385. A wake is held on every poll while the thread has a
    turn in flight, so on a busy thread it arrives hours after the child exited
    worded exactly like a fresh one. Observed 2026-12-16: a push that exited at
    00:19Z woke the thread at 02:00Z reporting a 120s timeout the branch had
    already moved three commits and one merged fix past.
    """
    log_path = tmp_path / "push.log"
    log_path.write_text("boom\n", encoding="utf-8")
    rc = tmp_path / "push.log.rc"
    rc.write_text("1\n", encoding="utf-8")
    exited = utcnow() - timedelta(hours=1, minutes=41)
    os.utime(rc, (exited.timestamp(), exited.timestamp()))

    blocks = "\n".join(
        continuation_blocks(
            1, "boom\n", COMMAND, str(log_path), registered_at=exited - timedelta(minutes=1)
        )
    )

    assert "Exited:" in blocks
    assert "1h41m before this turn started" in blocks
    assert "may have moved" in blocks
    # The age sits above the log tail, where a turn reads the exit code.
    assert blocks.index("Exited:") < blocks.index("Log tail:")


def test_a_wake_with_no_rc_claims_no_exit_time_rather_than_guessing_one(tmp_path):
    """The .rc is the only record of when the child exited; absent it, the prompt
    says nothing rather than passing the log's mtime off as the exit."""
    log_path = tmp_path / "push.log"
    log_path.write_text("still going\n", encoding="utf-8")

    blocks = "\n".join(
        continuation_blocks(None, "still going\n", COMMAND, str(log_path), registered_at=utcnow())
    )

    assert "Exited:" not in blocks
    assert "unknown — no .rc file" in blocks


@pytest.mark.parametrize(
    ("delta", "expected"),
    [
        (timedelta(seconds=-5), "0s"),
        (timedelta(seconds=12), "12s"),
        (timedelta(seconds=59), "59s"),
        (timedelta(seconds=60), "1m"),
        (timedelta(minutes=7, seconds=30), "7m"),
        (timedelta(minutes=59, seconds=59), "59m"),
        (timedelta(hours=1), "1h00m"),
        (timedelta(hours=1, minutes=41), "1h41m"),
        (timedelta(hours=26, minutes=3), "26h03m"),
    ],
)
def test_held_for_text_reads_as_a_duration_at_every_scale(delta, expected):
    """Including a negative delta: a clock skew must not print '-1h59m', which
    reads as the future."""
    assert held_for_text(delta) == expected


def test_a_wait_registered_after_an_existing_rc_reports_no_exit_code(tmp_path):
    """lg-carry-product-3370, the red case. `/tmp/mqwait-1424.log.rc` held a 1
    written four minutes before the live wait that reused the same log path. Read
    as that wait's status it tells a turn its still-running work failed, so an
    `.rc` older than the registration yields no code at all — and the prompt says
    which file it ignored and why.
    """
    log_path = tmp_path / "mqwait-1424.log"
    log_path.write_text("waiting for its checks\n", encoding="utf-8")
    rc = tmp_path / "mqwait-1424.log.rc"
    rc.write_text("1\n", encoding="utf-8")
    stale = utcnow() - timedelta(minutes=4)
    os.utime(rc, (stale.timestamp(), stale.timestamp()))
    registered_at = utcnow()

    reading = read_exit(str(log_path), registered_at)
    assert reading.code is None
    assert reading.recorded_at is None
    assert reading.stale_rc_at is not None

    blocks = "\n".join(
        continuation_blocks(
            reading.code,
            "waiting for its checks\n",
            COMMAND,
            str(log_path),
            registered_at=registered_at,
        )
    )
    assert "Exit code: 1" not in blocks
    assert "before this wait was registered" in blocks
    assert "records an earlier child and not this one" in blocks
    # The stale file's mtime is not passed off as this child's exit time.
    assert "Exited:" not in blocks


def test_a_child_that_really_exited_still_reports_its_code(tmp_path):
    """The other half: an `.rc` written after the registration is this child's,
    so refusing the stale one must not refuse the real one."""
    log_path = tmp_path / "push.log"
    log_path.write_text("push ok\n", encoding="utf-8")
    registered_at = utcnow() - timedelta(minutes=2)
    rc = tmp_path / "push.log.rc"
    rc.write_text("0\n", encoding="utf-8")
    exited = utcnow() - timedelta(seconds=30)
    os.utime(rc, (exited.timestamp(), exited.timestamp()))

    reading = read_exit(str(log_path), registered_at)
    assert reading.code == 0
    assert reading.stale_rc_at is None
    assert reading.recorded_at is not None

    blocks = "\n".join(
        continuation_blocks(
            reading.code, "push ok\n", COMMAND, str(log_path), registered_at=registered_at
        )
    )
    assert "Exit code: 0" in blocks
    assert "Exited:" in blocks


def test_the_watcher_records_no_exit_code_for_a_stale_rc(tmp_path):
    """The reader the watcher actually calls, against a ChatWait row: the column
    the continuation prompt is built from holds None, not the earlier child's 1."""
    log_path = tmp_path / "mqwait-1424.log"
    log_path.write_text("waiting\n", encoding="utf-8")
    rc = tmp_path / "mqwait-1424.log.rc"
    rc.write_text("1\n", encoding="utf-8")
    stale = utcnow() - timedelta(minutes=4)
    os.utime(rc, (stale.timestamp(), stale.timestamp()))
    wait = ChatWait(
        surface=ChatSurface.HOME,
        thread_key="thread",
        origin_run_id="run",
        pid=1,
        pid_identity="identity",
        command=COMMAND,
        log_path=str(log_path),
        registered_at=utcnow(),
        deadline=utcnow() + timedelta(hours=2),
    )

    assert wait_exit_code(wait) is None


def test_exit_recorded_at_is_none_when_the_rc_cannot_be_read(tmp_path):
    """An OSError that is not FileNotFoundError — here a regular file standing
    where the log's parent directory should be, so the stat raises
    NotADirectoryError. It is logged and reported as "never found out", not
    raised out of a prompt builder and not passed off as an exit time.
    """
    not_a_dir = tmp_path / "wedged"
    not_a_dir.write_text("", encoding="utf-8")
    assert exit_recorded_at(str(not_a_dir / "push.log")) is None


# ---- R3 named regression ------------------------------------------------


def test_triage_register_then_child_exit_starts_second_agent_run(db_session, ticket, tmp_path):
    """AC6 / R3.4. Exit 0 on the same ticket; prompt carries that code."""
    origin = _running_triage(db_session, ticket)
    log_path = _log(tmp_path, body="push ok\n", rc=None)
    with _child(new_session=True) as child:
        assert (
            register(
                db_session,
                pid=child.pid,
                command=COMMAND,
                log_path=str(log_path),
                ticket_id=ticket.id,
            )["ok"]
            is True
        )
        origin.status = RunStatus.SUCCEEDED
        db_session.add(origin)
        db_session.commit()
        child.kill()
        child.wait()
        # After registering, as the wrapper writes it: this `.rc` is this child's.
        _record_exit(log_path, 0)
        poll_chat_waits(db_session, on_unknown=ChatWaitUnknownPolicy.SKIP)

    runs = _runs_for_ticket(db_session, ticket.id)
    assert len(runs) == 2
    continuation = runs[1]
    assert continuation.stage_key == TRIAGE_STAGE_KEY
    assert continuation.id != origin.id
    assert continuation.auto_approve is True
    wait = db_session.exec(select(ChatWait).where(ChatWait.origin_run_id == origin.id)).one()
    assert wait.status is ChatWaitStatus.CONTINUED
    assert wait.continuation_run_id == continuation.id
    payload = take_continuation(db_session, continuation.id)
    assert payload is not None
    assert payload.exit_code == 0
    assert "push ok" in payload.log_tail
    extra = continuation_blocks(
        payload.exit_code,
        payload.log_tail,
        payload.command,
        payload.log_path,
        registered_at=payload.registered_at,
    )
    prompt = build_triage_prompt(
        ticket,
        list_triage_messages(db_session, ticket.id),
        "",
        session=db_session,
        extra_sections=extra,
    )
    assert "Exit code: 0" in prompt
    assert "push ok" in prompt
    assert "operator did not send a message" in prompt.lower()
    users = db_session.exec(
        select(TriageMessage).where(
            TriageMessage.ticket_id == ticket.id, TriageMessage.role == "user"
        )
    ).all()
    assert users == []


def test_one_command_watched_twice_wakes_the_thread_once(db_session, ticket, tmp_path):
    """lg-carry-product-3369. Rows written before the duplicate guard existed:
    two dead watches of one command take one turn, not two."""
    origin = _running_triage(db_session, ticket)
    log_path = _log(tmp_path, body="merged | merged as abc1234\n", rc=0)
    with _child(new_session=True) as first, _child(new_session=True) as second:
        assert (
            register(
                db_session,
                pid=first.pid,
                command=COMMAND,
                log_path=str(log_path),
                ticket_id=ticket.id,
            )["ok"]
            is True
        )
        assert (
            register(
                db_session,
                pid=second.pid,
                command="merge-queue wait abc",
                log_path=str(_log(tmp_path, name="queue.log", body="merged | merged as abc1234\n")),
                ticket_id=ticket.id,
            )["ok"]
            is True
        )
        # The pre-fix state: one thread, one command, two outstanding rows.
        rows = db_session.exec(
            select(ChatWait).where(
                ChatWait.thread_key == ticket.id,
                ChatWait.status == ChatWaitStatus.OUTSTANDING,
            )
        ).all()
        for row in rows:
            row.command = COMMAND
            db_session.add(row)
        db_session.commit()
        origin.status = RunStatus.SUCCEEDED
        db_session.add(origin)
        db_session.commit()
        first.kill()
        first.wait()
        second.kill()
        second.wait()
        poll_chat_waits(db_session, on_unknown=ChatWaitUnknownPolicy.SKIP)

    settled = db_session.exec(select(ChatWait).where(ChatWait.thread_key == ticket.id)).all()
    statuses = sorted(row.status.value for row in settled)
    assert statuses == [ChatWaitStatus.CANCELLED.value, ChatWaitStatus.CONTINUED.value]
    assert len(_runs_for_ticket(db_session, ticket.id)) == 2
    cancelled = next(row for row in settled if row.status is ChatWaitStatus.CANCELLED)
    continued = next(row for row in settled if row.status is ChatWaitStatus.CONTINUED)
    message = db_session.exec(
        select(TriageMessage)
        .where(TriageMessage.ticket_id == ticket.id)
        .order_by(col(TriageMessage.created_at).desc())
    ).first()
    assert message is not None
    assert continued.id in message.content
    assert cancelled.continuation_run_id is None


def test_two_children_that_exited_together_wake_the_thread_once(db_session, ticket, tmp_path):
    """Two exits, one turn that reports both, never two turns at a time.

    Each exit once started a turn of its own; each of those registered more, and
    on 2026-12-16 one thread branched into 42 turns from a single answer.
    """
    origin = _running_triage(db_session, ticket)
    push_log = _log(tmp_path, body="push ok\n", rc=0)
    queue_log = tmp_path / "queue.log"
    queue_log.write_text("merged\n", encoding="utf-8")
    queue_log.with_name(queue_log.name + ".rc").write_text("0", encoding="utf-8")
    with _child(new_session=True) as push, _child(new_session=True) as queue_wait:
        assert (
            register(
                db_session,
                pid=push.pid,
                command=COMMAND,
                log_path=str(push_log),
                ticket_id=ticket.id,
            )["ok"]
            is True
        )
        assert (
            register(
                db_session,
                pid=queue_wait.pid,
                command="merge-queue wait abc",
                log_path=str(queue_log),
                ticket_id=ticket.id,
            )["ok"]
            is True
        )
        origin.status = RunStatus.SUCCEEDED
        db_session.add(origin)
        db_session.commit()
        for child in (push, queue_wait):
            child.kill()
            child.wait()
        poll_chat_waits(db_session, on_unknown=ChatWaitUnknownPolicy.SKIP)
        # A later poll finds nothing left to wake the thread for.
        _succeed_run(db_session, _runs_for_ticket(db_session, ticket.id)[1])
        poll_chat_waits(db_session, on_unknown=ChatWaitUnknownPolicy.SKIP)

    runs = _runs_for_ticket(db_session, ticket.id)
    assert len(runs) == 2, [run.run_code for run in runs]
    waits = db_session.exec(select(ChatWait).where(ChatWait.thread_key == ticket.id)).all()
    assert all(wait.status is ChatWaitStatus.CONTINUED for wait in waits)
    assert {wait.continuation_run_id for wait in waits} == {runs[1].id}
    prompt = "\n".join(continuation_prompt(db_session, runs[1].id) or [])
    assert f"Command: {COMMAND}" in prompt
    assert "Command: merge-queue wait abc" in prompt
    assert "push ok" in prompt and "merged" in prompt
    assert prompt.count("## Background operation finished") == 1
    assert prompt.count("## Another background operation finished") == 1


@pytest.mark.parametrize("rc", [1, None])
def test_nonzero_and_missing_rc_also_continue(db_session, ticket, tmp_path, rc):
    origin = _running_triage(db_session, ticket)
    log_path = _log(tmp_path, rc=rc)
    if rc is None:
        rc_file = Path(str(log_path) + ".rc")
        if rc_file.exists():
            rc_file.unlink()
    with _child(new_session=True) as child:
        assert (
            register(
                db_session,
                pid=child.pid,
                command=COMMAND,
                log_path=str(log_path),
                ticket_id=ticket.id,
            )["ok"]
            is True
        )
        origin.status = RunStatus.SUCCEEDED
        db_session.add(origin)
        db_session.commit()
        child.kill()
        child.wait()
        poll_chat_waits(db_session, on_unknown=ChatWaitUnknownPolicy.SKIP)
    runs = _runs_for_ticket(db_session, ticket.id)
    assert len(runs) == 2
    assert db_session.exec(select(ChatWait)).one().status is ChatWaitStatus.CONTINUED


def test_home_continuation_binds_home_chat_stage_and_pending_assistant(
    db_session, workspace, tmp_path
):
    chat = _home_session(db_session, workspace)
    origin = _running_home(db_session, workspace, chat)
    log_path = _log(tmp_path, rc=0)
    with _child(new_session=True) as child:
        assert (
            register(
                db_session,
                pid=child.pid,
                command=COMMAND,
                log_path=str(log_path),
                chat_session_id=chat.id,
            )["ok"]
            is True
        )
        _succeed_run(db_session, origin)
        child.kill()
        child.wait()
        poll_chat_waits(db_session, on_unknown=ChatWaitUnknownPolicy.SKIP)
    home_runs = db_session.exec(
        select(AgentRun)
        .where(AgentRun.stage_key == HOME_CHAT_STAGE_KEY)
        .order_by(col(AgentRun.created_at).asc())
    ).all()
    assert len(home_runs) == 2
    pending = db_session.exec(
        select(BaxterChatMessage).where(
            BaxterChatMessage.session_id == chat.id,
            BaxterChatMessage.role == "assistant",
            BaxterChatMessage.status == "pending",
        )
    ).first()
    assert pending is not None
    assert pending.run_id == home_runs[1].id
    users = db_session.exec(
        select(BaxterChatMessage).where(
            BaxterChatMessage.session_id == chat.id, BaxterChatMessage.role == "user"
        )
    ).all()
    assert users == []


def test_branch_continuation_binds_branch_triage_stage(db_session, workspace, tmp_path):
    origin = _running_branch(db_session, workspace)
    log_path = _log(tmp_path, rc=0)
    with _child(new_session=True) as child:
        assert (
            register(
                db_session,
                pid=child.pid,
                command=COMMAND,
                log_path=str(log_path),
                workspace_slug=workspace.slug,
                branch=BRANCH,
            )["ok"]
            is True
        )
        _succeed_run(db_session, origin)
        child.kill()
        child.wait()
        poll_chat_waits(db_session, on_unknown=ChatWaitUnknownPolicy.SKIP)
    branch_runs = db_session.exec(
        select(AgentRun)
        .where(AgentRun.stage_key == BRANCH_TRIAGE_STAGE_KEY)
        .order_by(col(AgentRun.created_at).asc())
    ).all()
    assert len(branch_runs) == 2
    pending = db_session.exec(
        select(BranchTriageMessage).where(
            BranchTriageMessage.workspace_id == workspace.id,
            BranchTriageMessage.branch == BRANCH,
            BranchTriageMessage.role == "assistant",
            BranchTriageMessage.status == "pending",
        )
    ).first()
    assert pending is not None
    assert pending.run_id == branch_runs[1].id


def test_unknown_on_the_timer_is_never_gone(db_session, ticket, tmp_path):
    origin = _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    with _child(new_session=True) as child:
        assert (
            register(
                db_session,
                pid=child.pid,
                command=COMMAND,
                log_path=str(log_path),
                ticket_id=ticket.id,
            )["ok"]
            is True
        )
        origin.status = RunStatus.SUCCEEDED
        db_session.add(origin)
        db_session.commit()

        def times_out(args, *rest, **kwargs):
            raise subprocess.TimeoutExpired(args, kwargs.get("timeout", 5))

        with patch("loregarden.services.process_identity.subprocess.run", times_out):
            poll_chat_waits(db_session, on_unknown=ChatWaitUnknownPolicy.SKIP)
        assert (
            outstanding_for(db_session, ChatSurface.TICKET_TRIAGE, ticket.id).status
            is ChatWaitStatus.OUTSTANDING
        )
        assert len(_runs_for_ticket(db_session, ticket.id)) == 1
        assert _system_triage(db_session, ticket.id) == []


def test_alive_before_deadline_keeps_watching(db_session, ticket, tmp_path):
    origin = _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    with _child(new_session=True) as child:
        assert (
            register(
                db_session,
                pid=child.pid,
                command=COMMAND,
                log_path=str(log_path),
                ticket_id=ticket.id,
            )["ok"]
            is True
        )
        origin.status = RunStatus.SUCCEEDED
        db_session.add(origin)
        db_session.commit()
        poll_chat_waits(db_session, on_unknown=ChatWaitUnknownPolicy.SKIP)
        assert outstanding_for(db_session, ChatSurface.TICKET_TRIAGE, ticket.id) is not None
        assert len(_runs_for_ticket(db_session, ticket.id)) == 1


def test_poll_chat_waits_is_on_periodic_steps_and_resume_is_not():
    from loregarden.services.reconciliation import PERIODIC_STEPS

    names = {step.name for step in PERIODIC_STEPS}
    assert "poll_chat_waits" in names
    assert "resume_chat_waits" not in names


_BOOT_REAPERS = (
    "reattach_surviving_runs",
    "fail_interrupted_runs",
    "fail_interrupted_orchestration_runs",
    "fail_interrupted_triage_turns",
    "fail_interrupted_branch_triage_turns",
    "fail_interrupted_baxter_chat_turns",
    "fail_interrupted_studio_turns",
    "fail_interrupted_planner_turns",
    "fail_interrupted_asides",
)


def test_boot_resumes_chat_waits_only_after_every_chat_reaper(db_session):
    """A wait resumed while its origin turn still reads RUNNING would put two
    turns in flight on one thread; recovery settles those turns first."""
    from loregarden import main

    later = (
        "clear_orphaned_chat_turn_thinking",
        "settle_stranded_stages",
        "reconcile_worktrees",
        "enable_ref_logs_in_workspaces",
        "sweep_all_chat_branches",
        "reconcile_once",
        "resume_interrupted_orchestrations",
    )
    order: list[str] = []
    with contextlib.ExitStack() as stack:
        for name in (*_BOOT_REAPERS, "resume_chat_waits", *later):
            stack.enter_context(
                patch.object(
                    main, name, side_effect=lambda *_a, _name=name, **_k: order.append(_name)
                )
            )
        main._recover_previous_boot(db_session)

    assert order[0] == "reattach_surviving_runs"
    assert set(order[: order.index("resume_chat_waits")]) == set(_BOOT_REAPERS)
    assert order[-1] == "resume_interrupted_orchestrations"


# ---- R4 control-plane messages ------------------------------------------


def _register_then_succeed_origin(db_session, ticket, tmp_path, child):
    origin = _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    assert (
        register(
            db_session,
            pid=child.pid,
            command=COMMAND,
            log_path=str(log_path),
            ticket_id=ticket.id,
        )["ok"]
        is True
    )
    origin.status = RunStatus.SUCCEEDED
    db_session.add(origin)
    db_session.commit()
    return origin, log_path


def test_stop_writes_system_copy_does_not_kill_and_does_not_continue(db_session, ticket, tmp_path):
    with _child(new_session=True) as child:
        _register_then_succeed_origin(db_session, ticket, tmp_path, child)
        assert cancel_triage_turn(db_session, ticket.id) is None
        wait = db_session.exec(select(ChatWait)).one()
        assert wait.status is ChatWaitStatus.CANCELLED
        messages = _system_triage(db_session, ticket.id)
        assert len(messages) == 1
        assert messages[0].content == STOP_COPY.format(command=COMMAND, log_path=wait.log_path)
        assert messages[0].role == "system"
        assert identify(child.pid).state is ProcessState.ALIVE
        assert len(_runs_for_ticket(db_session, ticket.id)) == 1
        assert outstanding_for(db_session, ChatSurface.TICKET_TRIAGE, ticket.id) is None


def test_cancel_triage_after_miss_writes_stop_without_a_direct_cancel_wait_call(
    db_session, ticket, tmp_path
):
    """R4.2. cancel_triage_turn is the operator Stop path."""
    with _child(new_session=True) as child:
        _register_then_succeed_origin(db_session, ticket, tmp_path, child)
        result = cancel_triage_turn(db_session, ticket.id)
        assert result is None
        wait = db_session.exec(select(ChatWait)).one()
        assert wait.status is ChatWaitStatus.CANCELLED
        assert _system_triage(db_session, ticket.id)[0].content == STOP_COPY.format(
            command=COMMAND, log_path=wait.log_path
        )


def test_home_and_branch_stop_write_system_copy(db_session, workspace, tmp_path):
    chat = _home_session(db_session, workspace)
    home_run = _running_home(db_session, workspace, chat)
    branch_run = _running_branch(db_session, workspace)
    log_path = _log(tmp_path)
    with _child(new_session=True) as home_child, _child(new_session=True) as branch_child:
        assert (
            register(
                db_session,
                pid=home_child.pid,
                command=COMMAND,
                log_path=str(log_path),
                chat_session_id=chat.id,
            )["ok"]
            is True
        )
        assert (
            register(
                db_session,
                pid=branch_child.pid,
                command=COMMAND,
                log_path=str(log_path),
                workspace_slug=workspace.slug,
                branch=BRANCH,
            )["ok"]
            is True
        )
        _succeed_run(db_session, home_run)
        _succeed_run(db_session, branch_run)
        assert cancel_baxter_chat_turn(db_session, chat) is None
        assert cancel_branch_triage_turn(db_session, workspace, BRANCH) is None
        home_msg = db_session.exec(
            select(BaxterChatMessage).where(
                BaxterChatMessage.session_id == chat.id,
                BaxterChatMessage.role == "system",
            )
        ).one()
        branch_msg = db_session.exec(
            select(BranchTriageMessage).where(
                BranchTriageMessage.workspace_id == workspace.id,
                BranchTriageMessage.branch == BRANCH,
                BranchTriageMessage.role == "system",
            )
        ).one()
        assert home_msg.content == STOP_COPY.format(command=COMMAND, log_path=str(log_path))
        assert home_msg.status == "complete"
        assert branch_msg.content == STOP_COPY.format(command=COMMAND, log_path=str(log_path))


def test_timeout_alive_past_deadline_writes_timeout_copy_not_boot_copy(
    db_session, ticket, tmp_path
):
    with _child(new_session=True) as child:
        origin, log_path = _register_then_succeed_origin(db_session, ticket, tmp_path, child)
        wait = outstanding_for(db_session, ChatSurface.TICKET_TRIAGE, ticket.id)
        wait.registered_at = utcnow() - timedelta(seconds=7201)
        wait.deadline = utcnow() - timedelta(seconds=1)
        db_session.add(wait)
        db_session.commit()
        poll_chat_waits(db_session, on_unknown=ChatWaitUnknownPolicy.SKIP)
        wait = db_session.exec(select(ChatWait)).one()
        assert wait.status is ChatWaitStatus.TIMED_OUT
        assert _system_triage(db_session, ticket.id)[0].content == TIMEOUT_COPY.format(
            command=COMMAND, log_path=str(log_path)
        )
        assert identify(child.pid).state is ProcessState.ALIVE
        assert len(_runs_for_ticket(db_session, ticket.id)) == 1
        assert origin.id == _runs_for_ticket(db_session, ticket.id)[0].id


def test_timer_unknown_at_deadline_uses_timeout_copy(db_session, ticket, tmp_path):
    with _child(new_session=True) as child:
        _register_then_succeed_origin(db_session, ticket, tmp_path, child)
        wait = outstanding_for(db_session, ChatSurface.TICKET_TRIAGE, ticket.id)
        wait.deadline = utcnow() - timedelta(seconds=1)
        db_session.add(wait)
        db_session.commit()

        def times_out(args, *rest, **kwargs):
            raise subprocess.TimeoutExpired(args, kwargs.get("timeout", 5))

        with patch("loregarden.services.process_identity.subprocess.run", times_out):
            poll_chat_waits(db_session, on_unknown=ChatWaitUnknownPolicy.SKIP)
        wait = db_session.exec(select(ChatWait)).one()
        assert wait.status is ChatWaitStatus.TIMED_OUT
        text = _system_triage(db_session, ticket.id)[0].content
        assert text == TIMEOUT_COPY.format(command=COMMAND, log_path=wait.log_path)
        assert "server restart" not in text


def _ended_triage(db_session: Session, ticket: Ticket, code: str) -> AgentRun:
    run = AgentRun(
        run_code=code,
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id=TRIAGE_AGENT_ID,
        stage_key=TRIAGE_STAGE_KEY,
        status=RunStatus.SUCCEEDED,
        auto_approve=True,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    return run


def _continued(db_session: Session, ticket: Ticket, origin: AgentRun, run: AgentRun) -> None:
    """A wait from ``origin`` that already continued into ``run``."""
    db_session.add(
        ChatWait(
            surface=ChatSurface.TICKET_TRIAGE,
            thread_key=ticket.id,
            origin_run_id=origin.id,
            pid=1,
            pid_identity="stamp",
            command=COMMAND,
            log_path="/tmp/old.log",
            registered_at=utcnow(),
            deadline=utcnow() + timedelta(seconds=7200),
            status=ChatWaitStatus.CONTINUED,
            continuation_run_id=run.id,
        )
    )
    db_session.commit()


def _wait_from(
    db_session: Session, ticket: Ticket, origin: AgentRun, tmp_path: Path, *, body: str = "ok\n"
) -> ChatWait:
    """``origin`` registers a wait, ends, and the waited child exits; poll once."""
    log_path = _log(tmp_path, body=body, rc=0)
    with _child(new_session=True) as child:
        assert (
            register(
                db_session,
                pid=child.pid,
                command=COMMAND,
                log_path=str(log_path),
                ticket_id=ticket.id,
            )["ok"]
            is True
        )
        origin.status = RunStatus.SUCCEEDED
        db_session.add(origin)
        db_session.commit()
        child.kill()
        child.wait()
        poll_chat_waits(db_session, on_unknown=ChatWaitUnknownPolicy.SKIP)
    return db_session.exec(select(ChatWait).where(ChatWait.origin_run_id == origin.id)).one()


def test_fourth_continuation_in_a_row_writes_cap_copy_and_starts_no_turn(
    db_session, ticket, tmp_path
):
    first = _ended_triage(db_session, ticket, "run_chain_0")
    second = _ended_triage(db_session, ticket, "run_chain_1")
    third = _ended_triage(db_session, ticket, "run_chain_2")
    origin = _running_triage(db_session, ticket)
    _continued(db_session, ticket, first, second)
    _continued(db_session, ticket, second, third)
    _continued(db_session, ticket, third, origin)
    runs_before = len(_runs_for_ticket(db_session, ticket.id))

    capped = _wait_from(db_session, ticket, origin, tmp_path)

    assert capped.status is ChatWaitStatus.CAPPED
    assert _system_triage(db_session, ticket.id)[0].content == CAP_COPY.format(
        command=COMMAND, log_path=capped.log_path
    )
    assert len(_runs_for_ticket(db_session, ticket.id)) == runs_before


PUSHED_LOG = (
    "To github.com:owner/repo.git\n   0442e6aa4..7095f0d1a  HEAD -> claude/push-rows-collapse\n"
)


def _continued_with(
    db_session: Session, ticket: Ticket, origin: AgentRun, run: AgentRun, log_tail: str
) -> None:
    """A wait from ``origin`` whose child wrote ``log_tail`` and exited 0, continued into ``run``."""
    _continued(db_session, ticket, origin, run)
    wait = db_session.exec(select(ChatWait).where(ChatWait.continuation_run_id == run.id)).one()
    wait.exit_code = 0
    wait.log_tail = log_tail
    db_session.add(wait)
    db_session.commit()


@pytest.mark.parametrize(
    ("exit_code", "tail", "moved"),
    [
        (0, PUSHED_LOG, True),
        (None, PUSHED_LOG, True),
        (0, " * [new branch]      HEAD -> fix/x\n", True),
        (0, " + 1a2b3c4...5d6e7f8 HEAD -> fix/x (forced update)\n", True),
        (
            0,
            "[22:40:42Z] merged | merged as 0f15e1a87b24; landed tree equals the tested tree\n"
            "merged | merged as 0f15e1a87b24; landed tree equals the tested tree\n",
            True,
        ),
        (0, "Everything up-to-date\n", False),
        (1, " ! [rejected]        HEAD -> main (fetch first)\n", False),
        (1, PUSHED_LOG, False),
        (0, "", False),
        (0, None, False),
    ],
)
def test_moved_work_reads_a_push_or_a_merge_from_the_childs_output(exit_code, tail, moved):
    assert moved_work(exit_code, tail) is moved


def test_three_continuations_that_each_pushed_do_not_cap_the_fourth(db_session, ticket, tmp_path):
    """A CI-fix loop (push, wait, read the red run, push again) is progress, not a loop."""
    first = _ended_triage(db_session, ticket, "run_push_0")
    second = _ended_triage(db_session, ticket, "run_push_1")
    third = _ended_triage(db_session, ticket, "run_push_2")
    origin = _running_triage(db_session, ticket)
    _continued_with(db_session, ticket, first, second, PUSHED_LOG)
    _continued_with(db_session, ticket, second, third, PUSHED_LOG)
    _continued_with(db_session, ticket, third, origin, PUSHED_LOG)

    waited = _wait_from(db_session, ticket, origin, tmp_path)

    assert waited.status is ChatWaitStatus.CONTINUED
    assert waited.continued_index == 4
    assert _system_triage(db_session, ticket.id) == []


def test_a_push_by_the_wait_that_just_ended_lets_an_idle_chain_continue(
    db_session, ticket, tmp_path
):
    first = _ended_triage(db_session, ticket, "run_idle_0")
    second = _ended_triage(db_session, ticket, "run_idle_1")
    third = _ended_triage(db_session, ticket, "run_idle_2")
    origin = _running_triage(db_session, ticket)
    _continued(db_session, ticket, first, second)
    _continued(db_session, ticket, second, third)
    _continued(db_session, ticket, third, origin)

    waited = _wait_from(db_session, ticket, origin, tmp_path, body=PUSHED_LOG)

    assert waited.status is ChatWaitStatus.CONTINUED


def test_idle_links_after_the_last_push_still_cap(db_session, ticket, tmp_path):
    """Only the links since the newest push count; an older push does not buy more."""
    chain = [_ended_triage(db_session, ticket, f"run_mixed_{i}") for i in range(4)]
    origin = _running_triage(db_session, ticket)
    _continued_with(db_session, ticket, chain[0], chain[1], PUSHED_LOG)
    _continued(db_session, ticket, chain[1], chain[2])
    _continued(db_session, ticket, chain[2], chain[3])
    _continued(db_session, ticket, chain[3], origin)

    capped = _wait_from(db_session, ticket, origin, tmp_path)

    assert capped.status is ChatWaitStatus.CAPPED
    assert _system_triage(db_session, ticket.id)[0].content == CAP_COPY.format(
        command=COMMAND, log_path=capped.log_path
    )


def test_a_chain_that_pushes_forever_still_ends_at_the_ceiling(db_session, ticket, tmp_path):
    chain = [
        _ended_triage(db_session, ticket, f"run_ceiling_{i}") for i in range(MAX_CHAT_WAIT_CHAIN)
    ]
    origin = _running_triage(db_session, ticket)
    for earlier, later in zip(chain, [*chain[1:], origin]):
        _continued_with(db_session, ticket, earlier, later, PUSHED_LOG)
    runs_before = len(_runs_for_ticket(db_session, ticket.id))

    capped = _wait_from(db_session, ticket, origin, tmp_path, body=PUSHED_LOG)

    assert capped.status is ChatWaitStatus.CAPPED
    assert _system_triage(db_session, ticket.id)[0].content.startswith(
        f"This thread has continued {MAX_CHAT_WAIT_CHAIN} times in a row"
    )
    assert len(_runs_for_ticket(db_session, ticket.id)) == runs_before


def test_a_tree_of_turns_past_the_ceiling_ends_though_no_path_reaches_it(
    db_session, ticket, tmp_path
):
    """One turn that registered many waits branches; the ceiling counts every turn.

    Each path here is one link long and every link pushed, so neither the idle
    cap nor a path's length would ever stop it.
    """
    root = _ended_triage(db_session, ticket, "run_tree_root")
    for index in range(MAX_CHAT_WAIT_CHAIN - 1):
        branch = _ended_triage(db_session, ticket, f"run_tree_{index}")
        _continued_with(db_session, ticket, root, branch, PUSHED_LOG)
    origin = _running_triage(db_session, ticket)
    _continued_with(db_session, ticket, root, origin, PUSHED_LOG)
    runs_before = len(_runs_for_ticket(db_session, ticket.id))

    capped = _wait_from(db_session, ticket, origin, tmp_path, body=PUSHED_LOG)

    assert capped.status is ChatWaitStatus.CAPPED
    assert _system_triage(db_session, ticket.id)[0].content.startswith(
        f"This thread has continued {MAX_CHAT_WAIT_CHAIN} times in a row"
    )
    assert len(_runs_for_ticket(db_session, ticket.id)) == runs_before


def test_a_tree_under_the_ceiling_still_continues(db_session, ticket, tmp_path):
    root = _ended_triage(db_session, ticket, "run_small_root")
    for index in range(MAX_CHAT_WAIT_CHAIN - 3):
        branch = _ended_triage(db_session, ticket, f"run_small_{index}")
        _continued_with(db_session, ticket, root, branch, PUSHED_LOG)
    origin = _running_triage(db_session, ticket)
    _continued_with(db_session, ticket, root, origin, PUSHED_LOG)

    waited = _wait_from(db_session, ticket, origin, tmp_path, body=PUSHED_LOG)

    assert waited.status is ChatWaitStatus.CONTINUED


def test_a_child_held_past_its_deadline_is_reported_finished_not_running(
    db_session, ticket, tmp_path
):
    """A child that exited while its thread stayed busy is gone: the note says it
    finished and where its output is, never that the process was not killed."""
    origin = _running_triage(db_session, ticket)
    log_path = _log(tmp_path, body="pushed\n", rc=0)
    with _child(new_session=True) as child:
        assert (
            register(
                db_session,
                pid=child.pid,
                command=COMMAND,
                log_path=str(log_path),
                ticket_id=ticket.id,
            )["ok"]
            is True
        )
        child.kill()
        child.wait()
        wait = db_session.exec(select(ChatWait).where(ChatWait.origin_run_id == origin.id)).one()
        wait.deadline = utcnow() - timedelta(seconds=1)
        db_session.add(wait)
        db_session.commit()

        poll_chat_waits(db_session, on_unknown=ChatWaitUnknownPolicy.SKIP)

    db_session.refresh(wait)
    assert wait.status is ChatWaitStatus.TIMED_OUT
    text = _system_triage(db_session, ticket.id)[0].content
    assert text.startswith(f"{COMMAND} finished at ")
    assert "while this thread was busy" in text
    assert str(log_path) in text
    assert "not killed" not in text


def test_a_turn_nobody_continued_into_gets_the_full_allowance(db_session, ticket, tmp_path):
    """A long-lived thread (a Drive thread) that continued 3 times before is not capped for good.

    The turn a person or a Drive wake started is no wait's continuation, so the
    chain it begins starts at 0 however many continuations the thread had.
    """
    chain = [_ended_triage(db_session, ticket, f"run_old_{i}") for i in range(4)]
    for earlier, later in zip(chain, chain[1:]):
        _continued(db_session, ticket, earlier, later)
    origin = _running_triage(db_session, ticket)
    runs_before = len(_runs_for_ticket(db_session, ticket.id))

    wait = _wait_from(db_session, ticket, origin, tmp_path)

    assert wait.status is ChatWaitStatus.CONTINUED
    assert wait.continued_index == 1
    assert _system_triage(db_session, ticket.id) == []
    assert len(_runs_for_ticket(db_session, ticket.id)) == runs_before + 1


def test_boot_unknown_writes_boot_copy_and_drops_the_wait(db_session, ticket, tmp_path):
    with _child(new_session=True) as child:
        _register_then_succeed_origin(db_session, ticket, tmp_path, child)

        def times_out(args, *rest, **kwargs):
            raise subprocess.TimeoutExpired(args, kwargs.get("timeout", 5))

        with patch("loregarden.services.process_identity.subprocess.run", times_out):
            resume_chat_waits(db_session)
        wait = db_session.exec(select(ChatWait)).one()
        assert wait.status is ChatWaitStatus.INTERRUPTED
        assert _system_triage(db_session, ticket.id)[0].content == BOOT_UNKNOWN_COPY.format(
            command=COMMAND, log_path=wait.log_path
        )
        assert len(_runs_for_ticket(db_session, ticket.id)) == 1


def test_boot_empty_stamp_is_boot_unknown(db_session, ticket, tmp_path):
    with _child(new_session=True) as child:
        _register_then_succeed_origin(db_session, ticket, tmp_path, child)
        wait = outstanding_for(db_session, ChatSurface.TICKET_TRIAGE, ticket.id)
        wait.pid_identity = ""
        db_session.add(wait)
        db_session.commit()
        resume_chat_waits(db_session)
        wait = db_session.exec(select(ChatWait)).one()
        assert wait.status is ChatWaitStatus.INTERRUPTED
        assert "server restart" in _system_triage(db_session, ticket.id)[0].content


def test_boot_alive_keeps_watching(db_session, ticket, tmp_path):
    with _child(new_session=True) as child:
        _register_then_succeed_origin(db_session, ticket, tmp_path, child)
        resume_chat_waits(db_session)
        assert outstanding_for(db_session, ChatSurface.TICKET_TRIAGE, ticket.id) is not None
        assert _system_triage(db_session, ticket.id) == []


def test_boot_gone_continues_subject_to_cap(db_session, ticket, tmp_path):
    origin = _running_triage(db_session, ticket)
    log_path = _log(tmp_path, rc=0)
    with _child(new_session=True) as child:
        assert (
            register(
                db_session,
                pid=child.pid,
                command=COMMAND,
                log_path=str(log_path),
                ticket_id=ticket.id,
            )["ok"]
            is True
        )
        origin.status = RunStatus.SUCCEEDED
        db_session.add(origin)
        db_session.commit()
        child.kill()
        child.wait()
        resume_chat_waits(db_session)
    assert len(_runs_for_ticket(db_session, ticket.id)) == 2
    assert db_session.exec(select(ChatWait)).one().status is ChatWaitStatus.CONTINUED


def test_wait_end_messages_are_not_assistant_toasts_or_restart_copy(db_session, ticket, tmp_path):
    from loregarden.services.interruption_messages import restart_interruption_message
    from loregarden.services.triage_service import TRIAGE_AGENT_NAME

    restart = restart_interruption_message(
        TRIAGE_AGENT_NAME, "did not finish this turn. Send the message again."
    )
    with _child(new_session=True) as child:
        _register_then_succeed_origin(db_session, ticket, tmp_path, child)
        cancel_triage_turn(db_session, ticket.id)
    text = _system_triage(db_session, ticket.id)[0].content
    assert text != restart
    assistants = db_session.exec(
        select(TriageMessage).where(
            TriageMessage.ticket_id == ticket.id, TriageMessage.role == "assistant"
        )
    ).all()
    assert assistants == []


# ---- R5 snapshot --------------------------------------------------------


def test_snapshot_is_waiting_with_payload_and_null_active_ids(db_session, ticket, tmp_path):
    origin = _running_triage(db_session, ticket)
    log_path = _log(tmp_path)
    with _child(new_session=True) as child:
        assert (
            register(
                db_session,
                pid=child.pid,
                command=COMMAND,
                log_path=str(log_path),
                ticket_id=ticket.id,
            )["ok"]
            is True
        )
        origin.status = RunStatus.SUCCEEDED
        db_session.add(origin)
        db_session.commit()
        status, active = triage_run_status(db_session, ticket.id)
        assert status == "waiting"
        assert active is None
        snap = triage_snapshot(db_session, ticket)
        assert snap["run_status"] == "waiting"
        assert snap["active_run_id"] is None
        wait = snap["wait"]
        assert wait["command"] == COMMAND
        assert wait["log_path"] == str(log_path)
        assert wait["registered_at"]
        assert wait["deadline"]


def test_home_and_branch_snapshots_wait_the_same_way(db_session, workspace, tmp_path):
    chat = _home_session(db_session, workspace)
    home_run = _running_home(db_session, workspace, chat)
    branch_run = _running_branch(db_session, workspace)
    log_path = _log(tmp_path)
    with _child(new_session=True) as home_child, _child(new_session=True) as branch_child:
        register(
            db_session,
            pid=home_child.pid,
            command=COMMAND,
            log_path=str(log_path),
            chat_session_id=chat.id,
        )
        register(
            db_session,
            pid=branch_child.pid,
            command=COMMAND,
            log_path=str(log_path),
            workspace_slug=workspace.slug,
            branch=BRANCH,
        )
        _succeed_run(db_session, home_run)
        _succeed_run(db_session, branch_run)
        home_status, home_turn = baxter_chat_run_status(db_session, chat)
        branch_status, branch_turn = branch_triage_run_status(db_session, workspace.id, BRANCH)
        assert home_status == "waiting"
        assert home_turn is None
        assert branch_status == "waiting"
        assert branch_turn is None


def test_switching_home_archive_sessions_does_not_cancel_the_wait_left_behind(
    db_session, workspace, tmp_path
):
    first = _home_session(db_session, workspace)
    second = _home_session(db_session, workspace)
    origin = _running_home(db_session, workspace, first)
    log_path = _log(tmp_path)
    with _child(new_session=True) as child:
        assert (
            register(
                db_session,
                pid=child.pid,
                command=COMMAND,
                log_path=str(log_path),
                chat_session_id=first.id,
            )["ok"]
            is True
        )
        _succeed_run(db_session, origin)
        assert cancel_baxter_chat_turn(db_session, second) is None
        assert outstanding_for(db_session, ChatSurface.HOME, first.id) is not None
        assert outstanding_for(db_session, ChatSurface.HOME, second.id) is None


# ---- R7 leave-alone -----------------------------------------------------


# ---- Drive off: a Drive wake's chain stops waking its thread ----------------

DRIVE_OFF_COPY = (
    "Drive is off, so {command} finishing did not start another turn here "
    "— turn Drive on, or ask here. Its log is {log_path}."
)


def _woke(db_session: Session, ticket: Ticket, run: AgentRun, *, drive: bool) -> None:
    """``run`` is a Drive wake's turn on an initiative whose Drive reads ``drive``."""
    db_session.add(InitiativePlan(initiative_id=ticket.id, drive=drive))
    db_session.add(InitiativeDriveWake(initiative_id=ticket.id, run_id=run.id))
    db_session.commit()


def test_with_drive_off_a_wait_from_a_drive_wakes_chain_starts_no_turn(
    db_session, ticket, tmp_path
):
    """2026-12-15: off at night, a Drive chain's waits kept waking the thread, and one turn
    turned Drive back on. The wake is two links back, so the chain's start is what counts."""
    wake = _ended_triage(db_session, ticket, "run_drive_wake")
    middle = _ended_triage(db_session, ticket, "run_drive_1")
    origin = _running_triage(db_session, ticket)
    _continued_with(db_session, ticket, wake, middle, PUSHED_LOG)
    _continued_with(db_session, ticket, middle, origin, PUSHED_LOG)
    _woke(db_session, ticket, wake, drive=False)
    runs_before = len(_runs_for_ticket(db_session, ticket.id))

    stopped = _wait_from(db_session, ticket, origin, tmp_path, body=PUSHED_LOG)

    assert stopped.status is ChatWaitStatus.CANCELLED
    assert [m.content for m in _system_triage(db_session, ticket.id)] == [
        DRIVE_OFF_COPY.format(command=COMMAND, log_path=stopped.log_path)
    ]
    assert len(_runs_for_ticket(db_session, ticket.id)) == runs_before


def test_a_drive_chain_past_the_ceiling_is_still_traced_to_its_wake(db_session, ticket, tmp_path):
    """The ceiling bounds how many turns follow a start, not how far back the start is."""
    chain = [
        _ended_triage(db_session, ticket, f"run_drive_long_{i}")
        for i in range(MAX_CHAT_WAIT_CHAIN + 1)
    ]
    origin = _running_triage(db_session, ticket)
    for earlier, later in zip(chain, [*chain[1:], origin]):
        _continued_with(db_session, ticket, earlier, later, PUSHED_LOG)
    _woke(db_session, ticket, chain[0], drive=False)

    assert _wait_from(db_session, ticket, origin, tmp_path).status is ChatWaitStatus.CANCELLED


def test_with_drive_on_a_drive_wakes_chain_continues(db_session, ticket, tmp_path):
    origin = _running_triage(db_session, ticket)
    _woke(db_session, ticket, origin, drive=True)

    waited = _wait_from(db_session, ticket, origin, tmp_path)

    assert waited.status is ChatWaitStatus.CONTINUED
    assert _system_triage(db_session, ticket.id) == []


def test_a_chain_a_person_started_continues_with_drive_off(db_session, ticket, tmp_path):
    """Off stops what Drive started; a turn the operator asked for still gets its wait."""
    origin = _running_triage(db_session, ticket)
    other = _ended_triage(db_session, ticket, "run_some_drive_wake")
    _woke(db_session, ticket, other, drive=False)

    waited = _wait_from(db_session, ticket, origin, tmp_path)

    assert waited.status is ChatWaitStatus.CONTINUED
