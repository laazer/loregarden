"""How one run stands against one operator check.

The Rules tab counts past runs with `broken_by` and `run_rule_check_settlement`
settles a run with it, so a count and a verdict cannot disagree.
"""

from __future__ import annotations

import json
import logging

from loregarden.agents.rule_command_guard import Walk, broken_pattern, nothing_on_disk
from loregarden.models.domain import AgentRun, comparable_utc
from loregarden.models.domain.agent_rules_tables import AgentRunRuleChecks, RuleCheckKind
from loregarden.services.agent_rules.check_spec import CheckSpec, forbidden
from loregarden.services.agent_rules.matcher import (
    MatchOutcome,
    attributed_paths,
    called_tool,
    first_tool_call_at,
    parsed_transcript,
    session_of,
    ticket_siblings,
)

logger = logging.getLogger(__name__)


def _restored(run: AgentRun) -> set[str]:
    session = session_of(run)
    row = session.get(AgentRunRuleChecks, run.id) if session is not None else None
    if row is None:
        return set()
    try:
        return set(json.loads(row.restored_paths_json))
    except (json.JSONDecodeError, TypeError):
        logger.warning("unreadable restored paths on run %s", run.id, exc_info=True)
        return set()


def _files(spec: CheckSpec, run: AgentRun, settling: bool) -> list[str] | None:
    if run.changed_paths_recorded_at is None:
        return None
    session = session_of(run)
    siblings = ticket_siblings(session, run) if settling and session is not None else None
    restored = _restored(run)
    paths = [path for path in attributed_paths(run, siblings) if path not in restored]
    return forbidden(spec, paths)


def _commands(spec: CheckSpec, run: AgentRun) -> list[str] | None:
    """Every command issued counts, a refused one too: the agent broke the rule."""
    parsed = parsed_transcript(run)
    if parsed.empty:
        return None
    walk = Walk(run.start_repo_path, nothing_on_disk)
    return [
        command
        for _call, command in parsed.commands
        if broken_pattern(walk, spec.patterns, command, run.start_repo_path)
    ]


def _required_tools(spec: CheckSpec, run: AgentRun, settling: bool) -> list[str] | None:
    session = session_of(run)
    if session is None:
        return None
    # Calls were not always recorded. They are now, so a run that just ended can be asked.
    recording_since = None if settling else first_tool_call_at(session)
    if recording_since and run.started_at and comparable_utc(run.started_at) < recording_since:
        return None
    return [tool for tool in spec.patterns if not called_tool(session, run, tool)]


def broken_by(spec: CheckSpec, run: AgentRun, *, settling: bool = False) -> list[str] | None:
    """What of ``run`` breaks ``spec``: files, commands, or tools never called.

    Empty when nothing does; None when the run left no record to judge.
    ``settling`` judges a run that has just ended, by its own ticket's runs alone.
    """
    if spec.kind is RuleCheckKind.FILES:
        return _files(spec, run, settling)
    if spec.kind is RuleCheckKind.COMMANDS:
        return _commands(spec, run)
    return _required_tools(spec, run, settling)


def check_outcome(spec: CheckSpec, run: AgentRun) -> MatchOutcome:
    broken = broken_by(spec, run)
    if broken is None:
        return MatchOutcome.UNJUDGEABLE
    return MatchOutcome.BROKE if broken else MatchOutcome.CLEAN
