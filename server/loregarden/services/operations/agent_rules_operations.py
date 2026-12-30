"""Agent Studio Rules reads: the tab, one rule's broken runs, and index counts.

Seed, create, and agent update write the stored rows. These GET operations
read them. They are the operator's Studio views; agents do not call them.
"""

from __future__ import annotations

from loregarden.services.agent_rules.view import (
    agent_rule_break_index,
    agent_rule_breaks,
    agent_rules_view,
)
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from pydantic import BaseModel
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


def _rules(session: Session, args: AgentSlug, _caller: Caller):
    return agent_rules_view(session, args.slug).model_dump()


def _breaks(session: Session, args: RuleBreaksArgs, _caller: Caller):
    return agent_rule_breaks(session, args.slug, args.rule_id).model_dump()


def _index(session: Session, _args: IndexCountsArgs, _caller: Caller):
    return agent_rule_break_index(session)


AGENT_RULES_OPERATIONS = (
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
