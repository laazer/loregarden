"""MCP JSON-RPC protocol handler."""

from __future__ import annotations

import json
import time
from typing import Any

from sqlmodel import Session

from loregarden.mcp.caller import chat_turn_caller, mcp_client
from loregarden.mcp.shaped_errors import shape
from loregarden.mcp.tools import TOOL_DEFINITIONS, execute_tool
from loregarden.services.tool_call_ledger import record_dispatch
from loregarden.services.tool_telemetry import (
    DECISION_EXECUTED,
    DECISION_FAILED,
    DECISION_SHAPED,
)

SERVER_INFO = {"name": "loregarden", "version": "0.1.0"}
PROTOCOL_VERSION = "2024-11-05"


def handle_request(
    session: Session, req: dict[str, Any], *, orchestrated: bool = False, run_id: str = ""
) -> dict[str, Any] | None:
    method = req.get("method")
    req_id = req.get("id")

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }

    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"tools": TOOL_DEFINITIONS},
        }

    if method == "tools/call":
        params = req.get("params") or {}
        name = params.get("name")
        arguments = params.get("arguments") or {}
        started = time.monotonic()
        try:
            result = execute_tool(
                session, name, arguments, orchestrated=orchestrated, run_id=run_id
            )
        except Exception as exc:  # noqa: BLE001 - JSON-RPC boundary: a tool failure becomes a shaped reply or an isError result
            # The failed tool may have left writes pending on this session; a
            # ledger commit must not carry them through. True on the shaped
            # path too: the reply reads as a success, the transaction did not.
            session.rollback()
            # Classification is by exception TYPE, in one place. A substring
            # match here would let a caller forge any reply by quoting it.
            shaped = shape(exc)
            record_dispatch(
                session,
                name=name,
                arguments=arguments,
                decision=DECISION_SHAPED if shaped["shaped"] else DECISION_FAILED,
                decision_ms=int((time.monotonic() - started) * 1000),
                transport_run_id=run_id,
            )
            if shaped["shaped"]:
                reply = {key: value for key, value in shaped.items() if key != "shaped"}
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": json.dumps(reply, indent=2)}]},
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": str(exc)}],
                    "isError": True,
                },
            }
        record_dispatch(
            session,
            name=name,
            arguments=arguments,
            decision=DECISION_EXECUTED,
            decision_ms=int((time.monotonic() - started) * 1000),
            transport_run_id=run_id,
        )
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {"content": [{"type": "text", "text": result}]},
        }

    if method == "notifications/initialized":
        return None

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def handle_message(
    session: Session,
    body: Any,
    *,
    orchestrated: bool = False,
    run_id: str = "",
    chat_run_id: str = "",
    client: str = "",
    client_ref: str = "",
) -> Any:
    """Accept a single JSON-RPC object or a batch array.

    ``chat_run_id`` names the chat turn making the call (`mcp.caller`); it is
    exposed to tools for the length of this call through `current_chat_run_id`.
    ``client`` names the transport's client and ``client_ref`` its session
    (`mcp_client`), both recorded with each call.
    """
    with chat_turn_caller("" if orchestrated else chat_run_id), mcp_client(client, client_ref):
        return _handle_message(session, body, orchestrated=orchestrated, run_id=run_id)


def _handle_message(session: Session, body: Any, *, orchestrated: bool, run_id: str) -> Any:
    if isinstance(body, list):
        responses = []
        for item in body:
            if not isinstance(item, dict):
                continue
            resp = handle_request(session, item, orchestrated=orchestrated, run_id=run_id)
            if resp is not None:
                responses.append(resp)
        return responses
    if isinstance(body, dict):
        resp = handle_request(session, body, orchestrated=orchestrated, run_id=run_id)
        return resp if resp is not None else {}
    raise ValueError("Invalid MCP message body")
