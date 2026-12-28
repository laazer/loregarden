"""Build ticket trees and validate parent-child relationships."""

from __future__ import annotations

from loregarden.models.domain import (
    VALID_HIERARCHY,
    AgentRetry,
    BlockedOn,
    Ticket,
    TicketTreeNode,
    WaitingOnRef,
    WorkItemType,
    Workspace,
)
from loregarden.services.tickets.ticket_dependencies import refuse_reparent_onto_a_prerequisite
from loregarden.services.tickets.ticket_ids import respell_external_id
from loregarden.services.tickets.ticket_split_view import split_ticket_ids
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from sqlmodel import Session, col, func, select

#: SQLite's bound-parameter limit is far above this; it keeps one IN list small.
_CHILD_COUNT_CHUNK = 500


def child_count(session: Session, ticket_id: str) -> int:
    return child_counts(session, [ticket_id]).get(ticket_id, 0)


def child_counts(session: Session, ticket_ids: list[str]) -> dict[str, int]:
    """Direct children per ticket, counted in SQL. A ticket with none is absent."""
    counts: dict[str, int] = {}
    for start in range(0, len(ticket_ids), _CHILD_COUNT_CHUNK):
        chunk = ticket_ids[start : start + _CHILD_COUNT_CHUNK]
        rows = session.exec(
            select(Ticket.parent_ticket_id, func.count())
            .where(col(Ticket.parent_ticket_id).in_(chunk))
            .group_by(Ticket.parent_ticket_id)
        ).all()
        counts.update({parent_id: count for parent_id, count in rows if parent_id})
    return counts


def collect_ticket_scope_ids(session: Session, ticket_id: str) -> list[str]:
    """Ticket id plus all descendant work items (for triage/inbox roll-up)."""
    scope = [ticket_id]
    queue = [ticket_id]
    while queue:
        parent_id = queue.pop()
        children = session.exec(select(Ticket.id).where(Ticket.parent_ticket_id == parent_id)).all()
        for child_id in children:
            if child_id not in scope:
                scope.append(child_id)
                queue.append(child_id)
    return scope


def validate_parent_child(parent_type: WorkItemType, child_type: WorkItemType) -> None:
    allowed = VALID_HIERARCHY.get(parent_type, [])
    if child_type not in allowed:
        raise ValueError(
            f"{parent_type.value} cannot contain {child_type.value}; "
            f"allowed: {[t.value for t in allowed]}"
        )


#: Types that may sit at the forest root (parent_ticket_id is None).
_PARENTLESS_TYPES = frozenset({WorkItemType.INITIATIVE, WorkItemType.MILESTONE})


def validate_parent_assignment(child_type: WorkItemType, parent_type: WorkItemType | None) -> None:
    """Pure parent-link rules for create / reparent / import / finalize.

    Load, same-workspace, and cycle checks stay at the Session call site.
    """
    if parent_type is None:
        if child_type not in _PARENTLESS_TYPES:
            raise ValueError(f"{child_type.value} requires a parent work item")
        return
    validate_parent_child(parent_type, child_type)


def build_tree(
    session: Session,
    tickets: list[Ticket],
    *,
    stage_names: dict[str, str] | None = None,
    members: dict[str, list[str]] | None = None,
    blocked_on: dict[str, BlockedOn] | None = None,
    agent_retry: dict[str, AgentRetry] | None = None,
    waiting_on: dict[str, list[WaitingOnRef]] | None = None,
) -> list[TicketTreeNode]:
    """Assemble a forest from a flat ticket list (roots = no parent).

    ``members`` maps an initiative id to the ids it tracks without parenting
    them. Each one present in ``tickets`` is listed again under the initiative,
    after its children, as a leaf ``member_link`` copy.
    """
    stage_names = stage_names or {}
    members = members or {}
    blocked_on = blocked_on or {}
    agent_retry = agent_retry or {}
    waiting_on = waiting_on or {}
    by_id = {t.id: t for t in tickets}
    split_ids = split_ticket_ids(session, [t.id for t in tickets])
    workspace_slugs: dict[str | None, str] = {None: ""}
    for ticket in tickets:
        wid = ticket.workspace_id
        if wid is None or wid in workspace_slugs:
            continue
        ws = session.get(Workspace, wid)
        workspace_slugs[wid] = ws.slug if ws else ""
    children_map: dict[str | None, list[Ticket]] = {}
    for t in tickets:
        pid = t.parent_ticket_id
        if pid and pid not in by_id:
            pid = None
        children_map.setdefault(pid, []).append(t)

    def sort_key(t: Ticket) -> tuple:
        type_order = {
            WorkItemType.INITIATIVE: 0,
            WorkItemType.MILESTONE: 1,
            WorkItemType.FEATURE: 2,
            WorkItemType.CAPABILITY: 3,
            WorkItemType.TASK: 4,
            WorkItemType.BUG: 5,
        }
        return (type_order.get(t.work_item_type, 9), t.priority, t.external_id)

    def leaf(ticket: Ticket) -> TicketTreeNode:
        return TicketTreeNode(
            id=ticket.id,
            external_id=ticket.external_id,
            title=ticket.title,
            state=ticket.state,
            priority=ticket.priority,
            work_item_type=ticket.work_item_type,
            workspace_slug=workspace_slugs.get(ticket.workspace_id, ""),
            workflow_stage_name=stage_names.get(ticket.id, ""),
            workflow_stage_status=ticket.workflow_stage_status,
            blocked_on=blocked_on.get(ticket.id),
            agent_retry=agent_retry.get(ticket.id),
            waiting_on=waiting_on.get(ticket.id, []),
            was_split=ticket.id in split_ids,
        )

    def member_node(ticket: Ticket) -> TicketTreeNode:
        # The real parent may be filtered out of `tickets`; the identity map usually has it.
        parent = session.get(Ticket, ticket.parent_ticket_id) if ticket.parent_ticket_id else None
        return leaf(ticket).model_copy(
            update={
                "member_link": True,
                "home_parent_external_id": parent.external_id if parent else "",
            }
        )

    def node_for(ticket: Ticket) -> TicketTreeNode:
        kids = sorted(children_map.get(ticket.id, []), key=sort_key)
        # Parented wins, as in `initiative_coverage`: a child is not listed twice.
        tracked = sorted(
            (
                by_id[mid]
                for mid in members.get(ticket.id, [])
                if mid in by_id and by_id[mid].parent_ticket_id != ticket.id
            ),
            key=sort_key,
        )
        children = [node_for(k) for k in kids] + [member_node(m) for m in tracked]
        return leaf(ticket).model_copy(update={"child_count": len(children), "children": children})

    roots = sorted(children_map.get(None, []), key=sort_key)
    return [node_for(r) for r in roots]


def _is_descendant(session: Session, *, candidate: Ticket, ancestor: Ticket) -> bool:
    """Whether `candidate` sits somewhere under `ancestor`.

    Walks parent links upward, which is bounded by the depth of the tree rather
    than its width. The `seen` set is not defensive: it is what stops an
    already-corrupt cycle in the stored data from hanging the request that
    would otherwise report it.
    """
    seen: set[str] = set()
    current: Ticket | None = candidate
    while current is not None and current.parent_ticket_id:
        if current.parent_ticket_id in seen:
            return False
        seen.add(current.parent_ticket_id)
        if current.parent_ticket_id == ancestor.id:
            return True
        current = session.get(Ticket, current.parent_ticket_id)
    return False


def reparent_ticket(session: Session, ticket: Ticket, parent_ticket_id: str | None) -> Ticket:
    """Move a work item under a different parent.

    Exists so a human-gated ticket can be lifted out of a critical path
    directly, rather than by the four-step manual workaround parking replaces:
    split the work, amend the criteria, clear the block, mark it done
    (lg-workflow-integrity-449).

    Lives here rather than on `TicketService` for two reasons. It is the same
    concern `validate_parent_child` already owns, and `ticket_service` imports
    `orchestration` at module level — so the REST patch path could only reach a
    method on that service through a function-local import, which this repo
    treats as a cycle to fix rather than a cycle to dodge.

    The rules are creation's rules: `validate_parent_assignment` owns parentless
    allowlist and type-pair legality. The one rule creation does not need is the
    cycle check — a ticket being created has no descendants, so only a move can
    put a ticket underneath itself.
    """
    if parent_ticket_id is None:
        validate_parent_assignment(ticket.work_item_type, None)
        ticket.parent_ticket_id = None
    else:
        parent = session.get(Ticket, parent_ticket_id)
        if not parent:
            raise ValueError("Parent work item not found in workspace")
        # Null-workspace INITIATIVE parents may own a workspace-bound child.
        if parent.workspace_id is not None and parent.workspace_id != ticket.workspace_id:
            raise ValueError("Parent work item not found in workspace")
        if parent.id == ticket.id:
            raise ValueError("A work item cannot be its own parent")
        if _is_descendant(session, candidate=parent, ancestor=ticket):
            raise ValueError("Cannot reparent a work item beneath one of its own descendants")
        validate_parent_assignment(ticket.work_item_type, parent.work_item_type)
        if ticket.is_integration_review and parent.work_item_type == WorkItemType.INITIATIVE:
            # It depends on its siblings so that it runs last; away from them it reviews nothing.
            raise ValueError("An integration review stays with the work it reviews")
        refuse_reparent_onto_a_prerequisite(session, ticket.id, parent.id)
        ticket.parent_ticket_id = parent.id

    ticket.revision += 1
    ticket.last_updated_by = "human"
    session.add(ticket)
    _respell_subtree(session, ticket)
    return ticket


def _respell_subtree(session: Session, ticket: Ticket) -> None:
    """Re-derive the milestone segment of ``ticket`` and everything under it.

    A move can put the subtree under a different milestone, or under none, and
    every descendant's id carries that segment too. The number is unchanged, so
    the old spelling still resolves. Initiatives keep their global ``init-*``
    id, and rows that predate ``ticket_number`` keep theirs rather than being
    spelled ``-0``.
    """
    if ticket.workspace_id is None:
        return
    workspace = workspace_for_ticket(session, ticket)
    if workspace is None:
        return
    for item in [ticket, *descendants_by_root(session, [ticket.id])[ticket.id]]:
        if item.ticket_number:
            respell_external_id(session, item, workspace)
            session.add(item)


def descendants_by_root(session: Session, root_ids: list[str]) -> dict[str, list[Ticket]]:
    """Every descendant of each root, one query per tree level."""
    owner: dict[str, str] = {root: root for root in root_ids}
    found: dict[str, list[Ticket]] = {root: [] for root in root_ids}
    frontier = list(root_ids)
    while frontier:
        rows = session.exec(select(Ticket).where(col(Ticket.parent_ticket_id).in_(frontier))).all()
        frontier = []
        for child in rows:
            if child.id in owner:  # a parent cycle is a data bug; do not loop on it
                continue
            root = owner[child.parent_ticket_id or ""]
            owner[child.id] = root
            found[root].append(child)
            frontier.append(child.id)
    return found
