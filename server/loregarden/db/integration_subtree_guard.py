"""An integration point's whole subtree sits in one workspace.

An integration point is an assembly whose descendants' work lands on its branch,
and a branch lives in one repository, so one workspace. An initiative has no
workspace to hold the tree together, which is why this is a rule about the
subtree and not about the parent edge.

Registered on the session, not at the writers, because about thirty files assign
`parent_ticket_id` and only `hierarchy_service.reparent_ticket` and
`TicketService._validated_parent` ever checked a workspace. A new writer inherits
the rule instead of remembering it; `tests/test_integration_subtree_writers.py`
walks the writers and fails on one it has not seen.

**What it refuses**, judged on what the flush would leave, overlaying the
objects the flush carries on the stored rows (`move_ticket_workspace` moves a
whole subtree in one flush, and a new point and its new child arrive together):

- a ticket created or reparented under an integration point (or a descendant of
  one) in another workspace; its own subtree comes with it;
- one descendant's workspace moved away from the point's;
- `is_integration_point` set on a ticket whose subtree already spans workspaces;
- the point's own workspace changed while a descendant stays.

Initiatives (no workspace) never trip it, as parent, ancestor or descendant.

**Cost.** A flush with no Ticket that is new, or whose parent, workspace or flag
changed, returns before any query. A pre-existing spanning tree is not refused
for an unrelated edit: only the tickets a flush moves are judged.
"""

from __future__ import annotations

from collections.abc import Iterable

from loregarden.models.domain import Ticket, WorkItemType, Workspace
from sqlalchemy import event, inspect, select
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import UOWTransaction

# ceiling: raw SQL and bulk update() writes bypass ORM events, so a writer that skips the session is unguarded; holds for 0 such writers today (the census test lists every writer) -- upgrade: a SQLite trigger on tickets enforcing the same rule in the database
#: The attributes whose change can put a ticket in the wrong workspace for its tree.
_WATCHED = ("parent_ticket_id", "workspace_id", "is_integration_point")


class IntegrationSubtreeWorkspaceError(ValueError):
    """A write that would leave an integration point's subtree in two workspaces."""


def _changed(ticket: Ticket, attribute: str) -> bool:
    return inspect(ticket).attrs[attribute].history.has_changes()


def _is_point(ticket: Ticket) -> bool:
    return ticket.is_integration_point and ticket.work_item_type is not WorkItemType.INITIATIVE


def _label(ticket: Ticket) -> str:
    return ticket.external_id or ticket.id


class _Overlay:
    """The ticket tree as the flush would leave it: pending objects over stored rows."""

    def __init__(self, session: OrmSession, pending: Iterable[Ticket]) -> None:
        self.session = session
        self.pending = {ticket.id: ticket for ticket in pending}

    def get(self, ticket_id: str) -> Ticket | None:
        return self.pending.get(ticket_id) or self.session.get(Ticket, ticket_id)

    def ancestors(self, ticket: Ticket) -> list[Ticket]:
        """Parents, nearest first. Ends at no parent, a missing row, or a cycle."""
        chain: list[Ticket] = []
        seen = {ticket.id}
        parent_id = ticket.parent_ticket_id
        while parent_id and parent_id not in seen:
            seen.add(parent_id)
            parent = self.get(parent_id)
            if parent is None:
                break
            chain.append(parent)
            parent_id = parent.parent_ticket_id
        return chain

    def children(self, ticket_id: str) -> list[Ticket]:
        stored = self.session.scalars(
            select(Ticket).where(Ticket.parent_ticket_id == ticket_id)
        ).all()
        # A stored row this flush reparents still matches the query; its current value does not.
        found = {child.id: child for child in stored if child.parent_ticket_id == ticket_id}
        for child in self.pending.values():
            if child.parent_ticket_id == ticket_id:
                found.setdefault(child.id, child)
        return list(found.values())

    def subtree(self, ticket: Ticket, *, stored: bool = True) -> list[Ticket]:
        """Every descendant, breadth first; cycle-safe. A new ticket has no stored children."""
        out: list[Ticket] = []
        seen = {ticket.id}
        frontier = [ticket]
        while frontier:
            nxt: list[Ticket] = []
            for node in frontier:
                kids = (
                    self.children(node.id)
                    if stored
                    else [t for t in self.pending.values() if t.parent_ticket_id == node.id]
                )
                for kid in kids:
                    if kid.id not in seen:
                        seen.add(kid.id)
                        out.append(kid)
                        nxt.append(kid)
            frontier = nxt
        return out


def _refuse(
    session: OrmSession, point: Ticket, offender: Ticket
) -> IntegrationSubtreeWorkspaceError:
    def slug(workspace_id: str | None) -> str:
        workspace = session.get(Workspace, workspace_id) if workspace_id else None
        return workspace.slug if workspace is not None else str(workspace_id)

    return IntegrationSubtreeWorkspaceError(
        f"Integration point {_label(point)} (workspace {slug(point.workspace_id)}) must keep its "
        f"whole subtree in one workspace, but {_label(offender)} would sit in workspace "
        f"{slug(offender.workspace_id)}. Move the subtree together (loregarden_move_ticket_workspace) "
        "or keep the ticket in the point's workspace."
    )


def _first_offender(point: Ticket, nodes: Iterable[Ticket]) -> Ticket | None:
    """The first node in a workspace other than the point's; initiatives hold none."""
    for node in nodes:
        if node.workspace_id is not None and node.workspace_id != point.workspace_id:
            return node
    return None


def _judge(overlay: _Overlay, ticket: Ticket, *, new: bool) -> None:
    """Refuse the flush if `ticket`'s change leaves a point's subtree spanning workspaces."""
    points = [a for a in overlay.ancestors(ticket) if _is_point(a)]
    is_point = _is_point(ticket)
    if not points and not is_point:
        return
    moved_parent = new or _changed(ticket, "parent_ticket_id")
    # Its own subtree comes along when it is new or reparented, and when it is itself
    # the point whose flag or workspace changed.
    descendants = overlay.subtree(ticket, stored=not new) if moved_parent or is_point else []
    for point in points:
        offender = _first_offender(point, [ticket, *descendants])
        if offender is not None:
            raise _refuse(overlay.session, point, offender)
    if is_point:
        offender = _first_offender(ticket, descendants)
        if offender is not None:
            raise _refuse(overlay.session, ticket, offender)


@event.listens_for(OrmSession, "before_flush")
def guard_integration_subtrees(
    session: OrmSession, _flush: UOWTransaction, _objects: object
) -> None:
    """Judge every ticket this flush creates or moves; query nothing when there is none."""
    # session.new/dirty is SQLAlchemy's heterogeneous set of every mapped object in the
    # flush; there is no protocol to dispatch on, only the type.
    # isinstance: SQLAlchemy session sets hold every mapped class
    new = [o for o in session.new if isinstance(o, Ticket)]  # py-org: allow-isinstance
    # isinstance: SQLAlchemy session sets hold every mapped class
    dirty = [o for o in session.dirty if isinstance(o, Ticket)]  # py-org: allow-isinstance
    moved = [t for t in dirty if any(_changed(t, name) for name in _WATCHED)]
    if not new and not moved:
        return
    with session.no_autoflush:
        overlay = _Overlay(session, [*new, *dirty])
        for ticket in new:
            _judge(overlay, ticket, new=True)
        for ticket in moved:
            _judge(overlay, ticket, new=False)
