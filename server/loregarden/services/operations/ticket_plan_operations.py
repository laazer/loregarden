"""A chat's ticket plan as operations: Baxter proposes it, the operator reviews and creates it.

The proposal is MCP's (the agent drafting the tree in the chat); reading,
editing and creating are REST's (the chat's `ticket_plan` card). Each side is
refused on the other with its reason, because the split IS the review: an agent
that could create its own plan would skip the table the operator reads it in.
The work is `services.tickets.ticket_plans`.
"""

from __future__ import annotations

from typing import Any

from loregarden.models.domain import TicketStudioCommitResult, TicketStudioDraftItem
from loregarden.models.domain.ticket_studio_schemas import TicketStudioPlanDocument
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from loregarden.services.tickets.ticket_plans import (
    TicketPlanView,
    commit_ticket_plan,
    get_plan,
    propose_plan,
    update_plan_draft,
)
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session

_CREATE_IS_THE_OPERATORS = (
    "creating, editing and reading a plan back is the operator's, from the chat's "
    "ticket_plan card; an agent that could do it would skip the review the plan exists for"
)


class Proposal(BaseModel):
    """A whole ticket tree, for the operator to review before anything is created."""

    model_config = ConfigDict(extra="forbid")

    chat_session_id: str = Field(
        min_length=1, description="This chat's session id, as the turn prompt gives it."
    )
    title: str = Field(min_length=1, description="What the plan delivers, in a few words.")
    brief: str = Field(
        default="",
        description="The ask the plan answers; becomes the description of a milestone "
        "the commit adds when a root item is not a milestone or initiative.",
    )
    parent_ticket: str = Field(
        default="",
        description="An existing work item (UUID or external id) the plan's root items "
        "hang off; empty for a new root.",
    )
    items: list[TicketStudioDraftItem] = Field(
        min_length=1,
        description="Every ticket, parents first. `ref` is a short id unique in the plan; "
        "`parent_ref` names another item's ref; `depends_on`/`related_to` name refs or "
        "existing external ids; `workspace_slug` empty means the home workspace.",
    )
    documents: list[TicketStudioPlanDocument] = Field(
        default_factory=list,
        description="Planning documents to record against items once created "
        "(`ticket_ref` is an item's ref; `summary` is the first version's body).",
    )


class PlanRef(BaseModel):
    plan_id: str = Field(min_length=1, description="The ticket plan's id.")


class DraftEdit(PlanRef):
    items: list[TicketStudioDraftItem] = Field(
        description="The whole draft as the operator left it, selection included."
    )


def _fence(plan_id: str) -> str:
    return f'```loregarden\n{{"primitive":"ticket_plan","plan_id":"{plan_id}"}}\n```'


def _propose(session: Session, args: Proposal, _caller: Caller) -> dict[str, Any]:
    proposed = propose_plan(
        session,
        chat_session_id=args.chat_session_id,
        title=args.title,
        brief=args.brief,
        parent_ticket=args.parent_ticket,
        items=args.items,
        documents=args.documents,
    )
    plan = proposed.plan
    return {
        "plan_id": plan.id,
        "items": len(plan.draft),
        "home_workspace": plan.workspace_slug,
        "superseded_plan_ids": proposed.superseded_plan_ids,
        "show": _fence(plan.id),
        "next": "Emit `show` exactly as given, in your reply; the operator reviews the plan "
        "in that card and presses Create. Nothing exists until they do.",
    }


def _read(session: Session, args: PlanRef, _caller: Caller) -> TicketPlanView:
    return get_plan(session, args.plan_id)


def _edit(session: Session, args: DraftEdit, _caller: Caller) -> TicketPlanView:
    return update_plan_draft(session, args.plan_id, args.items)


def _commit(session: Session, args: PlanRef, _caller: Caller) -> TicketStudioCommitResult:
    return commit_ticket_plan(session, args.plan_id)


TICKET_PLAN_OPERATIONS = (
    Operation(
        id=OperationId.TICKET_PLAN_PROPOSE,
        effect=Effect.WRITE,
        args=Proposal,
        handler=_propose,
        unavailable_on={
            Transport.REST: "a plan is drafted by Baxter in a chat; the operator asks for "
            "one there and edits it in the card",
        },
    ),
    Operation(
        id=OperationId.TICKET_PLAN_READ,
        effect=Effect.READ,
        args=PlanRef,
        handler=_read,
        unavailable_on={
            Transport.MCP: "the proposing agent has the plan it sent; " + _CREATE_IS_THE_OPERATORS,
            Transport.CLI: "the CLI runs MCP's tools, which do not offer it",
        },
    ),
    Operation(
        id=OperationId.TICKET_PLAN_DRAFT_UPDATE,
        effect=Effect.WRITE,
        args=DraftEdit,
        handler=_edit,
        unavailable_on={
            Transport.MCP: "an agent revises a plan by proposing it again; "
            + _CREATE_IS_THE_OPERATORS,
            Transport.CLI: "the CLI runs MCP's tools, which do not offer it",
        },
    ),
    Operation(
        id=OperationId.TICKET_PLAN_COMMIT,
        effect=Effect.WRITE,
        args=PlanRef,
        handler=_commit,
        unavailable_on={
            Transport.MCP: _CREATE_IS_THE_OPERATORS,
            Transport.CLI: "the CLI runs MCP's tools, which do not offer it",
        },
    ),
)
