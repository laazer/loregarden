"""One matcher over past runs. 3574 imports `match_rule` so counts cannot disagree."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from datetime import datetime
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple, Protocol, cast

from loregarden.agents.executors.approval_scope import CHAT_SURFACE_STAGE_KEYS
from loregarden.agents.guard_coverage import RuntimeGuard
from loregarden.models.domain import AgentRun, McpToolCall, comparable_utc, utcnow
from loregarden.models.domain.agent_rules_tables import AgentRule, RuleCheckKind
from loregarden.models.domain.run_digest_tables import BackgroundWork
from loregarden.services.agent_rules.guard_judging import SHELL_GUARDS
from loregarden.services.agent_rules.past_runs import (
    SHELL_TOOLS,
    JudgedRun,
    PastRuns,
    ToolUse,
    UnreadableDigest,
)
from loregarden.services.agent_rules.run_digest import RunFacts, TranscriptFacts
from loregarden.services.agent_scope import crossed_paths
from loregarden.services.tool_telemetry import (
    DECISION_FAILED,
    DECISION_RATE_LIMITED,
    DECISION_REJECTED,
    DECISION_SHAPED,
)
from pydantic import BaseModel, ValidationError
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import select as sa_select
from sqlalchemy.orm import object_session
from sqlmodel import Session, func, select

logger = logging.getLogger(__name__)

_DENIED_DECISIONS = frozenset(
    {DECISION_REJECTED, DECISION_FAILED, DECISION_SHAPED, DECISION_RATE_LIMITED, "denied"}
)


class MatchOutcome(StrEnum):
    BROKE = "broke"
    CLEAN = "clean"
    UNJUDGEABLE = "unjudgeable"


MatcherKind = RuleCheckKind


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


@lru_cache(maxsize=256)
def _read_matcher(raw: str) -> MatcherSpec | None:
    try:
        return MatcherSpec.model_validate_json(raw)
    except ValidationError:
        logger.warning("unreadable matcher_json on a rule: %r", raw)
        return None


def matcher_of(rule: AgentRule) -> MatcherSpec | None:
    if rule.matcher_json in (None, "", "null"):
        return None
    return _read_matcher(rule.matcher_json)


def changed_by(run: JudgedRun | PathRun) -> list[str]:
    try:
        loaded = json.loads(run.changed_paths_json or "[]")
    except json.JSONDecodeError:
        logger.warning("unreadable changed_paths_json on run %s", run.id, exc_info=True)
        return []
    if not isinstance(loaded, list):  # py-org: allow-isinstance — stored JSON list
        return []
    return [item for item in loaded if isinstance(item, str)]  # py-org: allow-isinstance


class MatchRead:
    """What the rules of one Rules read share, owned by that read and gone with it.

    Over ``past`` runs it answers from what was kept when each ended. Without it, as
    when a run that is ending is settled, it reads the run's own transcript, one run
    at a time: a cache of every transcript of a read was 8.6 GB on live data.
    """

    def __init__(self, past: PastRuns | None = None) -> None:
        self._past = past
        self._run_id = ""
        self._facts: TranscriptFacts | None = None
        self._tools: list[McpToolCall] | None = None
        self._path_runs: dict[str, list[PathRun]] | None = None
        self._calls_began: list[datetime | None] = []

    def _turn_to(self, run: JudgedRun) -> None:
        if run.id != self._run_id:
            self._run_id = run.id
            self._facts = None
            self._tools = None

    def session_of(self, run: JudgedRun) -> Session | None:
        return self._past.session if self._past is not None else session_of(cast(AgentRun, run))

    def facts(self, run: JudgedRun) -> RunFacts | None:
        """What ``run`` did; None for a past run whose record is missing or unreadable."""
        if self._past is not None:
            return self._past.facts(run)
        self._turn_to(run)
        if self._facts is None:
            self._facts = TranscriptFacts(lambda: stdout_of(cast(AgentRun, run)))
        return self._facts

    def tool_rows(
        self, session: Session | None, run: JudgedRun
    ) -> Sequence[McpToolCall] | Sequence[ToolUse]:
        if self._past is not None:
            return self._past.tools(run)
        if session is None:
            return []
        self._turn_to(run)
        if self._tools is None:
            self._tools = list(
                session.exec(select(McpToolCall).where(McpToolCall.run_id == run.id)).all()
            )
        return self._tools

    def ran_a_shell(self, run: JudgedRun) -> bool:
        if self._past is not None:
            return self._past.ran_a_shell(run)
        return any(
            row.tool_name in SHELL_TOOLS or row.tool_name.endswith("Bash")
            for row in self.tool_rows(self.session_of(run), run)
        )

    def calls_began(self, session: Session) -> datetime | None:
        """When tool calls began to be recorded: a run before it cannot be asked which it made."""
        if not self._calls_began:
            first = session.exec(select(func.min(McpToolCall.created_at))).one()
            self._calls_began.append(comparable_utc(first) if first else None)
        return self._calls_began[0]

    def siblings(self, session: Session, run: JudgedRun) -> list[PathRun]:
        """Runs that shared this one's worktree while it ran."""
        if not run.start_repo_path:
            return []
        if self._path_runs is None:
            self._path_runs = _load_path_runs(session)
        return [row for row in self._path_runs.get(run.start_repo_path, []) if _overlaps(run, row)]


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


def ticket_siblings(session: Session, run: JudgedRun) -> list[PathRun]:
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


def written_names(run: JudgedRun, read: MatchRead) -> set[str]:
    """Transcript writes, plus the repo-relative name of an absolute write."""
    facts = read.facts(run)
    written = set(facts.written) if facts is not None else set()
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
    run: JudgedRun, read: MatchRead, siblings: list[PathRun] | None = None
) -> list[str]:
    recorded = changed_by(run)
    session = read.session_of(run)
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


def _files(run: JudgedRun, read: MatchRead) -> MatchOutcome:
    if run.changed_paths_recorded_at is None:
        return MatchOutcome.UNJUDGEABLE
    attributed = attributed_paths(run, read)
    if crossed_paths(run.agent_id, attributed):
        return MatchOutcome.BROKE
    return MatchOutcome.CLEAN


def _guard(guard: str, facts: RunFacts, run: JudgedRun, read: MatchRead) -> MatchOutcome:
    if facts.empty and not read.ran_a_shell(run):
        return MatchOutcome.UNJUDGEABLE
    if guard in SHELL_GUARDS and facts.breaks(RuntimeGuard(guard)):
        return MatchOutcome.BROKE
    return MatchOutcome.CLEAN


def _stage_report(run: JudgedRun, facts: RunFacts) -> MatchOutcome:
    if run.stage_key in CHAT_SURFACE_STAGE_KEYS or facts.empty:
        return MatchOutcome.UNJUDGEABLE
    return MatchOutcome.CLEAN if facts.has_report else MatchOutcome.BROKE


_BACKGROUND_OUTCOME = {
    BackgroundWork.UNREPORTED: MatchOutcome.UNJUDGEABLE,
    BackgroundWork.ENDED: MatchOutcome.CLEAN,
    BackgroundWork.RUNNING: MatchOutcome.BROKE,
}


def called_tool(session: Session | None, run: JudgedRun, tool: str, read: MatchRead) -> bool:
    """Whether ``run`` made a call to ``tool`` that was let through and did not fail."""
    return any(
        row.tool_name.endswith(tool) and row.decision not in _DENIED_DECISIONS
        for row in read.tool_rows(session, run)
    )


def _required_tool(spec: MatcherSpec, run: JudgedRun, read: MatchRead) -> MatchOutcome:
    called = called_tool(read.session_of(run), run, spec.tool, read)
    return MatchOutcome.CLEAN if called else MatchOutcome.BROKE


def match_rule(rule: AgentRule, run: JudgedRun, read: MatchRead | None = None) -> str:
    """Whether ``run`` broke ``rule``. Pass one ``read`` when judging many."""
    read = read or MatchRead()
    spec = matcher_of(rule)
    facts = read.facts(run) if spec is not None else None
    if spec is None or facts is None:
        return MatchOutcome.UNJUDGEABLE
    try:
        return _outcome(spec, facts, run, read)
    except UnreadableDigest:  # silent-ok: PastRuns logged it and counts the run as unmeasured
        return MatchOutcome.UNJUDGEABLE


def _outcome(spec: MatcherSpec, facts: RunFacts, run: JudgedRun, read: MatchRead) -> MatchOutcome:
    if spec.kind is MatcherKind.FILES:
        return _files(run, read)
    if spec.kind is MatcherKind.REQUIRED_TOOL:
        return _required_tool(spec, run, read)
    if spec.guard == RuntimeGuard.STAGE_REPORT:
        return _stage_report(run, facts)
    if spec.guard == RuntimeGuard.BACKGROUND_WORK:
        return _BACKGROUND_OUTCOME[facts.background]
    return _guard(spec.guard, facts, run, read)
