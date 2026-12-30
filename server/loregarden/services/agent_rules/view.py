"""On-read Rules payloads: labels, gaps, breaks, and index counts."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime

from loregarden.agents.executors.approval_scope import (
    BRANCH_TRIAGE_STAGE_KEY,
    HOME_CHAT_STAGE_KEY,
)
from loregarden.agents.guard_coverage import LaunchPath, RuntimeGuard, guard_gap
from loregarden.models.domain import (
    AgentRule,
    AgentRun,
    CliAdapter,
    StudioAgent,
    Ticket,
    Workspace,
    comparable_utc,
    utcnow,
)
from loregarden.models.domain.agent_rules_tables import AgentRuleSourceKind
from loregarden.models.domain.status_groups import TERMINAL_RUN_STATUSES
from loregarden.services.agent_rules.fill import chat_only_embed_texts, fill_missing
from loregarden.services.agent_rules.matcher import (
    MatcherKind,
    MatcherSpec,
    MatchOutcome,
    MatchRead,
    commands_of,
    guard_denial,
    match_rule,
    stdout_of,
)
from loregarden.services.provider_fallback import parse_chain
from pydantic import BaseModel, Field, ValidationError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

_CHAT_SLUGS = frozenset({"triage"})


class FallbackGap(BaseModel):
    adapter: str
    reason: str


class AgentRuleRow(BaseModel):
    id: str
    text: str
    stopped_by: str
    broken_label: str
    broken_count: int = 0
    measured_count: int = 0
    source_kind: str
    guard_key: str = ""
    reviewer_only: bool = False
    fallback_gaps: list[FallbackGap] = Field(default_factory=list)


class AgentRulesPayload(BaseModel):
    own_rules: list[AgentRuleRow]
    every_agent_rules: list[AgentRuleRow]


class AgentRuleBreakRun(BaseModel):
    run_id: str
    run_code: str
    finished_at: str
    did: str
    href: str | None
    link_label: str | None


class AgentRuleBreaksPayload(BaseModel):
    runs: list[AgentRuleBreakRun]


class AgentRulesNotFound(LookupError):  # noqa: N818 — reads as the condition
    """The agent or rule named by a Rules read is not there."""


def _workspace(session: Session) -> Workspace | None:
    named = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
    return named or session.exec(select(Workspace)).first()


def _agent(session: Session, slug: str) -> StudioAgent:
    agent = session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).first()
    if agent is None:
        raise AgentRulesNotFound(f"Studio agent not found: {slug}")
    return agent


def _adapters(workspace: Workspace | None) -> list[CliAdapter]:
    names: list[str] = []
    if workspace and workspace.cli_adapter:
        names.append(workspace.cli_adapter)
    if workspace:
        names.extend(entry.adapter.value for entry in parse_chain(workspace))
    adapters: list[CliAdapter] = []
    seen: set[str] = set()
    for name in names:
        if name in seen:
            continue
        seen.add(name)
        try:
            adapters.append(CliAdapter(name))
        except ValueError:
            logger.warning("unknown cli adapter %r on workspace", name)
    return adapters


def _paths_for(slug: str) -> list[LaunchPath]:
    paths = [LaunchPath.STAGE]
    if slug in _CHAT_SLUGS:
        paths.append(LaunchPath.CHAT)
    return paths


def _gaps(rule: AgentRule, slug: str, adapters: list[CliAdapter]) -> list[FallbackGap]:
    if rule.source_kind != AgentRuleSourceKind.GUARD or not rule.guard_key:
        return []
    try:
        guard = RuntimeGuard(rule.guard_key)
    except ValueError:
        logger.warning("unknown guard_key %r", rule.guard_key)
        return []
    gaps: list[FallbackGap] = []
    seen: set[str] = set()
    for adapter in adapters:
        reasons = [
            guard_gap(guard, path, adapter)
            for path in _paths_for(slug)
            if guard_gap(guard, path, adapter)
        ]
        if not reasons or adapter.value in seen:
            continue
        seen.add(adapter.value)
        gaps.append(FallbackGap(adapter=adapter.value, reason=reasons[0]))
    return gaps


def _ended_runs(session: Session, slugs: Sequence[str]) -> Iterator[AgentRun]:
    """These agents' ended runs, one at a time, each let go before the next is loaded.

    Judge a run while it is the current one; keep what was decided, never the run.
    The live transcripts are 8.6 GB together and no single one passes 4 MB, so a
    list of runs here is the difference between a page and a machine out of memory.
    """
    run_ids = session.exec(
        select(AgentRun.id)
        .where(col(AgentRun.agent_id).in_(slugs))
        .where(col(AgentRun.status).in_(tuple(TERMINAL_RUN_STATUSES)))
    ).all()
    for run_id in run_ids:
        run = session.get(AgentRun, run_id)
        if run is None:
            continue
        yield run
        # The session may still hold the row; it must not hold the transcript.
        session.expire(run, ["stdout"])


@dataclass
class _Tally:
    """How one rule fared over the runs seen so far."""

    judged: int = 0
    broke: int = 0

    def add(self, outcome: str) -> None:
        if outcome == MatchOutcome.UNJUDGEABLE:
            return
        self.judged += 1
        if outcome == MatchOutcome.BROKE:
            self.broke += 1

    @property
    def label(self) -> str:
        return f"{self.broke} of {self.judged} runs" if self.judged else "Not measured"


def _measure(session: Session, slug: str, rules: list[AgentRule]) -> dict[str, _Tally]:
    tallies = {rule.id: _Tally() for rule in rules}
    read = MatchRead()
    for run in _ended_runs(session, [slug]):
        for rule in rules:
            tallies[rule.id].add(match_rule(rule, run, read))
    return tallies


def _row(rule: AgentRule, tally: _Tally, slug: str, adapters: list[CliAdapter]) -> AgentRuleRow:
    return AgentRuleRow(
        id=rule.id,
        text=rule.text,
        stopped_by=rule.stopped_by,
        broken_label=tally.label,
        broken_count=tally.broke,
        measured_count=tally.judged,
        source_kind=str(rule.source_kind),
        guard_key=rule.guard_key,
        reviewer_only=rule.reviewer_only,
        fallback_gaps=_gaps(rule, slug, adapters),
    )


def _every_agent_rules_for(session: Session, slug: str) -> list[AgentRule]:
    every = list(session.exec(select(AgentRule).where(AgentRule.every_agent == True)).all())  # noqa: E712
    if slug in _CHAT_SLUGS:
        return every
    chat_only = chat_only_embed_texts()
    return [
        rule
        for rule in every
        if not (
            rule.source_kind == AgentRuleSourceKind.EVERY_AGENT_EMBED and rule.text in chat_only
        )
    ]


def agent_rules_view(session: Session, slug: str) -> AgentRulesPayload:
    fill_missing(session)
    _agent(session, slug)
    own = list(
        session.exec(
            select(AgentRule)
            .where(AgentRule.every_agent == False)  # noqa: E712
            .where(AgentRule.agent_slug == slug)
        ).all()
    )
    every = _every_agent_rules_for(session, slug)
    tallies = _measure(session, slug, own + every)
    adapters = _adapters(_workspace(session))
    return AgentRulesPayload(
        own_rules=[_row(rule, tallies[rule.id], slug, adapters) for rule in own],
        every_agent_rules=[_row(rule, tallies[rule.id], slug, adapters) for rule in every],
    )


def _rule_for(session: Session, slug: str, rule_id: str) -> AgentRule:
    rule = session.get(AgentRule, rule_id)
    if rule is None:
        raise AgentRulesNotFound(f"Rule not found: {rule_id}")
    if not rule.every_agent and rule.agent_slug != slug:
        raise AgentRulesNotFound(f"Rule not found: {rule_id}")
    return rule


def _matcher_of(rule: AgentRule) -> MatcherSpec | None:
    if rule.matcher_json in (None, "", "null"):
        return None
    try:
        return MatcherSpec.model_validate_json(rule.matcher_json)
    except ValidationError:
        logger.warning("unreadable matcher on rule %s", rule.id, exc_info=True)
        return None


def _files_did(run: AgentRun) -> str:
    paths: list[str] = []
    try:
        loaded = json.loads(run.changed_paths_json or "[]")
        paths = [item for item in loaded if isinstance(item, str)]  # py-org: allow-isinstance
    except json.JSONDecodeError:
        logger.warning("unreadable changed_paths on run %s", run.id, exc_info=True)
    path = paths[0] if paths else ""
    return f"Changed {path}" if path else "Changed a file"


def _command_did(spec: MatcherSpec, run: AgentRun) -> str:
    if spec.guard == RuntimeGuard.STAGE_REPORT:
        return "Ended with no stage report"
    if spec.guard == RuntimeGuard.BACKGROUND_WORK:
        return "Ended while a started command still ran"
    for _tool_id, command in commands_of(stdout_of(run)):
        if spec.guard and guard_denial(spec.guard, command):
            return f"Ran {command}"
        if not spec.guard:
            return f"Ran {command}"
    return "Ran a forbidden command"


def _did(rule: AgentRule, run: AgentRun) -> str:
    spec = _matcher_of(rule)
    if spec is None:
        return run.run_code
    if spec.kind is MatcherKind.FILES:
        return _files_did(run)
    if spec.kind is MatcherKind.REQUIRED_TOOL:
        return f"Did not call {spec.tool}"
    return _command_did(spec, run)


def _link(session: Session, run: AgentRun) -> tuple[str | None, str | None]:
    if run.ticket_id:
        ticket = session.get(Ticket, run.ticket_id)
        label = ticket.title if ticket is not None else run.ticket_id
        return f"/tickets/{run.ticket_id}/timeline", label
    if run.stage_key == HOME_CHAT_STAGE_KEY:
        return "/chat", "Chat"
    if run.stage_key == BRANCH_TRIAGE_STAGE_KEY:
        return "/branch-triage", "Branch triage"
    return None, None


def _break_stamp(run: AgentRun) -> datetime:
    stamp = run.finished_at or run.started_at
    return comparable_utc(stamp if stamp is not None else utcnow())


def agent_rule_breaks(session: Session, slug: str, rule_id: str) -> AgentRuleBreaksPayload:
    fill_missing(session)
    _agent(session, slug)
    rule = _rule_for(session, slug, rule_id)
    broke: list[tuple[datetime, AgentRuleBreakRun]] = []
    read = MatchRead()
    for run in _ended_runs(session, [slug]):
        if match_rule(rule, run, read) != MatchOutcome.BROKE:
            continue
        href, label = _link(session, run)
        row = AgentRuleBreakRun(
            run_id=run.id,
            run_code=run.run_code,
            finished_at=run.finished_at.isoformat() if run.finished_at else "",
            did=_did(rule, run),
            href=href,
            link_label=label,
        )
        broke.append((_break_stamp(run), row))
    broke.sort(key=lambda stamped: stamped[0], reverse=True)
    return AgentRuleBreaksPayload(runs=[row for _stamp, row in broke])


def _unstopped(rule: AgentRule) -> bool:
    return rule.stopped_by in {"Nothing", "Path-scope settlement"} or rule.source_kind == (
        AgentRuleSourceKind.GUARD
    )


def _matchable(rule: AgentRule) -> bool:
    return rule.matcher_json not in (None, "", "null")


def agent_rule_break_index(session: Session) -> dict[str, int]:
    fill_missing(session)
    own_by_slug: dict[str, list[AgentRule]] = {}
    for row in session.exec(
        select(AgentRule).where(AgentRule.every_agent == False)  # noqa: E712
    ).all():
        own_by_slug.setdefault(row.agent_slug, []).append(row)
    counted: dict[str, list[AgentRule]] = {}
    for slug in session.exec(select(StudioAgent.slug)).all():
        rules = own_by_slug.get(slug, []) + _every_agent_rules_for(session, slug)
        counted[slug] = [rule for rule in rules if _unstopped(rule) and _matchable(rule)]
    counts = dict.fromkeys(counted, 0)
    read = MatchRead()
    for run in _ended_runs(session, [slug for slug, rules in counted.items() if rules]):
        for rule in counted[run.agent_id]:
            if match_rule(rule, run, read) == MatchOutcome.BROKE:
                counts[run.agent_id] += 1
    return counts
