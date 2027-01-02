"""Parent-level integration-review tickets.

A feature/milestone whose children carry the work gets one childless
integration-review child, which runs its own workflow to check the pieces fit
together. It runs last because it *depends on* its siblings (see
TicketDependencyService). Review children are created on persisted tickets — as a
post-commit step of a ticket plan, and by the standalone backfill — never as
draft items, so the scope preview and imports are left untouched.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from loregarden.models.domain import Ticket, TicketDependency, WorkItemType
from loregarden.services.discovered_work import (
    in_chunks,
    owned_children,
    owned_children_by_parent,
)
from loregarden.services.tickets.ticket_dependencies import (
    LazyWaitGraph,
    TicketDependencyService,
)
from loregarden.services.tickets.ticket_service import TicketService
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from sqlmodel import Session, col, select

INTEGRATION_REVIEW_TITLE = "Integration review"
INTEGRATION_REVIEW_DESCRIPTION = (
    "Review that this work item's children integrate correctly as a whole. Added "
    "automatically; it depends on its siblings, so it runs last."
)

INTEGRATION_REVIEW_CRITERIA = [
    "Every sibling's acceptance criteria still hold on the branch that holds them all.",
    "Behaviour that crosses two or more siblings is exercised together, and each gap found "
    "is fixed or filed.",
]

# The childless review item slots in as the valid non-bug child of its parent, so
# it runs its own workflow (an aggregator parent runs no stages of its own).
_REVIEW_CHILD_TYPE: dict[WorkItemType, WorkItemType] = {
    WorkItemType.MILESTONE: WorkItemType.FEATURE,
    WorkItemType.FEATURE: WorkItemType.CAPABILITY,
}


@dataclass(frozen=True)
class OwnedChild:
    """A child's identity, read once for the whole batch and kept.

    `session.commit()` expires every ORM row the session holds, and this pass
    commits once per review it creates — so children read as `Ticket` rows for
    the whole batch were re-SELECTed one at a time the moment anything touched an
    attribute after the next review landed, which is a grouped read paying for
    itself and then paying again (lg-carry-product-3348). Only the two fields
    this module asks of a child, so there is nothing left to go stale.
    """

    id: str
    is_integration_review: bool

    @classmethod
    def of(cls, children: Iterable[Ticket]) -> list[OwnedChild]:
        return [
            cls(id=child.id, is_integration_review=child.is_integration_review)
            for child in children
        ]


def review_child_type(parent_type: WorkItemType | None) -> WorkItemType | None:
    """The work-item type an integration-review child takes under ``parent_type``,
    or None for parents that don't get one (capability/task/bug, or no parent)."""
    if parent_type is None:
        return None
    return _REVIEW_CHILD_TYPE.get(parent_type)


def link_review_to_siblings(
    session: Session,
    review_ticket_id: str,
    *,
    created_by: str = "",
    siblings: Sequence[OwnedChild] | None = None,
    waits: LazyWaitGraph | None = None,
) -> list[TicketDependency]:
    """Make an integration-review ticket depend on each of its non-review siblings,
    so it runs after them. Idempotent (add_dependency dedupes).

    ``siblings`` is the parent's owned children read once for the whole commit and
    ``waits`` the batch's wait graph, loaded once across every review the commit
    links; without them this reads each itself.
    """
    review = session.get(Ticket, review_ticket_id)
    if not review or not review.parent_ticket_id:
        return []
    if siblings is None:
        # An undecided or deferred finding is not a sibling's work: the review
        # never waits on it, which is `owned_children`'s filter and not a copy of it.
        siblings = OwnedChild.of(session.exec(owned_children(review.parent_ticket_id)).all())
    graph = (waits or LazyWaitGraph(session)).graph()
    # The review did not exist when the graph was loaded, and its parent is done
    # only once it is: without this the batch cannot see a loop running through it.
    graph.add_child(review.parent_ticket_id, review.id)
    dep_svc = TicketDependencyService(session)
    edges: list[TicketDependency] = []
    for sibling in siblings:
        if sibling.id == review.id or sibling.is_integration_review:
            continue
        edges.append(
            dep_svc.add_dependency(review.id, sibling.id, created_by=created_by, graph=graph)
        )
    return edges


def ensure_review_child(
    session: Session,
    parent: Ticket,
    *,
    created_by: str = "",
    children: Sequence[OwnedChild] | None = None,
    waits: LazyWaitGraph | None = None,
) -> str | None:
    """Ensure ``parent`` (a feature/milestone) has an integration-review child wired
    to depend on its real siblings. Creates one when the parent has real children
    and no review child yet; otherwise (re-)links an existing review child's
    dependencies. Idempotent. Returns a newly created review id, else None.

    ``children`` is ``parent``'s owned children when a caller has already read
    them for a whole batch of parents (`ensure_reviews_for_tickets`), and
    ``waits`` the wait graph that batch shares.
    """
    review_type = review_child_type(parent.work_item_type)
    if review_type is None or parent.is_integration_review:
        return None
    if children is None:
        children = OwnedChild.of(session.exec(owned_children(parent.id)).all())
    if not any(not c.is_integration_review for c in children):
        return None
    existing = [c for c in children if c.is_integration_review]
    if existing:
        for review in existing:
            link_review_to_siblings(
                session, review.id, created_by=created_by, siblings=children, waits=waits
            )
        return None
    workspace = workspace_for_ticket(session, parent)
    if not workspace:
        return None
    review = TicketService(session).create_ticket(
        workspace_slug=workspace.slug,
        title=INTEGRATION_REVIEW_TITLE,
        work_item_type=review_type,
        parent_ticket_id=parent.id,
        description=INTEGRATION_REVIEW_DESCRIPTION,
        acceptance_criteria=INTEGRATION_REVIEW_CRITERIA,
        is_integration_review=True,
    )
    link_review_to_siblings(
        session, review.id, created_by=created_by, siblings=children, waits=waits
    )
    return review.id


def _tickets_by_id(session: Session, ticket_ids: Sequence[str]) -> dict[str, Ticket]:
    """The rows ``ticket_ids`` name, read a chunk at a time rather than one by one."""
    found: dict[str, Ticket] = {}
    for chunk in in_chunks(ticket_ids):
        for ticket in session.exec(select(Ticket).where(col(Ticket.id).in_(chunk))).all():
            found[ticket.id] = ticket
    return found


def ensure_reviews_for_tickets(
    session: Session, ticket_ids: list[str], *, created_by: str = ""
) -> list[str]:
    """Ensure an integration-review child for each given ticket that is a
    feature/milestone with children. Used as the ticket-plan post-commit step.

    The candidates and their children are read as two grouped queries per chunk of
    ids, not one `session.get` and one `owned_children` per candidate: over the
    121-item reference plan that was 241 reads for a question two answer
    (lg-carry-product-3348). One wait graph is shared across every review the pass
    links, and is loaded only once a review actually has an edge to write.
    """
    candidates = _tickets_by_id(session, ticket_ids)
    children_by_parent = {
        parent_id: OwnedChild.of(children)
        for parent_id, children in owned_children_by_parent(session, list(candidates)).items()
    }
    waits = LazyWaitGraph(session)
    created: list[str] = []
    for tid in ticket_ids:
        ticket = candidates.get(tid)
        if ticket is None:
            continue
        new_id = ensure_review_child(
            session,
            ticket,
            created_by=created_by,
            children=children_by_parent.get(tid, []),
            waits=waits,
        )
        if new_id:
            created.append(new_id)
    return created


def backfill_integration_reviews(
    session: Session, *, workspace_slug: str | None = None, created_by: str = "backfill"
) -> list[str]:
    """Give every existing feature/milestone parent that has real children — and no
    integration-review child yet — one, wired to depend on its siblings. Existing
    review children just get their sibling dependencies (re-)linked. Idempotent.
    Returns the ids of newly created review tickets.
    """
    parents = session.exec(
        select(Ticket).where(
            Ticket.work_item_type.in_([WorkItemType.FEATURE, WorkItemType.MILESTONE])
        )
    ).all()
    children_by_parent = {
        parent_id: OwnedChild.of(children)
        for parent_id, children in owned_children_by_parent(
            session, [parent.id for parent in parents]
        ).items()
    }
    waits = LazyWaitGraph(session)
    created: list[str] = []
    for parent in parents:
        if workspace_slug:
            ws = workspace_for_ticket(session, parent)
            if not ws or ws.slug != workspace_slug:
                continue
        new_id = ensure_review_child(
            session,
            parent,
            created_by=created_by,
            children=children_by_parent.get(parent.id, []),
            waits=waits,
        )
        if new_id:
            created.append(new_id)
    return created
