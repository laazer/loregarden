"""How one run stands against one operator check.

The Rules tab counts past runs with `broken_by` and `run_rule_check_settlement`
settles a run with it, so a count and a verdict cannot disagree.
"""

from __future__ import annotations

import json
import logging

from loregarden.agents.rule_command_guard import Walk, first_break, nothing_on_disk
from loregarden.models.domain import AgentRun, comparable_utc
from loregarden.models.domain.agent_rules_tables import AgentRunRuleChecks, RuleCheckKind
from loregarden.services.agent_rules.check_spec import CheckSpec, forbidden
from loregarden.services.agent_rules.checks import given_checks
from loregarden.services.agent_rules.matcher import (
    MatchOutcome,
    MatchRead,
    PathRun,
    attributed_paths,
    called_tool,
    changed_by,
    session_of,
    ticket_siblings,
    written_names,
)
from sqlmodel import Session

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


def _files(spec: CheckSpec, run: AgentRun, read: MatchRead, settling: bool) -> list[str] | None:
    if run.changed_paths_recorded_at is None:
        return None
    session = session_of(run)
    siblings = ticket_siblings(session, run) if settling and session is not None else None
    restored = _restored(run)
    paths = attributed_paths(run, read, siblings)
    if siblings and session is not None:
        paths = [*paths, *_nobodys(spec, run, siblings, session, set(paths))]
    return forbidden(spec, [path for path in paths if path not in restored])


def _nobodys(
    spec: CheckSpec, run: AgentRun, siblings: list[PathRun], session: Session, known: set[str]
) -> list[str]:
    """Forbidden files that lanes sharing a checkout each leave to the other.

    A file a lane changed from its shell is in every lane's record and in no
    lane's edits. When each of them was kept from changing it, one of them broke
    the rule, and dropping it from all of them would pass it.
    """
    found: list[str] = []
    for path in forbidden(spec, [path for path in changed_by(run) if path not in known]):
        lanes = [
            other
            for sibling in siblings
            if path in changed_by(sibling) and (other := session.get(AgentRun, sibling.id))
        ]
        if not any(path in written_names(lane, MatchRead()) for lane in lanes) and all(
            _keeps_from(session, lane, path) for lane in lanes
        ):
            found.append(path)
    return found


def _keeps_from(session: Session, run: AgentRun, path: str) -> bool:
    return any(
        check.spec is not None
        and check.spec.kind is RuleCheckKind.FILES
        and forbidden(check.spec, [path])
        for check in given_checks(session, run)
    )


def _commands(spec: CheckSpec, run: AgentRun, read: MatchRead) -> list[str] | None:
    """Every command issued counts, a refused one too: the agent broke the rule."""
    parsed = read.parsed(run)
    if parsed.empty:
        return None
    walk = Walk(run.start_repo_path, nothing_on_disk)
    broken: list[str] = []
    here = run.start_repo_path
    for _call, command in parsed.commands:
        # Whether a shell stays where a `cd` left it is the CLI's own affair, and the
        # record does not say. A `cd` into a throwaway repository gets the benefit.
        if found := first_break(walk, spec.patterns, command, here):
            broken.append(found.command)
        here = walk.left_in or run.start_repo_path
    return broken


def _required_tools(
    spec: CheckSpec, run: AgentRun, read: MatchRead, settling: bool
) -> list[str] | None:
    session = session_of(run)
    if session is None:
        return None
    # Calls were not always recorded. They are now, so a run that just ended can be asked.
    recording_since = None if settling else read.calls_began(session)
    if recording_since and run.started_at and comparable_utc(run.started_at) < recording_since:
        return None
    return [tool for tool in spec.patterns if not called_tool(session, run, tool, read)]


def broken_by(
    spec: CheckSpec, run: AgentRun, read: MatchRead | None = None, *, settling: bool = False
) -> list[str] | None:
    """What of ``run`` breaks ``spec``: files, commands, or tools never called.

    Empty when nothing does; None when the run left no record to judge.
    ``settling`` judges a run that has just ended, by its own ticket's runs alone.
    Pass one ``read`` when judging many.
    """
    read = read or MatchRead()
    if spec.kind is RuleCheckKind.FILES:
        return _files(spec, run, read, settling)
    if spec.kind is RuleCheckKind.COMMANDS:
        return _commands(spec, run, read)
    return _required_tools(spec, run, read, settling)


def check_outcome(spec: CheckSpec, run: AgentRun, read: MatchRead) -> MatchOutcome:
    broken = broken_by(spec, run, read)
    if broken is None:
        return MatchOutcome.UNJUDGEABLE
    return MatchOutcome.BROKE if broken else MatchOutcome.CLEAN
