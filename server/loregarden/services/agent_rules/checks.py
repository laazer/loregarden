"""Turning a rule's check on and off, and giving each run the ones that are on.

A run is given its checks when its row is written (`give_checks`), so an edit
applies from the next run. A check that cannot be read is handed over as one that
cannot: it is reported where it would have been judged, never dropped.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence

from loregarden.agents.rule_command_guard import RULE_CHECKS_ENV
from loregarden.models.domain import AgentRun, utcnow
from loregarden.models.domain.agent_rules_tables import (
    AgentRule,
    AgentRuleCheck,
    AgentRuleSourceKind,
    AgentRunRuleChecks,
    RuleBreakAction,
    RuleCheckKind,
)
from loregarden.services.agent_rules.check_spec import CheckSpec, RuleCheckInvalid, checked_spec
from loregarden.services.agent_rules.extract import prompt_stopped
from pydantic import BaseModel, TypeAdapter, ValidationError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: Rules the server's own code holds. A check cannot replace, weaken or name one.
BUILT_IN_SOURCES = frozenset({AgentRuleSourceKind.GUARD, AgentRuleSourceKind.FOLDER_LIMIT})
#: Rules read out of a prompt, whose own words say whether a reviewer must judge them.
PROMPT_KINDS = frozenset(
    {
        AgentRuleSourceKind.ROLE_BODY,
        AgentRuleSourceKind.EVERY_AGENT_EMBED,
        AgentRuleSourceKind.CHECKOUT_FILE,
    }
)
_LINES = TypeAdapter(list[str])


class BuiltInRule(ValueError):  # noqa: N818 — reads as the condition
    """A guard or a folder limit, which nobody changes through Agent Studio."""


class GivenCheck(BaseModel):
    """One check as a run was given it."""

    rule_id: str
    rule: str
    #: None with `problem` set: the stored check could not be read.
    spec: CheckSpec | None = None
    problem: str = ""


_GIVEN = TypeAdapter(list[GivenCheck])


def spec_of(check: AgentRuleCheck) -> CheckSpec:
    """The stored check, read; raises `ValidationError` when it cannot be."""
    return CheckSpec(
        kind=check.kind,
        patterns=_LINES.validate_json(check.patterns_json),
        exceptions=_LINES.validate_json(check.exceptions_json),
        on_break=check.on_break,
    )


def checks_for(session: Session, slug: str) -> dict[str, AgentRuleCheck]:
    """The check on each rule as ``slug`` has it, by rule id, off ones included."""
    rows = session.exec(
        select(AgentRuleCheck).where(col(AgentRuleCheck.agent_slug).in_(("", slug)))
    ).all()
    return {row.rule_id: row for row in rows}


def _given(rule: AgentRule, check: AgentRuleCheck) -> GivenCheck:
    try:
        return GivenCheck(rule_id=rule.id, rule=rule.text, spec=spec_of(check))
    except ValidationError as exc:
        logger.warning("the check on rule %s cannot be read", rule.id, exc_info=True)
        return GivenCheck(rule_id=rule.id, rule=rule.text, problem=str(exc.errors()[0]["msg"]))


def checks_on(session: Session, slug: str) -> list[GivenCheck]:
    """Every check that is on for ``slug`` now."""
    rows = session.exec(
        select(AgentRule, AgentRuleCheck)
        .join(AgentRuleCheck, col(AgentRuleCheck.rule_id) == col(AgentRule.id))
        .where(col(AgentRuleCheck.enabled).is_(True))
        .where(col(AgentRuleCheck.agent_slug).in_(("", slug)))
        .order_by(col(AgentRuleCheck.created_at))
    ).all()
    return [_given(rule, check) for rule, check in rows]


def give_checks(session: Session, run: AgentRun) -> None:
    """Record on a new run the checks it runs under. The caller commits both."""
    given = checks_on(session, run.agent_id)
    if given:
        session.add(AgentRunRuleChecks(run_id=run.id, checks_json=_GIVEN.dump_json(given).decode()))


def given_checks(session: Session, run: AgentRun) -> list[GivenCheck]:
    """The checks ``run`` was given when it started."""
    row = session.get(AgentRunRuleChecks, run.id)
    if row is None:
        return []
    try:
        return _GIVEN.validate_json(row.checks_json)
    except ValidationError:
        logger.warning("run %s has unreadable rule checks", run.run_code, exc_info=True)
        return [GivenCheck(rule_id="", rule="", problem="the run's record of them is unreadable")]


def command_check_env(given: list[GivenCheck], repo: str) -> dict[str, str]:
    """What `rule_command_guard` reads in the run's process; nothing when no command is checked."""
    checks = [
        {"rule": check.rule, "patterns": check.spec.patterns, "on_break": check.spec.on_break.value}
        for check in given
        if check.spec is not None and check.spec.kind is RuleCheckKind.COMMANDS
    ]
    return {RULE_CHECKS_ENV: json.dumps({"repo": repo, "checks": checks})} if checks else {}


def chat_command_env(slug: str, repo: str) -> dict[str, str]:
    """`command_check_env` for a chat turn, which is launched with no session in hand."""
    from loregarden.db.session import engine

    with Session(engine) as session:
        return command_check_env(checks_on(session, slug), repo)


def _editable(rule: AgentRule) -> None:
    if rule.source_kind in BUILT_IN_SOURCES:
        raise BuiltInRule("This rule is built in. It cannot be edited or turned off here.")


def same_rule(text: str, rules: Sequence[AgentRule]) -> AgentRule | None:
    """The one of ``rules`` that says exactly ``text``, whatever its case."""
    return next((rule for rule in rules if rule.text.casefold() == text.casefold()), None)


def _refuse_duplicate(session: Session, rule: AgentRule, slug: str, text: str) -> None:
    others = session.exec(
        select(AgentRule)
        .where(AgentRule.id != rule.id)
        .where((col(AgentRule.every_agent).is_(True)) | (AgentRule.agent_slug == slug))
    ).all()
    if same := same_rule(text, others):
        raise RuleCheckInvalid("text", "This agent already has this rule.", rule_id=same.id)


def save_check(
    session: Session,
    rule: AgentRule,
    slug: str,
    *,
    text: str,
    every_agent: bool,
    kind: RuleCheckKind,
    patterns: list[str],
    exceptions: list[str],
    on_break: RuleBreakAction,
) -> AgentRuleCheck:
    """Put a check on ``rule`` and turn it on, for ``slug`` or for every agent."""
    _editable(rule)
    text = " ".join(text.split())
    if not text:
        raise RuleCheckInvalid("text", "Write the rule.")
    spec = checked_spec(kind, patterns, exceptions, on_break)
    if text != rule.text:
        _refuse_duplicate(session, rule, slug, text)
        rule.text = text
        if rule.source_kind in PROMPT_KINDS:
            rule.stopped_by, rule.reviewer_only = prompt_stopped(text)
        session.add(rule)
    check = put_check(session, rule, slug, every_agent=every_agent, spec=spec)
    session.commit()
    return check


def put_check(
    session: Session, rule: AgentRule, slug: str, *, every_agent: bool, spec: CheckSpec
) -> AgentRuleCheck:
    """Write ``spec`` as the check on ``rule`` and turn it on. The caller commits."""
    scope = "" if every_agent else slug
    check = checks_for(session, slug).get(rule.id)
    # Every agent's check replaces the ones single agents set, and one agent's
    # replaces every agent's, so no agent ever has two on one rule.
    others = session.exec(select(AgentRuleCheck).where(AgentRuleCheck.rule_id == rule.id)).all()
    for other in others:
        if other is not check and (every_agent or not other.agent_slug):
            session.delete(other)
    session.flush()
    if check is None:
        check = AgentRuleCheck(
            rule_id=rule.id, kind=spec.kind, patterns_json="[]", on_break=spec.on_break
        )
    check.agent_slug = scope
    check.kind = spec.kind
    check.patterns_json = json.dumps(spec.patterns)
    check.exceptions_json = json.dumps(spec.exceptions)
    check.on_break = spec.on_break
    check.enabled = True
    check.updated_at = utcnow()
    session.add(check)
    return check


def turn_off(session: Session, rule: AgentRule, slug: str) -> None:
    """Turn the check on ``rule`` off, keeping what it says for next time."""
    _editable(rule)
    check = checks_for(session, slug).get(rule.id)
    if check is None:
        raise RuleCheckInvalid("text", "This rule has no check to turn off.")
    check.enabled = False
    check.updated_at = utcnow()
    session.add(check)
    session.commit()


def checked_rule_ids(session: Session) -> set[str]:
    """Rules somebody put a check on: refilling an agent's rules keeps these rows."""
    return set(session.exec(select(AgentRuleCheck.rule_id)).all())


def release_rules(session: Session, rules: list[AgentRule]) -> list[AgentRule]:
    """An agent is going, and ``rules`` with it: the ones that can be deleted.

    Its own checks go. A check that covers every agent stays, and its rule becomes
    one every agent has.
    """
    going: list[AgentRule] = []
    for rule in rules:
        checks = session.exec(select(AgentRuleCheck).where(AgentRuleCheck.rule_id == rule.id)).all()
        if any(not check.agent_slug for check in checks):
            rule.every_agent, rule.agent_slug = True, ""
            session.add(rule)
            continue
        for check in checks:
            session.delete(check)
        going.append(rule)
    session.flush()
    return going
