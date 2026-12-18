"""A ticket tree proposed in a Baxter chat, reviewed and created by the operator.

Baxter proposes the whole tree with `loregarden_propose_ticket_plan`, the chat's
`ticket_plan` card shows it as a table, the operator edits and deselects items,
and Create commits the selection. Proposing writes no ticket: the operator's
Create is the write, which is why the proposal is auto-approved.

The checks and the commit are Ticket Studio's, unchanged: the hierarchy rules
(`draft_hierarchy.find_hierarchy_violations`), the edge and workspace rules
(`studio_plan_commit.PlanCommit.violations`), and the resumable commit
(`studio_plan_commit.commit_plan`). A proposal is refused with EVERY violation
listed, so the agent fixes them all in one retry rather than one per call.

What a proposal is checked for and what a commit is checked for differ on one
axis, the selection. A proposal or an edit is checked as a whole draft, every
item as if selected, because that is the shape a person is reviewing; a
deselection that strands an edge or a child is reported by the commit, which is
where the selection takes effect. Refusing to SAVE a checkbox would leave the
operator unable to undo it.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from loregarden.models.domain import (
    BaxterChatSession,
    Ticket,
    TicketPlan,
    TicketPlanStatus,
    TicketStudioCommitResult,
    TicketStudioDraftItem,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.ticket_studio_schemas import TicketStudioPlanDocument
from loregarden.services.acceptance_criteria import (
    MAX_ACCEPTANCE_CRITERIA,
    MAX_CRITERION_CHARS,
    normalize_criteria,
)
from loregarden.services.draft_hierarchy import find_hierarchy_violations
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.tickets.studio_plan_commit import PlanCommit, commit_plan, load_ledger
from loregarden.services.tickets.ticket_dependencies import resolve_prerequisites
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from pydantic import TypeAdapter
from sqlmodel import Field, Session, SQLModel, col, select

#: Who a chat plan's tickets, edges and documents are recorded as created by.
COMMITTED_BY = "ticket-plan"

_ITEMS = TypeAdapter(list[TicketStudioDraftItem])
_DOCUMENTS = TypeAdapter(list[TicketStudioPlanDocument])
_SLUGS = TypeAdapter(list[str])


class TicketPlanNotFound(LookupError):
    """No ticket plan has this id."""


class TicketPlanInvalid(ValueError):
    """A draft that cannot be saved, naming every reason at once."""

    def __init__(self, violations: list[str]) -> None:
        self.violations = violations
        super().__init__(
            "This plan has problems to fix first:\n"
            + "\n".join(f"- {violation}" for violation in violations)
        )


class TicketPlanNotDraft(ValueError):
    """The plan was already created or replaced; only a draft is edited or committed."""


class TicketPlanCommitRunning(ValueError):
    """A commit of this plan is already running; a second would race it."""


class TicketPlanView(SQLModel):
    """What the chat's `ticket_plan` card reads."""

    id: str
    chat_session_id: str
    #: The home workspace: where an item naming no workspace is created.
    workspace_slug: str
    parent_ticket_id: str | None = None
    parent_ticket_external_id: str = ""
    parent_ticket_title: str = ""
    title: str
    brief: str
    status: TicketPlanStatus
    draft: list[TicketStudioDraftItem] = Field(default_factory=list)
    documents: list[TicketStudioPlanDocument] = Field(default_factory=list)
    #: Every workspace an item may be moved to, the home workspace first.
    plan_workspaces: list[str] = Field(default_factory=list)
    #: `studio_plan_commit.CommitLedger`, readable while a commit runs.
    commit_ledger: dict = Field(default_factory=dict)


class ProposedPlan(SQLModel):
    """A proposal's outcome: the new plan, and the drafts it replaced."""

    plan: TicketPlanView
    superseded_plan_ids: list[str] = Field(default_factory=list)


# --- reading -----------------------------------------------------------------


def _plan_row(session: Session, plan_id: str) -> TicketPlan:
    plan = session.get(TicketPlan, plan_id)
    if plan is None:
        raise TicketPlanNotFound(f"No ticket plan {plan_id}")
    return plan


def _items(plan: TicketPlan) -> list[TicketStudioDraftItem]:
    return _ITEMS.validate_json(plan.draft_json or "[]")


def _documents(plan: TicketPlan) -> list[TicketStudioPlanDocument]:
    return _DOCUMENTS.validate_json(plan.documents_json or "[]")


def _plan_workspaces(plan: TicketPlan) -> list[str]:
    return _SLUGS.validate_json(plan.plan_workspaces_json or "[]")


def view_plan(session: Session, plan: TicketPlan) -> TicketPlanView:
    workspace = session.get(Workspace, plan.workspace_id)
    parent = session.get(Ticket, plan.parent_ticket_id) if plan.parent_ticket_id else None
    return TicketPlanView(
        id=plan.id,
        chat_session_id=plan.chat_session_id,
        workspace_slug=workspace.slug if workspace else "",
        parent_ticket_id=plan.parent_ticket_id,
        parent_ticket_external_id=parent.external_id if parent else "",
        parent_ticket_title=parent.title if parent else "",
        title=plan.title,
        brief=plan.brief,
        status=plan.status,
        draft=_items(plan),
        documents=_documents(plan),
        plan_workspaces=_plan_workspaces(plan),
        commit_ledger=load_ledger(plan),
    )


def get_plan(session: Session, plan_id: str) -> TicketPlanView:
    return view_plan(session, _plan_row(session, plan_id))


# --- checking a draft ----------------------------------------------------------


def _criteria_violations(items: list[TicketStudioDraftItem]) -> list[str]:
    """The criteria caps `create_ticket` enforces, asked before anything is created.

    Left to the commit they refuse at the item that breaks them, with the items
    before it already created.
    """
    violations: list[str] = []
    for item in items:
        criteria = normalize_criteria(item.acceptance_criteria)
        if len(criteria) > MAX_ACCEPTANCE_CRITERIA:
            violations.append(
                f"{item.ref}: {len(criteria)} acceptance criteria, over the cap of "
                f"{MAX_ACCEPTANCE_CRITERIA}; split the extra onto a second item"
            )
        long = [criterion for criterion in criteria if len(criterion) > MAX_CRITERION_CHARS]
        if long:
            violations.append(
                f"{item.ref}: {len(long)} acceptance criteria longer than "
                f"{MAX_CRITERION_CHARS} characters; write each as one behaviour a test can pin"
            )
    return violations


def _parent_workspace_violations(
    items: list[TicketStudioDraftItem], *, parent: Ticket | None, home: Workspace
) -> list[str]:
    """Root items that would leave the parent ticket's workspace.

    `PlanCommit` checks a parent link between two draft items; a root item hangs
    off the plan's parent ticket instead, and `create_ticket` refuses that link
    across workspaces too, part way through the commit. An initiative parent
    binds to no workspace, so it takes children from any.
    """
    if parent is None or parent.work_item_type == WorkItemType.INITIATIVE:
        return []
    return [
        f"{item.ref}: lands in '{item.workspace_slug}' but hangs off {parent.external_id} in "
        f"'{home.slug}'; a parent link may not cross a workspace, so leave its workspace blank "
        "or put it under a milestone of its own workspace"
        for item in items
        if not item.parent_ref and item.workspace_slug and item.workspace_slug != home.slug
    ]


def _missing_edge_targets(session: Session, items: list[TicketStudioDraftItem]) -> list[str]:
    """Edge targets that are not draft refs and name no ticket in this database."""
    refs = {item.ref for item in items}
    outside = dict.fromkeys(
        target.strip()
        for item in items
        for target in (*item.depends_on, *item.related_to)
        if target.strip() and target.strip() not in refs
    )
    violations: list[str] = []
    for target in outside:
        try:
            resolve_prerequisites(session, [target])
        except ValueError as exc:
            # Reported, not swallowed: it is one line of the refusal.
            violations.append(f"edge target '{target}': {exc}")
    return violations


def _draft_violations(
    session: Session,
    plan: TicketPlan,
    items: list[TicketStudioDraftItem],
    documents: list[TicketStudioPlanDocument],
    *,
    home: Workspace,
    parent: Ticket | None,
    plan_workspaces: list[str],
) -> list[str]:
    """Every reason this whole draft could not be created, every item taken as selected."""
    if not items:
        return ["a plan needs at least one item"]
    whole = [item.model_copy(update={"selected": True}) for item in items]
    violations = find_hierarchy_violations(
        whole, parent_type=parent.work_item_type if parent else None
    )
    violations.extend(_criteria_violations(whole))
    violations.extend(_parent_workspace_violations(whole, parent=parent, home=home))
    violations.extend(
        PlanCommit(
            session,
            plan,
            home_workspace=home,
            parent_ticket=parent,
            selected=whole,
            full_draft=whole,
            plan_workspaces=plan_workspaces,
            documents=documents,
        ).violations()
    )
    violations.extend(_missing_edge_targets(session, whole))
    return violations


def _all_workspace_slugs(session: Session, home: Workspace) -> list[str]:
    """The workspaces an item may land in: the home one first, then every other."""
    others = session.exec(select(Workspace.slug).order_by(col(Workspace.slug))).all()
    return [home.slug, *(slug for slug in others if slug != home.slug)]


def _home_workspace(
    session: Session,
    chat_session: BaxterChatSession,
    parent: Ticket | None,
    items: list[TicketStudioDraftItem],
) -> Workspace:
    """Where an item naming no workspace lands.

    The parent's workspace when it has one, since a child may not leave it; else
    the first workspace an item names; else the chat's own host.
    """
    workspace = workspace_for_ticket(session, parent) if parent is not None else None
    if workspace is not None:
        return workspace
    named = next(
        (
            item.workspace_slug
            for item in items
            if item.workspace_slug and item.work_item_type != WorkItemType.INITIATIVE
        ),
        "",
    )
    if named:
        workspace = session.exec(select(Workspace).where(Workspace.slug == named)).first()
        if workspace is not None:
            return workspace
    host = session.get(Workspace, chat_session.workspace_id)
    if host is None:
        raise ValueError("The workspace this chat runs in no longer exists")
    return host


# --- writing ---------------------------------------------------------------------


def _placed(items: list[TicketStudioDraftItem], home: Workspace) -> list[TicketStudioDraftItem]:
    """The items with the workspace each will be created in written on it.

    The commit creates an item naming no workspace in the home workspace; the
    stored draft says so, so the card groups, filters and counts it there rather
    than under "No workspace". An initiative belongs to no workspace and keeps none.
    """
    return [
        item.model_copy(update={"workspace_slug": home.slug})
        if not item.workspace_slug and item.work_item_type != WorkItemType.INITIATIVE
        else item
        for item in items
    ]


def propose_plan(
    session: Session,
    *,
    chat_session_id: str,
    title: str,
    brief: str,
    parent_ticket: str,
    items: list[TicketStudioDraftItem],
    documents: list[TicketStudioPlanDocument],
) -> ProposedPlan:
    """Hold a new plan for review, replacing the chat's earlier drafts.

    A draft whose commit already created something is NOT replaced: it is a
    half-created plan, and its card is the only place it can be resumed.
    """
    chat_session = session.get(BaxterChatSession, chat_session_id.strip())
    if chat_session is None:
        raise ValueError(f"Chat session not found: {chat_session_id}")
    parent = (
        OrchestrationCallbackService(session).resolve_ticket(ticket_id=parent_ticket.strip())
        if parent_ticket.strip()
        else None
    )
    home = _home_workspace(session, chat_session, parent, items)
    items = _placed(items, home)
    plan_workspaces = _all_workspace_slugs(session, home)
    plan = TicketPlan(
        chat_session_id=chat_session.id,
        workspace_id=home.id,
        parent_ticket_id=parent.id if parent else None,
        title=title.strip(),
        brief=brief,
        draft_json=_ITEMS.dump_json(items).decode(),
        documents_json=_DOCUMENTS.dump_json(documents).decode(),
        plan_workspaces_json=json.dumps(plan_workspaces),
    )
    violations = _draft_violations(
        session, plan, items, documents, home=home, parent=parent, plan_workspaces=plan_workspaces
    )
    if violations:
        raise TicketPlanInvalid(violations)

    superseded: list[str] = []
    for earlier in session.exec(
        select(TicketPlan).where(
            TicketPlan.chat_session_id == chat_session.id,
            TicketPlan.status == TicketPlanStatus.DRAFT,
        )
    ).all():
        if load_ledger(earlier)["items"]:
            continue
        earlier.status = TicketPlanStatus.SUPERSEDED
        earlier.updated_at = utcnow()
        session.add(earlier)
        superseded.append(earlier.id)
    session.add(plan)
    session.commit()
    session.refresh(plan)
    return ProposedPlan(plan=view_plan(session, plan), superseded_plan_ids=superseded)


def _require_draft(plan: TicketPlan) -> None:
    if plan.status != TicketPlanStatus.DRAFT:
        raise TicketPlanNotDraft(
            f"This plan is {plan.status.value}; only a draft plan can be changed or created"
        )


def update_plan_draft(
    session: Session, plan_id: str, items: list[TicketStudioDraftItem]
) -> TicketPlanView:
    """Save the operator's edits and selection, checked as a whole draft."""
    plan = _plan_row(session, plan_id)
    _require_draft(plan)
    home = session.get(Workspace, plan.workspace_id)
    if home is None:
        raise ValueError("This plan's home workspace no longer exists")
    items = _placed(items, home)
    parent = session.get(Ticket, plan.parent_ticket_id) if plan.parent_ticket_id else None
    plan_workspaces = _all_workspace_slugs(session, home)
    violations = _draft_violations(
        session,
        plan,
        items,
        _documents(plan),
        home=home,
        parent=parent,
        plan_workspaces=plan_workspaces,
    )
    if violations:
        raise TicketPlanInvalid(violations)
    plan.draft_json = _ITEMS.dump_json(items).decode()
    plan.plan_workspaces_json = json.dumps(plan_workspaces)
    plan.updated_at = utcnow()
    session.add(plan)
    session.commit()
    session.refresh(plan)
    return view_plan(session, plan)


_committing: set[str] = set()
_committing_lock = threading.Lock()


@contextmanager
def _sole_commit(plan_id: str) -> Iterator[None]:
    """One commit of a plan at a time; a second press while one runs is refused.

    The status check alone cannot stop it: a plan stays DRAFT until its commit
    finishes, and two concurrent passes over one ledger would both create the
    items neither had recorded yet.
    """
    with _committing_lock:
        if plan_id in _committing:
            raise TicketPlanCommitRunning("This plan is already being created")
        _committing.add(plan_id)
    try:
        yield
    finally:
        with _committing_lock:
            _committing.discard(plan_id)


def commit_ticket_plan(session: Session, plan_id: str) -> TicketStudioCommitResult:
    """Create the selected items, resuming whatever an earlier pass already created.

    Documents follow their ticket: one recorded against a deselected item is not
    written, because the ticket it describes is not being created.
    """
    plan = _plan_row(session, plan_id)
    _require_draft(plan)
    with _sole_commit(plan.id):
        home = session.get(Workspace, plan.workspace_id)
        if home is None:
            raise ValueError("This plan's home workspace no longer exists")
        draft = _items(plan)
        selected = [item for item in draft if item.selected]
        if not selected:
            raise ValueError("No item is selected; select at least one to create")
        parent = session.get(Ticket, plan.parent_ticket_id) if plan.parent_ticket_id else None
        violations = find_hierarchy_violations(
            selected, parent_type=parent.work_item_type if parent else None
        )
        if violations:
            raise TicketPlanInvalid(violations)
        selected_refs = {item.ref for item in selected}
        result = commit_plan(
            session,
            plan,
            home_workspace=home,
            parent_ticket=parent,
            selected=selected,
            full_draft=draft,
            plan_workspaces=_plan_workspaces(plan) or [home.slug],
            documents=[doc for doc in _documents(plan) if doc.ticket_ref in selected_refs],
            committed_by=COMMITTED_BY,
        )
        plan.status = TicketPlanStatus.COMMITTED
        plan.updated_at = utcnow()
        session.add(plan)
        session.commit()
        return result


# --- what other deletes owe a plan ------------------------------------------------


def delete_chat_plans(session: Session, chat_session_id: str) -> None:
    """Drop a deleted chat's plans. Tickets a plan created are not touched."""
    for plan in session.exec(
        select(TicketPlan).where(TicketPlan.chat_session_id == chat_session_id)
    ).all():
        session.delete(plan)
    session.flush()
