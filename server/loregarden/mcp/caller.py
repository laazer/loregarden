"""How a supervised run identifies itself to the MCP server.

Two transports, one vocabulary: an HTTP client sends the headers, a stdio
server is launched with the environment variables. Both are written by the
invocation builders in `agents/mcp_context.py` (and the LM Studio loop, which
speaks HTTP itself) and read by `api/mcp.py` and `cli/mcp_server.py`.

The variables are also set on the agent process itself, so `loregarden mcp
call` run from the agent's own shell (`cli/mcp_tools.py`) carries the run's
identity without the agent having to pass it.

The run id only ever travels beside the orchestrated flag. It is a claim, not a
credential: the memory tools check it names a real `agent_runs` row before
recording it as a write's `origin_ref`.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar

ORCHESTRATED_HEADER = "X-Loregarden-Orchestrated"
RUN_ID_HEADER = "X-Loregarden-Run"
ORCHESTRATED_ENV = "LOREGARDEN_MCP_ORCHESTRATED"
RUN_ID_ENV = "LOREGARDEN_MCP_RUN_ID"
#: Comma-separated step keys an agent-group run covers, in order (unset when ungrouped).
#: The stop hook lets the turn end only once the last one is reported.
GROUP_STAGE_KEYS_ENV = "LOREGARDEN_GROUP_STAGE_KEYS"
#: A chat turn (Baxter on a ticket, Home, branch triage) is not orchestrated, so
#: it never sends ``RUN_ID_HEADER`` — that id means "the stage run deciding its
#: own findings" to the run-aware tools. It sends its own turn's run id here
#: instead, so a tool can tell which chat turn made the call: a stage the chat
#: checks out with ``begin_external_stage`` is then recorded as the chat's own
#: (`AgentRun.checked_out_by_run_id`), and the chat is not later shut out of its
#: own worktree by it. Like the run id, a claim and not a credential.
CHAT_RUN_HEADER = "X-Loregarden-Chat-Run"
CHAT_RUN_ENV = "LOREGARDEN_MCP_CHAT_RUN_ID"

#: The chat turn behind the MCP request being handled, set by the transport for
#: the length of one ``handle_message`` call ("" outside a chat turn's call).
_CHAT_RUN_ID: ContextVar[str] = ContextVar("loregarden_mcp_chat_run_id", default="")

#: The client behind an MCP call that names no run and no chat turn: the HTTP
#: User-Agent, `stdio`, or `cli`. Recorded as the tool call's `caller`, so a write
#: from a terminal session, the CLI or a person's tool can be told apart from one
#: nobody can name: 769 ticket edits by 2026-12-17 were recorded with no caller.
_CLIENT: ContextVar[tuple[str, str]] = ContextVar("loregarden_mcp_client", default=("", ""))

#: The User-Agent the stdio proxy sends, so its calls are not credited to httpx.
STDIO_CLIENT = "stdio"
CLI_CLIENT = "cli"

#: The caller's own session, so a recorded call traces back to it. The plugin's
#: `.mcp.json` fills it from `CLAUDE_CODE_SESSION_ID`, the session's transcript id.
SESSION_HEADER = "X-Loregarden-Session"
CLAUDE_SESSION_ENV = "CLAUDE_CODE_SESSION_ID"
#: Issued at `initialize` to an HTTP client that names no session, and sent back
#: by it on every call after (MCP streamable HTTP), so its calls still group.
MCP_SESSION_HEADER = "Mcp-Session-Id"


def claude_session_ref(session_id: str) -> str:
    """The trace-back ref for a Claude Code session, or "" for none."""
    return f"claude:{session_id.strip()}" if session_id.strip() else ""


def orchestrated_from_env(environ: Mapping[str, str]) -> bool:
    """Whether ``environ`` belongs to a supervised run, read the way stdio does."""
    return environ.get(ORCHESTRATED_ENV, "").lower() in ("1", "true", "yes")


def run_id_from_env(environ: Mapping[str, str]) -> str:
    """The supervised run's id, or "" — it only ever travels beside the flag."""
    return environ.get(RUN_ID_ENV, "") if orchestrated_from_env(environ) else ""


def chat_run_id_from_env(environ: Mapping[str, str]) -> str:
    """The chat turn's run id, or "" — never beside the orchestrated flag."""
    return "" if orchestrated_from_env(environ) else environ.get(CHAT_RUN_ENV, "")


@contextmanager
def chat_turn_caller(chat_run_id: str) -> Iterator[None]:
    """Name the chat turn behind the MCP call handled inside this block."""
    token = _CHAT_RUN_ID.set(chat_run_id)
    try:
        yield
    finally:
        _CHAT_RUN_ID.reset(token)


@contextmanager
def mcp_client(label: str, ref: str = "") -> Iterator[None]:
    """Name the client behind the MCP call handled inside this block, and its session.

    ``ref`` is an id that traces the call back: ``claude:<session id>``,
    ``mcp-session:<id>``, ``process:<id>`` or ``pid:<parent pid>``.
    """
    token = _CLIENT.set((label, ref))
    try:
        yield
    finally:
        _CLIENT.reset(token)


def current_client() -> tuple[str, str]:
    """The client that made the MCP call being handled, and its ref; ("", "") outside one."""
    return _CLIENT.get()


def current_chat_run_id() -> str:
    """The chat turn that made the MCP call being handled, or ""."""
    return _CHAT_RUN_ID.get()
