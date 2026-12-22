"""A ticket tree Baxter proposed in a chat, held for the operator to review and create.

The agent drafts the whole tree with `loregarden_propose_ticket_plan`; the row is
the draft the chat's `ticket_plan` card reads, edits and commits. Nothing here is
a ticket until the operator presses Create: that commit is
`services.tickets.studio_plan_commit.PlanCommit.run`, the same resumable commit
Ticket Studio used, writing its ledger into ``commit_ledger_json`` as each item
and edge lands.

The draft, its documents and the plan's workspaces are JSON columns of the
Ticket Studio schemas (`TicketStudioDraftItem`, `TicketStudioPlanDocument`), so
one validator and one commit serve both until Ticket Studio is removed.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import uuid4

from loregarden.models.domain.enums import str_enum_column, utcnow
from sqlmodel import Field, SQLModel

__all__ = ["TicketPlan", "TicketPlanStatus"]


class TicketPlanStatus(StrEnum):
    """Where a chat's plan is: awaiting review, created, or replaced by a newer proposal."""

    DRAFT = "draft"
    COMMITTED = "committed"
    #: A later proposal in the same chat replaced it before anything was created.
    SUPERSEDED = "superseded"


class TicketPlan(SQLModel, table=True):
    __tablename__ = "ticket_plans"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    #: The chat the plan was proposed in; deleting the chat deletes its plans.
    chat_session_id: str = Field(foreign_key="baxter_chat_sessions.id", index=True)
    #: The home workspace: where an item naming no workspace of its own is created.
    workspace_id: str = Field(foreign_key="workspaces.id", index=True)
    #: The existing work item the plan hangs off, or None for a new root.
    parent_ticket_id: str | None = Field(default=None, foreign_key="tickets.id")
    title: str = ""
    brief: str = ""
    status: TicketPlanStatus = Field(
        default=TicketPlanStatus.DRAFT,
        sa_column=str_enum_column(TicketPlanStatus, TicketPlanStatus.DRAFT, index=True),
    )
    draft_json: str = "[]"
    documents_json: str = "[]"
    plan_workspaces_json: str = "[]"
    #: `studio_plan_commit.CommitLedger`, written per item and per edge as they land.
    commit_ledger_json: str = "{}"
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
