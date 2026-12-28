"""Every recorded MCP call says who made it, so an edit nobody ran can still be told apart.

769 ticket edits by 2026-12-17 were recorded with no run and nothing else:
a terminal session, a chat turn and a person's tool all read alike.
"""

from __future__ import annotations

import json
import os
from contextlib import nullcontext
from unittest.mock import patch

from fastapi.testclient import TestClient
from loregarden.cli import mcp_tools
from loregarden.db.migration_utils import drop_columns_if_present, table_columns
from loregarden.db.versions.tool_call_caller import m_tool_call_caller
from loregarden.mcp.caller import (
    CHAT_RUN_HEADER,
    CLAUDE_SESSION_ENV,
    MCP_SESSION_HEADER,
    SESSION_HEADER,
)
from loregarden.models.domain import McpToolCall, Ticket, WorkItemType
from loregarden.services.tickets.ticket_service import TicketService
from loregarden.services.tool_telemetry import DECISION_EXECUTED
from sqlalchemy import create_engine
from sqlmodel import Session, SQLModel, select
from tests.repo_paths import REPO_ROOT
from tests.test_tool_call_ledger import _running


def _ticket(session: Session) -> Ticket:
    return TicketService(session).create_ticket(
        workspace_slug="loregarden", title="caller", work_item_type=WorkItemType.MILESTONE
    )


def _call(client: TestClient, ticket: Ticket, headers: dict[str, str]) -> None:
    res = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "loregarden_get_ticket", "arguments": {"ticket_id": ticket.id}},
        },
        headers=headers,
    )
    assert res.status_code == 200


def _cli(session: Session, tool: str, arguments: dict) -> str:
    """`loregarden-cli.sh mcp call`, through `_run_tool`, on the test's database."""
    with (
        patch.object(mcp_tools.db_session, "init_db"),
        patch.object(mcp_tools, "refuse_primary_checkout_write"),
        patch.object(mcp_tools, "refuse_stale_write"),
        patch.object(mcp_tools, "Session", lambda _engine: nullcontext(session)),
    ):
        return mcp_tools._run_tool(
            tool, arguments, orchestrated=False, run_id="", allow_stale=False
        )


def _caller(session: Session) -> tuple[str, str]:
    [row] = session.exec(select(McpToolCall)).all()
    return row.caller, row.caller_ref


def test_a_call_from_an_unnamed_http_client_records_its_user_agent(
    client: TestClient, db_session: Session
):
    ticket = _ticket(db_session)
    _call(client, ticket, {"User-Agent": "claude-code/2.1"})
    assert _caller(db_session) == ("http:claude-code/2.1", "")


def test_a_claude_session_s_call_traces_back_to_its_transcript(
    client: TestClient, db_session: Session
):
    ticket = _ticket(db_session)
    _call(client, ticket, {"User-Agent": "claude-code/2.1", SESSION_HEADER: "2157d413-abc"})
    assert _caller(db_session) == ("http:claude-code/2.1", "claude:2157d413-abc")


def test_a_client_naming_no_session_is_issued_one_and_its_calls_carry_it(
    client: TestClient, db_session: Session
):
    init = client.post("/mcp", json={"jsonrpc": "2.0", "id": 0, "method": "initialize"})
    issued = init.headers[MCP_SESSION_HEADER]
    assert issued
    ticket = _ticket(db_session)
    _call(client, ticket, {"User-Agent": "other/1", MCP_SESSION_HEADER: issued})
    assert _caller(db_session) == ("http:other/1", f"mcp-session:{issued}")


def test_a_claude_session_is_not_issued_a_second_id(client: TestClient):
    init = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 0, "method": "initialize"},
        headers={SESSION_HEADER: "2157d413-abc"},
    )
    assert MCP_SESSION_HEADER not in init.headers


def test_a_chat_turn_s_call_records_the_turn(client: TestClient, db_session: Session):
    ticket = _ticket(db_session)
    _call(client, ticket, {CHAT_RUN_HEADER: "chat-run-9", "User-Agent": "claude-code/2.1"})
    assert _caller(db_session) == ("chat", "chat-run:chat-run-9")


def test_a_supervised_run_s_call_records_run(client: TestClient, db_session: Session):
    ticket = _ticket(db_session)
    run = _running(db_session, ticket)
    _call(client, ticket, {"X-Loregarden-Orchestrated": "1"})
    assert _caller(db_session) == ("run", f"run:{run.id}")


def test_the_stdio_proxy_is_recorded_as_stdio_not_as_its_http_library(
    client: TestClient, db_session: Session
):
    ticket = _ticket(db_session)
    _call(client, ticket, {"User-Agent": "stdio"})
    assert _caller(db_session)[0] == "stdio"


def test_a_cli_write_is_recorded_and_a_cli_read_is_not(db_session: Session, monkeypatch):
    monkeypatch.setenv(CLAUDE_SESSION_ENV, "2157d413-abc")
    ticket = _ticket(db_session)
    _cli(db_session, "loregarden_get_ticket", {"ticket_id": ticket.id})
    assert db_session.exec(select(McpToolCall)).all() == []
    _cli(
        db_session,
        "loregarden_update_ticket",
        {"ticket_id": ticket.id, "description": "edited from the CLI"},
    )
    [row] = db_session.exec(select(McpToolCall)).all()
    assert (row.caller, row.caller_ref, row.decision, row.ticket_id) == (
        "cli", "claude:2157d413-abc", DECISION_EXECUTED, ticket.id,
    )  # fmt: skip


def test_a_cli_write_outside_a_claude_session_traces_to_its_parent_process(
    db_session: Session, monkeypatch
):
    monkeypatch.delenv(CLAUDE_SESSION_ENV, raising=False)
    ticket = _ticket(db_session)
    _cli(db_session, "loregarden_update_ticket", {"ticket_id": ticket.id, "description": "edited"})
    assert _caller(db_session) == ("cli", f"pid:{os.getppid()}")


def test_both_mcp_configs_send_the_claude_session():
    for path in (REPO_ROOT / ".mcp.json", REPO_ROOT / "claude-plugin" / ".mcp.json"):
        server = json.loads(path.read_text(encoding="utf-8"))["mcpServers"]["loregarden"]
        assert server["headers"][SESSION_HEADER] == "${CLAUDE_CODE_SESSION_ID:-}", path


def test_the_migration_adds_the_column_and_reruns_as_a_no_op():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP INDEX IF EXISTS ix_mcp_tool_calls_caller_ref")
        drop_columns_if_present(conn, "mcp_tool_calls", ["caller", "caller_ref"])
        m_tool_call_caller(conn)
        m_tool_call_caller(conn)
        assert {"caller", "caller_ref"} <= set(table_columns(conn, "mcp_tool_calls"))
