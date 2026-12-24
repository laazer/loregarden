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
- **What is worth a wait.** A file both name, claimed by a sibling still at
  work. Sharing a folder, or a file with a blocked sibling, is warned about and
  not waited for (`overlap_holds`).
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
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    OrchestratorDecision,
    Ticket,
    TicketState,
)
from loregarden.models.domain.path_claim_enums import (
    ClaimDropReason,
    ClaimOutcome,
    PathClaimSource,
    StageParkReason,
)
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.overlap_holds import overlap_to_wait_for
from loregarden.services.path_claims import (
    OverlapRead,
    SiblingOverlap,
    sibling_overlaps,
)
from loregarden.services.replaced_plan import plan_is_being_replaced
from loregarden.services.sibling_order_edges import ORDER_CREATED_BY
from loregarden.services.sibling_overlap_resolution import SiblingOverlapPark
from loregarden.services.tickets.ticket_dependencies import (
    DependencyCycleError,
    LazyWaitGraph,
    TicketDependencyService,
)
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: Paths named per sibling on the history rail; the rest are counted.
MAX_PATHS_NAMED = 5


@dataclass(frozen=True)
class RefusedOrder:
    """A sibling that could not be ordered ahead of the ticket, and why."""

    overlap: SiblingOverlap
    reason: str


@dataclass(frozen=True)
class OverlapOrdering:
    """What `order_after_overlapping_siblings` did, and whether it could tell.

    `outcome` is the verdict on the READ, not on the ordering: EMPTY means the
    siblings were read and there was nothing to order, UNAVAILABLE means nobody
    knows whether there was. `pre_dispatch_checks` never calls `sibling_overlaps`
    itself — it reads this — so the outcome has to travel here or the dispatch
    cannot tell a clear lane from an unread one.
    """

    #: Siblings the ticket now waits for.
    ordered: tuple[SiblingOverlap, ...]
    #: Siblings left unordered, for the dispatch check to park on.
    refused: tuple[RefusedOrder, ...]
    #: The verdict the claims read carried.
    outcome: ClaimOutcome
    #: Per-cause counts from that read; empty unless something went unread.
    drops: Mapping[ClaimDropReason, int]

    def __post_init__(self) -> None:
        object.__setattr__(self, "drops", MappingProxyType(dict(self.drops)))


def unordered_overlaps(
    session: Session, ticket: Ticket, *, waits: LazyWaitGraph | None = None
) -> OverlapRead:
    """The in-flight siblings ``ticket`` overlaps and is not yet ordered with.

    Nothing to order — ``ticket`` has already started writing, its plan is
    being replaced (`replaced_plan`), every overlap is already ordered or is not
    worth a wait (`overlap_holds`), or one was already answered "run anyway" — is
    **EMPTY**, by policy: those are answers, and a dispatch that parked on them would park
    every stage after a ticket's first run. UNAVAILABLE is kept for the one
    thing it means: the siblings could not be read, so nothing can say whether
    there was anything to order.
    """
    read = sibling_overlaps(session, ticket)
    if read.outcome is ClaimOutcome.UNAVAILABLE:
        return read
    if PathClaimSource.OBSERVED in read.ours.claims.values():
        # Ordering buys a clear lane before the first write; past it, waiting
        # for the sibling costs the conflict it was meant to avoid.
        return read.nothing_to_order()
    if plan_is_being_replaced(session, ticket):
        # The plan that replaces this one is ordered when it is attached.
        # Ordering on the old one parks the run that would replace it.
        return read.nothing_to_order()
    answered = _run_anyway_siblings(session, ticket)
    # One graph for every pair this read asks about, and none at all when there
    # is nothing to ask: a view over zero overlaps pays no read.
    waits = waits or LazyWaitGraph(session)
    offered = tuple(
        worth_a_wait
        for overlap in read.overlaps
        if overlap.sibling.state is not TicketState.BACKLOG
        and overlap.sibling.id not in answered
        and (worth_a_wait := overlap_to_wait_for(read.ours.claims, overlap)) is not None
        and not already_ordered(session, ticket.id, overlap.sibling.id, waits=waits)
    )
    if not offered:
        return read.nothing_to_order()
    return OverlapRead(
        overlaps=offered,
        outcome=ClaimOutcome.FOUND,
        drops=read.drops,
        ours=read.ours,
        siblings_considered=read.siblings_considered,
        siblings_contributing_no_claims=read.siblings_contributing_no_claims,
    )


def order_after_overlapping_siblings(
    session: Session, ticket: Ticket, *, stage_key: str
) -> OverlapOrdering:
    """Link ``ticket`` to wait for each unordered in-flight sibling it overlaps.

    Commits each edge as it is linked (`add_dependency` does), and records one
    history-rail decision naming every sibling ordered. A sibling whose edge is
    refused for any reason but a loop is returned in ``refused`` rather than
    raised, so the others are still ordered.

    Carries the read's verdict through untouched: an UNAVAILABLE read orders
    nothing and says so, rather than reporting the empty ordering a clear lane
    would have produced.
    """
    # The read's `already_ordered` pairs and the edges written below are one
    # operation over one graph; each accepted edge folds into it, so a loop two
    # of these edges close only jointly is still refused (lg-carry-product-3348).
    waits = LazyWaitGraph(session)
    read = unordered_overlaps(session, ticket, waits=waits)
    if read.outcome is ClaimOutcome.UNAVAILABLE:
        return OverlapOrdering(ordered=(), refused=(), outcome=read.outcome, drops=read.drops)
    dependencies = TicketDependencyService(session)
    ordered: list[SiblingOverlap] = []
    refused: list[RefusedOrder] = []
    for overlap in read.overlaps:
        try:
            dependencies.add_dependency(
                ticket.id,
                overlap.sibling.id,
                created_by=ORDER_CREATED_BY,
                graph=waits.graph(),
            )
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
    return OverlapOrdering(
        ordered=tuple(ordered),
        refused=tuple(refused),
        outcome=read.outcome,
        drops=read.drops,
    )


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
    except Exception:  # noqa: BLE001 - silent-ok: logged with traceback, and reported as UNAVAILABLE so the caller's reply says the check did not run; the claim itself is committed and pre_dispatch_checks now PARKS rather than dispatching, so nothing proceeds on this empty ordering
        session.rollback()
        logger.exception("ordering %s after overlapping siblings failed", ticket.external_id)
        return OverlapOrdering(
            ordered=(),
            refused=(),
            outcome=ClaimOutcome.UNAVAILABLE,
            drops={ClaimDropReason.SIBLING_ENUMERATION_FAILED: 1},
        )


def already_ordered(
    session: Session, a: str, b: str, *, waits: LazyWaitGraph | None = None
) -> bool:
    """Whether either ticket already waits for the other, by edges or children.

    ``waits`` is the caller's wait graph, shared across every pair one claim or
    one card render asks about: the question is per pair, the read is per
    operation. Without one this loads its own, which is what a lone caller pays
    for its one question (lg-carry-product-3348 C11).
    """
    graph = (waits or LazyWaitGraph(session)).graph()
    return bool(graph.wait_path(a, {b}) or graph.wait_path(b, {a}))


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
