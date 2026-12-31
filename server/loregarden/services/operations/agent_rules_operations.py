"""Agent Studio Rules reads: the tab, one rule's broken runs, and index counts.

Seed, create, and agent update write the stored rows. The GET operations read
them; the write operations are how an operator adds a rule and turns one into a
check the server holds. They are the operator's Studio views; agents do not call them, and
an agent that could would turn off the check on itself.
"""

from __future__ import annotations

from loregarden.models.domain.agent_rules_tables import RuleBreakAction, RuleCheckKind
from loregarden.services.agent_rules.add import add_rule, rule_choices
from loregarden.services.agent_rules.check_spec import CheckSpec, checked_spec
from loregarden.services.agent_rules.checks import save_check, turn_off
from loregarden.services.agent_rules.try_check import try_check
from loregarden.services.agent_rules.view import (
    agent_rule_break_index,
    agent_rule_breaks,
    agent_rule_row,
    agent_rules_view,
    rule_for,
)
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session

_PERSON_ONLY = {
    Transport.MCP: "the operator's Agent Studio Rules tab; agents do not read it",
    Transport.CLI: "the CLI runs MCP's tools, which do not offer it",
}


class AgentSlug(BaseModel):
    slug: str


class RuleBreaksArgs(BaseModel):
    slug: str
    rule_id: str


class IndexCountsArgs(BaseModel):
    pass


class CheckBody(BaseModel):
    """A check, as the form holds it."""

    model_config = ConfigDict(extra="forbid")

    kind: RuleCheckKind
    patterns: list[str]
    exceptions: list[str] = Field(default_factory=list)
    on_break: RuleBreakAction
    every_agent: bool = False

    def spec(self) -> CheckSpec:
        return checked_spec(self.kind, self.patterns, self.exceptions, self.on_break)


class RuleCheckBody(CheckBody):
    """A rule and the check on it."""

    text: str


class AddRuleArgs(RuleCheckBody):
    slug: str


class TryCheckArgs(CheckBody):
    slug: str


class SaveCheckArgs(RuleCheckBody):
    slug: str
    rule_id: str


def _rules(session: Session, args: AgentSlug, _caller: Caller):
    return agent_rules_view(session, args.slug).model_dump()


def _breaks(session: Session, args: RuleBreaksArgs, _caller: Caller):
    return agent_rule_breaks(session, args.slug, args.rule_id).model_dump()


def _index(session: Session, _args: IndexCountsArgs, _caller: Caller):
    return agent_rule_break_index(session).model_dump()


def _choices(session: Session, args: AgentSlug, _caller: Caller):
    return rule_choices(session, args.slug).model_dump()


def _add(session: Session, args: AddRuleArgs, _caller: Caller):
    added = add_rule(
        session, args.slug, text=args.text, every_agent=args.every_agent, spec=args.spec()
    )
    rule = rule_for(session, args.slug, added.rule_id)
    return {
        "rule": agent_rule_row(session, args.slug, rule).model_dump(),
        "prompt_version": added.prompt_version,
    }


def _try(session: Session, args: TryCheckArgs, _caller: Caller):
    return try_check(session, args.slug, args.spec(), every_agent=args.every_agent).model_dump()


def _save_check(session: Session, args: SaveCheckArgs, _caller: Caller):
    rule = rule_for(session, args.slug, args.rule_id)
    save_check(
        session,
        rule,
        args.slug,
        text=args.text,
        every_agent=args.every_agent,
        kind=args.kind,
        patterns=args.patterns,
        exceptions=args.exceptions,
        on_break=args.on_break,
    )
    return agent_rule_row(session, args.slug, rule).model_dump()


def _turn_off(session: Session, args: RuleBreaksArgs, _caller: Caller):
    rule = rule_for(session, args.slug, args.rule_id)
    turn_off(session, rule, args.slug)
    return agent_rule_row(session, args.slug, rule).model_dump()


AGENT_RULES_OPERATIONS = (
    Operation(
        id=OperationId.AGENT_RULE_CHOICES,
        effect=Effect.READ,
        args=AgentSlug,
        handler=_choices,
        unavailable_on=_PERSON_ONLY,
    ),
    Operation(
        id=OperationId.AGENT_RULE_ADD,
        effect=Effect.WRITE,
        args=AddRuleArgs,
        handler=_add,
        unavailable_on=_PERSON_ONLY,
    ),
    Operation(
        id=OperationId.AGENT_RULE_CHECK_TRY,
        effect=Effect.READ,
        args=TryCheckArgs,
        handler=_try,
        unavailable_on=_PERSON_ONLY,
    ),
    Operation(
        id=OperationId.AGENT_RULE_CHECK_SAVE,
        effect=Effect.WRITE,
        args=SaveCheckArgs,
        handler=_save_check,
        unavailable_on=_PERSON_ONLY,
    ),
    Operation(
        id=OperationId.AGENT_RULE_CHECK_OFF,
        effect=Effect.WRITE,
        args=RuleBreaksArgs,
        handler=_turn_off,
        unavailable_on=_PERSON_ONLY,
    ),
    Operation(
        id=OperationId.AGENT_RULES_VIEW,
        effect=Effect.READ,
        args=AgentSlug,
        handler=_rules,
        unavailable_on=_PERSON_ONLY,
    ),
    Operation(
        id=OperationId.AGENT_RULE_BREAKS,
        effect=Effect.READ,
        args=RuleBreaksArgs,
        handler=_breaks,
        unavailable_on=_PERSON_ONLY,
    ),
    Operation(
        id=OperationId.AGENT_RULE_BREAK_INDEX,
        effect=Effect.READ,
        args=IndexCountsArgs,
        handler=_index,
        unavailable_on=_PERSON_ONLY,
    ),
)
