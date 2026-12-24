"""Runnable, derived: one leaf predicate and one hold, for every consumer.

Nobody marks a piece runnable (design 2.1 §2.1). A **leaf** — a ticket that owns
no children — is runnable iff it is not conceptual and its loaded acceptance
criteria are non-empty. Identified prerequisites are the dependency edges, and an
empty edge set counts as identified, so there is nothing to query for them.
Runnable is never stored: no column, no cache, because a stored answer goes stale
the moment any writer adds a criterion without remembering to recompute it.

**Leaf is owned children and nothing else.** `discovered_work.owned_children`
excludes findings nobody has decided; `hierarchy_service.child_counts` counts
every child. A ticket whose only child is an undecided finding is a leaf under
the first and not under the second, so the two would disagree about whether the
board shows a hold the dispatcher applies. There is no work-item-type condition
either: a childless milestone IS a leaf, so it is held and counted. The only type
filter anywhere here is the census excluding INITIATIVE, which counts bricks.

Four consumers share this module so they cannot drift: the hold every work driver
reads, `TicketSummary`, `TicketDetail`, and the landing census. The list paths
batch that answer with `owned_children_map` and pass it as `owned_children=`, so
a board fetch pays one query for the page rather than one per row. That argument
is the NEGATION of what `leaf_map` returns: `leaf_map` answers `is_leaf`, because
the ledger and the census consume it as leaves, and `owned_children_map` flips it
once here instead of at each call site (lg-work-model-3156).

A hold is **a refusal plus a history record** — never a `TicketState.BLOCKED`,
never a `BlockKind`, never a `WaitingOnRef`. `refuse_held_start` is the single
refusal: it carries the `StartHold` itself rather than a formatted sentence, so
the autopilot event, the queue's `failure_reason`, the REST refusal and the
Start-now outcome render one answer instead of four strings that drift apart.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from loregarden.models.domain import (
    StartHold,
    StartHoldClearAction,
    StartHoldCode,
    Ticket,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.acceptance_criteria import load_criteria
from loregarden.services.discovered_work import has_owned_children, held_out_ids
from sqlmodel import Session, col, select

#: Keeps one IN list small, like `hierarchy_service.child_counts`.
_LEAF_CHUNK = 500

_REASONS: dict[StartHoldCode, str] = {
    StartHoldCode.CONCEPTUAL: (
        "This piece is still conceptual: it is an unknown region, so there is no "
        "runnable work in it yet."
    ),
    StartHoldCode.NO_CRITERIA: (
        "This piece has no success criteria, so no stage could say whether it was done."
    ),
}


def is_leaf(session: Session, ticket: Ticket) -> bool:
    """Whether the ticket owns no children — held-out findings do not count."""
    return not has_owned_children(session, ticket.id)


def leaf_map(session: Session, ticket_ids: list[str]) -> dict[str, bool]:
    """`is_leaf` for a whole page, in one query per chunk rather than per row."""
    owning: set[str] = set()
    for start in range(0, len(ticket_ids), _LEAF_CHUNK):
        chunk = ticket_ids[start : start + _LEAF_CHUNK]
        rows = session.exec(
            select(Ticket.parent_ticket_id)
            .where(col(Ticket.parent_ticket_id).in_(chunk))
            .where(col(Ticket.id).not_in(held_out_ids()))
            .distinct()
        ).all()
        owning.update(parent_id for parent_id in rows if parent_id)
    return {ticket_id: ticket_id not in owning for ticket_id in ticket_ids}


def owned_children_map(session: Session, ticket_ids: list[str]) -> dict[str, bool]:
    """The `owned_children=` argument for a whole page: the negation of `leaf_map`.

    `leaf_map` answers `is_leaf` and keeps answering it — `initiative_done_ledger`
    and `no_criteria_census` read it as leaves. `runnable_start_hold` and
    `ticket_summary` want the opposite fact, so every batched caller used to
    write `not leaves[id]` by hand and a reader who trusted the prose inverted it
    (lg-work-model-3156). Built over `leaf_map`'s returned dict and not a second
    select, so the held-out-findings filter stays in one place and the two maps
    cannot disagree about a ticket whose only child is an undecided finding.

    Every requested id gets a key, so a caller never needs a `.get` default whose
    polarity is the whole defect.
    """
    return {ticket_id: not leaf for ticket_id, leaf in leaf_map(session, ticket_ids).items()}


def codes_for(*, is_conceptual: bool, criteria_json: str) -> list[StartHoldCode]:
    """The conditions that failed, in render order: conceptual, then no_criteria.

    Takes the two facts rather than the row so the census can ask for three
    columns instead of loading ~2,400 whole tickets, and so the single-row path
    and the census cannot answer differently.

    ``criteria_json`` is the stored column, read and never written — the name
    avoids reading as a write to `acceptance_criteria_json`, which
    `test_ticket_size_guard`'s writer census (rightly) treats as one.

    Criteria are judged on the LOADED list, not on the raw column: `""`, `"[]"`,
    whitespace and a list holding only blanks all mean zero criteria, and the
    live rows this exists for are mostly `"[]"`.
    """
    codes: list[StartHoldCode] = []
    if is_conceptual:
        codes.append(StartHoldCode.CONCEPTUAL)
    if not load_criteria(criteria_json):
        codes.append(StartHoldCode.NO_CRITERIA)
    return codes


def _codes(ticket: Ticket) -> list[StartHoldCode]:
    return codes_for(
        is_conceptual=ticket.is_conceptual,
        criteria_json=ticket.acceptance_criteria_json,
    )


def hold_for_codes(codes: list[StartHoldCode]) -> StartHold | None:
    """The hold those codes make, or None for an empty list.

    The clear action is computed from "is conceptual present", not from the last
    code: a piece held for both is resolved, and sending the operator to the
    criteria editor instead would offer a write that cannot clear the hold.
    """
    if not codes:
        return None
    return StartHold(
        codes=codes,
        reasons={code: _REASONS[code] for code in codes},
        clear_action=(
            StartHoldClearAction.RESOLVE_CONCEPTUAL
            if StartHoldCode.CONCEPTUAL in codes
            else StartHoldClearAction.ADD_CRITERIA
        ),
    )


def runnable_start_hold(
    session: Session, ticket: Ticket, *, owned_children: bool | None = None
) -> StartHold | None:
    """Why this leaf will not be dispatched, or None when nothing holds it.

    `None` for every non-leaf: an assembly's own hold is
    `child_readiness.subtree_start_hold`, a different fact with a different
    owner, and holding assemblies here would stop every parent run in the
    installation. Pass `owned_children` from a batched `owned_children_map` to
    skip the per-row query: it is the negation of `leaf_map`'s `is_leaf`, never
    `is_leaf` itself.

    `None` for every CLOSED piece too, and here rather than in each reader, so
    all five inherit it from one edit: `ticket_detail_view`, `initiative_graph`
    (which feeds the board and the autopilot), `ticket_summaries`,
    `queue_refusals` and `refuse_held_start`. The census already filters
    `CLOSED_TICKET_STATES`, so deriving the hold without reading
    the state put the two populations AC5 requires to agree apart by exactly the
    closed rows, and rendered "Needs attention: No criteria" on finished work
    nobody will start. The predicate is the one the codebase already uses, not a
    set written again here — a third terminal state is then inherited rather
    than remembered.
    """
    if ticket.state in CLOSED_TICKET_STATES:
        return None
    has_children = not is_leaf(session, ticket) if owned_children is None else bool(owned_children)
    if has_children:
        return None
    return hold_for_codes(_codes(ticket))


@dataclass(frozen=True)
class NoCriteriaCensus:
    """The AC6 landing figure: open leaf bricks, and how many get the no-criteria hold."""

    no_criteria: int = 0
    open_leaf_bricks: int = 0
    ticket_ids: frozenset[str] = field(default_factory=frozenset)


def no_criteria_census(session: Session, workspace_slug: str | None = None) -> NoCriteriaCensus:
    """Count the open bricks the no-criteria hold refuses. A read: it writes nothing.

    Bricks, so an INITIATIVE is excluded — `WORKFLOW_WORK_ITEM_TYPES` leaves it
    out and `_candidates` skips the plan root, so nobody could start one and
    counting it inflates the figure. Every other type is in, childless
    milestones included: they are leaves, so they are held.
    """
    # Three columns, not whole rows: this runs over every open brick, and at
    # landing it runs against the live database through a read-only connection
    # that a build ahead of it would otherwise ask for columns that are not
    # there yet.
    query = select(Ticket.id, Ticket.is_conceptual, Ticket.acceptance_criteria_json).where(
        col(Ticket.state).not_in(CLOSED_TICKET_STATES),
        Ticket.work_item_type != WorkItemType.INITIATIVE,
    )
    if workspace_slug:
        workspace = session.exec(select(Workspace).where(Workspace.slug == workspace_slug)).first()
        if workspace is None:
            return NoCriteriaCensus()
        query = query.where(Ticket.workspace_id == workspace.id)
    open_bricks = list(session.exec(query).all())
    leaves = leaf_map(session, [row.id for row in open_bricks])
    leaf_bricks = [row for row in open_bricks if leaves[row.id]]
    held = {
        row.id
        for row in leaf_bricks
        if StartHoldCode.NO_CRITERIA
        in codes_for(
            is_conceptual=row.is_conceptual,
            criteria_json=row.acceptance_criteria_json,
        )
    }
    return NoCriteriaCensus(
        no_criteria=len(held),
        open_leaf_bricks=len(leaf_bricks),
        ticket_ids=frozenset(held),
    )


class StartHeld(ValueError):
    """A work driver refused to start a piece that is not runnable.

    A `ValueError`, so every surface that already turns a refusal into a 400 or
    an abandoned claim handles this one without a new failure mode. The
    `StartHold` rides along so each driver renders the same two facts.
    """

    def __init__(self, ticket: Ticket, hold: StartHold, *, driver: str) -> None:
        super().__init__(
            f"{ticket.external_id or ticket.id} will not start ({driver}): {held_sentence(hold)}"
        )
        self.hold = hold
        self.ticket_id = ticket.id


def held_sentence(hold: StartHold) -> str:
    """The hold as one line: every reason, then the control that clears it.

    The single wording every driver records, so the autopilot event, the queue's
    `failure_reason` and the REST detail cannot say different things about the
    same refusal. It names the `clear_action` by value because the board and the
    ticket page look that value up to label their control.
    """
    reasons = " ".join(hold.reasons[code] for code in hold.codes)
    return f"{reasons} Clear it with: {hold.clear_action.value}."


def refuse_held_start(session: Session, ticket: Ticket, *, driver: str) -> None:
    """Raise `StartHeld` if this piece is not runnable; return quietly if it is.

    The one refusal every work driver calls. Starting a SINGLE STAGE is
    deliberately not routed through here: holding that would lock a
    criteria-less ticket out of the very spec stage that would add the criteria.
    """
    hold = runnable_start_hold(session, ticket)
    if hold is not None:
        raise StartHeld(ticket, hold, driver=driver)
