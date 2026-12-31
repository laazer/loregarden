"""Adding a rule to an agent: what there is to pick from, and what a save writes.

An added rule is a row of the agent's own, a copy of whatever it was picked from.
The agent only follows what its prompt says, so a rule the prompt lacks goes into
the prompt with it.
"""

from __future__ import annotations

from loregarden.models.domain import AgentRule, StudioAgent, StudioAgentUpdate
from loregarden.models.domain.agent_rules_tables import (
    AgentRuleCheck,
    AgentRuleSourceKind,
)
from loregarden.services.agent_rules.check_spec import CheckSpec, RuleCheckInvalid
from loregarden.services.agent_rules.check_view import RuleCheckView, read_check
from loregarden.services.agent_rules.checks import BUILT_IN_SOURCES, put_check, same_rule
from loregarden.services.agent_rules.extract import (
    extract_obligation_lines,
    prompt_states,
    prompt_stopped,
    with_rule,
)
from loregarden.services.agent_rules.fill import fill_missing
from loregarden.services.agent_rules.view import known_agent, rules_of
from loregarden.services.studio_service import StudioService
from pydantic import BaseModel, Field
from sqlmodel import Session, col, select


class RuleChoice(BaseModel):
    text: str
    #: Who has it, by name; empty for a rule from this agent's own prompt.
    agents: list[str] = Field(default_factory=list)
    check: RuleCheckView | None = None


class RuleChoices(BaseModel):
    in_prompt: list[RuleChoice]
    on_other_agents: list[RuleChoice]


class RuleAdded(BaseModel):
    rule_id: str
    #: The version that wrote it into the prompt; None when the prompt had it.
    prompt_version: int | None = None


#: Written for one agent's gate or hand-off form, and no rule for another agent
#: until somebody puts a check on it.
_FORM_SOURCES = frozenset({AgentRuleSourceKind.GATE_CHECK, AgentRuleSourceKind.HANDOFF_CHECK})


def _key(text: str) -> str:
    return text.casefold()


def _checks_on(session: Session) -> dict[tuple[str, str], RuleCheckView]:
    """Every readable check that is on, by rule and the agent it holds."""
    rows = session.exec(select(AgentRuleCheck).where(col(AgentRuleCheck.enabled).is_(True))).all()
    views = ((row, read_check(row)[0]) for row in rows)
    return {(row.rule_id, row.agent_slug): view for row, view in views if not view.problem}


def _check_key(view: RuleCheckView) -> tuple[str, frozenset[str], frozenset[str], str]:
    return view.kind, frozenset(view.patterns), frozenset(view.exceptions), view.on_break


def rule_choices(session: Session, slug: str) -> RuleChoices:
    """Rules ``slug`` could be given: from its prompt, and from the other agents."""
    fill_missing(session)
    agent = known_agent(session, slug)
    own, shared = rules_of(session, slug)
    checks = _checks_on(session)
    held = {_key(rule.text) for rule in [*own, *shared]}
    held_checks = {
        _check_key(view)
        for rule in [*own, *shared]
        for scope in ("", slug)
        if (view := checks.get((rule.id, scope)))
    }
    prompt = [
        text for text in extract_obligation_lines(agent.role_body or "") if _key(text) not in held
    ]
    taken = held | {_key(text) for text in prompt}
    names = dict(session.exec(select(StudioAgent.slug, StudioAgent.name)).all())
    found: dict[object, RuleChoice] = {}
    for rule in session.exec(
        select(AgentRule)
        .where(col(AgentRule.every_agent).is_(False))
        .where(AgentRule.agent_slug != slug)
        .order_by(col(AgentRule.created_at), col(AgentRule.id))
    ).all():
        view = checks.get((rule.id, rule.agent_slug))
        if rule.source_kind in BUILT_IN_SOURCES or _key(rule.text) in taken:
            continue
        if view is None and rule.source_kind in _FORM_SOURCES:
            continue
        key = _check_key(view) if view else _key(rule.text)
        if key in held_checks or rule.agent_slug not in names:
            continue
        choice = found.setdefault(key, RuleChoice(text=rule.text, agents=[], check=view))
        name = names[rule.agent_slug] or rule.agent_slug
        if name not in choice.agents:
            choice.agents.append(name)
    return RuleChoices(
        in_prompt=[RuleChoice(text=text) for text in prompt],
        # One that is enforced somewhere is the likelier pick, then the widely held.
        on_other_agents=sorted(
            found.values(), key=lambda one: (one.check is None, -len(one.agents), one.text)
        ),
    )


def add_rule(
    session: Session, slug: str, *, text: str, every_agent: bool, spec: CheckSpec
) -> RuleAdded:
    """Give ``slug`` a rule with its check on, and its prompt the rule if it lacks it."""
    fill_missing(session)
    agent = known_agent(session, slug)
    text = " ".join(text.split())
    if not text:
        raise RuleCheckInvalid("text", "Write the rule.")
    own, shared = rules_of(session, slug)
    if same := same_rule(text, [*own, *shared]):
        raise RuleCheckInvalid("text", "This agent already has this rule.", rule_id=same.id)
    stopped, reviewer = prompt_stopped(text)
    rule = AgentRule(
        every_agent=False,
        agent_slug=slug,
        source_kind=AgentRuleSourceKind.ROLE_BODY,
        text=text,
        stopped_by=stopped,
        reviewer_only=reviewer,
    )
    session.add(rule)
    session.flush()
    put_check(session, rule, slug, every_agent=every_agent, spec=spec)
    rule_id = rule.id
    if prompt_states(agent.role_body or "", text):
        session.commit()
        return RuleAdded(rule_id=rule_id)
    # Commits the rule, its check and the prompt together.
    saved = StudioService(session).update_agent(
        slug,
        StudioAgentUpdate(
            role_body=with_rule(agent.role_body or "", text), change_note=f"Added the rule “{text}”"
        ),
    )
    return RuleAdded(rule_id=rule_id, prompt_version=saved.version)
