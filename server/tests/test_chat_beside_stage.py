"""The operator's ticket-chat words reach the stage running beside them.

The case is blob-sprite-studio-190: the operator chose short sleeves in the chat a
minute after a generate run started, the read-only chat could not record it, and
the run and the one after it never saw it.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from unittest import mock

import pytest
from loregarden.agents.chat_role_prompt import CLAIMS_NEED_A_CHECK, chat_posture_blocks
from loregarden.agents.stage_context import turn_context_lines
from loregarden.models.domain import (
    AgentRun,
    ChatSurface,
    RunMessage,
    RunStatus,
    Ticket,
    TriageMessage,
)
from loregarden.services.chat_beside_stage import (
    chat_during_previous_run_lines,
    deliver_to_running_stage,
)
from loregarden.services.chat_mode import stage_run_in_flight
from loregarden.services.runs.run_concurrency import TRIAGE_STAGE_KEY
from loregarden.services.triage_run_service import _intent_beside_stage
from sqlmodel import Session, SQLModel, create_engine, select
from sqlmodel.pool import StaticPool
from tests.factories import make_agent_run, make_ticket, make_workspace

T0 = datetime(2026, 12, 2, 15, 56)
SLEEVES = "What should the sleeves be?\nAnswer: c (short-sleeve button-down)"


@pytest.fixture(name="session")
def session_fixture() -> Iterator[Session]:
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


@pytest.fixture(name="ticket")
def ticket_fixture(session: Session) -> Ticket:
    workspace = make_workspace(session, slug="blobert")
    return make_ticket(session, workspace_id=workspace.id, external_id="blob-sprite-studio-190")


def _run(session: Session, ticket: Ticket, code: str, **fields) -> AgentRun:
    return make_agent_run(
        session,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_code=code,
        agent_id="sprite-artist",
        stage_key="generate",
        **fields,
    )


def _say(session: Session, ticket: Ticket, at: datetime, text: str, role: str = "user") -> None:
    session.add(TriageMessage(ticket_id=ticket.id, role=role, content=text, created_at=at))
    session.commit()


def _on_adapter(adapter: str) -> str:
    return json.dumps({"adapter": adapter})


def test_next_run_gets_what_the_operator_said_while_the_last_one_ran(session, ticket):
    _run(
        session,
        ticket,
        "run_1e33a2",
        status=RunStatus.SUCCEEDED,
        created_at=T0,
        started_at=T0,
        finished_at=T0 + timedelta(minutes=14),
    )
    _say(session, ticket, T0 - timedelta(minutes=5), "before it started")
    _say(session, ticket, T0 + timedelta(minutes=1), SLEEVES)
    _say(session, ticket, T0 + timedelta(minutes=2), "Locked: short sleeves", role="assistant")
    _say(session, ticket, T0 + timedelta(minutes=50), "after it finished")
    following = _run(session, ticket, "run_next", created_at=T0 + timedelta(hours=1))

    text = "\n".join(turn_context_lines(session, ticket, following, None))

    assert SLEEVES in text
    assert "run_1e33a2" in text
    assert "before it started" not in text
    assert "after it finished" not in text
    assert "Locked: short sleeves" not in text


def test_a_run_still_going_counts_up_to_now(session, ticket):
    _run(session, ticket, "run_live", status=RunStatus.RUNNING, created_at=T0, started_at=T0)
    _say(session, ticket, T0 + timedelta(minutes=1), SLEEVES)
    retry = _run(session, ticket, "run_retry", created_at=T0 + timedelta(minutes=3))

    assert SLEEVES in "\n".join(chat_during_previous_run_lines(session, retry))


def test_nothing_is_carried_without_a_previous_run_or_for_a_triage_turn(session, ticket):
    _say(session, ticket, T0 + timedelta(minutes=1), SLEEVES)
    first = _run(session, ticket, "run_first", created_at=T0 + timedelta(minutes=2))
    turn = make_agent_run(
        session,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_code="run_turn",
        agent_id="triage",
        stage_key=TRIAGE_STAGE_KEY,
        created_at=T0 + timedelta(minutes=3),
        started_at=T0 + timedelta(minutes=3),
    )

    assert chat_during_previous_run_lines(session, first) == []
    assert chat_during_previous_run_lines(session, turn) == []


def test_a_run_that_can_take_input_is_sent_the_message_now(session, ticket):
    running = _run(
        session,
        ticket,
        "run_live",
        status=RunStatus.RUNNING,
        started_at=T0,
        runtime_exit_action_snapshot_json=_on_adapter("claude"),
    )

    delivery = deliver_to_running_stage(session, ticket.id, SLEEVES)

    assert delivery is not None and delivery.steered
    queued = session.exec(select(RunMessage).where(RunMessage.run_id == running.id)).all()
    assert len(queued) == 1 and SLEEVES in queued[0].content


def test_a_run_that_cannot_take_input_says_why_and_queues_nothing(session, ticket):
    running = _run(
        session,
        ticket,
        "run_live",
        status=RunStatus.RUNNING,
        started_at=T0,
        runtime_exit_action_snapshot_json=_on_adapter("cursor"),
    )

    delivery = deliver_to_running_stage(session, ticket.id, SLEEVES)

    assert delivery is not None and not delivery.steered
    assert "cursor" in delivery.refusal
    assert session.exec(select(RunMessage).where(RunMessage.run_id == running.id)).all() == []


def test_no_running_stage_means_the_chat_handles_it(session, ticket):
    assert deliver_to_running_stage(session, ticket.id, SLEEVES) is None


def test_the_read_only_turn_is_told_where_the_message_went(session, ticket):
    running = _run(
        session,
        ticket,
        "run_live",
        status=RunStatus.RUNNING,
        started_at=T0,
        runtime_exit_action_snapshot_json=_on_adapter("cursor"),
    )
    beside = stage_run_in_flight(running.agent_id, running.stage_key)
    with mock.patch(
        "loregarden.services.triage_run_service.resolve_ticket_chat_mode", return_value=beside
    ):
        intent, reason = _intent_beside_stage(session, ticket, "claude", SLEEVES)
        _, reason_without_message = _intent_beside_stage(session, ticket, "claude", "")

    delivery = deliver_to_running_stage(session, ticket.id, SLEEVES)
    assert intent == "advisory"
    assert delivery is not None and reason == f"{beside.reason} {delivery.sentence()}"
    assert reason_without_message == beside.reason


@pytest.mark.parametrize("interactive", [True, False])
def test_both_postures_require_a_check_before_saying_it_is_fixed(interactive):
    blocks = chat_posture_blocks(surface=ChatSurface.TICKET_TRIAGE, interactive=interactive)
    assert CLAIMS_NEED_A_CHECK in blocks
