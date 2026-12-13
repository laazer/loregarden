"""The boot reapers that settle interrupted chat turns run one after another.

`fail_interrupted_triage_turns` fails every unfinished `triage` run, and a Home
chat turn's run is one. The Home chat reaper then settles that turn's pending
reply and the same run. It used to fail the run a second time, which raised
`IllegalRunTransition` and failed the boot: four restarts in a row on
2026-12-12, nothing serving, and the initiative thread being driven lost a turn.
"""

from __future__ import annotations

from datetime import timedelta

from loregarden.models.domain import (
    AgentRun,
    BaxterChatMessage,
    BaxterChatSession,
    RunStatus,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.baxter_chat_run_service import fail_interrupted_baxter_chat_turns
from loregarden.services.chat_reply_invariant import (
    CHAT_REPLIES_SETTLE_WITH_THEIR_RUN,
    ORPHANED_REPLY_MESSAGE,
    REPLY_SETTLE_GRACE,
)
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.runs import run_state
from loregarden.services.triage_run_service import fail_interrupted_triage_turns
from sqlmodel import Session


def _home_turn_in_flight(session: Session) -> tuple[BaxterChatMessage, AgentRun]:
    workspace = Workspace(slug="proj", name="proj", repo_path="/nonexistent/proj")
    session.add(workspace)
    session.commit()
    chat = BaxterChatSession(workspace_id=workspace.id, title="Drive it")
    run = AgentRun(
        run_code="r1",
        ticket_id=None,
        workspace_id=workspace.id,
        agent_id="triage",
        stage_key="home-chat",
        status=RunStatus.RUNNING,
    )
    session.add(chat)
    session.add(run)
    session.commit()
    reply = BaxterChatMessage(session_id=chat.id, role="assistant", status="pending", run_id=run.id)
    session.add(reply)
    session.commit()
    return reply, run


def test_the_home_chat_reaper_after_the_triage_reaper_settles_the_turn(isolated_db):
    with Session(isolated_db) as session:
        reply, run = _home_turn_in_flight(session)

        fail_interrupted_triage_turns(session)
        settled = fail_interrupted_baxter_chat_turns(session)

        assert [m.id for m in settled] == [reply.id]
        session.refresh(reply)
        session.refresh(run)
        assert reply.status == "failed"
        assert run.status is RunStatus.FAILED


def test_failing_a_run_that_already_ended_keeps_its_verdict(isolated_db):
    with Session(isolated_db) as session:
        _reply, run = _home_turn_in_flight(session)
        run_state.transition(run, RunStatus.SUCCEEDED, caller="test")
        session.add(run)
        session.commit()

        assert run_state.fail_run_in_place(session, run, "interrupted", caller="test") is False
        assert run.status is RunStatus.SUCCEEDED


def _ended(session: Session, run: AgentRun, ago: timedelta) -> None:
    run_state.transition(run, RunStatus.FAILED, caller="test", failure_text="reaped")
    run.finished_at = utcnow() - ago
    session.add(run)
    session.commit()


def test_a_reply_left_pending_after_its_run_ended_is_settled(isolated_db):
    """Between boots nothing else settles it, and a pending reply holds the
    composer and Drive's wake as "a turn is running"."""
    with Session(isolated_db) as session:
        reply, run = _home_turn_in_flight(session)
        _ended(session, run, REPLY_SETTLE_GRACE + timedelta(minutes=1))

        violations = CHAT_REPLIES_SETTLE_WITH_THEIR_RUN.detect(session)

        assert [v.subject_id for v in violations] == [reply.id]
        assert CHAT_REPLIES_SETTLE_WITH_THEIR_RUN.repair(session, violations) == 1
        session.refresh(reply)
        assert (reply.status, reply.content) == ("failed", ORPHANED_REPLY_MESSAGE)
        assert CHAT_REPLIES_SETTLE_WITH_THEIR_RUN.detect(session) == []


def test_a_reply_its_turn_is_about_to_settle_is_left_alone(isolated_db):
    with Session(isolated_db) as session:
        _reply, run = _home_turn_in_flight(session)
        _ended(session, run, timedelta(seconds=5))

        assert CHAT_REPLIES_SETTLE_WITH_THEIR_RUN.detect(session) == []


def test_the_invariant_is_registered():
    assert CHAT_REPLIES_SETTLE_WITH_THEIR_RUN in INVARIANTS
