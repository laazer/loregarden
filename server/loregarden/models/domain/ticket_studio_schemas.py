"""Ticket Studio DTOs: scoping sessions, their drafts, and what a commit creates.

Split out of ``schemas.py`` (which was at its module size limit) as one cohesive
surface: the scoping session the operator works in, the reference repos and survey
findings it reads, and the hierarchy the commit writes.
"""

from datetime import datetime
from typing import Any

from loregarden.models.domain.enums import TicketStudioSessionStatus
from loregarden.models.domain.work_item_types import WorkItemType
from sqlmodel import Field, SQLModel


class TicketStudioDraftItem(SQLModel):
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
    # The workspace this item is created in; "" means the session's own. An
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


class TicketStudioPlanDocument(SQLModel):
    """One entry in a plan's approved planning-document index.

    The INDEX only. Document bodies are deliberately not drafted: 24 of them at
    up to 122k chars inside `draft_json` is ~400KB shipped to the client on every
    session poll. Bodies are written one per turn after the commit by
    `ticket_documents.write_document`, which versions them by (ticket, kind, title).
    """

    ref: str
    #: The draft ref of the ticket this document is recorded against.
    ticket_ref: str = ""
    kind: str = "document"
    title: str
    summary: str = ""


class TicketStudioSurveyFinding(SQLModel):
    """One part of a reference repo the scoper thinks is worth pulling over."""

    ref: str
    title: str
    repo_slug: str = ""
    source_paths: list[str] = Field(default_factory=list)
    what_it_gives: str = ""
    fit: str = ""
    risks: str = ""
    # adopt (port largely as-is) | adapt (rework to our shape) | inspire (idea
    # only, own implementation) | skip (looked, not worth it)
    verdict: str = "adapt"
    effort: str = ""  # S | M | L
    selected: bool = False


class TicketStudioSurveyUpdate(SQLModel):
    findings: list[TicketStudioSurveyFinding]


class TicketStudioReferenceReposUpdate(SQLModel):
    reference_repo_ids: list[str]


class ReferenceRepoCreate(SQLModel):
    workspace_slug: str
    url: str
    notes: str = ""


class ReferenceRepoView(SQLModel):
    id: str
    workspace_slug: str
    url: str
    slug: str
    name: str
    local_path: str
    default_branch: str = ""
    head_sha: str = ""
    notes: str = ""
    cloned: bool = False
    last_synced_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class TicketStudioSessionCreate(SQLModel):
    workspace_slug: str
    title: str
    brief: str = ""
    parent_ticket_id: str | None = None
    is_preview: bool = False
    imported_tickets: list[dict[str, Any]] = Field(default_factory=list)
    reference_repo_ids: list[str] = Field(default_factory=list)


class TicketStudioSessionUpdate(SQLModel):
    title: str | None = None
    brief: str | None = None
    parent_ticket_id: str | None = None
    #: The workspaces this plan spans, validated against `workspaces` on write.
    #: The session's own workspace is always one of them.
    plan_workspaces: list[str] | None = None
    #: The approved planning-document INDEX. On this update rather than a route of
    #: its own: all 17 ticket-studio routes are ledgered legacy, and the criteria
    #: add none.
    documents: list[TicketStudioPlanDocument] | None = None


class TicketStudioDraftUpdate(SQLModel):
    items: list[TicketStudioDraftItem]


class TicketStudioClarificationsUpdate(SQLModel):
    answers: list[str]


class TicketStudioMessageCreate(SQLModel):
    content: str


class TicketStudioSessionView(SQLModel):
    id: str
    workspace_slug: str
    title: str
    brief: str
    parent_ticket_id: str | None = None
    parent_ticket_title: str = ""
    status: TicketStudioSessionStatus
    summary: str = ""
    clarifying_questions: list[str] = Field(default_factory=list)
    clarifying_answers: list[str] = Field(default_factory=list)
    clarifying_resolved: bool = True
    draft: list[TicketStudioDraftItem] = Field(default_factory=list)
    messages: list[dict[str, Any]] = Field(default_factory=list)
    #: A dump of `WorkspaceRuntimeSettings`, which is no longer all strings —
    #: `lmstudio_max_iterations` is a bounded count. Typed `str | int` rather than
    #: `Any` so the widening says what actually varies.
    runtime: dict[str, str | int] = Field(default_factory=dict)
    is_preview: bool = False
    imported_tickets: list[dict[str, Any]] = Field(default_factory=list)
    # idle | running. Server-derived, so a reload mid-turn still shows the
    # scoper working instead of an idle panel that silently changes later.
    run_status: str = "idle"
    active_turn_id: str | None = None
    reference_repos: list[ReferenceRepoView] = Field(default_factory=list)
    survey: list[TicketStudioSurveyFinding] = Field(default_factory=list)
    #: The plan's workspaces, its approved document index, and the commit ledger.
    #: The ledger is `{"items": {ref: external_id}, "edges": [...], "total_items":
    #: int, "total_edges": int}` and is readable WHILE a commit runs, which is
    #: where the in-flight and half-commit copy reads its counts from.
    plan_workspaces: list[str] = Field(default_factory=list)
    documents: list[TicketStudioPlanDocument] = Field(default_factory=list)
    commit_ledger: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime


class TicketStudioCommitResult(SQLModel):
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
