"""An agent's ended runs, and what each did, without opening a transcript.

`agent_run_digests` holds what each run did. A run whose digest is missing, of
another version or unreadable has no facts: it is counted in `unmeasured` and no
rule is judged on it, since a run nobody could read has not kept a rule.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from functools import cached_property, lru_cache
from typing import NamedTuple

from loregarden.agents.executors.read_paths import CLAUDE_SHELL_TOOL
from loregarden.agents.guard_coverage import RuntimeGuard
from loregarden.models.domain import AgentRun, McpToolCall
from loregarden.models.domain.run_digest_tables import AgentRunDigest, BackgroundWork
from loregarden.models.domain.status_groups import TERMINAL_RUN_STATUSES
from loregarden.services.agent_rules.guard_judging import guard_version
from loregarden.services.agent_rules.run_digest import (
    DIGEST_VERSION,
    RunFacts,
    ShellCall,
    breaks_guard,
)
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select as sa_select
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: Runs whose commands are held at once. The commands of every run are 108 MB.
_COMMANDS_AT_ONCE = 200

_WRITTEN = TypeAdapter(frozenset[str])
_GUARDS = TypeAdapter(dict[str, tuple[str, bool]])
_CALLS = TypeAdapter(list[tuple[str, bool]])

# The same few texts stand on thousands of runs.
_read_written = lru_cache(maxsize=4096)(_WRITTEN.validate_json)
read_guards = lru_cache(maxsize=256)(_GUARDS.validate_json)


#: What each CLI calls its shell when it asks to use it.
SHELL_TOOLS = frozenset({CLAUDE_SHELL_TOOL, "Shell", "shell"})


class UnreadableDigest(ValueError):  # noqa: N818 — reads as the condition
    """A run's kept commands cannot be read, so nothing can be said about them."""


class PastRun(NamedTuple):
    """The columns of an ended run that a rule or its report asks about.

    All of them are in `ix_agent_runs_rule_reads`. Mapped runs would do, but building
    12,000 of them, each with 58 columns left unloaded, was 40% of the agents index.
    """

    id: str
    agent_id: str
    stage_key: str
    start_repo_path: str
    started_at: datetime | None
    finished_at: datetime | None
    changed_paths_recorded_at: datetime | None
    changed_paths_json: str
    run_code: str
    ticket_id: str | None


#: A run as it is judged: one that is ending, or one read among many.
JudgedRun = AgentRun | PastRun


class ToolUse(NamedTuple):
    tool_name: str
    decision: str


class StoredFacts(NamedTuple):
    """One run's facts as they were kept when it ended."""

    empty: bool
    has_report: bool
    stopped_by_check: bool
    background: BackgroundWork
    written: frozenset[str]
    judged: dict[str, tuple[str, bool]]
    read_calls: Callable[[], list[ShellCall]]
    version_of: Callable[[RuntimeGuard], str]

    @property
    def calls(self) -> list[ShellCall]:
        return self.read_calls()

    def breaks(self, guard: RuntimeGuard) -> bool:
        kept = self.judged.get(guard.value)
        if kept is not None and kept[0] == self.version_of(guard):
            return kept[1]
        return breaks_guard(guard, self.calls)


class PastRuns:
    """The ended runs of ``slugs`` for one Rules read, newest first, gone with it.

    ``newest`` reads only that many of them.
    """

    def __init__(self, session: Session, slugs: Sequence[str], newest: int | None = None) -> None:
        self.session = session
        self._slugs = slugs
        self._newest = newest
        #: Runs a rule was asked of and could not be judged for want of a digest.
        self.unmeasured: set[str] = set()
        self._versions: dict[RuntimeGuard, str] = {}
        self._commands: dict[str, str] = {}
        self._calls: tuple[str, list[ShellCall]] = ("", [])

    @cached_property
    def runs(self) -> list[PastRun]:
        columns = AgentRun.__table__.c
        return [
            PastRun(*row)
            for row in self.session.execute(
                sa_select(*(columns[name] for name in PastRun._fields))
                .where(columns.agent_id.in_(self._slugs))
                .where(columns.status.in_(tuple(TERMINAL_RUN_STATUSES)))
                .order_by(columns.started_at.desc())
                .limit(self._newest)
            )
        ]

    @cached_property
    def _positions(self) -> dict[str, int]:
        return {run.id: index for index, run in enumerate(self.runs)}

    @cached_property
    def _facts(self) -> dict[str, StoredFacts]:
        rows = self.session.execute(
            sa_select(
                col(AgentRunDigest.run_id),
                col(AgentRunDigest.empty),
                col(AgentRunDigest.has_report),
                col(AgentRunDigest.stopped_by_check),
                col(AgentRunDigest.background),
                col(AgentRunDigest.written_json),
                col(AgentRunDigest.guards_json),
            )
            .join(AgentRun, col(AgentRun.id) == col(AgentRunDigest.run_id))
            .where(col(AgentRun.agent_id).in_(self._slugs))
            .where(col(AgentRunDigest.digest_version) == DIGEST_VERSION)
        ).all()
        found: dict[str, StoredFacts] = {}
        for run_id, empty, has_report, stopped, background, written, guards in rows:
            try:
                found[run_id] = StoredFacts(
                    empty,
                    has_report,
                    stopped,
                    background,
                    _read_written(written),
                    read_guards(guards),
                    lambda run_id=run_id: self._calls_of(run_id),
                    self._version,
                )
            except ValidationError:
                logger.warning("the digest of run %s cannot be read", run_id, exc_info=True)
        return found

    def _version(self, guard: RuntimeGuard) -> str:
        if guard not in self._versions:
            self._versions[guard] = guard_version(guard)
        return self._versions[guard]

    def facts(self, run: JudgedRun) -> RunFacts | None:
        """What ``run`` did, or None when that is not known."""
        found = self._facts.get(run.id)
        if found is None:
            self.unmeasured.add(run.id)
        return found

    def _calls_of(self, run_id: str) -> list[ShellCall]:
        """One run's at a time: every rule is judged on a run before the next run."""
        if run_id != self._calls[0]:
            self._calls = (run_id, self._read_calls(run_id))
        return self._calls[1]

    def _read_calls(self, run_id: str) -> list[ShellCall]:
        if run_id not in self._commands:
            start = self._positions[run_id]
            wanted = [run.id for run in self.runs[start : start + _COMMANDS_AT_ONCE]]
            self._commands = dict(
                self.session.exec(
                    select(AgentRunDigest.run_id, AgentRunDigest.commands_json).where(
                        col(AgentRunDigest.run_id).in_(wanted)
                    )
                ).all()
            )
        try:
            return [ShellCall(*call) for call in _CALLS.validate_json(self._commands[run_id])]
        except (KeyError, ValidationError) as exc:
            logger.warning("the commands of run %s cannot be read", run_id, exc_info=True)
            self.unmeasured.add(run_id)
            raise UnreadableDigest(run_id) from exc

    @cached_property
    def _tools(self) -> dict[str, list[ToolUse]]:
        used: dict[str, list[ToolUse]] = {}
        for run_id, tool_name, decision in self.session.exec(
            select(McpToolCall.run_id, McpToolCall.tool_name, McpToolCall.decision)
            .join(AgentRun, col(AgentRun.id) == col(McpToolCall.run_id))
            .where(col(AgentRun.agent_id).in_(self._slugs))
            .distinct()
        ).all():
            used.setdefault(run_id, []).append(ToolUse(tool_name, decision))
        return used

    def tools(self, run: JudgedRun) -> list[ToolUse]:
        """The tools ``run`` called, each with how it was answered."""
        return self._tools.get(run.id, [])

    @cached_property
    def _shells(self) -> set[str]:
        return set(
            self.session.exec(
                select(McpToolCall.run_id)
                .where(
                    col(McpToolCall.tool_name).in_(SHELL_TOOLS)
                    | col(McpToolCall.tool_name).op("GLOB")("*Bash")
                )
                .distinct()
            ).all()
        )

    def ran_a_shell(self, run: JudgedRun) -> bool:
        return run.id in self._shells

    def __iter__(self) -> Iterator[PastRun]:
        return iter(self.runs)
