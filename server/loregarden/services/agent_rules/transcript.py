"""Writes, shell calls, and denials from the three CLI transcript schemas."""

from __future__ import annotations

import logging

from loregarden.agents.executors.read_paths import (
    CLAUDE_SHELL_TOOL,
    CODEX_SHELL_ITEM,
    CURSOR_SHELL_CALL,
    CursorCallBody,
    ReadArgs,
    ShellArgs,
    TranscriptEvent,
    unwrap_shell,
)
from loregarden.services.agent_scope import FILE_WRITE_TOOLS
from pydantic import ValidationError

logger = logging.getLogger(__name__)

CURSOR_WRITE_CALLS = frozenset({"editToolCall", "writeToolCall"})
_SHELL_TOOLS = frozenset({CLAUDE_SHELL_TOOL, "Shell", "shell"})
_DENIED_STATUSES = frozenset({"failed", "denied", "rejected"})
_CLAUDE_WRITE_OR_SHELL = (
    '"Bash"',
    '"Shell"',
    '"Write"',
    '"Edit"',
    '"MultiEdit"',
    '"NotebookEdit"',
)
_CURSOR_WRITE_OR_SHELL = ("shellToolCall", "editToolCall", "writeToolCall")


_INERT_PREFIXES = (
    '{"type":"system"',
    '{"type":"thinking"',
    '{"type":"result"',
    '{"type":"tool_prog"',
    '{"type":"rate_limi"',
    '{"type":"control_r"',
    '{"is_error":',
)


def _denied_result(line: str) -> bool:
    if '"is_error":true' in line or '"is_error": true' in line:
        return True
    return "denied" in line.lower()


def _starts(line: str, compact: str, spaced: str) -> bool:
    return line.startswith(compact) or line.startswith(spaced)


def _typed_worth(line: str) -> bool | None:
    """Worth from a leading `type` field, or None when the shape is unknown."""
    if line.startswith(_INERT_PREFIXES):
        return False
    if _starts(line, '{"type":"assistant"', '{"type": "assistant"'):
        return '"tool_use"' in line and any(token in line for token in _CLAUDE_WRITE_OR_SHELL)
    if _starts(line, '{"type":"user"', '{"type": "user"'):
        return '"tool_result"' in line and _denied_result(line)
    if _starts(line, '{"type":"tool_call"', '{"type": "tool_call"'):
        return any(token in line for token in _CURSOR_WRITE_OR_SHELL)
    if _starts(line, '{"type":"item.completed"', '{"type": "item.completed"'):
        return True
    if _starts(line, '{"type":"item.started"', '{"type": "item.started"'):
        return "command_execution" in line or "file_change" in line
    return None


def _fallback_worth(line: str) -> bool:
    if (
        "tool_" not in line
        and "item." not in line
        and "file_change" not in line
        and "command_execution" not in line
    ):
        return False
    if "item.completed" in line or "command_execution" in line or "file_change" in line:
        return True
    if '"tool_call"' in line:
        return any(token in line for token in _CURSOR_WRITE_OR_SHELL)
    if '"tool_result"' in line:
        return _denied_result(line)
    if '"tool_use"' in line:
        return any(token in line for token in _CLAUDE_WRITE_OR_SHELL)
    return False


def _worth_scanning(line: str) -> bool:
    """True when this line can name a write, a shell, or a denial.

    Read/Grep tool_use and successful tool_result lines dominate a compacted
    transcript and cannot change a match, so they never reach pydantic.
    Live stream-json writes `type` first; other shapes fall through.
    """
    typed = _typed_worth(line)
    if typed is not None:
        return typed
    return _fallback_worth(line)


def _parse_event(line: str) -> TranscriptEvent | None:
    try:
        return TranscriptEvent.model_validate_json(line)
    except ValidationError:  # silent-ok: mixed JSONL; a line this model rejects contributes none
        return None


def _paths_from_args(raw: object) -> list[str]:
    try:
        return ReadArgs.model_validate(raw).paths()
    except ValidationError:
        logger.warning("ignoring an unparseable write tool payload", exc_info=True)
        return []


def _command_text(raw: object) -> str:
    try:
        return ShellArgs.model_validate(raw).command
    except ValidationError:
        logger.warning("ignoring an unparseable shell tool call in a transcript", exc_info=True)
        return ""


def _claude_writes(event: TranscriptEvent) -> set[str]:
    if event.message is None:
        return set()
    written: set[str] = set()
    for block in event.message.content:
        if block.type == "tool_use" and block.name in FILE_WRITE_TOOLS:
            written.update(_paths_from_args(block.input))
    return written


def _cursor_writes(event: TranscriptEvent) -> set[str]:
    if event.type != "tool_call" or event.subtype not in {"", "started"}:  # py-org: allow-string
        return set()
    written: set[str] = set()
    for name in CURSOR_WRITE_CALLS:
        body = event.tool_call.get(name)
        if body is None:
            continue
        try:
            args = CursorCallBody.model_validate(body).args
        except ValidationError:
            logger.warning("ignoring an unparseable cursor %s", name, exc_info=True)
            continue
        written.update(_paths_from_args(args))
    return written


def _codex_writes(event: TranscriptEvent) -> set[str]:
    item = event.item
    if item is None or item.type != "file_change":
        return set()
    return {path for path in (item.path, item.file_path) if path}


def writes_from_event(event: TranscriptEvent) -> set[str]:
    """Paths this event names as a write, in any of the three schemas."""
    return _claude_writes(event) | _cursor_writes(event) | _codex_writes(event)


def _claude_denied(event: TranscriptEvent) -> set[str]:
    if event.message is None:
        return set()
    denied: set[str] = set()
    for block in event.message.content:
        if block.type != "tool_result":
            continue
        if not (block.is_error or "denied" in block.content.lower()):
            continue
        if block.tool_use_id:
            denied.add(block.tool_use_id)
    return denied


def _cursor_denied(event: TranscriptEvent) -> set[str]:
    if (
        event.type != "tool_call" or event.subtype != "completed" or not event.call_id
    ):  # py-org: allow-string
        return set()
    for body in event.tool_call.values():
        try:
            parsed = CursorCallBody.model_validate(body)
        except ValidationError:
            continue
        if parsed.result.error or parsed.result.rejected is not None:
            return {event.call_id}
    return set()


def _codex_denied(event: TranscriptEvent) -> set[str]:
    item = event.item
    if event.type != "item.completed" or item is None or not item.id:
        return set()
    if item.status in _DENIED_STATUSES:
        return {item.id}
    return set()


def denied_ids_from_event(event: TranscriptEvent) -> set[str]:
    """Call ids whose transcript result says the tool did not run."""
    return _claude_denied(event) | _cursor_denied(event) | _codex_denied(event)


def _claude_shells(event: TranscriptEvent) -> list[tuple[str, str]]:
    if event.message is None:
        return []
    found: list[tuple[str, str]] = []
    for block in event.message.content:
        if block.type == "tool_use" and block.name in _SHELL_TOOLS:
            command = _command_text(block.input)
            if command:
                found.append((block.id, command))
    return found


def _cursor_shells(event: TranscriptEvent) -> list[tuple[str, str]]:
    if event.type != "tool_call" or event.subtype != "started":  # py-org: allow-string
        return []
    body = event.tool_call.get(CURSOR_SHELL_CALL)
    if body is None:
        return []
    try:
        args = CursorCallBody.model_validate(body).args
    except ValidationError:
        logger.warning("ignoring an unparseable cursor shell call", exc_info=True)
        return []
    command = _command_text(args)
    return [(event.call_id, command)] if command else []


def _codex_shells(event: TranscriptEvent) -> list[tuple[str, str]]:
    item = event.codex_tool_item()
    if item is None or item.type != CODEX_SHELL_ITEM:
        return []
    command = unwrap_shell(item.command)
    return [(item.id, command)] if command else []


def shell_calls_from_event(event: TranscriptEvent) -> list[tuple[str, str]]:
    """`(call_id, command)` this event ran, in any of the three schemas."""
    return [*_claude_shells(event), *_cursor_shells(event), *_codex_shells(event)]


def scan_transcript(stdout: str) -> tuple[list[tuple[str, str]], set[str], set[str]]:
    """Commands with ids, denied ids, and written paths from one transcript."""
    denied: set[str] = set()
    written: set[str] = set()
    commands: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw in stdout.splitlines():
        line = raw.strip()
        if not line or not _worth_scanning(line):
            continue
        event = _parse_event(line)
        if event is None:
            continue
        denied.update(denied_ids_from_event(event))
        written.update(writes_from_event(event))
        for call_id, command in shell_calls_from_event(event):
            if call_id and call_id in seen:
                continue
            if call_id:
                seen.add(call_id)
            commands.append((call_id, command))
    return commands, denied, written
