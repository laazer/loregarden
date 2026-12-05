"""Order a ticket after the in-flight siblings whose files it claims, before it writes.

Two siblings in one landing tree that edit the same file conflict when the
second lands. Until this module, the overlap was found at the next stage's
dispatch and parked for a person: Run anyway, or Wait. Over the 30 days to
2026-12-05 that asked 35 times (31 tickets), every one answered or still
waiting on a person, and Wait won 26 of the 31 answered. So the answer a
person gives five times in six is now given when the claim is made:

- **When.** As soon as the ticket claims files and has written none: when its
  plan is attached (`OrchestrationCallbackService.attach_artifact`), when an
  agent declares paths (`loregarden_claim_paths`), and again before every
  stage dispatch (`pre_dispatch_checks`), which catches a claim made before
  this existed.
- **Who goes first.** The sibling already in flight. The ticket making the new
  claim is the newcomer, so it waits: the same direction a person's Wait
  linked, and the one that never stops work already running.
- **What the operator sees.** An `ORDERED_AFTER_OVERLAPPING_SIBLING` line on
  the ticket's history rail naming each sibling and the files they share, and
  then the dependency hold's own line while it waits.
- **Loops.** No edge here closes one. `add_dependency` refuses an edge as a
  cycle exactly when the sibling already waits for the ticket, and such a
  pair is already ordered, so `unordered_overlaps` never offers it. If another
  claim links that edge between the check and the link, the refusal is that
  ordering arriving first: logged, and the pair left as it is.
- **When it cannot.** Any other refusal (an ancestor wait, which the sibling
  rule should make unreachable) leaves that sibling unordered, and the
  dispatch check parks it for a person with the refusal in the card.

A sibling in another workspace is ordered the same way: an edge is two ticket
ids, and the hold honors it across workspaces (`ticket_dependencies`).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    OrchestratorDecision,
    Ticket,
    TicketState,
)
from loregarden.models.domain.path_claim_enums import PathClaimSource, StageParkReason
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.path_claims import SiblingOverlap, sibling_overlaps, ticket_claims
from loregarden.services.sibling_overlap_resolution import SiblingOverlapPark
from loregarden.services.ticket_dependencies import (
    DependencyCycleError,
    TicketDependencyService,
    wait_path,
)
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: `TicketDependency.created_by` on an edge this module linked.
ORDER_CREATED_BY = "sibling_overlap_order"
#: Paths named per sibling on the history rail; the rest are counted.
MAX_PATHS_NAMED = 5


@dataclass(frozen=True)
class RefusedOrder:
    """A sibling that could not be ordered ahead of the ticket, and why."""

    overlap: SiblingOverlap
    reason: str


@dataclass(frozen=True)
class OverlapOrdering:
    """What `order_after_overlapping_siblings` did."""

    #: Siblings the ticket now waits for.
    ordered: tuple[SiblingOverlap, ...]
    #: Siblings left unordered, for the dispatch check to park on.
    refused: tuple[RefusedOrder, ...]


def unordered_overlaps(session: Session, ticket: Ticket) -> list[SiblingOverlap]:
    """The in-flight siblings ``ticket`` overlaps and is not yet ordered with, or [].

    Empty unless ``ticket`` is about to start writing (it claims files and has
    changed none), and never a sibling that is still in the backlog (it is
    ordered when it claims, since this ticket is then in flight), already
    ordered with this one either way, or already answered "run anyway".
    """
    claims = ticket_claims(session, ticket)
    if not claims or PathClaimSource.OBSERVED in claims.values():
        return []
    answered = _run_anyway_siblings(session, ticket)
    return [
        overlap
        for overlap in sibling_overlaps(session, ticket)
        if overlap.sibling.state is not TicketState.BACKLOG
        and overlap.sibling.id not in answered
        and not already_ordered(session, ticket.id, overlap.sibling.id)
    ]


def order_after_overlapping_siblings(
    session: Session, ticket: Ticket, *, stage_key: str
) -> OverlapOrdering:
    """Link ``ticket`` to wait for each unordered in-flight sibling it overlaps.

    Commits each edge as it is linked (`add_dependency` does), and records one
    history-rail decision naming every sibling ordered. A sibling whose edge is
    refused for any reason but a loop is returned in ``refused`` rather than
    raised, so the others are still ordered.
    """
    dependencies = TicketDependencyService(session)
    ordered: list[SiblingOverlap] = []
    refused: list[RefusedOrder] = []
    for overlap in unordered_overlaps(session, ticket):
        try:
            dependencies.add_dependency(ticket.id, overlap.sibling.id, created_by=ORDER_CREATED_BY)
        except DependencyCycleError as exc:
            # The sibling waits for this ticket already, so they are ordered
            # the other way: a concurrent claim linked first.
            logger.warning(
                "%s not ordered after %s: %s", ticket.external_id, overlap.sibling.external_id, exc
            )
            continue
        except ValueError as exc:
            refused.append(RefusedOrder(overlap=overlap, reason=str(exc)))
            continue
        ordered.append(overlap)
    if ordered:
        _record_ordering(session, ticket, ordered, stage_key=stage_key)
    return OverlapOrdering(ordered=tuple(ordered), refused=tuple(refused))


def order_on_claim(session: Session, ticket: Ticket) -> OverlapOrdering:
    """`order_after_overlapping_siblings` where ``ticket`` has just claimed files.

    The claim (a plan attached, paths declared) is the write the caller exists
    for and is already committed; ordering is what it buys next, so a failure
    here must not undo or refuse it.
    """
    try:
        return order_after_overlapping_siblings(
            session, ticket, stage_key=ticket.workflow_stage_key or ""
        )
    except Exception:  # noqa: BLE001 - silent-ok: logged with traceback; pre_dispatch_checks orders again (or parks) before the next stage starts
        session.rollback()
        logger.exception("ordering %s after overlapping siblings failed", ticket.external_id)
        return OverlapOrdering(ordered=(), refused=())


def already_ordered(session: Session, a: str, b: str) -> bool:
    """Whether either ticket already waits for the other, by edges or children."""
    return bool(wait_path(session, a, {b}) or wait_path(session, b, {a}))


def _record_ordering(
    session: Session, ticket: Ticket, ordered: list[SiblingOverlap], *, stage_key: str
) -> None:
    names = ", ".join(o.sibling.external_id for o in ordered)
    record_orchestrator_decision(
        session,
        ticket,
        decision=OrchestratorDecision.ORDERED_AFTER_OVERLAPPING_SIBLING,
        stage_key=stage_key,
        reason=(
            f"{ticket.external_id} waits for {names} to land before it writes: "
            f"{'; '.join(_describe(o) for o in ordered)}. They claimed these files "
            "first, so whichever landed second would conflict."
        ),
        evidence={
            "siblings": {
                o.sibling.external_id: [claim.path for claim in o.shared] for o in ordered
            },
        },
    )
    session.commit()


def _describe(overlap: SiblingOverlap) -> str:
    paths = [claim.path for claim in overlap.shared]
    extra = len(paths) - MAX_PATHS_NAMED
    more = f" and {extra} more" if extra > 0 else ""
    return f"{overlap.sibling.external_id} shares {', '.join(paths[:MAX_PATHS_NAMED])}{more}"


def _run_anyway_siblings(session: Session, ticket: Ticket) -> set[str]:
    rows = session.exec(
        select(Approval).where(
            Approval.ticket_id == ticket.id,
            Approval.kind == ApprovalKind.STAGE_PARK,
            Approval.tool_name == StageParkReason.SIBLING_OVERLAP.value,
            col(Approval.status) == ApprovalStatus.APPROVED,
        )
    ).all()
    return {
        sibling_id
        for row in rows
        for sibling_id in SiblingOverlapPark.model_validate_json(row.tool_input_json).sibling_ids
    }
