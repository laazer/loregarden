"""The dependency shape of an initiative's subtree, and the archetype over it.

lg-construction-view-2895, design §9 "Procedural Structure Generation". Two
halves with a deliberate seam between them:

- `extract_dependency_shape` is the only half that reads a `Session`. It
  measures the initiative's PARENT SUBTREE in one walk plus one edge read
  (UX-5's `depth + 2` statements).
- `classify_archetype` is PURE. It takes the frozen record and returns one of
  three archetypes with the rule that answered. It reaches no database, no
  forecast and no graph, so the fixture that pins it against the seven live
  initiatives cannot be made to disagree with it.

TWO MEASURED TRAPS, both read off the live database rather than reasoned.

1. The integration-point flag carries NO shape information, so it is not a
   signal here and this module never reads it. `db/versions/ticket_work_model.py`
   backfilled it to mean "direct child of an initiative that has children", so
   its count equals the assembly count on live data (tinkercg 14/14,
   app-security 4/4, conv-workbench 1/1): a Bridge rule keyed on it labels all
   six non-empty initiatives Bridge while every test passes. What discriminates
   is CONVERGENCE — a piece receiving prerequisites from two or more distinct
   sibling assemblies — which uses the integration points as targets rather
   than as a count.
2. The piece set is the parent subtree, NEVER `initiative_members`.
   `init-pre-tinkercg-3` has 0 subtree pieces against 97 member rows, and
   `client/src/lib/construction/layout.ts` already commits to the subtree
   reading. A classifier reading membership would disagree with the layout
   engine about an initiative that really exists.

Design §11 forbids coupling geometry to forecasting, so nothing here imports
`initiative_graph`, `initiative_forecast` or `initiative_autopilot`: they blend
pace, dates, lanes and the critical path, and an archetype must not be a
function of a schedule.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from loregarden.models.domain import StructureArchetype, Ticket, TicketDependency
from sqlmodel import Session, select

#: Rule 2's two thresholds, and rule 1's. Named because AC-4's fixture is built
#: to redden when one of them moves, and a reader comparing the fixture to the
#: chain should find the same numbers in both places.
SINGLE_COLUMN_ASSEMBLIES = 1
CONVERGENCE_FLOOR = 1
CROSS_RATIO_FLOOR = 0.25


@dataclass(frozen=True)
class DependencyShape:
    """The eight counted signals of one initiative's subtree.

    Frozen, so a caller cannot adjust a signal after the extractor measured it
    and hand the classifier a shape no subtree has. Measured over the subtree
    EXCLUDING the initiative row: the structure, not the structure plus the
    thing it is a structure of.
    """

    #: Every ticket under the initiative, at any depth.
    pieces: int
    #: Direct children of the initiative.
    assemblies: int
    #: Direct children that have at least one descendant.
    non_empty_assemblies: int
    #: `ticket_dependencies` rows with BOTH ends in the subtree.
    internal_edges: int
    #: Internal edges whose two ends sit under different assemblies.
    cross_assembly_edges: int
    #: `cross_assembly_edges / internal_edges`, and 0.0 when there are no
    #: internal edges — otherwise undefined on 2 of the 7 live initiatives.
    cross_ratio: float
    #: Longest path of the internal DAG, counted in NODES, and 0 when there are
    #: no internal edges (a node count over an edgeless graph would give 1).
    longest_chain: int
    #: Pieces whose internal prerequisites' assemblies, minus the piece's own
    #: assembly, number two or more.
    convergence: int


@dataclass(frozen=True)
class ClassifiedArchetype:
    """One archetype, with the shape and the rule that chose it."""

    archetype: StructureArchetype
    #: The shape handed in, not a fresh measurement: a re-measurement is how the
    #: reported signals and the decision drift apart.
    shape: DependencyShape
    #: Which of the four ordered rules answered, first match wins.
    rule: int


def classify_archetype(shape: DependencyShape) -> ClassifiedArchetype:
    """The ordered chain, first match wins, total over every shape.

    1. one non-empty assembly or none -> TOWER. A single column: nothing to
       spread and nothing to converge.
    2. convergence and a quarter of the edges crossing -> BRIDGE. Both, because
       `init-app-security-4`'s cross ratio is 100% off a SINGLE edge, so a rule
       keyed on the ratio alone calls four independent assemblies a bridge.
    3. chain at least as long as the assembly count -> TOWER. Deep and narrow
       is layering.
    4. otherwise VILLAGE.

    Total includes the empty shape: `init-pre-tinkercg-3` has 0 subtree pieces
    and rule 1 still answers Tower for it. What is deferred at zero pieces is
    the WRITE (`archetype_choice.choose_archetype`), never the answer.
    """
    if shape.non_empty_assemblies <= SINGLE_COLUMN_ASSEMBLIES:
        return ClassifiedArchetype(StructureArchetype.TOWER, shape, 1)
    if shape.convergence >= CONVERGENCE_FLOOR and shape.cross_ratio >= CROSS_RATIO_FLOOR:
        return ClassifiedArchetype(StructureArchetype.BRIDGE, shape, 2)
    if shape.longest_chain >= shape.non_empty_assemblies:
        return ClassifiedArchetype(StructureArchetype.TOWER, shape, 3)
    return ClassifiedArchetype(StructureArchetype.VILLAGE, shape, 4)


def extract_dependency_shape(session: Session, initiative: Ticket) -> DependencyShape:
    """Measure `initiative`'s parent subtree, in `depth + 2` statements.

    One statement per frontier level of the subtree walk, selecting
    `(id, parent_ticket_id)` — the shape at `ticket_dependencies._subtree_ids`,
    widened to carry the parent so membership and tree shape come back in one
    pass — plus exactly one for the internal `ticket_dependencies` rows. No
    per-piece and no per-assembly query: 4 statements at the live maximum (292
    pieces across 14 assemblies, depth 2) and 5 at depth 3.
    """
    root_id = initiative.id
    parent_of = _subtree_parents(session, root_id)
    assembly_of = _assemblies_of(parent_of, root_id)
    edges = _internal_edges(session, parent_of)
    cross = [
        (dependent, prerequisite)
        for dependent, prerequisite in edges
        if assembly_of.get(dependent) != assembly_of.get(prerequisite)
    ]
    return DependencyShape(
        pieces=len(parent_of),
        assemblies=sum(1 for parent in parent_of.values() if parent == root_id),
        # An assembly is non-empty when some OTHER piece maps to it, which is
        # the difference between `assemblies` and this signal: a direct child
        # with no descendant maps only to itself.
        non_empty_assemblies=len({a for piece, a in assembly_of.items() if piece != a}),
        internal_edges=len(edges),
        cross_assembly_edges=len(cross),
        cross_ratio=0.0 if not edges else len(cross) / len(edges),
        longest_chain=_longest_chain(edges),
        convergence=_convergence(edges, assembly_of),
    )


def _subtree_parents(session: Session, root_id: str) -> dict[str, str]:
    """Every ticket under `root_id`, mapped to its parent; the root excluded.

    Level-wise rather than recursive, which is what makes the statement count a
    function of the tree's DEPTH and not of its size. Live data reaches depth 3,
    so this is not a one-level children query.
    """
    parent_of: dict[str, str] = {}
    frontier = [root_id]
    while frontier:
        # ceiling: 990 ids per frontier level — upgrade: chunk the level, or
        # read the subtree with the recursive CTE UX-5 also permits. That is
        # SQLite's default bound on host parameters in one statement; the live
        # maximum is 278 ids, on `init-tinkercg-build-1`'s leaf level.
        rows = session.exec(
            select(Ticket.id, Ticket.parent_ticket_id).where(Ticket.parent_ticket_id.in_(frontier))
        ).all()
        frontier = []
        for ticket_id, parent_id in rows:
            if ticket_id == root_id or ticket_id in parent_of:
                continue
            parent_of[ticket_id] = parent_id
            frontier.append(ticket_id)
    return parent_of


def _assemblies_of(parent_of: dict[str, str], root_id: str) -> dict[str, str]:
    """Each piece mapped to the ASSEMBLY it sits under, however deep.

    Not its parent: a piece two levels below an assembly belongs to that
    assembly, and reading "the piece's assembly" as "its parent" turns an edge
    between two grandchildren of one assembly into a cross-assembly edge. An
    assembly maps to itself, which is what lets `non_empty_assemblies` be read
    off this one map.
    """
    assembly_of: dict[str, str] = {}
    for piece in parent_of:
        climbed: list[str] = []
        current = piece
        while current not in assembly_of and parent_of.get(current) not in (None, root_id):
            climbed.append(current)
            current = parent_of[current]
        if current not in assembly_of and parent_of.get(current) == root_id:
            assembly_of[current] = current
        settled = assembly_of.get(current)
        if settled is None:
            continue
        for node in climbed:
            assembly_of[node] = settled
    return assembly_of


def _internal_edges(session: Session, parent_of: dict[str, str]) -> list[tuple[str, str]]:
    """The `(dependent, prerequisite)` pairs with both ends in the subtree.

    One statement, whatever the subtree's size. An edge with one end outside is
    not this structure's edge: it orders this initiative against another's work,
    which is a fact about the schedule and not about the shape.
    """
    ids = list(parent_of)
    rows = session.exec(
        select(TicketDependency.ticket_id, TicketDependency.depends_on_ticket_id).where(
            TicketDependency.ticket_id.in_(ids),
            TicketDependency.depends_on_ticket_id.in_(ids),
        )
    ).all()
    return [(dependent, prerequisite) for dependent, prerequisite in rows]


def _longest_chain(edges: list[tuple[str, str]]) -> int:
    """Nodes along the longest path of the internal DAG; 0 when there are none.

    Kahn's order rather than a memoized recursion: a cycle `ticket_dependencies`
    somehow admitted leaves its nodes unsettled and out of the answer, where a
    recursion would not return at all.
    """
    dependents: dict[str, list[str]] = {}
    waiting: dict[str, int] = {}
    for dependent, prerequisite in edges:
        dependents.setdefault(prerequisite, []).append(dependent)
        waiting[dependent] = waiting.get(dependent, 0) + 1
        waiting.setdefault(prerequisite, 0)
    nodes_at = {node: 1 for node, count in waiting.items() if count == 0}
    queue = deque(nodes_at)
    while queue:
        node = queue.popleft()
        for dependent in dependents.get(node, ()):
            nodes_at[dependent] = max(nodes_at.get(dependent, 1), nodes_at[node] + 1)
            waiting[dependent] -= 1
            if waiting[dependent] == 0:
                queue.append(dependent)
    return max(nodes_at.values(), default=0)


def _convergence(edges: list[tuple[str, str]], assembly_of: dict[str, str]) -> int:
    """Pieces whose internal prerequisites reach two or more SIBLING assemblies.

    The piece's own assembly is subtracted first, which is what separates a
    convergence point from a piece that simply waits for its neighbours: a leaf
    waiting on one piece in its own assembly converges on nothing.
    """
    sources: dict[str, set[str]] = {}
    for dependent, prerequisite in edges:
        sources.setdefault(dependent, set()).add(assembly_of.get(prerequisite, ""))
    return sum(
        1
        for dependent, assemblies in sources.items()
        if len(assemblies - {assembly_of.get(dependent, "")}) >= 2
    )
