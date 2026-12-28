"""Shared fixtures for the archetype suites: a subtree, and the signals over it.

Three suites need the same thing — an initiative with assemblies, leaves and
`ticket_dependencies` rows — so the builder lives here rather than being
re-grown in each. The DRY gate flagged exactly this shape three times already
(`factories.make_workspace_ticket`'s own docstring records it).

Nothing here asserts. The builder returns the ids it planted so a test can
name the piece it means in an assertion message, which is what makes a failing
signal readable: "convergence 0, expected 1" says nothing without the edge list.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from loregarden.models.domain import (
    InitiativeMember,
    Ticket,
    TicketDependency,
    WorkItemType,
    Workspace,
)
from sqlalchemy import event
from sqlmodel import Session, select
from tests.factories import make_ticket

#: AC-3a's writer enumeration, and AC-3c's loop, from ONE list.
#:
#: AC-3a pins WHICH functions may assign `Ticket.archetype` (a census over the
#: source, in `test_archetype_choice.py`); AC-3c pins that every one of them
#: refuses a non-initiative (`test_archetype_writer_guard.py`). Both read this
#: set, so a third writer added later fails BOTH rows rather than being added
#: to one hand-written list and forgotten in the other — which is the same drift
#: AC-3c exists to prevent, one level up.
ARCHETYPE_WRITERS = frozenset(
    {
        "services/archetype_choice.py::choose_archetype",
        "services/archetype_choice.py::set_archetype",
    }
)

#: UX-3's sentence (b), as a template. Interpolated, never paraphrased.
#:
#: It lives here rather than in one suite because TWO criteria assert it:
#: UX-3 pins it as the operation's refusal copy, and AC-3c pins it as the
#: refusal BOTH writers raise from the one shared predicate. Two copies of the
#: expected text would let the two suites drift into two wordings while each
#: stayed green, which is the very failure the criterion names.
NOT_AN_INITIATIVE = (
    "{external_id} is not an initiative, so it has no archetype; an archetype is "
    "chosen for the initiative whose structure is drawn"
)

#: The clause of that sentence that is distinctive enough to locate it in the
#: server source, used by AC-3c's "one shared predicate" row.
NOT_AN_INITIATIVE_CLAUSE = "is not an initiative, so it has no archetype"


@dataclass
class PlantedSubtree:
    """What `plant` built, by the names the test used for it."""

    initiative: Ticket
    #: Assembly label -> the direct child row.
    assemblies: dict[str, Ticket] = field(default_factory=dict)
    #: Leaf label -> the row, for every piece below an assembly.
    leaves: dict[str, Ticket] = field(default_factory=dict)
    #: Everything planted outside the subtree, by label.
    outside: dict[str, Ticket] = field(default_factory=dict)

    def id_of(self, label: str) -> str:
        for bucket in (self.assemblies, self.leaves, self.outside):
            if label in bucket:
                return bucket[label].id
        if label == "initiative":
            return self.initiative.id
        raise KeyError(f"nothing planted under the label {label!r}")


def plant(
    session: Session,
    *,
    external_id: str,
    #: Assembly label -> the leaf labels under it, in order. An assembly with an
    #: empty list is a direct child with no descendant, which is what separates
    #: `assemblies` from `nonEmptyAssemblies`.
    assemblies: dict[str, list[str]],
    #: Edges as (dependent, prerequisite): `dependent` waits for `prerequisite`,
    #: which is `a depends_on b` and means b precedes a.
    edges: tuple[tuple[str, str], ...] = (),
    #: Labels planted OUTSIDE the subtree, under their own parent. Used to show
    #: that an edge with one end outside is not an internal edge.
    outside: tuple[str, ...] = (),
    #: Labels added as `initiative_members` rows, to show membership is never
    #: read: 97 of the 160 live rows sit on `init-pre-tinkercg-3`, which has 0
    #: subtree pieces, so a classifier reading membership and one reading the
    #: subtree disagree about an initiative that really exists.
    members: tuple[str, ...] = (),
    #: Deeper nesting: leaf label -> the labels parented under it.
    below: dict[str, list[str]] | None = None,
    #: The ROOT's own type. INITIATIVE for every shape the classifier is about;
    #: AC-3c's guard suite plants a MILESTONE carrying the same subtree, because
    #: a guard can only be shown to refuse a non-initiative that really does
    #: have pieces — a root with no pieces would be refused by UX-3's sentence
    #: (d) as well, and the test could not say which condition answered.
    root_type: WorkItemType = WorkItemType.INITIATIVE,
) -> PlantedSubtree:
    workspace = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    initiative = make_ticket(
        session,
        # None only for an initiative, which binds to no workspace.
        workspace_id=None if root_type is WorkItemType.INITIATIVE else workspace.id,
        external_id=external_id,
        title=external_id,
        work_item_type=root_type,
    )
    planted = PlantedSubtree(initiative=initiative)

    def child(label: str, parent_id: str | None) -> Ticket:
        return make_ticket(
            session,
            workspace_id=workspace.id,
            external_id=f"{external_id}--{label}",
            title=label,
            work_item_type=WorkItemType.TASK,
            parent_ticket_id=parent_id,
        )

    for label, leaf_labels in assemblies.items():
        planted.assemblies[label] = child(label, initiative.id)
        for leaf_label in leaf_labels:
            planted.leaves[leaf_label] = child(leaf_label, planted.assemblies[label].id)
    for parent_label, deeper in (below or {}).items():
        parent_id = planted.id_of(parent_label)
        for leaf_label in deeper:
            planted.leaves[leaf_label] = child(leaf_label, parent_id)
    # Outside pieces hang off their own root, never off this initiative.
    outside_root = child("outside-root", None) if outside else None
    for label in outside:
        planted.outside[label] = child(label, outside_root.id if outside_root else None)
    if outside_root is not None:
        planted.outside["outside-root"] = outside_root

    for dependent, prerequisite in edges:
        session.add(
            TicketDependency(
                ticket_id=planted.id_of(dependent),
                depends_on_ticket_id=planted.id_of(prerequisite),
            )
        )
    for label in members:
        session.add(InitiativeMember(initiative_id=initiative.id, ticket_id=planted.id_of(label)))
    session.commit()
    session.refresh(initiative)
    return planted


def extend(
    session: Session,
    planted: PlantedSubtree,
    *,
    #: Assembly label -> leaf labels, added as NEW direct children.
    assemblies: dict[str, list[str]] | None = None,
    edges: tuple[tuple[str, str], ...] = (),
) -> PlantedSubtree:
    """Grow an already-planted subtree, which is what AC-3b's freeze is tested against.

    A second `plant` call with the same external id would be a second initiative
    row, so growth is its own function: the point of AC-3b is that ONE
    initiative's shape changed under a stored answer.
    """
    workspace = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    for label, leaf_labels in (assemblies or {}).items():
        planted.assemblies[label] = make_ticket(
            session,
            workspace_id=workspace.id,
            external_id=f"{planted.initiative.external_id}--{label}",
            title=label,
            work_item_type=WorkItemType.TASK,
            parent_ticket_id=planted.initiative.id,
        )
        for leaf_label in leaf_labels:
            planted.leaves[leaf_label] = make_ticket(
                session,
                workspace_id=workspace.id,
                external_id=f"{planted.initiative.external_id}--{leaf_label}",
                title=leaf_label,
                work_item_type=WorkItemType.TASK,
                parent_ticket_id=planted.assemblies[label].id,
            )
    for dependent, prerequisite in edges:
        session.add(
            TicketDependency(
                ticket_id=planted.id_of(dependent),
                depends_on_ticket_id=planted.id_of(prerequisite),
            )
        )
    session.commit()
    return planted


class StatementCounter:
    """Every statement the engine executed while the block ran."""

    def __init__(self, session: Session) -> None:
        self.engine = session.get_bind()
        self.statements: list[str] = []

    def __enter__(self) -> StatementCounter:
        event.listen(self.engine, "before_cursor_execute", self._record)
        return self

    def __exit__(self, *_exc) -> None:
        event.remove(self.engine, "before_cursor_execute", self._record)

    def _record(self, _conn, _cursor, statement, _params, _context, _many) -> None:
        self.statements.append(statement)

    @property
    def selects(self) -> list[str]:
        return [s for s in self.statements if s.lstrip().upper().startswith("SELECT")]
