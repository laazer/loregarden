"""What a ticket plan is made of: its draft items, its document index, the
result of committing it, and the hierarchy an import or a split creates.

The draft and document shapes are the JSON columns of `TicketPlan`
(``ticket_plan_tables``); ``studio_plan_commit.PlanCommit.run`` turns them into
tickets and returns a `TicketPlanCommitResult`.
"""

from loregarden.models.domain.work_item_types import WorkItemType
from sqlmodel import Field, SQLModel


class TicketPlanDraftItem(SQLModel):
    ref: str
    work_item_type: WorkItemType
    parent_ref: str | None = None
    title: str
    description: str = ""
    acceptance_criteria: list[str] = Field(default_factory=list)
    priority: int = 3
    # Workflow this item should run, "" to inherit the workspace default. Per
    # item so one commit can mix shapes — a feature planned in full while its
    # tasks, already scoped here, take a shorter path.
    workflow_template_slug: str = ""
    # The workspace this item is created in; "" means the plan's home workspace. An
    # `initiative` item carries none at all — it binds to no workspace. Named to
    # match `create_ticket`'s own parameter, as `depends_on` and `related_to`
    # match `create_ticket`'s `depends_on` and `link_relation`'s `related_to`.
    workspace_slug: str = ""
    # Refs of the draft items (or external ids of tickets predating the plan)
    # this item waits for, and the ones it is merely related to. `default_factory`
    # rather than `= []`: a shared class-level list would make one row's
    # dependency appear silently on every other item in the draft.
    depends_on: list[str] = Field(default_factory=list)
    related_to: list[str] = Field(default_factory=list)
    selected: bool = True


class TicketPlanDocument(SQLModel):
    """One entry in a plan's approved planning-document index.

    The INDEX only. Document bodies are deliberately not drafted: 24 of them at
    up to 122k chars inside `draft_json` is ~400KB shipped to the client on every
    plan read. Bodies are written one per turn after the commit by
    `ticket_documents.write_document`, which versions them by (ticket, kind, title).
    """

    ref: str
    #: The draft ref of the ticket this document is recorded against.
    ticket_ref: str = ""
    kind: str = "document"
    title: str
    summary: str = ""


class TicketPlanCommitResult(SQLModel):
    session_id: str
    created_ticket_ids: list[str]
    created_count: int
    breakdown: dict[str, int] = Field(default_factory=dict)
    root_ticket_id: str | None = None


class HierarchyWorkItem(SQLModel):
    external_id: str
    title: str
    work_item_type: WorkItemType
    description: str = ""
    acceptance_criteria: list[str] = Field(default_factory=list)
    priority: int = 3
    parent_ticket_id: str | None = None
    children: list["HierarchyWorkItem"] = Field(default_factory=list)


class FinalizeHierarchyRequest(SQLModel):
    workspace_slug: str
    hierarchy: list[HierarchyWorkItem]


class FinalizeHierarchyResponse(SQLModel):
    created_ids: list[str]
    total_created: int


HierarchyWorkItem.model_rebuild()
