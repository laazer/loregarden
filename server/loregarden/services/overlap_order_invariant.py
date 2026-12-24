"""Invariant: a no-diff ticket waits on no sibling for files only its plan named.

`sibling_overlap_order` links a ticket to wait for an in-flight sibling whose
files it claims. A ticket with a `no_diff_reason` has declared that its branch
carries no change, whichever of the two reasons holds — its deliverable is
control-plane state in this repository (an artifact revision, a ticket edit, a
workflow-template change), or it lands in another repository — so its plan's
`modules_touched` predicts no write to this tree (`path_claims._planned_paths`,
which reads the field and not its prose). Before that guard,
lg-carry-product-887's
"server/loregarden/ — UNTOUCHED" was read as a claim on every server file, and
887 was linked to wait on three unrelated siblings. This finds any such edge
whose overlap no longer stands and removes it.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import InvariantReentry, Ticket, TicketDependency
from loregarden.models.domain.path_claim_enums import ClaimOutcome
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.path_claims import sibling_overlaps
from loregarden.services.sibling_overlap_order import ORDER_CREATED_BY
from loregarden.services.tickets.ticket_dependencies import TicketDependencyService
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


def _unfounded(session: Session, edge: TicketDependency) -> bool:
    """Whether no current overlap supports ``edge``, said only when that is known.

    Removing the edge un-orders two siblings about to write the same file, so
    it needs a trustworthy zero and not merely an empty one: on an UNAVAILABLE
    read nothing here knows whether the overlap still stands, and the edge
    stays. The repair is for an edge that is provably unfounded, which is what
    makes it safe to run on a timer.
    """
    ticket = session.get(Ticket, edge.ticket_id)
    if ticket is None or not ticket.no_diff_reason or ticket.state in CLOSED_TICKET_STATES:
        return False
    read = sibling_overlaps(session, ticket)
    if read.outcome is ClaimOutcome.UNAVAILABLE:
        logger.warning(
            "%s: the sibling claims read is unavailable, so its ordering edge on %s stands",
            ticket.external_id,
            edge.depends_on_ticket_id,
        )
        return False
    return all(o.sibling.id != edge.depends_on_ticket_id for o in read.overlaps)


def unfounded_overlap_orders(session: Session) -> list[Violation]:
    """Ordering edges on open no-diff tickets that no current overlap supports."""
    edges = session.exec(
        select(TicketDependency).where(
            TicketDependency.created_by == ORDER_CREATED_BY,
            col(TicketDependency.ticket_id).in_(
                select(Ticket.id).where(Ticket.no_diff_reason != "")
            ),
        )
    ).all()
    return [
        Violation(
            subject_id=edge.id,
            ticket_id=edge.ticket_id,
            entered_at=edge.created_at,
            detail=(
                f"ticket {edge.ticket_id} has a no_diff_reason but waits on "
                f"{edge.depends_on_ticket_id} for files only its plan named"
            ),
        )
        for edge in edges
        if _unfounded(session, edge)
    ]


def remove_unfounded_overlap_orders(session: Session, violations: Sequence[Violation]) -> int:
    """Remove each violation's edge if it is still unfounded; re-checks each one."""
    dependencies = TicketDependencyService(session)
    removed = 0
    for violation in violations:
        edge = session.get(TicketDependency, violation.subject_id)
        if edge is None or not _unfounded(session, edge):
            continue
        if dependencies.remove_dependency(edge.ticket_id, edge.depends_on_ticket_id):
            logger.warning("removed unfounded overlap order: %s", violation.detail)
            removed += 1
    return removed


NO_DIFF_TICKETS_WAIT_ON_NO_PLANNED_OVERLAP = Invariant(
    name="no_diff_tickets_wait_on_no_planned_overlap",
    ticket="lg-intervention-guards-3014",
    statement=(
        "a ticket with a no_diff_reason has no sibling-overlap ordering edge that no "
        "current overlap supports"
    ),
    detect=unfounded_overlap_orders,
    repair=remove_unfounded_overlap_orders,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 6),
    prevented_by=(
        "server/tests/test_sibling_overlap_order.py"
        "::test_a_ticket_whose_branch_changes_nothing_here_is_never_ordered_on_its_plan"
    ),
)
