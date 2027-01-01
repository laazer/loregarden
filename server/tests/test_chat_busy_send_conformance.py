"""No chat surface refuses the operator because its thread is busy.

2026-12-15: a Drive thread was working nearly all the time, and every answer to
its question card was refused ("Baxter is still working on this conversation").
Two refusals did it: a running turn, and an outstanding background wait. Home
was fixed first; ticket triage and branch triage refused the same way.

This module is the check that keeps it fixed, on every surface at once:

- every `ChatSurface` either keeps a message for a running turn
  (`chat_queue.register_surface`) or is named in `chat_queue.EXEMPT_SURFACES`
  with a reason, and the exemption's reason is itself checked;
- on every surface that keeps them, the same behaviour, driven through each of
  that surface's turn-ending paths (reply, failure, Stop, restart reap): the
  message is kept while the turn runs and starts when it ends, one at a time;
- an outstanding wait never refuses the operator, and holds while their turn runs.

A new surface, a new turn-ending path left out of `start_next_queued`, or a
refusal added back fails here.
"""

from __future__ import annotations

import ast
import functools
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta

_FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)
from pathlib import Path

import pytest
from loregarden.models.domain import (
    AgentRun,
    BaxterChatMessage,
    BaxterChatSession,
    BranchTriageMessage,
    ChatSurface,
    RunStatus,
    Ticket,
    TriageMessage,
    Workspace,
)
from loregarden.models.domain.chat_queue_tables import ChatQueuedMessage
from loregarden.models.domain.chat_wait_enums import ChatWaitStatus, ChatWaitUnknownPolicy
from loregarden.models.domain.chat_wait_tables import ChatWait
from loregarden.models.domain.enums import utcnow
from loregarden.services import (
    baxter_chat_run_service,
    branch_triage_run_service,
    chat_queue,
    triage_run_service,
)
from loregarden.services.chat_queue import (
    EXEMPT_SURFACES,
    queue_message,
    registered_surfaces,
    start_idle_queued,
)
from loregarden.services.chat_turn_survival import PID_RECORD_WINDOW_SECONDS
from loregarden.services.chat_wait import register, thread_key
from loregarden.services.chat_wait_watch import poll_chat_waits
from sqlmodel import Session, col, select
from tests.factories import make_workspace_ticket
from tests.test_chat_wait import (
    BRANCH,
    _child,
    _log,
    _running_branch,
    _running_home,
    _running_triage,
)

SERVER = Path(__file__).resolve().parents[1] / "loregarden"


# ---- every surface is decided -------------------------------------------


def test_every_surface_keeps_a_message_for_a_running_turn_or_says_why_not():
    queues = registered_surfaces()
    exempt = frozenset(EXEMPT_SURFACES)

    assert queues | exempt == frozenset(ChatSurface), (
        f"undecided: {sorted(s.value for s in frozenset(ChatSurface) - queues - exempt)} — "
        "register it with chat_queue.register_surface, or name it in EXEMPT_SURFACES with why"
    )
    assert not queues & exempt
    assert all(reason.strip() for reason in EXEMPT_SURFACES.values())


def test_an_exempt_surface_has_no_background_waits():
    for surface in EXEMPT_SURFACES:
        with pytest.raises(ValueError, match="not offered"):
            thread_key(surface, ticket_id="t", chat_session_id="c", workspace_slug="w", branch="b")


#: The only places an exempt surface's turn may be scheduled: the operator's send.
EXEMPT_TURN_STARTERS = {
    "schedule_planner_turn": {"api/initiatives.py"},
}


@functools.cache
def _calls_by_name() -> dict[str, frozenset[str]]:
    """Every name called anywhere in the server, mapped to where it is called.

    Parsed once for every case: parsing the whole tree per starter took each
    case past the per-test ceiling.
    """
    found: dict[str, set[str]] = {}
    for path in SERVER.rglob("*.py"):
        tree = ast.parse(path.read_text(), filename=str(path))
        relative = path.relative_to(SERVER).as_posix()
        for fn in ast.walk(tree):
            if not isinstance(fn, _FUNCTION_NODES):
                continue
            for node in ast.walk(fn):
                callee = node.func if isinstance(node, ast.Call) else None
                called = getattr(callee, "id", None) or getattr(callee, "attr", None)
                if called:
                    module_level = relative.startswith("api/")
                    found.setdefault(called, set()).add(
                        relative if module_level else f"{relative}:{fn.name}"
                    )
    return {called: frozenset(where) for called, where in found.items()}


def _callers(name: str) -> set[str]:
    return set(_calls_by_name().get(name, frozenset()))


@pytest.mark.parametrize("starter", sorted(EXEMPT_TURN_STARTERS))
def test_nothing_starts_an_exempt_surfaces_turn_unprompted(starter: str):
    """The exemption holds only while every turn there is the operator's own.

    A card is then answered after the turn that asked it ended; a wake, a wait
    or any other unprompted starter would make that thread busy under the
    operator, and the surface would need the queue.
    """
    assert _callers(starter) == EXEMPT_TURN_STARTERS[starter]


# ---- the same behaviour on every surface that keeps messages ------------


@dataclass
class Thread:
    surface: ChatSurface
    key: str
    #: A turn of the thread, running.
    make_busy: Callable[[], None]
    #: Unfinished turns, oldest first, as the surface counts them.
    turns: Callable[[], list[str]]
    #: The thread's user messages, oldest first.
    user_messages: Callable[[], list[str]]
    #: Each way the running turn can end.
    endings: dict[str, Callable[[], None]]
    #: The operator's own send, as the composer makes it.
    operator_send: Callable[[str], None]
    #: Register a wait from a running turn, then let that turn finish.
    register_wait: Callable[[int, Path], None]
    delete_thread: Callable[[], None]


@pytest.fixture
def scheduled(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Turns the code asked to start; none runs a model here."""
    started: list[str] = []
    monkeypatch.delenv("LOREGARDEN_SYNC_RUNS", raising=False)
    for module, name in (
        (baxter_chat_run_service, "schedule_baxter_chat_turn"),
        (triage_run_service, "schedule_triage_turn"),
        (branch_triage_run_service, "schedule_branch_triage_turn"),
    ):
        monkeypatch.setattr(module, name, started.append)
    monkeypatch.setattr(baxter_chat_run_service, "turn_agent_is_gone", lambda _s, _r: True)
    monkeypatch.setattr(branch_triage_run_service, "turn_agent_is_gone", lambda _s, _r: True)
    return started


@pytest.fixture
def ticket(db_session: Session) -> Ticket:
    return make_workspace_ticket(db_session, "busy-send")


@pytest.fixture
def workspace(db_session: Session, ticket: Ticket) -> Workspace:
    found = db_session.get(Workspace, ticket.workspace_id)
    assert found is not None
    return found


def _home(session: Session, workspace: Workspace, _ticket: Ticket) -> Thread:
    chat = BaxterChatSession(workspace_id=workspace.id, title="busy send")
    session.add(chat)
    session.commit()
    session.refresh(chat)

    def turns() -> list[str]:
        return list(
            session.exec(
                select(BaxterChatMessage.id)
                .where(
                    BaxterChatMessage.session_id == chat.id, BaxterChatMessage.status == "pending"
                )
                .order_by(col(BaxterChatMessage.created_at))
            ).all()
        )

    def reply() -> None:
        baxter_chat_run_service._settle(session, turns()[0], content="done", status="complete")

    def failure() -> None:
        baxter_chat_run_service._settle(session, turns()[0], content="broke", status="failed")

    def register_wait(pid: int, log: Path) -> None:
        _running_home(session, workspace, chat)
        assert register(
            session, pid=pid, command="git push", log_path=str(log), chat_session_id=chat.id
        )["ok"]
        baxter_chat_run_service._settle(session, turns()[0], content="pushing", status="complete")

    def delete() -> None:
        for row in session.exec(
            select(BaxterChatMessage).where(BaxterChatMessage.session_id == chat.id)
        ).all():
            session.delete(row)
        session.delete(chat)
        session.commit()

    return Thread(
        surface=ChatSurface.HOME,
        key=chat.id,
        make_busy=lambda: _running_home(session, workspace, chat),
        turns=turns,
        user_messages=lambda: [
            m.content
            for m in session.exec(
                select(BaxterChatMessage)
                .where(BaxterChatMessage.session_id == chat.id, BaxterChatMessage.role == "user")
                .order_by(col(BaxterChatMessage.created_at))
            ).all()
        ],
        endings={
            "reply": reply,
            "failure": failure,
            "stop": lambda: baxter_chat_run_service.cancel_baxter_chat_turn(session, chat),
            "restart reap": lambda: baxter_chat_run_service.fail_interrupted_baxter_chat_turns(
                session
            ),
        },
        operator_send=lambda text: baxter_chat_run_service.start_baxter_chat_turn(
            session, chat, text
        ),
        register_wait=register_wait,
        delete_thread=delete,
    )


def _ticket_triage(session: Session, _workspace: Workspace, ticket: Ticket) -> Thread:
    def turns() -> list[str]:
        return list(
            session.exec(
                select(AgentRun.id)
                .where(
                    AgentRun.ticket_id == ticket.id,
                    AgentRun.agent_id == triage_run_service.TRIAGE_AGENT_ID,
                    col(AgentRun.status).in_(
                        [RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.AWAITING_PERMISSION]
                    ),
                )
                .order_by(col(AgentRun.created_at))
            ).all()
        )

    def finish(status: RunStatus, reply: str) -> Callable[[], None]:
        def end() -> None:
            run = session.get(AgentRun, turns()[0])
            assert run is not None
            triage_run_service.TriageTurnExecutor(session)._finish(
                run, ticket, status=status, reply=reply, stderr=""
            )

        return end

    def register_wait(pid: int, log: Path) -> None:
        origin = _running_triage(session, ticket)
        assert register(
            session, pid=pid, command="git push", log_path=str(log), ticket_id=ticket.id
        )["ok"]
        triage_run_service.TriageTurnExecutor(session)._finish(
            origin, ticket, status=RunStatus.SUCCEEDED, reply="pushing", stderr=""
        )

    def restart_reap() -> None:
        """What a restart actually leaves: a turn whose agent did not survive it.

        `_running_triage` stamps this pytest process as the agent, so the turn
        is provably alive, and the reaper spares what it cannot prove is dead
        (lg-carry-product-3523). Clearing the pid and ageing the run past the
        spawn window is the state the reaper is there to settle.
        """
        for run_id in turns():
            run = session.get(AgentRun, run_id)
            assert run is not None
            run.agent_pid = None
            run.agent_pid_identity = ""
            run.started_at = utcnow() - timedelta(seconds=PID_RECORD_WINDOW_SECONDS + 1)
            session.add(run)
        session.commit()
        triage_run_service.fail_interrupted_triage_turns(session)

    def delete() -> None:
        # A ticket is not deleted in this product; a queued row whose ticket id
        # names nothing is what that would leave.
        row = session.exec(
            select(ChatQueuedMessage).where(ChatQueuedMessage.thread_key == ticket.id)
        ).first()
        assert row is not None
        row.thread_key = "no-such-ticket"
        session.add(row)
        session.commit()
        thread.key = "no-such-ticket"

    thread = Thread(
        surface=ChatSurface.TICKET_TRIAGE,
        key=ticket.id,
        make_busy=lambda: _running_triage(session, ticket),
        turns=turns,
        user_messages=lambda: [
            m.content
            for m in session.exec(
                select(TriageMessage)
                .where(TriageMessage.ticket_id == ticket.id, TriageMessage.role == "user")
                .order_by(col(TriageMessage.created_at))
            ).all()
        ],
        endings={
            "reply": finish(RunStatus.SUCCEEDED, "done"),
            "failure": finish(RunStatus.FAILED, "broke"),
            "stop": lambda: triage_run_service.cancel_triage_turn(session, ticket.id),
            "restart reap": restart_reap,
        },
        operator_send=lambda text: triage_run_service.start_triage_run(session, ticket, text),
        register_wait=register_wait,
        delete_thread=delete,
    )
    return thread


def _branch_triage(session: Session, workspace: Workspace, _ticket: Ticket) -> Thread:
    def turns() -> list[str]:
        return list(
            session.exec(
                select(BranchTriageMessage.id)
                .where(
                    BranchTriageMessage.workspace_id == workspace.id,
                    BranchTriageMessage.branch == BRANCH,
                    BranchTriageMessage.status == "pending",
                )
                .order_by(col(BranchTriageMessage.created_at))
            ).all()
        )

    def register_wait(pid: int, log: Path) -> None:
        _running_branch(session, workspace)
        assert register(
            session,
            pid=pid,
            command="git push",
            log_path=str(log),
            workspace_slug=workspace.slug,
            branch=BRANCH,
        )["ok"]
        branch_triage_run_service._settle(session, turns()[0], content="pushing", status="complete")

    def delete() -> None:
        for row in session.exec(
            select(ChatQueuedMessage).where(ChatQueuedMessage.surface == ChatSurface.BRANCH_TRIAGE)
        ).all():
            row.thread_key = thread_key(
                ChatSurface.BRANCH_TRIAGE, workspace_slug="no-such-workspace", branch=BRANCH
            )
            session.add(row)
        session.commit()
        thread.key = thread_key(
            ChatSurface.BRANCH_TRIAGE, workspace_slug="no-such-workspace", branch=BRANCH
        )

    thread = Thread(
        surface=ChatSurface.BRANCH_TRIAGE,
        key=thread_key(ChatSurface.BRANCH_TRIAGE, workspace_slug=workspace.slug, branch=BRANCH),
        make_busy=lambda: _running_branch(session, workspace),
        turns=turns,
        user_messages=lambda: [
            m.content
            for m in session.exec(
                select(BranchTriageMessage)
                .where(
                    BranchTriageMessage.workspace_id == workspace.id,
                    BranchTriageMessage.branch == BRANCH,
                    BranchTriageMessage.role == "user",
                )
                .order_by(col(BranchTriageMessage.created_at))
            ).all()
        ],
        endings={
            "reply": lambda: branch_triage_run_service._settle(
                session, turns()[0], content="done", status="complete"
            ),
            "failure": lambda: branch_triage_run_service._settle(
                session, turns()[0], content="broke", status="failed"
            ),
            "stop": lambda: branch_triage_run_service.cancel_branch_triage_turn(
                session, workspace, BRANCH
            ),
            "restart reap": lambda: branch_triage_run_service.fail_interrupted_branch_triage_turns(
                session
            ),
        },
        operator_send=lambda text: branch_triage_run_service.start_branch_triage_run(
            session, workspace, BRANCH, text
        ),
        register_wait=register_wait,
        delete_thread=delete,
    )
    return thread


BUILDERS = {
    ChatSurface.HOME: _home,
    ChatSurface.TICKET_TRIAGE: _ticket_triage,
    ChatSurface.BRANCH_TRIAGE: _branch_triage,
}
ENDINGS = ("reply", "failure", "stop", "restart reap")


def test_every_queueing_surface_is_driven_here():
    assert frozenset(BUILDERS) == registered_surfaces()


@pytest.fixture(params=sorted(BUILDERS, key=lambda s: s.value), ids=lambda s: s.value)
def thread(request, db_session: Session, workspace: Workspace, ticket: Ticket, scheduled) -> Thread:
    return BUILDERS[request.param](db_session, workspace, ticket)


def _queued(session: Session, thread: Thread) -> list[str]:
    return [row.content for row in chat_queue.queued_for(session, thread.surface, thread.key)]


def test_a_message_sent_mid_turn_is_kept_and_nothing_starts_beside_the_turn(
    db_session, thread: Thread, scheduled
):
    thread.make_busy()
    [running] = thread.turns()

    queue_message(db_session, thread.surface, thread.key, "Keep it at 1")
    start_idle_queued(db_session)

    assert thread.turns() == [running]
    assert _queued(db_session, thread) == ["Keep it at 1"]
    assert scheduled == []


@pytest.mark.parametrize("ending", [e for e in ENDINGS if e != "restart reap"])
def test_each_way_a_turn_ends_starts_the_kept_message(
    db_session, thread: Thread, scheduled, ending: str
):
    thread.make_busy()
    [running] = thread.turns()
    queue_message(db_session, thread.surface, thread.key, "Keep it at 1")

    thread.endings[ending]()

    [started] = thread.turns()
    assert started != running
    assert scheduled == [started]
    assert _queued(db_session, thread) == []
    assert thread.user_messages()[-1] == "Keep it at 1"


def test_a_kept_message_follows_the_turn_a_restart_cut_off(db_session, thread: Thread, scheduled):
    """The cut-off turn is picked up first (`chat_turn_resume`); the message is not lost."""
    thread.make_busy()
    [running] = thread.turns()
    queue_message(db_session, thread.surface, thread.key, "Keep it at 1")

    thread.endings["restart reap"]()

    [stand_in] = thread.turns()
    assert stand_in != running
    assert scheduled == []
    assert _queued(db_session, thread) == ["Keep it at 1"]

    run = db_session.exec(select(AgentRun).where(AgentRun.resumed_from_run_id != "")).one()
    run.status = RunStatus.RUNNING
    db_session.add(run)
    db_session.commit()
    thread.endings["reply"]()

    [started] = thread.turns()
    assert scheduled == [started]
    assert started != stand_in
    assert _queued(db_session, thread) == []
    assert thread.user_messages()[-1] == "Keep it at 1"


def test_two_kept_messages_start_one_turn_at_a_time_in_order(db_session, thread: Thread):
    thread.make_busy()
    queue_message(db_session, thread.surface, thread.key, "first")
    queue_message(db_session, thread.surface, thread.key, "second")

    thread.endings["reply"]()
    # The started turn is scheduled but not yet claimed; the sweep must see it.
    start_idle_queued(db_session)

    assert len(thread.turns()) == 1
    assert thread.user_messages()[-1] == "first"
    assert _queued(db_session, thread) == ["second"]


def test_a_message_kept_just_after_the_turn_ended_starts_at_once(
    db_session, thread: Thread, scheduled
):
    """The sender saw a turn; it ended before the row was written."""
    queue_message(db_session, thread.surface, thread.key, "Keep it at 1")

    assert len(thread.turns()) == 1
    assert len(scheduled) == 1
    assert _queued(db_session, thread) == []


def test_the_sweep_starts_a_kept_message_on_an_idle_thread(db_session, thread: Thread, scheduled):
    """The net under every turn-ending path: one that missed the call still drains."""
    db_session.add(ChatQueuedMessage(surface=thread.surface, thread_key=thread.key, content="hi"))
    db_session.commit()

    poll_chat_waits(db_session, on_unknown=ChatWaitUnknownPolicy.SKIP)

    assert len(thread.turns()) == 1
    assert _queued(db_session, thread) == []


def test_a_kept_message_for_a_thread_that_is_gone_is_dropped(db_session, thread: Thread):
    thread.make_busy()
    queue_message(db_session, thread.surface, thread.key, "Keep it at 1")
    thread.delete_thread()

    start_idle_queued(db_session)

    assert _queued(db_session, thread) == []


def test_an_outstanding_wait_does_not_refuse_the_operator_and_holds_for_their_turn(
    db_session, thread: Thread, tmp_path: Path
):
    with _child(new_session=True) as child:
        thread.register_wait(child.pid, _log(tmp_path))

        thread.operator_send("what's next?")
        [mine] = thread.turns()
        child.kill()
        child.wait()
        poll_chat_waits(db_session, on_unknown=ChatWaitUnknownPolicy.SKIP)

    wait = db_session.exec(
        select(ChatWait).where(
            ChatWait.surface == thread.surface, ChatWait.thread_key == thread.key
        )
    ).one()
    assert wait.status is ChatWaitStatus.OUTSTANDING
    assert thread.turns() == [mine]


def test_a_kept_message_goes_before_a_finished_wait_on_the_same_tick(
    db_session, thread: Thread, tmp_path: Path
):
    """The operator asked before the child finished: their message runs first.

    Both are found on one tick of `poll_chat_waits` (the turn ended and the
    child exited since the last): the wait holds for the kept message, which
    the sweep then starts.
    """
    with _child(new_session=True) as child:
        thread.register_wait(child.pid, _log(tmp_path))
        db_session.add(
            ChatQueuedMessage(surface=thread.surface, thread_key=thread.key, content="Keep it at 1")
        )
        db_session.commit()
        child.kill()
        child.wait()
        poll_chat_waits(db_session, on_unknown=ChatWaitUnknownPolicy.SKIP)

    wait = db_session.exec(
        select(ChatWait).where(
            ChatWait.surface == thread.surface, ChatWait.thread_key == thread.key
        )
    ).one()
    assert wait.status is ChatWaitStatus.OUTSTANDING
    assert thread.user_messages()[-1] == "Keep it at 1"
    assert len(thread.turns()) == 1
