"""Build a chat's ticket plan row directly, and drive it through the plan service.

The commit suites test `studio_plan_commit.PlanCommit.run` through the service the
`ticket_plan` card calls (`ticket_plans.commit_ticket_plan`), and several of
them need a draft that `propose_plan` would refuse — an edge onto an unselected
item, a cycle, a deleted plan workspace — to prove the COMMIT refuses it too. So
the row is written here rather than proposed. Nothing in this module asserts.
"""

from __future__ import annotations

import json

from loregarden.models.domain import (
    BaxterChatSession,
    TicketPlan,
    TicketPlanCommitResult,
    TicketPlanDocument,
    TicketPlanDraftItem,
    Workspace,
)
from loregarden.services.tickets.ticket_plans import (
    TicketPlanView,
    commit_ticket_plan,
    get_plan,
    update_plan_draft,
)
from pydantic import TypeAdapter
from sqlmodel import Session, select

_ITEMS = TypeAdapter(list[TicketPlanDraftItem])
_DOCUMENTS = TypeAdapter(list[TicketPlanDocument])


def make_plan(
    db: Session,
    items: list[TicketPlanDraftItem],
    *,
    workspace_slug: str = "loregarden",
    title: str = "TinkerCG plan",
    parent_ticket_id: str | None = None,
    documents: list[dict] | None = None,
    plan_workspaces: list[str] | None = None,
) -> str:
    """A DRAFT plan carrying `items`, held by a fresh chat in `workspace_slug`."""
    workspace = db.exec(select(Workspace).where(Workspace.slug == workspace_slug)).one()
    chat = BaxterChatSession(workspace_id=workspace.id, title=title)
    db.add(chat)
    db.flush()
    plan = TicketPlan(
        chat_session_id=chat.id,
        workspace_id=workspace.id,
        parent_ticket_id=parent_ticket_id,
        title=title,
        draft_json=_ITEMS.dump_json(items).decode(),
        documents_json=_DOCUMENTS.dump_json(
            [TicketPlanDocument.model_validate(doc) for doc in documents or []]
        ).decode(),
        plan_workspaces_json=json.dumps(plan_workspaces or [workspace_slug]),
    )
    db.add(plan)
    db.commit()
    return plan.id


class PlanService:
    """The plan reads and writes a commit test drives, over one database session."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def commit(self, plan_id: str) -> TicketPlanCommitResult:
        return commit_ticket_plan(self.db, plan_id)

    def get(self, plan_id: str) -> TicketPlanView:
        return get_plan(self.db, plan_id)

    def update_draft(self, plan_id: str, items: list[TicketPlanDraftItem]) -> TicketPlanView:
        return update_plan_draft(self.db, plan_id, items)
