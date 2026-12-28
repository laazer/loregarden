"""Resolve a sibling-overlap park: what its approval carries, and what "wait" does.

Kept apart from `sibling_overlap_park`, which raises the park, because the
approval resolver imports this and `stage_parking` imports the resolver's
module chain; one module holding both closed an import cycle.
"""

from __future__ import annotations

import logging

from loregarden.models.domain import Approval, ApprovalKind, Ticket
from loregarden.models.domain.path_claim_enums import StageParkReason
from loregarden.services.tickets.ticket_dependencies import (
    LazyWaitGraph,
    TicketDependencyService,
)
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session

logger = logging.getLogger(__name__)

#: Starts the block a rejected overlap park leaves when its wait cannot be linked.
#: `sibling_overlap_strands` finds tickets still blocked under it.
WAIT_REFUSED_PREFIX = "Could not wait for the overlapping siblings:"


#: What a rejected park leaves when its check could not run: it names no sibling, so
#: there is nothing to wait for. Before, the reject linked nothing and requeued the
#: stage, which met the same unreadable check and parked again within seconds
#: (blob-mesh-surface-154, rejected twice on 2026-12-22, re-parked each time).
CHECK_UNAVAILABLE_HOLD = (
    "Held by a person: the sibling file-claim check could not run, so there is no "
    "sibling to wait for. Order the siblings by hand (link this ticket to wait for "
    "them on the ticket page), then requeue the ticket; or approve Run anyway on the "
    "next park."
)


class SiblingOverlapPark(BaseModel):
    """What an overlap park's approval carries in `tool_input_json`."""

    model_config = ConfigDict(frozen=True)

    sibling_ids: list[str]
    #: For the inbox card, which names the siblings on its Wait button.
    sibling_external_ids: list[str]


def is_sibling_overlap_park(approval: Approval) -> bool:
    return (
        approval.kind is ApprovalKind.STAGE_PARK
        and approval.tool_name == StageParkReason.SIBLING_OVERLAP
    )


def names_no_sibling(approval: Approval) -> bool:
    """Whether an overlap park was raised because the check could not run.

    `sibling_overlap_park._park_unavailable` is the one writer of an empty list:
    a refused ordering always names the siblings it refused.
    """
    return not SiblingOverlapPark.model_validate_json(approval.tool_input_json).sibling_ids


def wait_for_siblings(session: Session, ticket: Ticket, approval: Approval) -> None:
    """Link ``ticket`` to wait for every sibling the park named that does not already wait for it.

    A sibling that waits for ``ticket`` (by edges or through its children) is
    already ordered after it, so the overlap is settled and ``ticket`` goes
    first. Two siblings parked against each other is the usual case: whichever
    Wait resolves second finds the other already waiting. Linking that edge
    would close a loop; blocking instead stranded both tickets, one blocked and
    the other waiting for it to land (lg-cycles-one-2848 and 2849, 12-01).
    """
    park = SiblingOverlapPark.model_validate_json(approval.tool_input_json)
    dependencies = TicketDependencyService(session)
    # One graph for the whole resolution: the guard below and the edges written
    # after it are the same question over the same world, and each accepted edge
    # folds into it (lg-carry-product-3348 C11).
    waits = LazyWaitGraph(session)
    waited_for: list[str] = []
    for sibling_id, sibling_external_id in zip(
        park.sibling_ids, park.sibling_external_ids, strict=True
    ):
        if waits.graph().wait_path(sibling_id, {ticket.id}):
            continue
        dependencies.add_dependency(
            ticket.id, sibling_id, created_by=f"approval:{approval.id}", graph=waits.graph()
        )
        waited_for.append(sibling_external_id)
    logger.info(
        "%s now waits for %s (sibling overlap park %s)",
        ticket.external_id,
        ", ".join(waited_for) or "none: every sibling already waits for it",
        approval.id,
    )
