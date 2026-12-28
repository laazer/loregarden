"""The ticket page's answer to "which open siblings will collide with this ticket?".

`path_claims.sibling_overlaps` already finds them for the prompt and the park;
this shapes the same answer for a person: each sibling, the files it shares
with this ticket and how it claims them, and whether the two are already
ordered, so the page can offer to order the ones that are not.
"""

from __future__ import annotations

from loregarden.models.domain import Ticket, TicketState
from loregarden.models.domain.path_claim_enums import (
    ClaimDropReason,
    ClaimOutcome,
    PathClaimSource,
)
from loregarden.services.path_claims import sibling_overlaps
from loregarden.services.sibling_overlap_order import already_ordered
from loregarden.services.tickets.ticket_dependencies import LazyWaitGraph
from pydantic import BaseModel
from sqlmodel import Session


class SharedPath(BaseModel):
    path: str
    #: How the sibling claims it: it has changed it, declared it, or planned it.
    source: PathClaimSource


class SiblingClaim(BaseModel):
    ticket_id: str
    external_id: str
    title: str
    state: TicketState
    #: Either ticket already waits for the other, so they cannot run side by side.
    ordered: bool
    paths: list[SharedPath]


class SiblingClaimsView(BaseModel):
    #: How many files this ticket claims. **Not** the state signal: a 0 here
    #: can arrive under `outcome` UNAVAILABLE, where nothing was comparable.
    claimed_paths: int
    siblings: list[SiblingClaim]
    #: Whether the comparison answered. A typed unavailable is a 200 carrying
    #: this, never a 500: the request succeeded and its answer is unknown.
    outcome: ClaimOutcome
    #: Per-cause counts. A cause that did not fire is absent, never 0.
    drops: dict[ClaimDropReason, int]
    #: Open siblings compared against; `null` when they could not be listed,
    #: `0` when there are none. No client may coerce the first into the second.
    siblings_considered: int | None
    #: Of those, how many claimed no file at all; `null` for the same reason.
    siblings_contributing_no_claims: int | None


#: Strongest claim first, so a file a sibling has already changed leads.
_SOURCE_ORDER = {
    PathClaimSource.OBSERVED: 0,
    PathClaimSource.DECLARED: 1,
    PathClaimSource.PLANNED: 2,
}


def sibling_claims_view(session: Session, ticket: Ticket) -> SiblingClaimsView:
    """Which open siblings collide with ``ticket``, or that nothing could say.

    An untyped failure (the database is locked, the ticket does not resolve)
    still raises and still reaches the card's error branch. A read that
    answered "unknown" is a 200 carrying `outcome` UNAVAILABLE, because an
    operator has learned to dismiss the error styling.
    """
    read = sibling_overlaps(session, ticket)
    # One graph for the whole card: `already_ordered` is asked once per sibling,
    # and a view over no overlaps asks nothing and reads nothing.
    waits = LazyWaitGraph(session)
    siblings = [
        SiblingClaim(
            ticket_id=overlap.sibling.id,
            external_id=overlap.sibling.external_id,
            title=overlap.sibling.title,
            state=overlap.sibling.state,
            ordered=already_ordered(session, ticket.id, overlap.sibling.id, waits=waits),
            paths=[
                SharedPath(path=claim.path, source=claim.source)
                for claim in sorted(overlap.shared, key=lambda c: (_SOURCE_ORDER[c.source], c.path))
            ],
        )
        for overlap in read.overlaps
    ]
    # Unordered siblings lead: they are the ones that can still collide.
    siblings.sort(key=lambda s: (s.ordered, s.external_id))
    return SiblingClaimsView(
        claimed_paths=len(read.ours.claims),
        siblings=siblings,
        outcome=read.outcome,
        drops=dict(read.drops),
        siblings_considered=read.siblings_considered,
        siblings_contributing_no_claims=read.siblings_contributing_no_claims,
    )
