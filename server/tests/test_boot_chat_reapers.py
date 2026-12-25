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
from loregarden.services.chat_turn_survival import PID_RECORD_WINDOW_SECONDS
from loregarden.services.runs import run_state
from loregarden.services.triage_run_service import fail_interrupted_triage_turns
from sqlmodel import Session


def _home_turn_in_flight(
    session: Session, *, age_seconds: int = PID_RECORD_WINDOW_SECONDS + 60
) -> tuple[BaxterChatMessage, AgentRun]:
    """A Home turn whose run is `age_seconds` old.

    A boot reaper never meets a run that started a moment ago: the server it
    belonged to is already gone, so the default is past
    `PID_RECORD_WINDOW_SECONDS`, where an absent pid is evidence of death. Pass a
    younger age to build the turn whose CLI has not recorded its pid yet.
    """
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
        started_at=utcnow().replace(tzinfo=None) - timedelta(seconds=age_seconds),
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


def test_a_turn_whose_pid_has_not_landed_yet_is_spared_by_both_reapers(isolated_db):
    """The window the reapers spare: RUNNING, no pid, started seconds ago.

    Neither reaper may settle it — its CLI is being spawned, and settling it is
    what made `register_chat_wait` refuse `no_in_flight_turn` for the rest of a
    live turn (lg-carry-product-3523).
    """
    with Session(isolated_db) as session:
        reply, run = _home_turn_in_flight(session, age_seconds=1)

        assert fail_interrupted_triage_turns(session) == []
        assert fail_interrupted_baxter_chat_turns(session) == []

        session.refresh(reply)
        session.refresh(run)
        assert reply.status == "pending"
        assert run.status is RunStatus.RUNNING


def test_failing_a_run_that_already_ended_keeps_its_verdict(isolated_db):
    with Session(isolated_db) as session:
        _reply, run = _home_turn_in_flight(session)
        run_state.transition(run, RunStatus.SUCCEEDED, caller="test")
        session.add(run)
        session.commit()

        assert run_state.fail_run_in_place(session, run, "interrupted", caller="test") is False
        assert run.status is RunStatus.SUCCEEDED
