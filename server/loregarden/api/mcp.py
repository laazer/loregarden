"""MCP HTTP endpoint — mounted on the main Loregarden FastAPI app."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from loregarden.core.json_payload import as_object
from loregarden.db.session import get_session
from loregarden.mcp.caller import (
    CHAT_RUN_HEADER,
    MCP_SESSION_HEADER,
    ORCHESTRATED_HEADER,
    RUN_ID_HEADER,
    SESSION_HEADER,
    STDIO_CLIENT,
    claude_session_ref,
)
from loregarden.mcp.protocol import SERVER_INFO, handle_message
from sqlmodel import Session

router = APIRouter(tags=["mcp"])


@router.get("")
def mcp_info() -> dict[str, Any]:
    return {
        "service": "loregarden-mcp",
        "transport": "streamable-http",
        "serverInfo": SERVER_INFO,
        "usage": "POST JSON-RPC messages to this URL (initialize, tools/list, tools/call).",
    }


def _client_label(request: Request) -> str:
    """The client a call came from, for `mcp_tool_calls.caller`."""
    agent = request.headers.get("user-agent", "").strip()
    if agent == STDIO_CLIENT:
        return STDIO_CLIENT
    return f"http:{agent}" if agent else "http"


def _client_ref(request: Request) -> str:
    """The id that traces a call back to its session, for `mcp_tool_calls.caller_ref`."""
    if ref := claude_session_ref(request.headers.get(SESSION_HEADER, "")):
        return ref
    mcp_session = request.headers.get(MCP_SESSION_HEADER, "").strip()
    return f"mcp-session:{mcp_session}" if mcp_session else ""


def _is_initialize(body: Any) -> bool:
    message = as_object(body)
    return message is not None and message.get("method") == "initialize"


@router.post("")
async def mcp_post(
    request: Request,
    session: Session = Depends(get_session),
) -> JSONResponse:
    body = await request.json()
    # Set only by Loregarden's own CLI invocation builders for a run they supervise
    # (see agents/mcp_context.py) — a plain curl or an external_mcp-driven orchestrator
    # never sends it, so this covers the CLI-subprocess path only. See the
    # `orchestrated` docstring on mcp.tools.execute_tool for the known gap.
    orchestrated = request.headers.get(ORCHESTRATED_HEADER, "") == "1"
    # Which run, when it is one. A claim the memory tools verify before recording.
    run_id = request.headers.get(RUN_ID_HEADER, "") if orchestrated else ""
    # Which chat turn, when it is one (never beside the orchestrated flag).
    chat_run_id = "" if orchestrated else request.headers.get(CHAT_RUN_HEADER, "")
    # Off the event loop. `handle_message` is synchronous and a tool can run for
    # as long as it likes — `loregarden_start_orchestration` on the builtin
    # driver executes the whole orchestration before returning. Called inline
    # from this coroutine, that parked every other request on the server —
    # /health, the UI, the queue board, every agent's own MCP call — for the
    # life of the run. Measured: three 20-second timeouts on /health, 45
    # minutes into a run that was otherwise healthy (lg-milestone-that-776).
    result = await run_in_threadpool(
        handle_message,
        session,
        body,
        orchestrated=orchestrated,
        run_id=run_id,
        chat_run_id=chat_run_id,
        client=_client_label(request),
        client_ref=_client_ref(request),
    )
    response = JSONResponse(content=result)
    if _is_initialize(body) and not request.headers.get(SESSION_HEADER, "").strip():
        # A client that names no session gets one, and sends it back on every
        # call after, so its calls still trace to one connection.
        response.headers[MCP_SESSION_HEADER] = str(uuid4())
    return response
