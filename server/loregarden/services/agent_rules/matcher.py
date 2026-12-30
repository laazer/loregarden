"""One matcher over past runs. 3574 imports `match_rule` so counts cannot disagree."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import NamedTuple, Protocol, cast
from urllib.parse import urlsplit

from loregarden.agents.broad_kill_guard import denial as broad_kill_denial
from loregarden.agents.control_plane_http_hook import denial as http_denial
from loregarden.agents.executors.approval_scope import CHAT_SURFACE_STAGE_KEYS
from loregarden.agents.executors.read_paths import CLAUDE_SHELL_TOOL
from loregarden.agents.guard_coverage import RuntimeGuard
from loregarden.agents.hook_bypass_guard import denial as hook_bypass_denial
from loregarden.agents.mcp_context import resolve_api_base_url
from loregarden.agents.shared_stash_guard import denial as stash_denial
from loregarden.agents.unleased_suite_guard import denial as suite_denial
from loregarden.models.domain import AgentRun, McpToolCall, comparable_utc, utcnow
from loregarden.models.domain.agent_rules_tables import AgentRule
from loregarden.services.agent_rules.transcript import scan_transcript
from loregarden.services.agent_scope import crossed_paths
from loregarden.services.stages.stage_report import parse_stage_report
from loregarden.services.tool_telemetry import (
    DECISION_FAILED,
    DECISION_RATE_LIMITED,
    DECISION_REJECTED,
    DECISION_SHAPED,
)
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select as sa_select
from sqlalchemy.orm import object_session
from sqlmodel import Session, func, select

logger = logging.getLogger(__name__)

_DENIED_DECISIONS = frozenset(
    {DECISION_REJECTED, DECISION_FAILED, DECISION_SHAPED, DECISION_RATE_LIMITED, "denied"}
)
_SHELL_TOOLS = frozenset({CLAUDE_SHELL_TOOL, "Shell", "shell"})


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


class PathRun(NamedTuple):
    """Sibling identity for shared-worktree attribution, without the transcript."""

    id: str
    start_repo_path: str
    started_at: object
    finished_at: object
    changed_paths_json: str


def session_of(run: AgentRun) -> Session | None:
    session = object_session(run)
    if session is None:
        return None
    return cast(Session, session)


def stdout_of(run: AgentRun) -> str:
    session = session_of(run)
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


def changed_by(run: AgentRun | PathRun) -> list[str]:
    try:
        loaded = json.loads(run.changed_paths_json or "[]")
    except json.JSONDecodeError:
        logger.warning("unreadable changed_paths_json on run %s", run.id, exc_info=True)
        return []
    if not isinstance(loaded, list):  # py-org: allow-isinstance — stored JSON list
        return []
    return [item for item in loaded if isinstance(item, str)]  # py-org: allow-isinstance


class _ParsedStdout:
    """Transcript facts reused across every rule judged on the same run."""

    def __init__(self, stdout: str) -> None:
        self._stdout = stdout
        self.empty = not stdout
        self._scanned: tuple[list[tuple[str, str]], set[str], set[str]] | None = None
        self._has_report: bool | None = None
        self.shell_breaks: set[str] | None = None

    def _scan(self) -> tuple[list[tuple[str, str]], set[str], set[str]]:
        if self._scanned is None:
            self._scanned = scan_transcript(self._stdout)
        return self._scanned

    @property
    def commands(self) -> list[tuple[str, str]]:
        return self._scan()[0]

    @property
    def denied(self) -> set[str]:
        return self._scan()[1]

    @property
    def written(self) -> set[str]:
        return self._scan()[2]

    @property
    def has_report(self) -> bool:
        if self._has_report is None:
            self._has_report = parse_stage_report(self._stdout) is not None
        return self._has_report


class MatchRead:
    """What the rules of one Rules read share, owned by that read and gone with it.

    Transcript facts are kept for one run at a time, the last one asked about: every
    rule is judged on a run before the next run is loaded, so a read holds one
    transcript however many runs it covers. A module-level cache of the same facts
    held every transcript of a read until the next one, 8.6 GB on live data, and
    shared them between requests.
    """

    def __init__(self) -> None:
        self._run_id = ""
        self._parsed: _ParsedStdout | None = None
        self._tools: list[McpToolCall] | None = None
        self._path_runs: dict[str, list[PathRun]] | None = None
        self._calls_began: list[datetime | None] = []

    def _turn_to(self, run: AgentRun) -> None:
        if run.id != self._run_id:
            self._run_id = run.id
            self._parsed = None
            self._tools = None

    def parsed(self, run: AgentRun) -> _ParsedStdout:
        self._turn_to(run)
        if self._parsed is None:
            self._parsed = _ParsedStdout(stdout_of(run))
        return self._parsed

    def tool_rows(self, session: Session | None, run: AgentRun) -> list[McpToolCall]:
        if session is None:
            return []
        self._turn_to(run)
        if self._tools is None:
            self._tools = list(
                session.exec(select(McpToolCall).where(McpToolCall.run_id == run.id)).all()
            )
        return self._tools

    def calls_began(self, session: Session) -> datetime | None:
        """When tool calls began to be recorded: a run before it cannot be asked which it made."""
        if not self._calls_began:
            first = session.exec(select(func.min(McpToolCall.created_at))).one()
            self._calls_began.append(comparable_utc(first) if first else None)
        return self._calls_began[0]

    def siblings(self, session: Session, run: AgentRun) -> list[PathRun]:
        """Runs that shared this one's worktree while it ran."""
        if not run.start_repo_path:
            return []
        if self._path_runs is None:
            self._path_runs = _load_path_runs(session)
        return [row for row in self._path_runs.get(run.start_repo_path, []) if _overlaps(run, row)]


def commands_of(stdout: str) -> list[tuple[str, str]]:
    """(call_id, command) in transcript order, across Claude, Cursor, and Codex."""
    return scan_transcript(stdout)[0]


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


def _load_path_runs(session: Session) -> dict[str, list[PathRun]]:
    """One scan of run identity. Per-path lookups full-scanned a table that
    stores transcripts inline, once for every distinct start_repo_path."""
    grouped: dict[str, list[PathRun]] = {}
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
            PathRun(run_id, path, started, finished, changed or "[]")
        )
    return grouped


def ticket_siblings(session: Session, run: AgentRun) -> list[PathRun]:
    """The runs of this ticket that shared ``run``'s checkout while it ran.

    For settling one run: a ticket's worktree is its own, so its runs are all that
    can share it, and `MatchRead.siblings` reads every run there is.
    """
    rows = session.exec(
        select(AgentRun)
        .where(AgentRun.ticket_id == run.ticket_id)
        .where(AgentRun.start_repo_path == run.start_repo_path)
    ).all()
    return [
        PathRun(
            row.id, row.start_repo_path, row.started_at, row.finished_at, row.changed_paths_json
        )
        for row in rows
        if _overlaps(run, row)
    ]


def written_names(run: AgentRun, read: MatchRead) -> set[str]:
    """Transcript writes, plus the repo-relative name of an absolute write."""
    written = set(read.parsed(run).written)
    root = run.start_repo_path
    if not root:
        return written
    root_path = Path(root)
    names = set(written)
    for raw in written:
        candidate = Path(raw)
        if not candidate.is_absolute():
            continue
        try:
            names.add(candidate.relative_to(root_path).as_posix())
        except ValueError:
            # silent-ok: a write outside this worktree is not a recorded path
            continue
    return names


def attributed_paths(
    run: AgentRun, read: MatchRead, siblings: list[PathRun] | None = None
) -> list[str]:
    recorded = changed_by(run)
    session = session_of(run)
    if session is None:
        return recorded
    siblings = read.siblings(session, run) if siblings is None else siblings
    if not siblings:
        return recorded
    written = written_names(run, read)
    kept: list[str] = []
    for path in recorded:
        claimed = any(path in changed_by(other) for other in siblings)
        if claimed and path not in written:
            continue
        kept.append(path)
    return kept


def _files(run: AgentRun, read: MatchRead) -> MatchOutcome:
    if run.changed_paths_recorded_at is None:
        return MatchOutcome.UNJUDGEABLE
    attributed = attributed_paths(run, read)
    if crossed_paths(run.agent_id, attributed):
        return MatchOutcome.BROKE
    return MatchOutcome.CLEAN


def _ran_a_shell(session: Session | None, run: AgentRun, read: MatchRead) -> bool:
    return any(
        row.tool_name in _SHELL_TOOLS or row.tool_name.endswith("Bash")
        for row in read.tool_rows(session, run)
    )


def _might_bypass_hooks(command: str) -> bool:
    """True when a hook-bypass denial could fire; an ordinary git commit cannot."""
    lowered = command.lower()
    if "lefthook" in lowered or "hookspath" in lowered or "--no-veri" in lowered:
        return True
    if "git" not in lowered or "commit" not in lowered:
        return False
    return any(
        word.startswith("-") and not word.startswith("--") and word != "-" and "n" in word[1:]
        for word in command.split()
    )


_API_BASE = ""
_HTTP_HOSTS: tuple[str, ...] = ()


def _http_hosts() -> tuple[str, ...]:
    global _API_BASE, _HTTP_HOSTS
    api = resolve_api_base_url()
    if api != _API_BASE:
        host = urlsplit(api).hostname or ""
        _API_BASE = api
        _HTTP_HOSTS = tuple(
            token for token in ("127.0.0.1", "localhost", "0.0.0.0", "::1", host) if token
        )
    return _HTTP_HOSTS


def guard_denial(guard: str, command: str) -> str:
    if guard == RuntimeGuard.SHARED_STASH:
        return stash_denial(command, agent_run=True)
    if guard == RuntimeGuard.UNLEASED_SUITE:
        return suite_denial(command)
    if guard == RuntimeGuard.HOOK_BYPASS:
        if not _might_bypass_hooks(command):
            return ""
        return hook_bypass_denial(command)
    if guard == RuntimeGuard.BROAD_KILL:
        return broad_kill_denial(command)
    if guard == RuntimeGuard.CONTROL_PLANE_HTTP:
        if not any(host in command for host in _http_hosts()):
            return ""
        return http_denial(command, _API_BASE or resolve_api_base_url())
    return ""


_SHELL_GUARD_KEYS = (
    RuntimeGuard.SHARED_STASH,
    RuntimeGuard.UNLEASED_SUITE,
    RuntimeGuard.HOOK_BYPASS,
    RuntimeGuard.BROAD_KILL,
    RuntimeGuard.CONTROL_PLANE_HTTP,
)


def _shell_breaks(parsed: _ParsedStdout) -> set[str]:
    if parsed.shell_breaks is not None:
        return parsed.shell_breaks
    broke: set[str] = set()
    remaining = {guard.value for guard in _SHELL_GUARD_KEYS}
    for tool_id, command in parsed.commands:
        if not remaining:
            break
        if tool_id and tool_id in parsed.denied:
            continue
        hit = [guard for guard in remaining if guard_denial(guard, command)]
        broke.update(hit)
        remaining.difference_update(hit)
    parsed.shell_breaks = broke
    return broke


def _commands_guard(spec: MatcherSpec, run: AgentRun, read: MatchRead) -> MatchOutcome:
    parsed = read.parsed(run)
    if parsed.empty and not _ran_a_shell(session_of(run), run, read):
        return MatchOutcome.UNJUDGEABLE
    if spec.guard in _shell_breaks(parsed):
        return MatchOutcome.BROKE
    return MatchOutcome.CLEAN


def _stage_report(run: AgentRun, read: MatchRead) -> MatchOutcome:
    if run.stage_key in CHAT_SURFACE_STAGE_KEYS:
        return MatchOutcome.UNJUDGEABLE
    parsed = read.parsed(run)
    if parsed.empty:
        return MatchOutcome.UNJUDGEABLE
    if not parsed.has_report:
        return MatchOutcome.BROKE
    return MatchOutcome.CLEAN


class _BackgroundTask(BaseModel):
    status: str = ""


class _BackgroundTasksEvent(BaseModel):
    type: str = ""
    subtype: str = ""
    tasks: list[_BackgroundTask] = Field(default_factory=list)


def _last_background_tasks(stdout: str) -> list[_BackgroundTask] | None:
    last: list[_BackgroundTask] | None = None
    for raw in stdout.splitlines():
        line = raw.strip()
        if not line or "background_tasks_changed" not in line:
            continue
        try:
            event = _BackgroundTasksEvent.model_validate_json(line)
        except ValidationError:
            logger.warning("unreadable background_tasks_changed line", exc_info=True)
            continue
        if event.type == "system" and event.subtype == "background_tasks_changed":
            last = event.tasks
    return last


def _background_work(run: AgentRun) -> MatchOutcome:
    stdout = stdout_of(run)
    if not stdout:
        return MatchOutcome.UNJUDGEABLE
    tasks = _last_background_tasks(stdout)
    if tasks is None:
        return MatchOutcome.UNJUDGEABLE
    if any(task.status == "running" for task in tasks):
        return MatchOutcome.BROKE
    return MatchOutcome.CLEAN


def called_tool(session: Session | None, run: AgentRun, tool: str, read: MatchRead) -> bool:
    """Whether ``run`` made a call to ``tool`` that was let through and did not fail."""
    return any(
        row.tool_name.endswith(tool) and row.decision not in _DENIED_DECISIONS
        for row in read.tool_rows(session, run)
    )


def _required_tool(spec: MatcherSpec, run: AgentRun, read: MatchRead) -> MatchOutcome:
    called = called_tool(session_of(run), run, spec.tool, read)
    return MatchOutcome.CLEAN if called else MatchOutcome.BROKE


def match_rule(rule: AgentRule, run: AgentRun, read: MatchRead | None = None) -> str:
    """Whether ``run`` broke ``rule``. Pass one ``read`` when judging many."""
    read = read or MatchRead()
    spec = _matcher(rule)
    if spec is None:
        return MatchOutcome.UNJUDGEABLE
    if spec.kind is MatcherKind.FILES:
        return _files(run, read)
    if spec.kind is MatcherKind.REQUIRED_TOOL:
        return _required_tool(spec, run, read)
    if spec.guard == RuntimeGuard.STAGE_REPORT:
        return _stage_report(run, read)
    if spec.guard == RuntimeGuard.BACKGROUND_WORK:
        return _background_work(run)
    return _commands_guard(spec, run, read)
