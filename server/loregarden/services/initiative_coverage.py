"""The tickets an initiative covers — the one walk every initiative reader shares.

An initiative covers two kinds of top-level ticket, its **roots**:

* its **children** — milestones, and the features or bugs a sprint parents
  directly (`VALID_HIERARCHY`);
* its **members** (`initiative_members`) — any non-initiative ticket it tracks
  without parenting it. A member keeps its parent, its milestone, its
  workspace and its integration branch; membership only says "this initiative
  tracks and schedules this ticket".

Either way a root brings its whole subtree. The roots are the plan's phases,
in one order: priority, then age. A ticket may be a member of several
initiatives, and each one shows it.

Landing, worktrees, dependency readiness and branch targeting never read this
module. They follow `parent_ticket_id` alone (`target_branch.subtree_root`), so
adding or removing a member cannot move where a ticket's work lands.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from loregarden.models.domain import (
    InitiativeMember,
    Ticket,
    WorkItemType,
    Workspace,
    comparable_utc,
)
from loregarden.services.hierarchy_service import descendants_by_root
from sqlmodel import Session, col, select


@dataclass(frozen=True)
class InitiativeRoots:
    """An initiative's top-level tickets, and which of them are members."""

    roots: list[Ticket]
    member_ids: frozenset[str]

    def is_member(self, ticket_id: str) -> bool:
        return ticket_id in self.member_ids


@dataclass(frozen=True)
class InitiativeCoverage:
    """Every ticket an initiative covers: its roots, and each root's subtree."""

    roots: list[Ticket]
    member_ids: frozenset[str]
    #: Root id -> every ticket below it (the root itself excluded). A root that
    #: sits inside another root's subtree keeps its own tree; the outer one
    #: stops at it, so no ticket is listed twice.
    trees: dict[str, list[Ticket]]

    def tickets(self) -> list[Ticket]:
        return [*self.roots, *(t for root in self.roots for t in self.trees[root.id])]

    def ticket_ids(self) -> set[str]:
        return {t.id for t in self.tickets()}


def _order(ticket: Ticket) -> tuple[int, datetime, str]:
    return (ticket.priority, comparable_utc(ticket.created_at), ticket.id)


def member_rows(session: Session, initiative_ids: list[str]) -> list[InitiativeMember]:
    if not initiative_ids:
        return []
    return list(
        session.exec(
            select(InitiativeMember).where(col(InitiativeMember.initiative_id).in_(initiative_ids))
        ).all()
    )


def initiative_roots(session: Session, initiative_ids: list[str]) -> dict[str, InitiativeRoots]:
    """Each initiative's children and members, one order. Two queries for any number."""
    if not initiative_ids:
        return {}
    by_initiative: dict[str, dict[str, Ticket]] = defaultdict(dict)
    for child in session.exec(
        select(Ticket).where(col(Ticket.parent_ticket_id).in_(initiative_ids))
    ).all():
        by_initiative[child.parent_ticket_id or ""][child.id] = child

    members: dict[str, set[str]] = defaultdict(set)
    rows = session.exec(
        select(InitiativeMember, Ticket)
        .join(Ticket, col(Ticket.id) == col(InitiativeMember.ticket_id))
        .where(col(InitiativeMember.initiative_id).in_(initiative_ids))
    ).all()
    for row, ticket in rows:
        tickets = by_initiative[row.initiative_id]
        # Parented wins: a member later re-parented under the same initiative
        # is one root, and it is not one a "remove member" could take away.
        if ticket.id not in tickets:
            tickets[ticket.id] = ticket
            members[row.initiative_id].add(ticket.id)

    return {
        initiative_id: InitiativeRoots(
            roots=sorted(by_initiative[initiative_id].values(), key=_order),
            member_ids=frozenset(members[initiative_id]),
        )
        for initiative_id in initiative_ids
    }


def initiative_coverage(session: Session, initiative_id: str) -> InitiativeCoverage:
    """Every ticket one initiative covers, one query per tree level."""
    roots = initiative_roots(session, [initiative_id])[initiative_id]
    return InitiativeCoverage(
        roots=roots.roots,
        member_ids=roots.member_ids,
        trees=descendants_by_root(session, [r.id for r in roots.roots]),
    )


def plan_coverage(session: Session, root: Ticket) -> InitiativeCoverage:
    """What a plan rooted at ``root`` covers.

    An initiative's plan is its roots (`initiative_coverage`). Any other parent
    — a milestone, a feature — is its own single phase: the plan works through
    its subtree the way an initiative's works through one milestone.
    """
    if root.work_item_type == WorkItemType.INITIATIVE:
        return initiative_coverage(session, root.id)
    return InitiativeCoverage(
        roots=[root],
        member_ids=frozenset(),
        trees=descendants_by_root(session, [root.id]),
    )


def covered_ticket_ids(session: Session, ticket_id: str) -> list[str]:
    """The ids a board scoped to ``ticket_id`` shows, below it.

    An initiative's board shows everything it covers, members included; any
    other ticket's shows its subtree.
    """
    ticket = session.get(Ticket, ticket_id)
    if ticket is not None and ticket.work_item_type == WorkItemType.INITIATIVE:
        return sorted(initiative_coverage(session, ticket_id).ticket_ids())
    return [t.id for t in descendants_by_root(session, [ticket_id])[ticket_id]]


def initiative_workspace_slugs(session: Session, ticket: Ticket) -> list[str]:
    """Every workspace the initiatives covering ``ticket`` reach, own slug first.

    Recall fans out over this list (lg-carry-product-829): a lesson recorded
    while building one workspace of an initiative is evidence about the work
    in every other workspace of it. Writes never fan out — one lesson in N
    graph files under N ids is not one lesson.

    Coverage is the nearest INITIATIVE ancestor through the parent chain,
    UNION every initiative holding the ticket **or any of its ancestors** as a
    member. Asking about the ticket alone answers ``[own]`` for a task whose
    milestone an initiative tracks, which is the common shape.

    **Derived from an initiative's ROOTS, not its covered subtree.** The
    expensive answer (`initiative_coverage` / `covered_ticket_ids`) looks like
    the obvious one, and the next reader will want to "fix" it back, so the
    reason is here rather than in a commit message:
    `hierarchy_service.py:222` and `tickets/ticket_service.py:166` both refuse
    a non-initiative parent in a different workspace, so a covered ticket
    always shares its root's workspace. Measured read-only over all 7 live
    initiatives, ``{workspaces of roots} == {workspaces of the whole covered
    subtree}`` for every one — init-tinkercg-build-1 has 56 roots against 356
    covered tickets and both sets are
    ``{blobert, lore-eden, loregarden, loremaker, tinkercg}``. The push path
    runs this derivation on every prompt build, so the order-of-magnitude
    difference in rows read is the point.

    The chain walk is guarded against a parent loop the way
    `initiative_membership._ancestors` is, but it RETURNS what it reached
    instead of raising. This is a recall path: refusing to recall anything
    because one ticket's parent chain is malformed turns a data defect into
    silently absent knowledge on every prompt in that tree, and an initiative
    found below the loop was already reachable.

    Knows nothing about memory: it reads tickets and initiative members only.
    The slugs come off `Workspace` rows, so they still pass
    `require_bare_segment` inside `graph_path_for_workspace` and no second
    slug validator belongs at the fan-out.
    """
    chain: list[Ticket] = []
    nearest: str | None = None
    seen: set[str] = set()
    current: Ticket | None = ticket
    while current is not None and current.id not in seen:
        seen.add(current.id)
        if current.work_item_type == WorkItemType.INITIATIVE:
            nearest = current.id
            break
        chain.append(current)
        current = (
            session.get(Ticket, current.parent_ticket_id) if current.parent_ticket_id else None
        )

    initiative_ids = list(
        dict.fromkeys(
            ([nearest] if nearest else [])
            + initiatives_tracking(session, [link.id for link in chain])
        )
    )

    workspace_ids: list[str] = [ticket.workspace_id] if ticket.workspace_id else []
    for roots in initiative_roots(session, initiative_ids).values():
        workspace_ids += [root.workspace_id for root in roots.roots if root.workspace_id]
    if not workspace_ids:
        return []

    by_id = {
        row.id: row.slug
        for row in session.exec(
            select(Workspace).where(col(Workspace.id).in_(set(workspace_ids)))
        ).all()
    }
    own = by_id.get(ticket.workspace_id or "") or ""
    # An initiative binds to no workspace, and a root of one can be another
    # initiative: an empty slug here is not "no workspace" downstream, it is
    # the shared multi-tenant BASE graph file.
    others = sorted({by_id.get(wid) or "" for wid in workspace_ids} - {own, ""})
    return ([own] if own else []) + others


def initiatives_tracking(session: Session, ticket_ids: list[str]) -> list[str]:
    """Initiatives holding any of ``ticket_ids`` as a member."""
    if not ticket_ids:
        return []
    return sorted(
        set(
            session.exec(
                select(InitiativeMember.initiative_id).where(
                    col(InitiativeMember.ticket_id).in_(ticket_ids)
                )
            ).all()
        )
    )


def tracked_ticket_ids(session: Session, ticket_ids: list[str]) -> set[str]:
    """Which of ``ticket_ids`` some initiative holds as a member."""
    if not ticket_ids:
        return set()
    return set(
        session.exec(
            select(InitiativeMember.ticket_id).where(
                col(InitiativeMember.ticket_id).in_(ticket_ids)
            )
        ).all()
    )


def member_initiative_ids(session: Session) -> set[str]:
    """Every initiative with at least one member."""
    return set(session.exec(select(InitiativeMember.initiative_id).distinct()).all())


def members_among(session: Session, ticket_ids: list[str]) -> dict[str, list[str]]:
    """Initiative id -> which of ``ticket_ids`` it holds as members."""
    if not ticket_ids:
        return {}
    by_initiative: dict[str, list[str]] = defaultdict(list)
    for row in session.exec(
        select(InitiativeMember).where(col(InitiativeMember.ticket_id).in_(ticket_ids))
    ).all():
        by_initiative[row.initiative_id].append(row.ticket_id)
    return dict(by_initiative)
