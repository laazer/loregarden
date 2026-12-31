"""On-read Rules payloads: labels, gaps, breaks, and index counts."""

from __future__ import annotations

import json
import logging
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from loregarden.agents.executors.approval_scope import (
    BRANCH_TRIAGE_STAGE_KEY,
    HOME_CHAT_STAGE_KEY,
)
from loregarden.agents.guard_coverage import LaunchPath, RuntimeGuard, guard_gap
from loregarden.models.domain import (
    AgentRule,
    CliAdapter,
    StudioAgent,
    Ticket,
    Workspace,
    comparable_utc,
    utcnow,
)
from loregarden.models.domain.agent_rules_tables import (
    AgentRuleCheck,
    AgentRuleSourceKind,
    RuleBreakAction,
)
from loregarden.services.agent_rules.check_match import check_outcome
from loregarden.services.agent_rules.check_spec import CheckSpec
from loregarden.services.agent_rules.check_view import (
    STOPPED_BY_CHECK,
    UNREADABLE,
    CheckGap,
    RuleCheckView,
    check_gaps,
    read_check,
    what_broke,
)
from loregarden.services.agent_rules.checks import BUILT_IN_SOURCES, checks_for
from loregarden.services.agent_rules.fill import chat_only_embed_texts, fill_missing
from loregarden.services.agent_rules.guard_judging import guard_denial
from loregarden.services.agent_rules.matcher import (
    MatcherKind,
    MatcherSpec,
    MatchOutcome,
    MatchRead,
    match_rule,
    matcher_of,
)
from loregarden.services.agent_rules.past_runs import JudgedRun, PastRuns
from loregarden.services.provider_fallback import parse_chain
from pydantic import BaseModel, Field
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

_CHAT_SLUGS = frozenset({"triage"})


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
    fallback_gaps: list[CheckGap] = Field(default_factory=list)
    #: Whether the operator may put a check on it. The server's own guards and
    #: folder limits are not theirs to change.
    editable: bool = False
    check: RuleCheckView | None = None


class AgentRulesPayload(BaseModel):
    #: Where a check of each kind would not hold for this agent, for its form.
    check_gaps: dict[str, list[CheckGap]] = Field(default_factory=dict)
    own_rules: list[AgentRuleRow]
    every_agent_rules: list[AgentRuleRow]
    #: Ended runs no count here covers, because what they did is not recorded yet.
    unmeasured_runs: int = 0


class AgentRuleBreakIndex(BaseModel):
    #: By agent slug; None for an agent with ended runs, none of them measured.
    breaks: dict[str, int | None]
    #: Ended runs no count here covers, because what they did is not recorded yet.
    unmeasured_runs: int = 0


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


def known_agent(session: Session, slug: str) -> StudioAgent:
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


def _gaps(rule: AgentRule, slug: str, adapters: list[CliAdapter]) -> list[CheckGap]:
    if rule.source_kind != AgentRuleSourceKind.GUARD or not rule.guard_key:
        return []
    try:
        guard = RuntimeGuard(rule.guard_key)
    except ValueError:
        logger.warning("unknown guard_key %r", rule.guard_key)
        return []
    gaps: list[CheckGap] = []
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
        gaps.append(CheckGap(adapter=adapter.value, reason=reasons[0]))
    return gaps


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


@dataclass(frozen=True)
class _Held:
    """A rule as one agent has it, with the operator's check on it while that is on."""

    rule: AgentRule
    check: AgentRuleCheck | None = None
    spec: CheckSpec | None = None

    def outcome(self, run: JudgedRun, read: MatchRead) -> str:
        """By the operator's check while one is on, else by the matcher the rule came with."""
        if self.spec is None:
            return match_rule(self.rule, run, read)
        return check_outcome(self.spec, run, read)


def _held(rule: AgentRule, checks: dict[str, AgentRuleCheck]) -> _Held:
    check = checks.get(rule.id)
    on = check is not None and check.enabled
    return _Held(rule, check, read_check(check)[1] if check is not None and on else None)


def _measure(past: PastRuns, held: list[_Held]) -> dict[str, _Tally]:
    tallies = {one.rule.id: _Tally() for one in held}
    read = MatchRead(past)
    for run in past:
        for one in held:
            tallies[one.rule.id].add(one.outcome(run, read))
    return tallies


def _row(held: _Held, tally: _Tally, slug: str, adapters: list[CliAdapter]) -> AgentRuleRow:
    rule, check, spec = held.rule, held.check, held.spec
    stopped_by, gaps = rule.stopped_by, _gaps(rule, slug, adapters)
    if check is not None and check.enabled:
        stopped_by = STOPPED_BY_CHECK[check.on_break] if spec else UNREADABLE
        gaps = check_gaps(check.kind, chats=slug in _CHAT_SLUGS, in_chain=adapters)
        if spec is not None and spec.on_break is RuleBreakAction.RECORD:
            gaps = []  # it stops nothing anywhere, and counts everywhere
    return AgentRuleRow(
        id=rule.id,
        text=rule.text,
        stopped_by=stopped_by,
        broken_label=tally.label,
        broken_count=tally.broke,
        measured_count=tally.judged,
        source_kind=str(rule.source_kind),
        guard_key=rule.guard_key,
        reviewer_only=rule.reviewer_only,
        fallback_gaps=gaps,
        editable=rule.source_kind not in BUILT_IN_SOURCES,
        check=read_check(check)[0] if check is not None else None,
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


def _covering_every_agent(session: Session) -> set[str]:
    """Rules an operator's check holds every agent to, whoever's they were."""
    return set(
        session.exec(
            select(AgentRuleCheck.rule_id)
            .where(AgentRuleCheck.agent_slug == "")
            .where(col(AgentRuleCheck.enabled).is_(True))
        ).all()
    )


def rules_of(session: Session, slug: str) -> tuple[list[AgentRule], list[AgentRule]]:
    """The agent's own rules, and the ones it shares with every agent."""
    covering = _covering_every_agent(session)
    own = session.exec(
        select(AgentRule)
        .where(AgentRule.every_agent == False)  # noqa: E712
        .where(AgentRule.agent_slug == slug)
    ).all()
    shared = session.exec(
        select(AgentRule)
        .where(AgentRule.every_agent == False)  # noqa: E712
        .where(col(AgentRule.id).in_(covering))
    ).all()
    return (
        [rule for rule in own if rule.id not in covering],
        [*shared, *_every_agent_rules_for(session, slug)],
    )


def agent_rules_view(session: Session, slug: str) -> AgentRulesPayload:
    fill_missing(session)
    known_agent(session, slug)
    own_rules, every_rules = rules_of(session, slug)
    checks = checks_for(session, slug)
    own = [_held(rule, checks) for rule in own_rules]
    every = [_held(rule, checks) for rule in every_rules]
    past = PastRuns(session, [slug])
    tallies = _measure(past, own + every)
    adapters = _adapters(_workspace(session))
    return AgentRulesPayload(
        own_rules=[_row(one, tallies[one.rule.id], slug, adapters) for one in own],
        every_agent_rules=[_row(one, tallies[one.rule.id], slug, adapters) for one in every],
        check_gaps={
            kind.value: check_gaps(kind, chats=slug in _CHAT_SLUGS, in_chain=adapters)
            for kind in MatcherKind
        },
        unmeasured_runs=len(past.unmeasured),
    )


def agent_rule_row(session: Session, slug: str, rule: AgentRule) -> AgentRuleRow:
    """One rule as the tab lists it, with its past runs not counted.

    What a save answers with: the tab counts again when it next reads.
    """
    held = _held(rule, checks_for(session, slug))
    return _row(held, _Tally(), slug, _adapters(_workspace(session)))


def rule_for(session: Session, slug: str, rule_id: str) -> AgentRule:
    rule = session.get(AgentRule, rule_id)
    if rule is None:
        raise AgentRulesNotFound(f"Rule not found: {rule_id}")
    if (
        not rule.every_agent
        and rule.agent_slug != slug
        and rule.id not in _covering_every_agent(session)
    ):
        raise AgentRulesNotFound(f"Rule not found: {rule_id}")
    return rule


def _files_did(run: JudgedRun) -> str:
    paths: list[str] = []
    try:
        loaded = json.loads(run.changed_paths_json or "[]")
        paths = [item for item in loaded if isinstance(item, str)]  # py-org: allow-isinstance
    except json.JSONDecodeError:
        logger.warning("unreadable changed_paths on run %s", run.id, exc_info=True)
    path = paths[0] if paths else ""
    return f"Changed {path}" if path else "Changed a file"


def _command_did(spec: MatcherSpec, run: JudgedRun, read: MatchRead) -> str:
    if spec.guard == RuntimeGuard.STAGE_REPORT:
        return "Ended with no stage report"
    if spec.guard == RuntimeGuard.BACKGROUND_WORK:
        return "Ended while a started command still ran"
    facts = read.facts(run)
    for call in facts.calls if facts is not None else []:
        if not spec.guard or guard_denial(spec.guard, call.command):
            return f"Ran {call.command}"
    return "Ran a forbidden command"


def _did(rule: AgentRule, run: JudgedRun, read: MatchRead) -> str:
    spec = matcher_of(rule)
    if spec is None:
        return run.run_code
    if spec.kind is MatcherKind.FILES:
        return _files_did(run)
    if spec.kind is MatcherKind.REQUIRED_TOOL:
        return f"Did not call {spec.tool}"
    return _command_did(spec, run, read)


def _link(session: Session, run: JudgedRun) -> tuple[str | None, str | None]:
    if run.ticket_id:
        ticket = session.get(Ticket, run.ticket_id)
        label = ticket.title if ticket is not None else run.ticket_id
        return f"/tickets/{run.ticket_id}/timeline", label
    if run.stage_key == HOME_CHAT_STAGE_KEY:
        return "/chat", "Chat"
    if run.stage_key == BRANCH_TRIAGE_STAGE_KEY:
        return "/branch-triage", "Branch triage"
    return None, None


def break_row(session: Session, run: JudgedRun, did: str) -> AgentRuleBreakRun:
    href, label = _link(session, run)
    return AgentRuleBreakRun(
        run_id=run.id,
        run_code=run.run_code,
        finished_at=run.finished_at.isoformat() if run.finished_at else "",
        did=did,
        href=href,
        link_label=label,
    )


def _break_stamp(run: JudgedRun) -> datetime:
    stamp = run.finished_at or run.started_at
    return comparable_utc(stamp if stamp is not None else utcnow())


def agent_rule_breaks(session: Session, slug: str, rule_id: str) -> AgentRuleBreaksPayload:
    fill_missing(session)
    known_agent(session, slug)
    rule = rule_for(session, slug, rule_id)
    held = _held(rule, checks_for(session, slug))
    broke: list[tuple[datetime, AgentRuleBreakRun]] = []
    past = PastRuns(session, [slug])
    read = MatchRead(past)
    for run in past:
        if held.outcome(run, read) != MatchOutcome.BROKE:
            continue
        did = what_broke(held.spec, run, read) if held.spec else _did(rule, run, read)
        broke.append((_break_stamp(run), break_row(session, run, did)))
    broke.sort(key=lambda stamped: stamped[0], reverse=True)
    return AgentRuleBreaksPayload(runs=[row for _stamp, row in broke])


def _unstopped(rule: AgentRule) -> bool:
    return rule.stopped_by in {"Nothing", "Path-scope settlement"} or rule.source_kind == (
        AgentRuleSourceKind.GUARD
    )


def _matchable(rule: AgentRule) -> bool:
    return rule.matcher_json not in (None, "", "null")


def _counts(held: _Held) -> bool:
    """Whether the index counts its breaks: nothing stops them, and they can be told."""
    if held.spec is not None:
        return held.spec.on_break is RuleBreakAction.RECORD
    return _unstopped(held.rule) and _matchable(held.rule)


def agent_rule_break_index(session: Session) -> AgentRuleBreakIndex:
    fill_missing(session)
    own_by_slug: dict[str, list[AgentRule]] = {}
    for row in session.exec(
        select(AgentRule).where(AgentRule.every_agent == False)  # noqa: E712
    ).all():
        own_by_slug.setdefault(row.agent_slug, []).append(row)
    covered = _covering_every_agent(session)
    covering = [rule for rules in own_by_slug.values() for rule in rules if rule.id in covered]
    counted: dict[str, list[_Held]] = {}
    for slug in session.exec(select(StudioAgent.slug)).all():
        shared = [rule for rule in covering if rule.agent_slug != slug]
        rules = own_by_slug.get(slug, []) + shared + _every_agent_rules_for(session, slug)
        checks = checks_for(session, slug)
        counted[slug] = [one for rule in rules if _counts(one := _held(rule, checks))]
    counts: dict[str, int | None] = dict.fromkeys(counted, 0)
    broken: Counter[str] = Counter()
    measured: Counter[str] = Counter()
    past = PastRuns(session, [slug for slug, held in counted.items() if held])
    read = MatchRead(past)
    for run in past:
        for one in counted[run.agent_id]:
            if one.outcome(run, read) == MatchOutcome.BROKE:
                broken[run.agent_id] += 1
        measured[run.agent_id] += run.id not in past.unmeasured
    counts.update({slug: broken[slug] if ran else None for slug, ran in measured.items()})
    return AgentRuleBreakIndex(breaks=counts, unmeasured_runs=len(past.unmeasured))
