"""One matcher over past runs. 3574 imports `match_rule` so counts cannot disagree."""

from __future__ import annotations

import json
import logging
import re
from enum import StrEnum
from typing import NamedTuple, Protocol, cast

from loregarden.agents.broad_kill_guard import denial as broad_kill_denial
from loregarden.agents.control_plane_http_hook import denial as http_denial
from loregarden.agents.executors.approval_scope import CHAT_SURFACE_STAGE_KEYS
from loregarden.agents.executors.read_paths import (
    CLAUDE_SHELL_TOOL,
    TranscriptEvent,
    commands_from_event,
)
from loregarden.agents.guard_coverage import RuntimeGuard
from loregarden.agents.hook_bypass_guard import denial as hook_bypass_denial
from loregarden.agents.mcp_context import resolve_api_base_url
from loregarden.agents.shared_stash_guard import denial as stash_denial
from loregarden.agents.unleased_suite_guard import denial as suite_denial
from loregarden.models.domain import AgentRun, McpToolCall, comparable_utc, utcnow
from loregarden.models.domain.agent_rules_tables import AgentRule
from loregarden.services.agent_scope import FILE_WRITE_TOOLS, crossed_paths
from loregarden.services.stages.stage_report_contract import STAGE_REPORT_SENTINEL
from loregarden.services.tool_telemetry import (
    DECISION_FAILED,
    DECISION_RATE_LIMITED,
    DECISION_REJECTED,
    DECISION_SHAPED,
)
from pydantic import BaseModel, Field, ValidationError, field_validator
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select as sa_select
from sqlalchemy.orm import object_session
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

_DENIED_DECISIONS = frozenset(
    {DECISION_REJECTED, DECISION_FAILED, DECISION_SHAPED, DECISION_RATE_LIMITED, "denied"}
)
_SHELL_TOOLS = frozenset({CLAUDE_SHELL_TOOL, "Shell", "shell"})
_PARSE_CACHE: dict[str, _ParsedStdout] = {}
_SHELL_CACHE: dict[str, list[McpToolCall]] = {}
_TOOL_CACHE: dict[str, list[McpToolCall]] = {}
_PATH_RUNS: dict[str, list[_PathRun]] = {}
_PATH_RUNS_LOADED = False
_PATH_RUNS_SESSION = 0
_REPORT_BLOCK = re.compile(
    r"<<<LOREGARDEN_STAGE_REPORT>>>\s*(\{.*?\})\s*<<<END_(?:LOREGARDEN_)?STAGE_REPORT>>>",
    re.DOTALL,
)
_VALID_REPORT_STATUSES = frozenset({"pass", "fail", "needs_rework", "blocked"})
_SCAN_HINTS = (
    "tool_use",
    "tool_result",
    "tool_call",
    "command_execution",
    "item.started",
    "item.completed",
)


class _ReportStatus(BaseModel):
    status: str | None = None


class MatchOutcome(StrEnum):
    BROKE = "broke"
    CLEAN = "clean"
    UNJUDGEABLE = "unjudgeable"


class MatcherKind(StrEnum):
    FILES = "files"
    COMMANDS = "commands"
    REQUIRED_TOOL = "required_tool"


class MatcherSpec(BaseModel):
    kind: MatcherKind
    guard: str = ""
    tool: str = ""


class _TimedRun(Protocol):
    id: str
    start_repo_path: str
    started_at: object
    finished_at: object


class _PathRun(NamedTuple):
    """Sibling identity for shared-worktree attribution, without the transcript."""

    id: str
    start_repo_path: str
    started_at: object
    finished_at: object
    changed_paths_json: str


class _ToolInput(BaseModel):
    command: str = ""
    file_path: str = ""
    notebook_path: str = ""
    path: str = ""


class _ContentBlock(BaseModel):
    type: str = ""
    name: str = ""
    id: str = ""
    tool_use_id: str = ""
    is_error: bool = False
    input: _ToolInput = Field(default_factory=_ToolInput)
    content: object = ""


class _Message(BaseModel):
    content: list[_ContentBlock] = Field(default_factory=list)

    @field_validator("content", mode="before")
    @classmethod
    def _list_content(cls, value: object) -> object:
        # Claude user turns store content as a string; tool blocks are a list.
        if isinstance(value, str):  # py-org: allow-isinstance — Claude string user content
            return []
        return value


class _Event(BaseModel):
    type: str = ""
    message: _Message | None = None
    tool_call: dict[str, object] = Field(default_factory=dict)


def _session_of(run: AgentRun) -> Session | None:
    session = object_session(run)
    if session is None:
        return None
    return cast(Session, session)


def stdout_of(run: AgentRun) -> str:
    session = _session_of(run)
    if session is not None:
        state = sa_inspect(run)
        if "stdout" in state.unloaded:
            session.refresh(run, attribute_names=["stdout"])
    return run.stdout or ""


def _matcher(rule: AgentRule) -> MatcherSpec | None:
    raw = rule.matcher_json
    if raw in (None, "", "null"):
        return None
    try:
        return MatcherSpec.model_validate_json(raw)
    except ValidationError:
        logger.warning("unreadable matcher_json on rule %s: %r", rule.id, raw)
        return None


def _paths(run: AgentRun | _PathRun) -> list[str]:
    try:
        loaded = json.loads(run.changed_paths_json or "[]")
    except json.JSONDecodeError:
        logger.warning("unreadable changed_paths_json on run %s", run.id, exc_info=True)
        return []
    if not isinstance(loaded, list):  # py-org: allow-isinstance — stored JSON list
        return []
    return [item for item in loaded if isinstance(item, str)]  # py-org: allow-isinstance


def _events(stdout: str) -> list[_Event]:
    events: list[_Event] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line or not _worth_scanning(line):
            continue
        try:
            events.append(_Event.model_validate_json(line))
        except ValidationError:
            continue
    return events


def _worth_scanning(line: str) -> bool:
    return any(hint in line for hint in _SCAN_HINTS)


def _denied_ids(events: list[_Event]) -> set[str]:
    denied: set[str] = set()
    for event in events:
        if event.message is None:
            continue
        for block in event.message.content:
            if block.type == "tool_result" and (
                block.is_error or "denied" in str(block.content).lower()
            ):
                if block.tool_use_id:
                    denied.add(block.tool_use_id)
    return denied


def _write_paths_from_events(events: list[_Event]) -> set[str]:
    written: set[str] = set()
    for event in events:
        if event.message is None:
            continue
        for block in event.message.content:
            if block.type == "tool_use" and block.name in FILE_WRITE_TOOLS:
                for value in (block.input.file_path, block.input.notebook_path, block.input.path):
                    if value:
                        written.add(value)
    return written


def _write_paths(stdout: str) -> set[str]:
    return _write_paths_from_events(_events(stdout))


def _parse_event(line: str) -> _Event | None:
    try:
        return _Event.model_validate_json(line)
    except (
        ValidationError
    ):  # silent-ok: a line this model rejects is tried as a TranscriptEvent next
        return None


def _shell_commands(parsed: _Event) -> list[tuple[str, str]]:
    if parsed.message is None:
        return []
    found: list[tuple[str, str]] = []
    for block in parsed.message.content:
        if block.type == "tool_use" and block.name in _SHELL_TOOLS and block.input.command:
            found.append((block.id, block.input.command))
    return found


def _fallback_commands(line: str) -> list[tuple[str, str]]:
    try:
        event = TranscriptEvent.model_validate_json(line)
    except (
        ValidationError
    ):  # silent-ok: mixed JSONL; a line that is not a command event contributes none
        return []
    return [("", command) for command in commands_from_event(event)]


def _scan_stdout(stdout: str) -> tuple[list[_Event], list[tuple[str, str]]]:
    """One parse of each transcript line: events plus shell commands."""
    events: list[_Event] = []
    found: list[tuple[str, str]] = []
    for raw in stdout.splitlines():
        line = raw.strip()
        if not line or not _worth_scanning(line):
            continue
        before = len(found)
        parsed = _parse_event(line)
        if parsed is not None:
            events.append(parsed)
            found.extend(_shell_commands(parsed))
        if len(found) > before:
            continue
        found.extend(_fallback_commands(line))
    return events, found


class _ParsedStdout:
    """Transcript facts reused across every rule judged on the same run."""

    def __init__(self, stdout: str) -> None:
        events, self.commands = _scan_stdout(stdout)
        self.denied = _denied_ids(events)
        self.written = _write_paths_from_events(events)
        self.empty = not stdout
        self.has_report = _has_stage_report(stdout) if stdout else False


def _parsed(run: AgentRun) -> _ParsedStdout:
    cached = _PARSE_CACHE.get(run.id)
    if cached is not None:
        return cached
    parsed = _ParsedStdout(stdout_of(run))
    _PARSE_CACHE[run.id] = parsed
    return parsed


def _has_stage_report(stdout: str) -> bool:
    """True when a sentinel block carries a status parse_stage_report would accept."""
    if STAGE_REPORT_SENTINEL not in stdout:
        return False
    for raw in reversed(_REPORT_BLOCK.findall(stdout)):
        try:
            parsed = _ReportStatus.model_validate_json(raw)
        except ValidationError:
            continue
        if parsed.status in _VALID_REPORT_STATUSES:
            return True
    return False


def commands_of(stdout: str) -> list[tuple[str, str]]:
    """(tool_use_id, command) in transcript order.

    Claude's `id` is not on TranscriptEvent.ContentBlock, so dumping that
    model drops the pairing key a denied tool_result needs.
    """
    return _scan_stdout(stdout)[1]


def clear_match_caches() -> None:
    """Drop per-process matcher caches at the start of a Rules read."""
    global _PATH_RUNS_LOADED, _PATH_RUNS_SESSION
    _PARSE_CACHE.clear()
    _SHELL_CACHE.clear()
    _TOOL_CACHE.clear()
    _PATH_RUNS.clear()
    _PATH_RUNS_LOADED = False
    _PATH_RUNS_SESSION = 0


def _overlaps(a: _TimedRun, b: _TimedRun) -> bool:
    if not a.start_repo_path or a.start_repo_path != b.start_repo_path:
        return False
    if a.id == b.id:
        return False
    a_start = comparable_utc(a.started_at) if a.started_at else None
    b_start = comparable_utc(b.started_at) if b.started_at else None
    if a_start is None or b_start is None:
        return False
    now = utcnow()
    a_end = comparable_utc(a.finished_at) if a.finished_at else now
    b_end = comparable_utc(b.finished_at) if b.finished_at else now
    return a_start <= b_end and b_start <= a_end


def _load_path_runs(session: Session) -> None:
    """One scan of run identity. Per-path lookups full-scanned a table that
    stores transcripts inline, once for every distinct start_repo_path."""
    global _PATH_RUNS_LOADED, _PATH_RUNS_SESSION
    token = id(session)
    if _PATH_RUNS_LOADED and _PATH_RUNS_SESSION == token:
        return
    grouped: dict[str, list[_PathRun]] = {}
    runs = AgentRun.__table__.c
    for run_id, path, started, finished, changed in session.execute(
        sa_select(
            runs.id,
            runs.start_repo_path,
            runs.started_at,
            runs.finished_at,
            runs.changed_paths_json,
        )
    ).all():
        if not path:
            continue
        grouped.setdefault(path, []).append(
            _PathRun(run_id, path, started, finished, changed or "[]")
        )
    _PATH_RUNS.clear()
    _PATH_RUNS.update(grouped)
    _PATH_RUNS_LOADED = True
    _PATH_RUNS_SESSION = token


def _siblings(session: Session, run: AgentRun) -> list[_PathRun]:
    if not run.start_repo_path:
        return []
    _load_path_runs(session)
    return [row for row in _PATH_RUNS.get(run.start_repo_path, []) if _overlaps(run, row)]


def _attributed_paths(run: AgentRun) -> list[str]:
    recorded = _paths(run)
    session = _session_of(run)
    if session is None:
        return recorded
    siblings = _siblings(session, run)
    if not siblings:
        return recorded
    written = _parsed(run).written
    kept: list[str] = []
    for path in recorded:
        claimed = any(path in _paths(other) for other in siblings)
        if claimed and path not in written:
            continue
        kept.append(path)
    return kept


def _files(rule: AgentRule, run: AgentRun) -> MatchOutcome:
    del rule
    if run.changed_paths_recorded_at is None:
        return MatchOutcome.UNJUDGEABLE
    attributed = _attributed_paths(run)
    if crossed_paths(run.agent_id, attributed):
        return MatchOutcome.BROKE
    return MatchOutcome.CLEAN


def _tool_rows(session: Session | None, run: AgentRun) -> list[McpToolCall]:
    if session is None:
        return []
    cached = _TOOL_CACHE.get(run.id)
    if cached is not None:
        return cached
    rows = list(session.exec(select(McpToolCall).where(McpToolCall.run_id == run.id)).all())
    _TOOL_CACHE[run.id] = rows
    return rows


def _shell_rows(session: Session | None, run: AgentRun) -> list[McpToolCall]:
    cached = _SHELL_CACHE.get(run.id)
    if cached is not None:
        return cached
    rows = [
        row
        for row in _tool_rows(session, run)
        if row.tool_name in _SHELL_TOOLS or row.tool_name.endswith("Bash")
    ]
    _SHELL_CACHE[run.id] = rows
    return rows


def guard_denial(guard: str, command: str) -> str:
    if guard == RuntimeGuard.SHARED_STASH:
        return stash_denial(command, agent_run=True)
    if guard == RuntimeGuard.UNLEASED_SUITE:
        return suite_denial(command)
    if guard == RuntimeGuard.HOOK_BYPASS:
        return hook_bypass_denial(command)
    if guard == RuntimeGuard.BROAD_KILL:
        return broad_kill_denial(command)
    if guard == RuntimeGuard.CONTROL_PLANE_HTTP:
        return http_denial(command, resolve_api_base_url())
    return ""


def _commands_guard(spec: MatcherSpec, run: AgentRun) -> MatchOutcome:
    parsed = _parsed(run)
    session = _session_of(run)
    if parsed.empty and not _shell_rows(session, run):
        return MatchOutcome.UNJUDGEABLE
    for tool_id, command in parsed.commands:
        if tool_id and tool_id in parsed.denied:
            continue
        if guard_denial(spec.guard, command):
            return MatchOutcome.BROKE
    return MatchOutcome.CLEAN


def _stage_report(run: AgentRun) -> MatchOutcome:
    if run.stage_key in CHAT_SURFACE_STAGE_KEYS:
        return MatchOutcome.UNJUDGEABLE
    parsed = _parsed(run)
    if parsed.empty:
        return MatchOutcome.UNJUDGEABLE
    if not parsed.has_report:
        return MatchOutcome.BROKE
    return MatchOutcome.CLEAN


def _background_work(run: AgentRun) -> MatchOutcome:
    stdout = stdout_of(run)
    if not stdout:
        return MatchOutcome.UNJUDGEABLE
    lowered = stdout.lower()
    if "background_tasks" in lowered or "still running in the background" in lowered:
        if '"status": "running"' in stdout or "still running" in lowered:
            return MatchOutcome.BROKE
        return MatchOutcome.CLEAN
    return MatchOutcome.UNJUDGEABLE


def _required_tool(spec: MatcherSpec, run: AgentRun) -> MatchOutcome:
    session = _session_of(run)
    if session is None:
        return MatchOutcome.BROKE
    rows = _tool_rows(session, run)
    for row in rows:
        if row.tool_name == spec.tool or row.tool_name.endswith(spec.tool):
            if row.decision not in _DENIED_DECISIONS:
                return MatchOutcome.CLEAN
    return MatchOutcome.BROKE


def match_rule(rule: AgentRule, run: AgentRun) -> str:
    spec = _matcher(rule)
    if spec is None:
        return MatchOutcome.UNJUDGEABLE
    if spec.kind is MatcherKind.FILES:
        return _files(rule, run)
    if spec.kind is MatcherKind.REQUIRED_TOOL:
        return _required_tool(spec, run)
    if spec.guard == RuntimeGuard.STAGE_REPORT:
        return _stage_report(run)
    if spec.guard == RuntimeGuard.BACKGROUND_WORK:
        return _background_work(run)
    return _commands_guard(spec, run)
