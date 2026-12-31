"""The facts of one run that its agent's rules are judged on.

Read from the transcript of a run that is ending (`TranscriptFacts`), or from the
row kept when it ended (`past_runs.StoredFacts`). Both answer the same questions,
so a rule is judged the same way against either.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from functools import cached_property
from typing import NamedTuple, Protocol

from loregarden.agents.guard_coverage import RuntimeGuard
from loregarden.models.domain.run_digest_tables import BackgroundWork
from loregarden.services.agent_rules.guard_judging import (
    SHELL_GUARDS,
    guard_denial,
    guard_version,
)
from loregarden.services.agent_rules.transcript import scan_transcript
from loregarden.services.sandbox_endpoint import SandboxMcpUrlError
from loregarden.services.stages.stage_report import parse_stage_report
from pydantic import BaseModel, Field, ValidationError

logger = logging.getLogger(__name__)

#: Raise it when what is read out of a transcript changes: every kept digest is then
#: read again, and is not measured until it has been.
DIGEST_VERSION = 1


#: How `rule_command_guard` opens what it tells an agent it has stopped.
CHECK_REFUSAL = "Blocked by a rule set in Agent Studio"


class ShellCall(NamedTuple):
    command: str
    #: The transcript says it did not run.
    refused: bool


class RunFacts(Protocol):
    """What a rule may ask of a run."""

    @property
    def empty(self) -> bool: ...

    @property
    def has_report(self) -> bool: ...

    @property
    def stopped_by_check(self) -> bool: ...

    @property
    def background(self) -> BackgroundWork: ...

    @property
    def written(self) -> frozenset[str]: ...

    @property
    def calls(self) -> list[ShellCall]: ...

    def breaks(self, guard: RuntimeGuard) -> bool: ...


def breaks_guard(guard: RuntimeGuard, calls: list[ShellCall]) -> bool:
    """Whether a command that ran is one ``guard`` refuses."""
    return any(not call.refused and guard_denial(guard, call.command) for call in calls)


class _BackgroundTask(BaseModel):
    status: str = ""


class _BackgroundTasksEvent(BaseModel):
    type: str = ""
    subtype: str = ""
    tasks: list[_BackgroundTask] = Field(default_factory=list)


def _background_work(stdout: str) -> BackgroundWork:
    last = BackgroundWork.UNREPORTED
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
            running = any(task.status == BackgroundWork.RUNNING for task in event.tasks)
            last = BackgroundWork.RUNNING if running else BackgroundWork.ENDED
    return last


class TranscriptFacts:
    """A run's facts, each read from its transcript when first asked for."""

    def __init__(self, read_stdout: Callable[[], str]) -> None:
        self._read_stdout = read_stdout

    @cached_property
    def _stdout(self) -> str:
        return self._read_stdout()

    @cached_property
    def _scanned(self) -> tuple[list[ShellCall], frozenset[str]]:
        commands, denied, written = scan_transcript(self._stdout)
        calls = [ShellCall(command, bool(call) and call in denied) for call, command in commands]
        return calls, frozenset(written)

    @property
    def empty(self) -> bool:
        return not self._stdout

    @cached_property
    def has_report(self) -> bool:
        return parse_stage_report(self._stdout) is not None

    @cached_property
    def stopped_by_check(self) -> bool:
        return CHECK_REFUSAL in self._stdout

    @cached_property
    def background(self) -> BackgroundWork:
        return _background_work(self._stdout)

    @property
    def written(self) -> frozenset[str]:
        return self._scanned[1]

    @property
    def calls(self) -> list[ShellCall]:
        return self._scanned[0]

    def breaks(self, guard: RuntimeGuard) -> bool:
        return breaks_guard(guard, self.calls)


def judged_guards(calls: list[ShellCall]) -> str:
    """`{guard: [version, broke]}` for every guard this process can judge by."""
    judged: dict[str, tuple[str, bool]] = {}
    for guard in SHELL_GUARDS:
        try:
            judged[guard.value] = (guard_version(guard), breaks_guard(guard, calls))
        except SandboxMcpUrlError as exc:
            # Left out, so a read judges it from the commands instead of believing it.
            logger.warning("%s is not judged for this run yet: %s", guard.value, exc)
    return json.dumps(judged)


def digest_values(stdout: str) -> dict[str, str | int | bool]:
    """The `agent_run_digests` row for a transcript as it is stored, but for its run."""
    facts = TranscriptFacts(lambda: stdout)
    return {
        "digest_version": DIGEST_VERSION,
        "empty": facts.empty,
        "has_report": facts.has_report,
        "stopped_by_check": facts.stopped_by_check,
        "background": facts.background.value,
        "written_json": json.dumps(sorted(facts.written)),
        "guards_json": judged_guards(facts.calls),
        "commands_json": json.dumps([[c.command, c.refused] for c in facts.calls]),
    }
