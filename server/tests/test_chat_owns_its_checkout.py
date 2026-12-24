"""A ticket chat is not shut out of its own worktree by a stage it checked out.

The case is blob-sprite-studio-227 on 2026-12-04. Baxter checked the implement
stage out to itself with `begin_external_stage`, wrote ~1,200 lines, and on its
next turn was made read-only by that same checkout: the chat-mode gate counted
every in-flight stage run as a writer to collide with. Read-only, it could not
commit, finish or release the run it held, and it told the operator its own
checkout was another agent it could not reach. Stopping the run from the UI
cancelled the orchestration with the work uncommitted.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from unittest import mock

import pytest
from loregarden.agents.chat_role_prompt import (
    DO_WHAT_WAS_ASKED,
    OWN_YOUR_CHECKOUT,
    chat_posture_blocks,
)
from loregarden.agents.mcp_context import (
    loregarden_mcp_cli_config_json,
    loregarden_mcp_server_entry,
)
from loregarden.mcp import protocol
from loregarden.mcp.caller import (
    CHAT_RUN_ENV,
    CHAT_RUN_HEADER,
    RUN_ID_HEADER,
    chat_run_id_from_env,
    current_chat_run_id,
)
from loregarden.models.domain import (
    AgentRun,
    ChatSurface,
    ExternalHarness,
    RunStatus,
    Ticket,
)
from loregarden.models.domain.schemas import ExternalStageRunView, ExternalStageView
from loregarden.services.chat_mode import ChatAdvisoryCause
from loregarden.services.external_harness import _stamp_chat_checkout
from loregarden.services.runs.run_concurrency import TRIAGE_STAGE_KEY
from loregarden.services.triage_service import _checkout_note, resolve_ticket_chat_mode
from sqlmodel import Session, SQLModel, create_engine
from sqlmodel.pool import StaticPool
from tests.factories import make_agent_run, make_ticket, make_workspace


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
    return make_ticket(session, workspace_id=workspace.id, external_id="blob-sprite-studio-227")


def _chat_turn(session: Session, ticket: Ticket, code: str = "run_chat01") -> AgentRun:
    return make_agent_run(
        session,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_code=code,
        agent_id="triage",
        stage_key=TRIAGE_STAGE_KEY,
        status=RunStatus.RUNNING,
    )


def _implement(session: Session, ticket: Ticket, code: str = "run_a09e9f", **fields) -> AgentRun:
    return make_agent_run(
        session,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_code=code,
        agent_id="implementation_backend",
        stage_key="implement",
        status=RunStatus.RUNNING,
        external_harness=ExternalHarness.CLAUDE_CODE,
        **fields,
    )


def _view(*runs: AgentRun) -> ExternalStageView:
    return ExternalStageView(
        stage_key="implement",
        runs=[ExternalStageRunView(agent_run_id=run.id, run_code=run.run_code) for run in runs],
    )


# --- the checkout records which chat took it ---------------------------------


def test_a_chat_checkout_is_stamped_with_the_turn_that_took_it(session, ticket):
    turn = _chat_turn(session, ticket)
    stage = _implement(session, ticket)

    _stamp_chat_checkout(session, ticket, _view(stage), turn.id)

    session.refresh(stage)
    assert stage.checked_out_by_run_id == turn.id


def test_a_checkout_outside_any_chat_is_nobodys(session, ticket):
    stage = _implement(session, ticket)

    _stamp_chat_checkout(session, ticket, _view(stage), "")

    session.refresh(stage)
    assert stage.checked_out_by_run_id == ""


def test_a_chat_on_another_ticket_cannot_claim_this_checkout(session, ticket):
    other = make_ticket(session, workspace_id=ticket.workspace_id, external_id="blob-other-1")
    foreign_turn = _chat_turn(session, other, code="run_chat99")
    stage = _implement(session, ticket)

    _stamp_chat_checkout(session, ticket, _view(stage), foreign_turn.id)

    session.refresh(stage)
    assert stage.checked_out_by_run_id == ""


def test_a_stage_run_id_is_not_a_chat_turn(session, ticket):
    impostor = _implement(session, ticket, code="run_stage1")
    stage = _implement(session, ticket, code="run_stage2")

    _stamp_chat_checkout(session, ticket, _view(stage), impostor.id)

    session.refresh(stage)
    assert stage.checked_out_by_run_id == ""


# --- the gate lets the chat act beside its own checkout -----------------------


def test_the_chat_can_act_beside_the_stage_it_checked_out(session, ticket):
    turn = _chat_turn(session, ticket)
    _implement(session, ticket, checked_out_by_run_id=turn.id)

    mode = resolve_ticket_chat_mode(session, ticket, "claude")

    assert mode.can_act


def test_a_checkout_held_outside_the_chat_still_makes_it_read_only_and_says_whose(session, ticket):
    _implement(session, ticket)

    mode = resolve_ticket_chat_mode(session, ticket, "claude")

    assert not mode.can_act
    assert mode.cause is ChatAdvisoryCause.STAGE_RUN_IN_FLIGHT
    assert "run_a09e9f" in mode.reason
    assert "external" in mode.reason
    assert "loregarden_finish_external_stage" in mode.reason


def test_a_chat_held_member_does_not_hide_a_real_agent_beside_it(session, ticket):
    turn = _chat_turn(session, ticket)
    _implement(session, ticket, code="run_mine01", checked_out_by_run_id=turn.id)
    make_agent_run(
        session,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_code="run_theirs",
        agent_id="static_qa",
        stage_key="review",
        status=RunStatus.RUNNING,
    )

    mode = resolve_ticket_chat_mode(session, ticket, "claude")

    assert not mode.can_act
    assert "run_theirs" in mode.reason


def test_the_run_list_marks_which_checkouts_the_chat_holds(session, ticket):
    turn = _chat_turn(session, ticket)
    mine = _implement(session, ticket, code="run_mine01", checked_out_by_run_id=turn.id)
    theirs = _implement(session, ticket, code="run_theirs")
    finished = _implement(session, ticket, code="run_done01", checked_out_by_run_id=turn.id)
    finished.status = RunStatus.SUCCEEDED

    assert "this ticket's chat" in _checkout_note(mine)
    assert "outside this chat" in _checkout_note(theirs)
    assert _checkout_note(finished) == ""


def test_every_executing_turn_is_told_to_act_and_to_finish_its_checkout():
    blocks = chat_posture_blocks(surface=ChatSurface.TICKET_TRIAGE, interactive=True)

    assert DO_WHAT_WAS_ASKED in blocks
    assert OWN_YOUR_CHECKOUT in blocks


# --- the transport carries the chat turn's identity ---------------------------


@mock.patch.dict("os.environ", {"LOREGARDEN_MCP_TRANSPORT": "http"})
def test_a_chat_turns_http_config_names_the_turn_and_not_a_supervised_run():
    entry = loregarden_mcp_server_entry(orchestrated=False, chat_run_id="turn-1")

    assert entry["headers"] == {CHAT_RUN_HEADER: "turn-1"}


@mock.patch.dict("os.environ", {"LOREGARDEN_MCP_TRANSPORT": "http"})
def test_a_stage_run_never_sends_a_chat_turn_id():
    entry = loregarden_mcp_server_entry(orchestrated=True, run_id="stage-1", chat_run_id="turn-1")

    assert CHAT_RUN_HEADER not in entry["headers"]
    assert entry["headers"][RUN_ID_HEADER] == "stage-1"


@mock.patch.dict("os.environ", {"LOREGARDEN_MCP_TRANSPORT": "stdio"})
def test_a_chat_turns_stdio_config_carries_the_turn_in_its_env():
    config = json.loads(loregarden_mcp_cli_config_json(orchestrated=False, chat_run_id="turn-1"))

    assert config["mcpServers"]["loregarden"]["env"][CHAT_RUN_ENV] == "turn-1"


def test_the_chat_turn_id_is_ignored_beside_the_orchestrated_flag():
    assert chat_run_id_from_env({CHAT_RUN_ENV: "turn-1"}) == "turn-1"
    assert chat_run_id_from_env({CHAT_RUN_ENV: "turn-1", "LOREGARDEN_MCP_ORCHESTRATED": "1"}) == ""


def test_a_tool_sees_the_chat_turn_only_for_the_call_it_belongs_to():
    seen: list[str] = []

    def fake_request(session, req, *, orchestrated, run_id):
        seen.append(current_chat_run_id())
        return {"ok": True}

    with mock.patch.object(protocol, "handle_request", side_effect=fake_request):
        protocol.handle_message(None, {"method": "ping"}, chat_run_id="turn-1")
        protocol.handle_message(None, {"method": "ping"}, orchestrated=True, chat_run_id="turn-1")

    assert seen == ["turn-1", ""]
    assert current_chat_run_id() == ""
