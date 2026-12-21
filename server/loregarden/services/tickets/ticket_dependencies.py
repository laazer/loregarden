"""Ticket dependency edges: directed, best-effort "waits for" links.

``ticket_id`` depends on ``depends_on_ticket_id`` and should run after it. The
edges are kept acyclic on insert, and a ticket cannot wait on an ancestor:
the parent is done only when its children are, so that edge deadlocks both.

Two consumers, and they answer different questions. ``order_children_for_subtree``
in subtree_auto_run asks *what order should these siblings run in*, and ignores
edges pointing outside the sibling set. ``unmet_prerequisites`` here asks *may
this ticket start at all*, and ignores nothing — which is what makes an edge to
another workspace mean something. Before it existed, every cross-workspace edge
was recorded, rendered in the UI as a prerequisite, and had no effect on
anything (676).

Enforcement is deliberately asymmetric, and the asymmetry is the point:

- The orchestrator will not *choose* a ticket whose prerequisites are unmet. It
  holds it and reports why, the way it already holds a parked child.
- An operator starting a named ticket is not blocked. That escape is why this
  module said edges "do not hard-block a standalone run" from the beginning, and
  removing it would let one stale edge wedge a ticket with no way out.

So the system stops picking up work that cannot succeed yet, and a person can
still override it.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from loregarden.models.domain import Ticket, TicketDependency
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.deferral_state import is_deferred
from loregarden.services.discovered_work import held_out_ids
from loregarden.services.tickets.ticket_discovery import looks_like_ticket_uuid
from loregarden.services.tickets.ticket_ids import TicketNotFound, resolve_one
from sqlmodel import Session, select

#: Raised when an edge would wait on a parent (or further ancestor). Cycle
#: detection only walks ``ticket_dependencies``; the parent→child wait is
#: hierarchy, so this deadlock was invisible to it (lg-milestone-that-1604).
ANCESTOR_WAIT_REFUSED = (
    "A ticket cannot depend on an ancestor; a parent is done only when its children are"
)
REPARENT_ONTO_PREREQUISITE_REFUSED = (
    "Cannot reparent under a ticket this subtree already depends on"
)


class DependencyCycleError(ValueError):
    """Adding an edge would create a cycle in the dependency graph."""


def resolve_prerequisites(session: Session, refs: Iterable[str]) -> list[Ticket]:
    """The tickets ``refs`` name (UUIDs or external ids), in order, deduplicated.

    Raises `TicketNotFound` naming the first that resolves to nothing, so a
    caller can refuse before writing anything.
    """
    found: dict[str, Ticket] = {}
    for ref in refs:
        value = ref.strip()
        if not value:
            continue
        ticket = session.get(Ticket, value)
        if ticket is None:
            if looks_like_ticket_uuid(value):
                raise TicketNotFound(value)
            ticket = resolve_one(session, value)
        found.setdefault(ticket.id, ticket)
    return list(found.values())


def ancestor_ids(session: Session, ticket_id: str) -> set[str]:
    """Every parent walking up from ``ticket_id``, bounded by a seen-set so a
    stored parent cycle cannot hang the writer that would report it."""
    found: set[str] = set()
    current = session.get(Ticket, ticket_id)
    while current is not None and current.parent_ticket_id:
        if current.parent_ticket_id in found:
            break
        found.add(current.parent_ticket_id)
        current = session.get(Ticket, current.parent_ticket_id)
    return found


def refuse_wait_on_ancestor(
    session: Session,
    ticket_id: str,
    depends_on_ticket_id: str,
    *,
    graph: WaitGraph | None = None,
) -> None:
    """Raise if ``depends_on_ticket_id`` sits above ``ticket_id`` in the tree.

    ``graph`` answers from a batch's single read; without one the parent chain is
    walked a row at a time, which is what a lone writer pays for one edge.
    """
    above = graph.ancestors(ticket_id) if graph is not None else ancestor_ids(session, ticket_id)
    if depends_on_ticket_id in above:
        raise ValueError(ANCESTOR_WAIT_REFUSED)


def refuse_reparent_onto_a_prerequisite(
    session: Session, ticket_id: str, new_parent_id: str
) -> None:
    """Raise if attaching ``ticket_id`` under ``new_parent_id`` would make any
    ticket in that subtree wait on a new ancestor.

    The other half of the conjunction ``add_dependency`` refuses: a parent link
    completing an ancestor-wait. ``reparent_ticket`` and the workspace-move
    parent rewrite both call this before writing ``parent_ticket_id``.
    """
    new_ancestors = {new_parent_id} | ancestor_ids(session, new_parent_id)
    subtree = _subtree_ids(session, ticket_id)
    rows = session.exec(
        select(TicketDependency).where(TicketDependency.ticket_id.in_(subtree))
    ).all()
    if any(row.depends_on_ticket_id in new_ancestors for row in rows):
        raise ValueError(REPARENT_ONTO_PREREQUISITE_REFUSED)
    # Under its new parent the subtree is waited for by every new ancestor, so
    # one it already waits for, through edges or children, closes a loop.
    path = wait_path(session, ticket_id, new_ancestors)
    if path:
        raise DependencyCycleError(
            f"{REPARENT_ONTO_PREREQUISITE_REFUSED}: {' → '.join(path)}, and {path[-1]} would "
            f"then wait for {path[0]}"
        )


def refuse_prerequisites_for_new_child(
    session: Session,
    parent_id: str | None,
    prerequisites: Sequence[Ticket],
    *,
    waits: LazyWaitGraph | None = None,
) -> None:
    """Raise before a ticket is created under ``parent_id`` if one of its
    prerequisites would close a loop of waits.

    The new ticket has no edges or children yet, so the only loop it can close
    runs through its ancestors: each waits for it once it exists. Asked before
    the ticket is written, so a refusal leaves nothing behind. lg-milestone-
    that-2596 was committed first and refused after, and stayed as an ordinary
    child of its source with no finding recorded.

    ``waits`` is the create's own wait graph, so asking this of five
    prerequisites costs one read rather than five: the same question over the
    same graph, which `create_ticket` then hands to `add_dependency`
    (lg-carry-product-3348 C11).
    """
    if parent_id is None:
        return
    if not prerequisites:
        return
    graph = (waits or LazyWaitGraph(session)).graph()
    ancestors = {parent_id} | graph.ancestors(parent_id)
    for prerequisite in prerequisites:
        if prerequisite.id in ancestors:
            raise ValueError(ANCESTOR_WAIT_REFUSED)
        path = graph.wait_path(prerequisite.id, ancestors)
        if path:
            raise DependencyCycleError(
                f"{prerequisite.external_id} already waits for {path[-1]} "
                f"({' → '.join(path)}), and a ticket under it would close the loop"
            )


def _subtree_ids(session: Session, root_id: str) -> set[str]:
    found = {root_id}
    frontier = [root_id]
    while frontier:
        children = session.exec(
            select(Ticket.id).where(Ticket.parent_ticket_id.in_(frontier))
        ).all()
        frontier = [child_id for child_id in children if child_id not in found]
        found.update(frontier)
    return found


@dataclass(frozen=True)
class AncestorWait:
    """One ``ticket_dependencies`` row whose far end is an ancestor."""

    edge: TicketDependency
    dependent: Ticket
    ancestor: Ticket


def ancestor_waits(session: Session) -> list[AncestorWait]:
    """Edges from a ticket to a parent or further ancestor.

    Loads the parent map once and walks it in Python: the tree is hundreds of
    rows, and a recursive CTE would be the same walk with worse tests.
    """
    parent_of = dict(session.exec(select(Ticket.id, Ticket.parent_ticket_id)).all())
    tickets = {row.id: row for row in session.exec(select(Ticket)).all()}
    found: list[AncestorWait] = []
    for edge in session.exec(select(TicketDependency)).all():
        seen: set[str] = set()
        cursor = parent_of.get(edge.ticket_id) or None
        while cursor:
            if cursor == edge.depends_on_ticket_id:
                dependent = tickets.get(edge.ticket_id)
                ancestor = tickets.get(edge.depends_on_ticket_id)
                if dependent is not None and ancestor is not None:
                    found.append(AncestorWait(edge=edge, dependent=dependent, ancestor=ancestor))
                break
            if cursor in seen:
                break
            seen.add(cursor)
            cursor = parent_of.get(cursor) or None
    return found


def drop_ancestor_waits(session: Session, waits: Sequence[AncestorWait]) -> int:
    """Delete the given ancestor-wait edges. Re-reads each row; the world may
    have moved between detect and repair. Returns how many it deleted."""
    deleted = 0
    for wait in waits:
        edge = session.get(TicketDependency, wait.edge.id)
        if edge is None:
            continue
        session.delete(edge)
        deleted += 1
    if deleted:
        session.commit()
    return deleted


class TicketDependencyService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def add_dependency(
        self,
        ticket_id: str,
        depends_on_ticket_id: str,
        *,
        created_by: str = "",
        graph: WaitGraph | None = None,
    ) -> TicketDependency:
        """Link ``ticket_id`` to wait for ``depends_on_ticket_id``. Idempotent;
        rejects self-edges, ancestor-waits, and any edge that would close a cycle.

        ``graph`` is a batch's :class:`WaitGraph`, loaded once by the caller: the
        edge is validated against it and, once accepted, folded into it. Without
        one this loads its own. Either way this is the single writer and the
        single cycle rule — the batch is an argument to it, not a path beside it.
        """
        if ticket_id == depends_on_ticket_id:
            raise ValueError("A ticket cannot depend on itself")
        waits = graph if graph is not None else load_wait_graph(self.session)
        refuse_wait_on_ancestor(self.session, ticket_id, depends_on_ticket_id, graph=waits)
        existing = self.session.exec(
            select(TicketDependency).where(
                TicketDependency.ticket_id == ticket_id,
                TicketDependency.depends_on_ticket_id == depends_on_ticket_id,
            )
        ).first()
        if existing:
            return existing
        # A cycle would form iff the prospective prerequisite already waits,
        # by edges or through its children, for the dependent.
        path = waits.wait_path(depends_on_ticket_id, {ticket_id})
        if path:
            raise DependencyCycleError(
                f"{path[0]} already waits for {path[-1]} ({' → '.join(path)}); "
                "this edge would close the loop and nothing in it could start"
            )
        edge = TicketDependency(
            ticket_id=ticket_id,
            depends_on_ticket_id=depends_on_ticket_id,
            created_by=created_by,
        )
        self.session.add(edge)
        self.session.commit()
        self.session.refresh(edge)
        # After the check, so a refused edge is never left in a batch's graph.
        waits.add_edge(ticket_id, depends_on_ticket_id)
        return edge

    def remove_dependency(self, ticket_id: str, depends_on_ticket_id: str) -> bool:
        edge = self.session.exec(
            select(TicketDependency).where(
                TicketDependency.ticket_id == ticket_id,
                TicketDependency.depends_on_ticket_id == depends_on_ticket_id,
            )
        ).first()
        if not edge:
            return False
        self.session.delete(edge)
        self.session.commit()
        return True

    def prerequisites(self, ticket_id: str) -> list[str]:
        return list(
            self.session.exec(
                select(TicketDependency.depends_on_ticket_id).where(
                    TicketDependency.ticket_id == ticket_id
                )
            ).all()
        )

    #: A prerequisite stops blocking when it reaches one of these. ``WONT_DO``
    #: counts: work that will never be done cannot be waited for, and treating it
    #: as unmet is how a dependency graph deadlocks on a decision already taken.
    SATISFIED_STATES = CLOSED_TICKET_STATES

    def unmet_prerequisites(self, ticket_id: str) -> list[Ticket]:
        """Prerequisite tickets that have not reached a satisfied state.

        Returns the ticket rows, not ids, because the caller has to be able to
        *name* them — and for a cross-workspace edge the name alone is not
        enough. The board you are looking at does not show the other workspace,
        so "waiting on lor-extract-lore-35" is only actionable with the
        workspace beside it.

        No workspace filter, anywhere in this path. An edge is two ticket ids;
        that they belong to different workspaces is not a special case to
        support, it is the absence of a restriction nobody had reason to add.
        """
        prerequisite_ids = self.prerequisites(ticket_id)
        if not prerequisite_ids:
            return []
        rows = self.session.exec(select(Ticket).where(Ticket.id.in_(prerequisite_ids))).all()
        # A deferred prerequisite holds nothing (`ticket_deferral`).
        return [
            row for row in rows if row.state not in self.SATISFIED_STATES and not is_deferred(row)
        ]

    def dependents(self, ticket_id: str) -> list[str]:
        return list(
            self.session.exec(
                select(TicketDependency.ticket_id).where(
                    TicketDependency.depends_on_ticket_id == ticket_id
                )
            ).all()
        )

    def prerequisites_map(self, ticket_ids: list[str]) -> dict[str, set[str]]:
        """Prerequisite ids for each id in ``ticket_ids`` (edges to tickets outside
        the set are included; callers restrict to the set if they only order it)."""
        ids = set(ticket_ids)
        result: dict[str, set[str]] = {tid: set() for tid in ids}
        if not ids:
            return result
        rows = self.session.exec(
            select(TicketDependency).where(TicketDependency.ticket_id.in_(ids))
        ).all()
        for row in rows:
            result[row.ticket_id].add(row.depends_on_ticket_id)
        return result


@dataclass
class WaitGraph:
    """Every wait in the database, read once and walked in memory.

    A *wait* is what :func:`wait_path` says it is: a depends-on edge, and a
    parent, which is done only once its owned children are. Both are held here as
    adjacency maps so a batch of edges is checked against one read instead of one
    read per edge — 34,132 of one plan commit's 40,802 SQL statements were
    `wait_path` walking the graph from scratch for every edge the commit added
    (lg-carry-product-3348).

    Not a cache. :func:`load_wait_graph` reads the database on every call and the
    graph lives only as long as the batch it was loaded for; an edge the batch
    accepts is folded in with :meth:`add_edge`, so a loop closed *jointly* by two
    edges of one batch is refused on the second — the shape the per-edge check
    made unconstructible by committing every edge before checking the next.
    """

    #: ``ticket_id`` → the ids it waits for by edge.
    prerequisites: dict[str, list[str]] = field(default_factory=dict)
    #: ``parent_id`` → its owned children, the ones it is done only once they are.
    children: dict[str, list[str]] = field(default_factory=dict)
    #: ``ticket_id`` → its parent, for the ancestor-wait refusal.
    parent_of: dict[str, str] = field(default_factory=dict)
    #: ``ticket_id`` → ``external_id``, so a refusal names the path as it always has.
    names: dict[str, str] = field(default_factory=dict)

    def ancestors(self, ticket_id: str) -> set[str]:
        """Every parent walking up from ``ticket_id``, bounded by a seen-set so a
        stored parent cycle cannot hang the writer that would report it."""
        found: set[str] = set()
        cursor = self.parent_of.get(ticket_id)
        while cursor and cursor not in found:
            found.add(cursor)
            cursor = self.parent_of.get(cursor)
        return found

    def add_edge(self, ticket_id: str, depends_on_ticket_id: str) -> None:
        """Fold an edge this graph *accepted* into it, so the next question the
        batch asks is asked of a world that contains it.

        Called after the check, never before: an edge folded in first and refused
        afterwards leaves the batch answering against an edge nobody stored.
        """
        waits_for = self.prerequisites.setdefault(ticket_id, [])
        if depends_on_ticket_id not in waits_for:
            waits_for.append(depends_on_ticket_id)

    def add_child(self, parent_id: str, child_id: str) -> None:
        """Fold in a child created after the load — the integration review the
        commit's last step creates under a parent this graph already holds."""
        self.parent_of[child_id] = parent_id
        owned = self.children.setdefault(parent_id, [])
        if child_id not in owned:
            owned.append(child_id)

    def wait_path(self, start: str, targets: set[str]) -> list[str]:
        """How ``start`` comes to wait for one of ``targets``, or [] when it does not.

        The same breadth-first walk :func:`wait_path` ran against the database,
        over the maps instead — edges first, then children, so the path a refusal
        names is the one it named before.
        """
        came_from: dict[str, tuple[str, bool] | None] = {start: None}
        queue = deque([start])
        while queue:
            current = queue.popleft()
            if current in targets:
                return self._spell(came_from, current)
            onward = [(nxt, False) for nxt in self.prerequisites.get(current, ())]
            onward += [(nxt, True) for nxt in self.children.get(current, ())]
            for nxt, is_child in onward:
                if nxt not in came_from:
                    came_from[nxt] = (current, is_child)
                    queue.append(nxt)
        return []

    def _spell(self, came_from: dict[str, tuple[str, bool] | None], end: str) -> list[str]:
        """The external ids along the way, each child step marked, for a refusal
        to name. A node created after the load has no name yet and spells as its id."""
        steps: list[tuple[str, bool]] = []
        cursor: str | None = end
        while cursor is not None:
            back = came_from[cursor]
            steps.append((cursor, back[1] if back else False))
            cursor = back[0] if back else None
        steps.reverse()
        return [
            f"{'child ' if is_child else ''}{self.names.get(tid, tid)}" for tid, is_child in steps
        ]


def load_wait_graph(session: Session) -> WaitGraph:
    """Read every wait in the database, once, for a batch of edges to check against.

    Three statements whatever the plan's size, against the one depends-on read
    plus one owned-children read per node per edge that :func:`wait_path` ran.
    The held-out findings come from `discovered_work.held_out_ids` rather than a
    restatement of it, so "whose children are the parent's work" has one answer
    here and in `owned_children`.
    """
    prerequisites: dict[str, list[str]] = {}
    for dependent, prerequisite in session.exec(
        select(TicketDependency.ticket_id, TicketDependency.depends_on_ticket_id)
    ).all():
        prerequisites.setdefault(dependent, []).append(prerequisite)
    held_out = set(session.exec(held_out_ids()).all())
    children: dict[str, list[str]] = {}
    parent_of: dict[str, str] = {}
    names: dict[str, str] = {}
    for ticket_id, parent_id, external_id in session.exec(
        select(Ticket.id, Ticket.parent_ticket_id, Ticket.external_id)
    ).all():
        names[ticket_id] = external_id
        if not parent_id:
            continue
        parent_of[ticket_id] = parent_id
        if ticket_id not in held_out:
            children.setdefault(parent_id, []).append(ticket_id)
    return WaitGraph(
        prerequisites=prerequisites, children=children, parent_of=parent_of, names=names
    )


class LazyWaitGraph:
    """One :class:`WaitGraph` for a batch, loaded when the batch first needs it.

    `integration_review.ensure_reviews_for_tickets` reads 121 candidates and
    writes edges for 8 of them; a graph loaded up front is three table reads a
    pass over childless candidates never asks a question of.
    """

    def __init__(self, session: Session) -> None:
        self.session = session
        self._graph: WaitGraph | None = None

    def graph(self) -> WaitGraph:
        if self._graph is None:
            self._graph = load_wait_graph(self.session)
        return self._graph


def wait_path(session: Session, start: str, targets: set[str]) -> list[str]:
    """How ``start`` comes to wait for one of ``targets``, or [] when it does not.

    Two things make a ticket wait: a depends-on edge, and being a parent,
    which is done only once its owned children are. Following only the edges
    let lg-milestone-that-1661 wait for 1420 while 1431, a child of 1420,
    waited for 1661: no edge path closes that loop, but 1420 waits for 1431,
    and all three sat for a week (10-30). Returns the external ids along the
    way, each child step marked, for a refusal to name.

    Loads the whole graph and walks it in memory. A caller with a *batch* of
    edges loads it once with :func:`load_wait_graph` and hands it to
    `add_dependency`, which is the same question asked of the same rule.
    """
    return load_wait_graph(session).wait_path(start, targets)


@dataclass(frozen=True)
class WaitLoop:
    """One edge whose prerequisite already waits for its dependent."""

    edge: TicketDependency
    path: list[str]


def wait_loops(session: Session) -> list[WaitLoop]:
    """Every edge that closes a loop of waits, through edges or children.

    One graph for the whole database: this asks the question of every stored
    edge, so a graph reloaded per edge was the commit path's quadratic at the
    width of the whole table.
    """
    graph = load_wait_graph(session)
    found: list[WaitLoop] = []
    for edge in session.exec(select(TicketDependency)).all():
        path = graph.wait_path(edge.depends_on_ticket_id, {edge.ticket_id})
        if path:
            found.append(WaitLoop(edge=edge, path=path))
    return found
