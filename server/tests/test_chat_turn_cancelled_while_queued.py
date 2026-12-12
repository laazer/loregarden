"""A chat turn cancelled while queued is not started (lg-workflow-integrity-3265).

The chat turns (ticket triage, branch triage, Home chat) exist as ``queued`` rows
before their background starter runs, so a cancel can reach one first. The
starter claims ``queued -> running`` by compare-and-swap and, finding the run
already ended, leaves it ended, starts nothing, and settles the turn's reply.
The cancel itself settles the row in place: `complete_run` would route the
ticket's workflow off a chat turn.
"""

from __future__ import annotations

import logging
from datetime import timedelta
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
    RunUsageStatus,
    Ticket,
    TriageMessage,
    WorkItemType,
    Workspace,
)
from loregarden.services import baxter_chat_run_service, branch_triage_run_service
from loregarden.services.chat_cancel_invariant import chat_turns_started_after_their_cancel
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.runs.run_cancellation import QUEUED_CHAT_TURN_CANCELLED, request_cancel
from loregarden.services.tickets.ticket_service import TicketService
from loregarden.services.triage_run_service import (
    CANCELLED_TURN_MESSAGE,
    TriageTurnExecutor,
    execute_triage_turn_background,
)
from loregarden.services.triage_service import TRIAGE_AGENT_ID
from sqlmodel import Session, select


def _errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records if record.levelno >= logging.ERROR]


def _queued_run(session: Session, *, workspace_id: str, stage_key: str, ticket_id=None) -> AgentRun:
    run = AgentRun(
        run_code=f"run_{stage_key}_queued",
        ticket_id=ticket_id,
        workspace_id=workspace_id,
        agent_id=TRIAGE_AGENT_ID,
        stage_key=stage_key,
        status=RunStatus.QUEUED,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def _workspace(session: Session) -> Workspace:
    return session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()


def _cancel(session: Session, run: AgentRun) -> None:
    request_cancel(session, run)
    session.refresh(run)
    assert run.status is RunStatus.CANCELLED


# ---- ticket triage ----------------------------------------------------------


class _TriageTurn(NamedTuple):
    session: Session
    ticket: Ticket
    run: AgentRun


@pytest.fixture
def cancelled_queued_triage_turn(db_session: Session) -> _TriageTurn:
    """A triage turn cancelled before its background task started it."""
    ticket = TicketService(db_session).create_ticket(
        workspace_slug="loregarden", title="triage turn", work_item_type=WorkItemType.MILESTONE
    )
    run = _queued_run(
        db_session, workspace_id=ticket.workspace_id, stage_key="triage", ticket_id=ticket.id
    )
    _cancel(db_session, run)
    return _TriageTurn(db_session, ticket, run)


def test_cancelling_a_queued_chat_turn_settles_it_without_complete_run(
    db_session: Session,
) -> None:
    run = _queued_run(db_session, workspace_id=_workspace(db_session).id, stage_key="triage")

    with patch.object(OrchestrationService, "complete_run") as complete_run:
        request_cancel(db_session, run)

    complete_run.assert_not_called()
    db_session.expire_all()
    run = db_session.get(AgentRun, run.id)
    assert run.status is RunStatus.CANCELLED
    assert run.stderr == QUEUED_CHAT_TURN_CANCELLED
    assert run.finished_at is not None
    assert run.usage_status is RunUsageStatus.NOT_RUN


def test_a_triage_turn_cancelled_while_queued_is_not_started(
    cancelled_queued_triage_turn: _TriageTurn, caplog: pytest.LogCaptureFixture
) -> None:
    turn = cancelled_queued_triage_turn
    started: list[str] = []

    with patch.object(
        TriageTurnExecutor, "execute", lambda self, run, ticket: started.append(run.id)
    ):
        execute_triage_turn_background(turn.run.id)

    turn.session.expire_all()
    assert turn.session.get(AgentRun, turn.run.id).status is RunStatus.CANCELLED
    assert started == []
    assert _errors(caplog) == []
    replies = turn.session.exec(
        select(TriageMessage.content).where(TriageMessage.run_id == turn.run.id)
    ).all()
    assert replies == [CANCELLED_TURN_MESSAGE]


# ---- branch triage ----------------------------------------------------------


@pytest.fixture
def cancelled_queued_branch_turn(db_session: Session) -> BranchTriageMessage:
    workspace = _workspace(db_session)
    run = _queued_run(db_session, workspace_id=workspace.id, stage_key=BRANCH_TRIAGE_STAGE_KEY)
    assistant = BranchTriageMessage(
        workspace_id=workspace.id,
        branch="feature/x",
        role="assistant",
        content="",
        status="pending",
        run_id=run.id,
    )
    db_session.add(assistant)
    db_session.commit()
    _cancel(db_session, run)
    return assistant


def test_a_branch_turn_cancelled_while_queued_is_not_started(
    db_session: Session,
    cancelled_queued_branch_turn: BranchTriageMessage,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assistant = cancelled_queued_branch_turn
    with patch.object(
        branch_triage_run_service,
        "invoke_branch_triage_model",
        side_effect=AssertionError("started"),
    ):
        branch_triage_run_service.execute_branch_triage_turn_background(assistant.id)

    db_session.expire_all()
    assert db_session.get(AgentRun, assistant.run_id).status is RunStatus.CANCELLED
    settled = db_session.get(BranchTriageMessage, assistant.id)
    assert (settled.status, settled.content) == (
        "failed",
        branch_triage_run_service.CANCELLED_TURN_MESSAGE,
    )
    assert _errors(caplog) == []


# ---- Home chat --------------------------------------------------------------


@pytest.fixture
def cancelled_queued_home_turn(db_session: Session) -> BaxterChatMessage:
    workspace = _workspace(db_session)
    chat = BaxterChatSession(workspace_id=workspace.id)
    db_session.add(chat)
    db_session.commit()
    run = _queued_run(db_session, workspace_id=workspace.id, stage_key="home_chat")
    assistant = BaxterChatMessage(
        session_id=chat.id, role="assistant", content="", status="pending", run_id=run.id
    )
    db_session.add(assistant)
    db_session.commit()
    _cancel(db_session, run)
    return assistant


def test_a_home_turn_cancelled_while_queued_is_not_started(
    db_session: Session,
    cancelled_queued_home_turn: BaxterChatMessage,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assistant = cancelled_queued_home_turn
    with patch.object(
        baxter_chat_run_service,
        "invoke_baxter_chat_model",
        side_effect=AssertionError("started"),
    ):
        baxter_chat_run_service.execute_baxter_chat_turn_background(assistant.id)

    db_session.expire_all()
    assert db_session.get(AgentRun, assistant.run_id).status is RunStatus.CANCELLED
    settled = db_session.get(BaxterChatMessage, assistant.id)
    assert (settled.status, settled.content) == (
        "failed",
        baxter_chat_run_service.CANCELLED_TURN_MESSAGE,
    )
    assert _errors(caplog) == []


# ---- the invariant ----------------------------------------------------------


def test_the_invariant_finds_a_turn_revived_after_its_cancel(
    cancelled_queued_triage_turn: _TriageTurn,
) -> None:
    turn = cancelled_queued_triage_turn
    assert chat_turns_started_after_their_cancel(turn.session) == []

    # What the old starter left: started after the cancel, then settled over it.
    turn.run.started_at = turn.run.cancel_requested_at + timedelta(seconds=1)
    turn.run.status = RunStatus.SUCCEEDED
    turn.session.add(turn.run)
    turn.session.commit()

    found = chat_turns_started_after_their_cancel(turn.session)
    assert [violation.subject_id for violation in found] == [turn.run.id]
