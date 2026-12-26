"""A chat turn a restart cut off picks itself up again (`chat_turn_resume`)."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

import pytest
from loregarden.models.domain import (
    AgentRun,
    BaxterChatMessage,
    BaxterChatSession,
    BranchTriageMessage,
    ChatSurface,
    ChatTurnThinking,
    ChatWait,
    InitiativeDriveWake,
    InitiativePlan,
    RunStatus,
    Ticket,
    TriageMessage,
)
from loregarden.models.domain.chat_wait_enums import ChatWaitStatus
from loregarden.models.domain.enums import utcnow
from loregarden.services import chat_wait_watch
from loregarden.services.baxter_chat_run_service import fail_interrupted_baxter_chat_turns
from loregarden.services.branch_triage_run_service import fail_interrupted_branch_triage_turns
from loregarden.services.chat_thinking import clear_orphaned_chat_turn_thinking
from loregarden.services.chat_turn_liveness_invariant import (
    pending_chat_turns_whose_agent_exited,
    settle_chat_turns_whose_agent_exited,
)
from loregarden.services.chat_turn_resume import MAX_TURN_RESUMES, turn_sections
from loregarden.services.chat_turn_run import start_turn_run
from loregarden.services.chat_turn_survival import PID_RECORD_WINDOW_SECONDS, turn_is_worked_here
from loregarden.services.chat_wait import continuation_chain
from loregarden.services.chat_wait_watch import start_queued_chat_turns
from loregarden.services.drain import begin_drain, end_drain
from loregarden.services.triage_run_service import (
    TriageTurnExecutor,
    execute_triage_turn_background,
    fail_interrupted_triage_turns,
)
from sqlmodel import Session, select
from tests.factories import make_workspace_ticket

ASK = "seems like merging completed, right?"
LOG = "Bash · git push origin HEAD"


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session) -> Ticket:
    return make_workspace_ticket(db_session, "turn-resume")


@pytest.fixture(name="chat")
def chat_fixture(db_session: Session, ticket: Ticket) -> BaxterChatSession:
    chat = BaxterChatSession(workspace_id=ticket.workspace_id, title="Drive it")
    db_session.add(chat)
    db_session.commit()
    return chat


def _dead_run(session: Session, ticket: Ticket, *, code: str = "r_dead", **fields) -> AgentRun:
    """A turn RUNNING when its server died: no agent, older than the spawn window."""
    run = AgentRun(
        run_code=code,
        workspace_id=ticket.workspace_id,
        agent_id="triage",
        stage_key=fields.pop("stage_key", "triage"),
        status=RunStatus.RUNNING,
        started_at=utcnow() - timedelta(seconds=PID_RECORD_WINDOW_SECONDS + 1),
        **fields,
    )
    session.add(run)
    session.commit()
    return run


def _dead_ticket_turn(session: Session, ticket: Ticket, **fields) -> AgentRun:
    run = _dead_run(session, ticket, ticket_id=ticket.id, **fields)
    session.add(TriageMessage(ticket_id=ticket.id, role="user", content=ASK, run_id=run.id))
    session.add(ChatTurnThinking(turn_id=run.id, content=LOG))
    session.commit()
    return run


def _dead_home_turn(session: Session, ticket: Ticket, chat: BaxterChatSession) -> AgentRun:
    run = _dead_run(session, ticket, stage_key="home-chat")
    reply = BaxterChatMessage(session_id=chat.id, role="assistant", status="pending", run_id=run.id)
    session.add(reply)
    session.add(ChatTurnThinking(turn_id=reply.id, content=LOG))
    session.commit()
    return run


def _stand_in(session: Session, dead: AgentRun) -> AgentRun | None:
    return session.exec(select(AgentRun).where(AgentRun.resumed_from_run_id == dead.id)).first()


def test_a_cut_off_ticket_turn_leaves_a_stand_in_told_what_was_done(db_session, ticket):
    dead = _dead_ticket_turn(db_session, ticket, auto_approve=True)

    fail_interrupted_triage_turns(db_session)

    stand_in = _stand_in(db_session, dead)
    assert stand_in is not None
    assert (stand_in.status, stand_in.auto_approve) == (RunStatus.QUEUED, True)
    reply = db_session.exec(select(TriageMessage).where(TriageMessage.role == "assistant")).one()
    assert "interrupted by a server restart" in reply.content
    assert "Send the message again" not in reply.content
    told = "\n".join(turn_sections(db_session, stand_in.id) or [])
    assert ASK in told
    assert LOG in told


def test_a_cut_off_home_turn_leaves_a_pending_stand_in(db_session, ticket, chat):
    dead = _dead_home_turn(db_session, ticket, chat)

    # Boot runs both, this one first, and it fails the Home run too.
    fail_interrupted_triage_turns(db_session)
    fail_interrupted_baxter_chat_turns(db_session)

    stand_in = _stand_in(db_session, dead)
    pending = db_session.exec(
        select(BaxterChatMessage).where(BaxterChatMessage.status == "pending")
    ).one()
    assert pending.run_id == stand_in.id
    assert LOG in "\n".join(turn_sections(db_session, stand_in.id) or [])
    # A later pass, before anything started it, leaves it alone.
    assert fail_interrupted_baxter_chat_turns(db_session) == []


def test_a_cut_off_branch_turn_leaves_a_pending_stand_in(db_session, ticket):
    dead = _dead_run(db_session, ticket, stage_key="branch-triage")
    db_session.add(
        BranchTriageMessage(
            workspace_id=ticket.workspace_id,
            branch="fix/x",
            role="assistant",
            status="pending",
            run_id=dead.id,
        )
    )
    db_session.commit()

    fail_interrupted_branch_triage_turns(db_session)

    pending = db_session.exec(
        select(BranchTriageMessage).where(BranchTriageMessage.status == "pending")
    ).one()
    assert (pending.branch, pending.run_id) == ("fix/x", _stand_in(db_session, dead).id)


def test_the_timer_starts_the_stand_in_and_it_answers(db_session, ticket):
    dead = _dead_ticket_turn(db_session, ticket)
    fail_interrupted_triage_turns(db_session)

    assert start_queued_chat_turns(db_session) == 1

    stand_in = _stand_in(db_session, dead)
    db_session.refresh(stand_in)
    assert stand_in.finished_at is not None
    answered = db_session.exec(
        select(TriageMessage).where(TriageMessage.run_id == stand_in.id)
    ).one()
    assert answered.role == "assistant"
    assert start_queued_chat_turns(db_session) == 0


def test_a_draining_server_starts_nothing(db_session, ticket):
    _dead_ticket_turn(db_session, ticket)
    fail_interrupted_triage_turns(db_session)
    begin_drain()
    try:
        assert start_queued_chat_turns(db_session) == 0
    finally:
        end_drain()


def test_a_turn_its_creator_is_about_to_start_is_left_to_it(db_session, ticket):
    run = _dead_ticket_turn(db_session, ticket)
    run.status = RunStatus.QUEUED
    db_session.add(run)
    db_session.commit()
    with patch.object(chat_wait_watch, "schedule_triage_turn") as schedule:
        assert start_queued_chat_turns(db_session) == 0
        run.created_at = utcnow() - timedelta(minutes=5)
        db_session.add(run)
        db_session.commit()
        assert start_queued_chat_turns(db_session) == 1
    schedule.assert_called_once_with(run.id)


def test_a_turn_is_picked_up_only_so_many_times(db_session, ticket):
    run = _dead_ticket_turn(db_session, ticket)
    for _ in range(MAX_TURN_RESUMES):
        fail_interrupted_triage_turns(db_session)
        run = _stand_in(db_session, run)
        run.status = RunStatus.RUNNING
        run.started_at = utcnow() - timedelta(seconds=PID_RECORD_WINDOW_SECONDS + 1)
        db_session.add(run)
        db_session.commit()

    fail_interrupted_triage_turns(db_session)

    assert _stand_in(db_session, run) is None
    last = db_session.exec(select(TriageMessage).where(TriageMessage.run_id == run.id)).one()
    assert "Send the message again" in last.content


def test_a_turn_the_operator_was_stopping_is_not_picked_up(db_session, ticket):
    dead = _dead_ticket_turn(db_session, ticket, cancel_requested_at=utcnow())

    fail_interrupted_triage_turns(db_session)

    assert _stand_in(db_session, dead) is None


def _wait(session: Session, ticket: Ticket, *, origin: AgentRun, **fields) -> ChatWait:
    wait = ChatWait(
        surface=ChatSurface.TICKET_TRIAGE,
        thread_key=ticket.id,
        origin_run_id=origin.id,
        pid=1,
        pid_identity="x",
        command=fields.pop("command"),
        log_path="/nonexistent/wait.log",
        registered_at=utcnow(),
        deadline=utcnow() + timedelta(hours=1),
        **fields,
    )
    session.add(wait)
    session.commit()
    return wait


def test_the_stand_in_takes_over_the_waits_the_dead_turn_held(db_session, ticket):
    origin = _dead_run(db_session, ticket, code="r_origin", ticket_id=ticket.id)
    origin.status = RunStatus.SUCCEEDED
    db_session.add(origin)
    dead = _dead_ticket_turn(db_session, ticket)
    reported = _wait(
        db_session,
        ticket,
        origin=origin,
        command="git push",
        status=ChatWaitStatus.CONTINUED,
        continuation_run_id=dead.id,
        log_tail="pushed",
    )
    watching = _wait(db_session, ticket, origin=dead, command="merge-queue wait")
    chain = continuation_chain(db_session, dead.id)

    fail_interrupted_triage_turns(db_session)

    stand_in = _stand_in(db_session, dead)
    db_session.refresh(reported)
    db_session.refresh(watching)
    assert reported.continuation_run_id == stand_in.id
    assert watching.origin_run_id == stand_in.id
    assert continuation_chain(db_session, stand_in.id) == chain
    told = "\n".join(turn_sections(db_session, stand_in.id) or [])
    assert "Command: git push" in told
    assert "- merge-queue wait" in told


def test_the_timer_settles_a_ticket_turn_the_boot_spared(db_session, ticket):
    """Spared at boot while its agent lived; it kept no pending row to be found by."""
    dead = _dead_ticket_turn(db_session, ticket)

    found = pending_chat_turns_whose_agent_exited(db_session)
    assert [violation.subject_id for violation in found] == [dead.id]
    assert settle_chat_turns_whose_agent_exited(db_session, found) == 1
    assert pending_chat_turns_whose_agent_exited(db_session) == []


def test_boot_keeps_the_work_log_of_a_turn_it_spared(db_session, ticket):
    spared = _dead_ticket_turn(db_session, ticket)
    db_session.add(ChatTurnThinking(turn_id="ended", content="old"))
    db_session.commit()

    assert clear_orphaned_chat_turn_thinking(db_session) == 1
    assert db_session.get(ChatTurnThinking, spared.id) is not None


@pytest.mark.parametrize("drive", [True, False])
def test_a_drive_turn_is_picked_up_only_while_drive_is_on(db_session, ticket, chat, drive):
    dead = _dead_home_turn(db_session, ticket, chat)
    db_session.add(InitiativePlan(initiative_id=ticket.id, drive=drive))
    wake = InitiativeDriveWake(initiative_id=ticket.id, chat_session_id=chat.id, run_id=dead.id)
    db_session.add(wake)
    db_session.commit()

    fail_interrupted_baxter_chat_turns(db_session)

    stand_in = _stand_in(db_session, dead)
    assert (stand_in is not None) is drive
    db_session.refresh(wake)
    assert wake.run_id == (stand_in.id if stand_in else dead.id)


def test_a_starting_turn_says_this_process_runs_it(db_session, ticket):
    """What keeps the timer's reaper off a turn between its claim and its reply."""
    run = _dead_run(db_session, ticket, stage_key="home-chat")
    run.status = RunStatus.QUEUED
    db_session.add(run)
    db_session.commit()

    assert start_turn_run(db_session, run.id, turn_label="Home chat turn", caller="test")
    assert turn_is_worked_here(run.id)


def test_a_starting_ticket_turn_says_this_process_runs_it(db_session, ticket):
    run = _dead_ticket_turn(db_session, ticket)
    run.status = RunStatus.QUEUED
    db_session.add(run)
    db_session.commit()

    with patch.object(TriageTurnExecutor, "execute"):
        execute_triage_turn_background(run.id)

    assert turn_is_worked_here(run.id)


def test_a_queued_turn_whose_thread_is_gone_is_ended(db_session, ticket):
    run = _dead_run(db_session, ticket, stage_key="home-chat")
    run.status = RunStatus.QUEUED
    run.created_at = utcnow() - timedelta(minutes=5)
    db_session.add(run)
    db_session.commit()

    assert start_queued_chat_turns(db_session) == 0

    db_session.refresh(run)
    assert run.status is RunStatus.FAILED
