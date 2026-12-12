"""A chat turn's late settle leaves a run something else already ended as it was.

The triage-agent chat turns (ticket triage, branch triage, Home chat, and the
`agent_turn_runner` that drives an interactive one) end their run outside
`complete_run`. A stop ends a live turn before its CLI exits, and an interactive
Home turn is ended twice by design. `run_state.settle` keeps the first verdict;
these tests hold that the writer also keeps the first stderr, finished_at and
reply (lg-workflow-integrity-3264).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import NamedTuple
from unittest.mock import patch

import pytest
from loregarden.agents.executors.permission_bridge import BRANCH_TRIAGE_STAGE_KEY
from loregarden.models.domain import (
    AgentRun,
    BaxterChatMessage,
    BaxterChatSession,
    BranchTriageMessage,
    RunStatus,
    Ticket,
    TriageMessage,
    WorkItemType,
    Workspace,
)
from loregarden.services import agent_turn_runner, baxter_chat_run_service
from loregarden.services.branch_triage_run_service import (
    CANCELLED_TURN_MESSAGE as BRANCH_STOP_MESSAGE,
)
from loregarden.services.branch_triage_run_service import _settle, cancel_branch_triage_turn
from loregarden.services.chat_stop_invariant import (
    restore_stopped_triage_turns,
    stopped_triage_turns_rewritten,
)
from loregarden.services.tickets.ticket_service import TicketService
from loregarden.services.triage_run_service import (
    CANCELLED_TURN_MESSAGE,
    TriageTurnExecutor,
    cancel_triage_turn,
)
from loregarden.services.triage_service import TRIAGE_AGENT_ID
from sqlmodel import Session, select

_STOPPED_AT = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


def _row(run: AgentRun) -> tuple[RunStatus, str, datetime | None]:
    return run.status, run.stderr, run.finished_at


def _reload(session: Session, run_id: str) -> AgentRun:
    session.expire_all()
    run = session.get(AgentRun, run_id)
    assert run is not None
    return run


# ---- ticket triage ----------------------------------------------------------


class _TriageTurn(NamedTuple):
    session: Session
    ticket: Ticket
    run: AgentRun


@pytest.fixture
def stopped_triage_turn(db_session: Session) -> _TriageTurn:
    """A live triage turn the operator stopped; its CLI has not exited yet."""
    ticket = TicketService(db_session).create_ticket(
        workspace_slug="loregarden", title="triage turn", work_item_type=WorkItemType.MILESTONE
    )
    run = AgentRun(
        run_code="run_triage_turn",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id=TRIAGE_AGENT_ID,
        stage_key="triage",
        status=RunStatus.RUNNING,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    with patch("loregarden.services.runs.run_cancellation.stop_detached_process"):
        cancel_triage_turn(db_session, ticket.id)
    db_session.refresh(run)
    assert run.status is RunStatus.FAILED
    return _TriageTurn(db_session, ticket, run)


def test_a_stopped_triage_turn_keeps_its_stop_when_the_cli_exits(
    stopped_triage_turn: _TriageTurn,
) -> None:
    turn = stopped_triage_turn
    stopped = _row(turn.run)

    TriageTurnExecutor(turn.session)._finish(
        turn.run, turn.ticket, status=RunStatus.SUCCEEDED, reply="late answer", stderr=""
    )

    assert _row(_reload(turn.session, turn.run.id)) == stopped
    replies = turn.session.exec(
        select(TriageMessage.content).where(TriageMessage.run_id == turn.run.id)
    ).all()
    assert replies == [CANCELLED_TURN_MESSAGE]
    assert stopped_triage_turns_rewritten(turn.session) == []


def test_the_invariant_restores_a_stop_a_late_settle_rewrote(
    stopped_triage_turn: _TriageTurn,
) -> None:
    """The row the old writer left: the stop's verdict, the late settle's stderr and time."""
    turn = stopped_triage_turn
    stopped = _row(turn.run)
    turn.run.stderr = ""
    turn.run.finished_at = stopped[2] + timedelta(minutes=9)
    turn.session.add(turn.run)
    turn.session.commit()

    found = stopped_triage_turns_rewritten(turn.session)
    assert [violation.subject_id for violation in found] == [turn.run.id]

    assert restore_stopped_triage_turns(turn.session, found) == 1
    run = _reload(turn.session, turn.run.id)
    assert run.status is RunStatus.FAILED
    assert run.stderr == CANCELLED_TURN_MESSAGE
    assert stopped[2] <= run.finished_at < stopped[2] + timedelta(seconds=5)
    assert stopped_triage_turns_rewritten(turn.session) == []


def test_a_triage_turn_reaped_without_a_reply_keeps_the_reap_and_posts_its_reply(
    db_session: Session, ended_chat_run: AgentRun
) -> None:
    """The lease sweep fails a run through complete_run and writes no chat reply."""
    ticket = TicketService(db_session).create_ticket(
        workspace_slug="loregarden", title="reaped turn", work_item_type=WorkItemType.MILESTONE
    )
    ended_chat_run.ticket_id = ticket.id
    db_session.add(ended_chat_run)
    db_session.commit()
    reaped = _row(ended_chat_run)

    TriageTurnExecutor(db_session)._finish(
        ended_chat_run, ticket, status=RunStatus.SUCCEEDED, reply="late answer", stderr=""
    )

    assert _row(_reload(db_session, ended_chat_run.id)) == reaped
    replies = db_session.exec(
        select(TriageMessage.content).where(TriageMessage.run_id == ended_chat_run.id)
    ).all()
    assert replies == ["late answer"]


# ---- branch triage ----------------------------------------------------------


class _BranchTurn(NamedTuple):
    session: Session
    run: AgentRun
    assistant: BranchTriageMessage


@pytest.fixture
def stopped_branch_turn(db_session: Session) -> _BranchTurn:
    """A live branch-triage turn the operator stopped; its CLI has not exited yet."""
    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    run = AgentRun(
        run_code="run_branch_turn",
        workspace_id=workspace.id,
        agent_id=TRIAGE_AGENT_ID,
        stage_key=BRANCH_TRIAGE_STAGE_KEY,
        status=RunStatus.RUNNING,
    )
    assistant = BranchTriageMessage(
        workspace_id=workspace.id,
        branch="feature/x",
        role="assistant",
        content="",
        status="pending",
        run_id=run.id,
    )
    db_session.add(run)
    db_session.add(assistant)
    db_session.commit()
    with patch("loregarden.services.runs.run_cancellation.stop_detached_process"):
        cancel_branch_triage_turn(db_session, workspace, "feature/x")
    db_session.refresh(run)
    db_session.refresh(assistant)
    assert run.status is RunStatus.FAILED
    assert assistant.content == BRANCH_STOP_MESSAGE
    return _BranchTurn(db_session, run, assistant)


def test_a_stopped_branch_turn_keeps_its_stop_when_the_cli_exits(
    stopped_branch_turn: _BranchTurn,
) -> None:
    turn = stopped_branch_turn
    stopped = _row(turn.run)

    _settle(turn.session, turn.assistant.id, content="late answer", status="complete")

    assert _row(_reload(turn.session, turn.run.id)) == stopped
    assistant = turn.session.get(BranchTriageMessage, turn.assistant.id)
    assert (assistant.status, assistant.content) == ("failed", BRANCH_STOP_MESSAGE)


# ---- agent_turn_runner, and the Home settle after it ------------------------


@pytest.fixture
def ended_chat_run(db_session: Session) -> AgentRun:
    """A chat run a stop already ended, with the stop's stderr and time."""
    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    run = AgentRun(
        run_code="run_home_turn",
        workspace_id=workspace.id,
        agent_id=TRIAGE_AGENT_ID,
        stage_key="home_chat",
        status=RunStatus.CANCELLED,
        stderr="Stopped by operator",
        finished_at=_STOPPED_AT,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    return run


def test_agent_turn_runner_leaves_an_ended_run_as_it_was(
    db_session: Session, ended_chat_run: AgentRun
) -> None:
    stopped = _row(ended_chat_run)

    agent_turn_runner._finish_run(
        db_session, ended_chat_run.id, status=RunStatus.SUCCEEDED, stderr="late"
    )

    assert _row(_reload(db_session, ended_chat_run.id)) == stopped


def test_the_home_settle_after_agent_turn_runner_keeps_the_first_ending(
    db_session: Session, ended_chat_run: AgentRun
) -> None:
    chat = BaxterChatSession(workspace_id=ended_chat_run.workspace_id)
    db_session.add(chat)
    db_session.commit()
    assistant = BaxterChatMessage(
        session_id=chat.id, role="assistant", status="pending", run_id=ended_chat_run.id
    )
    db_session.add(assistant)
    db_session.commit()
    stopped = _row(ended_chat_run)

    baxter_chat_run_service._settle(
        db_session, assistant.id, content="the reply", status="complete"
    )

    assert _row(_reload(db_session, ended_chat_run.id)) == stopped
    settled = db_session.get(BaxterChatMessage, assistant.id)
    assert (settled.status, settled.content) == ("complete", "the reply")


def test_a_branch_turn_whose_run_was_reaped_keeps_the_reap_and_still_replies(
    db_session: Session, ended_chat_run: AgentRun
) -> None:
    assistant = BranchTriageMessage(
        workspace_id=ended_chat_run.workspace_id,
        branch="feature/y",
        role="assistant",
        content="",
        status="pending",
        run_id=ended_chat_run.id,
    )
    db_session.add(assistant)
    db_session.commit()
    stopped = _row(ended_chat_run)

    _settle(db_session, assistant.id, content="the reply", status="complete")

    assert _row(_reload(db_session, ended_chat_run.id)) == stopped
    settled = db_session.get(BranchTriageMessage, assistant.id)
    assert (settled.status, settled.content) == ("complete", "the reply")
