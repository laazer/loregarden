"""Settling a Home Baxter chat turn: the assistant row, its run, and its thread."""

import logging
from datetime import timedelta

import pytest
from loregarden.models.domain import (
    AgentRun,
    BaxterChatMessage,
    BaxterChatSession,
    RunStatus,
    utcnow,
)
from loregarden.services.baxter_chat_run_service import _settle
from loregarden.testing.factories import make_agent_run, make_workspace
from sqlmodel import Session

_EARLIER = utcnow() - timedelta(days=1)


def _pending(session: Session, *, with_run: bool) -> BaxterChatMessage:
    workspace = make_workspace(session)
    thread = BaxterChatSession(workspace_id=workspace.id, updated_at=_EARLIER)
    session.add(thread)
    session.commit()
    run = (
        make_agent_run(session, workspace_id=workspace.id, status=RunStatus.RUNNING)
        if with_run
        else None
    )
    message = BaxterChatMessage(
        session_id=thread.id,
        role="assistant",
        status="pending",
        run_id=run.id if run else None,
    )
    session.add(message)
    session.commit()
    session.refresh(message)
    return message


def _fresh(session: Session, model, row_id: str):
    with Session(session.get_bind()) as other:
        row = other.get(model, row_id)
        other.expunge(row)
    return row


def test_an_unknown_assistant_row_settles_nothing_and_says_so(
    db_session: Session, caplog: pytest.LogCaptureFixture
):
    with caplog.at_level(logging.ERROR):
        assert _settle(db_session, "no-such-message", content="x", status="complete") is None
    assert [r.levelno for r in caplog.records if "no-such-message" in r.getMessage()] == [
        logging.ERROR
    ]


def test_a_completed_turn_saves_its_reply_and_succeeds_its_run(db_session: Session):
    message = _pending(db_session, with_run=True)

    settled = _settle(db_session, message.id, content="All done", status="complete")

    assert settled is not None and settled.id == message.id
    stored = _fresh(db_session, BaxterChatMessage, message.id)
    assert (stored.content, stored.status) == ("All done", "complete")
    run = _fresh(db_session, AgentRun, message.run_id)
    assert run.status is RunStatus.SUCCEEDED
    assert run.finished_at is not None
    assert not run.stderr
    thread = _fresh(db_session, BaxterChatSession, message.session_id)
    assert thread.updated_at.replace(tzinfo=None) > _EARLIER.replace(tzinfo=None)


def test_a_failed_turn_fails_its_run_with_the_reason_on_stderr(db_session: Session):
    message = _pending(db_session, with_run=True)
    reason = "x" * 5000

    _settle(db_session, message.id, content=reason, status="failed")

    stored = _fresh(db_session, BaxterChatMessage, message.id)
    assert stored.status == "failed"
    run = _fresh(db_session, AgentRun, message.run_id)
    assert run.status is RunStatus.FAILED
    assert run.stderr == reason[:4000]
    assert run.finished_at is not None


def test_a_turn_with_no_run_still_settles_its_row_and_thread(db_session: Session):
    message = _pending(db_session, with_run=False)

    settled = _settle(db_session, message.id, content="Answer", status="complete")

    assert settled is not None
    stored = _fresh(db_session, BaxterChatMessage, message.id)
    assert (stored.content, stored.status) == ("Answer", "complete")
    thread = _fresh(db_session, BaxterChatSession, message.session_id)
    assert thread.updated_at.replace(tzinfo=None) > _EARLIER.replace(tzinfo=None)
