"""On-read Rules payloads: labels, gaps, breaks, and index counts."""

from __future__ import annotations

import json
import logging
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
from loregarden.models.domain.agent_rules_tables import (
    AgentRuleCheck,
    AgentRuleSourceKind,
    RuleBreakAction,
)
from loregarden.models.domain.status_groups import TERMINAL_RUN_STATUSES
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
from loregarden.services.agent_rules.matcher import (
    MatcherKind,
    MatcherSpec,
    MatchOutcome,
    clear_match_caches,
    commands_of,
    guard_denial,
    match_rule,
    stdout_of,
)
from loregarden.services.provider_fallback import parse_chain
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import undefer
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


def _ended_runs(session: Session, slug: str) -> list[AgentRun]:
    return list(
        session.exec(
            select(AgentRun)
            .where(AgentRun.agent_id == slug)
            .where(col(AgentRun.status).in_(tuple(TERMINAL_RUN_STATUSES)))
            .options(undefer(AgentRun.stdout))
        ).all()
    )


def _outcome(rule: AgentRule, spec: CheckSpec | None, run: AgentRun) -> str:
    """By the operator's check while one is on, else by the matcher the rule came with."""
    return match_rule(rule, run) if spec is None else check_outcome(spec, run)


def _measure(rule: AgentRule, spec: CheckSpec | None, runs: list[AgentRun]) -> tuple[str, int, int]:
    judged = 0
    broke = 0
    for run in runs:
        outcome = _outcome(rule, spec, run)
        if outcome == MatchOutcome.UNJUDGEABLE:
            continue
        judged += 1
        if outcome == MatchOutcome.BROKE:
            broke += 1
    if judged == 0:
        return "Not measured", 0, 0
    return f"{broke} of {judged} runs", broke, judged


def _row(
    rule: AgentRule,
    check: AgentRuleCheck | None,
    runs: list[AgentRun],
    slug: str,
    adapters: list[CliAdapter],
) -> AgentRuleRow:
    view, spec = read_check(check) if check is not None else (None, None)
    stopped_by, gaps = rule.stopped_by, _gaps(rule, slug, adapters)
    if check is not None and check.enabled:
        stopped_by = STOPPED_BY_CHECK[check.on_break] if spec else UNREADABLE
        gaps = check_gaps(check.kind, chats=slug in _CHAT_SLUGS, in_chain=adapters)
        if spec is not None and spec.on_break is RuleBreakAction.RECORD:
            gaps = []  # it stops nothing anywhere, and counts everywhere
    else:
        spec = None
    label, broke, judged = _measure(rule, spec, runs)
    return AgentRuleRow(
        id=rule.id,
        text=rule.text,
        stopped_by=stopped_by,
        broken_label=label,
        broken_count=broke,
        measured_count=judged,
        source_kind=str(rule.source_kind),
        guard_key=rule.guard_key,
        reviewer_only=rule.reviewer_only,
        fallback_gaps=gaps,
        editable=rule.source_kind not in BUILT_IN_SOURCES,
        check=view,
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


def _rules_of(session: Session, slug: str) -> tuple[list[AgentRule], list[AgentRule]]:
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
    clear_match_caches()
    _agent(session, slug)
    own, every = _rules_of(session, slug)
    checks = checks_for(session, slug)
    runs = _ended_runs(session, slug)
    adapters = _adapters(_workspace(session))
    return AgentRulesPayload(
        own_rules=[_row(rule, checks.get(rule.id), runs, slug, adapters) for rule in own],
        every_agent_rules=[_row(rule, checks.get(rule.id), runs, slug, adapters) for rule in every],
        check_gaps={
            kind.value: check_gaps(kind, chats=slug in _CHAT_SLUGS, in_chain=adapters)
            for kind in MatcherKind
        },
    )


def agent_rule_row(session: Session, slug: str, rule: AgentRule) -> AgentRuleRow:
    """One rule as the tab lists it, with its past runs not counted.

    What a save answers with: counting reads every transcript the agent has.
    """
    check = checks_for(session, slug).get(rule.id)
    return _row(rule, check, [], slug, _adapters(_workspace(session)))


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


def _enabled_spec(session: Session, slug: str, rule: AgentRule) -> CheckSpec | None:
    check = checks_for(session, slug).get(rule.id)
    return read_check(check)[1] if check is not None and check.enabled else None


def _break_stamp(run: AgentRun) -> datetime:
    stamp = run.finished_at or run.started_at
    return comparable_utc(stamp if stamp is not None else utcnow())


def agent_rule_breaks(session: Session, slug: str, rule_id: str) -> AgentRuleBreaksPayload:
    fill_missing(session)
    clear_match_caches()
    _agent(session, slug)
    rule = rule_for(session, slug, rule_id)
    spec = _enabled_spec(session, slug, rule)
    runs = [
        run for run in _ended_runs(session, slug) if _outcome(rule, spec, run) == MatchOutcome.BROKE
    ]
    runs.sort(key=_break_stamp, reverse=True)
    rows: list[AgentRuleBreakRun] = []
    for run in runs:
        href, label = _link(session, run)
        finished = run.finished_at.isoformat() if run.finished_at else ""
        rows.append(
            AgentRuleBreakRun(
                run_id=run.id,
                run_code=run.run_code,
                finished_at=finished,
                did=what_broke(spec, run) if spec else _did(rule, run),
                href=href,
                link_label=label,
            )
        )
    return AgentRuleBreaksPayload(runs=rows)


def _unstopped(rule: AgentRule) -> bool:
    return rule.stopped_by in {"Nothing", "Path-scope settlement"} or rule.source_kind == (
        AgentRuleSourceKind.GUARD
    )


def _matchable(rule: AgentRule) -> bool:
    return rule.matcher_json not in (None, "", "null")


def _ended_runs_by_agent(session: Session) -> dict[str, list[AgentRun]]:
    grouped: dict[str, list[AgentRun]] = {}
    for run in session.exec(
        select(AgentRun)
        .where(col(AgentRun.status).in_(tuple(TERMINAL_RUN_STATUSES)))
        .options(undefer(AgentRun.stdout))
    ).all():
        grouped.setdefault(run.agent_id, []).append(run)
    return grouped


def agent_rule_break_index(session: Session) -> dict[str, int]:
    fill_missing(session)
    counts: dict[str, int] = {}
    own_by_slug: dict[str, list[AgentRule]] = {}
    for row in session.exec(
        select(AgentRule).where(AgentRule.every_agent == False)  # noqa: E712
    ).all():
        own_by_slug.setdefault(row.agent_slug, []).append(row)
    covered = _covering_every_agent(session)
    covering = [rule for rules in own_by_slug.values() for rule in rules if rule.id in covered]
    agents = list(session.exec(select(StudioAgent)).all())
    runs_by_agent = _ended_runs_by_agent(session)
    clear_match_caches()
    for agent in agents:
        own = own_by_slug.get(agent.slug, [])
        every = _every_agent_rules_for(session, agent.slug)
        runs = runs_by_agent.get(agent.slug, [])
        checks = checks_for(session, agent.slug)
        shared = [rule for rule in covering if rule.agent_slug != agent.slug]
        total = 0
        for rule in own + shared + every:
            check = checks.get(rule.id)
            spec = read_check(check)[1] if check is not None and check.enabled else None
            stopped = spec.on_break is not RuleBreakAction.RECORD if spec else not _unstopped(rule)
            if stopped or not (spec or _matchable(rule)):
                continue
            for run in runs:
                if _outcome(rule, spec, run) == MatchOutcome.BROKE:
                    total += 1
        counts[agent.slug] = total
    return counts
