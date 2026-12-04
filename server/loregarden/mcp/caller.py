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


def current_chat_run_id() -> str:
    """The chat turn that made the MCP call being handled, or ""."""
    return _CHAT_RUN_ID.get()
