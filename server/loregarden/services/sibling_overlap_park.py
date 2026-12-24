"""Ask a person about a sibling overlap that could not be ordered by itself.

An overlap with an in-flight sibling is ordered when the ticket claims its
files (`services.sibling_overlap_order`): the ticket waits for the sibling.
Two things are left for a person. A sibling whose edge was refused for a reason
other than a loop, and — since this ticket's repair — a check that could not be
run at all, which used to dispatch the stage on an empty result. Either way the
stage parks with the question and what is known:

- **Run anyway** (approve) arms the park's one-shot waiver, as every park does.
- **Wait** (reject) links the ticket to wait for each sibling that does not
  already wait for it (`sibling_overlap_resolution.wait_for_siblings`). An
  unavailable check names no sibling, so there is nothing to wait for: its
  reject holds the stage blocked until a person orders the siblings by hand
  and requeues it (`CHECK_UNAVAILABLE_HOLD`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from loregarden.models.domain import AgentRun, Approval, Ticket
from loregarden.models.domain.path_claim_enums import ClaimDropReason, StageParkReason
from loregarden.services.path_claims import SiblingOverlap, describe_drops
from loregarden.services.sibling_overlap_order import RefusedOrder
from loregarden.services.sibling_overlap_resolution import SiblingOverlapPark
from loregarden.services.stages.stage_parking import park_stage
from sqlmodel import Session

#: Paths named per sibling in the inbox card; the rest are counted.
MAX_PATHS_SHOWN = 5


def park_for_sibling_overlap(
    session: Session,
    *,
    run: AgentRun,
    ticket: Ticket,
    refused: Sequence[RefusedOrder] = (),
    drops: Mapping[ClaimDropReason, int] | None = None,
) -> Approval:
    """Park ``run``'s stage on the overlap it could not settle by itself, saying why.

    With ``drops``, the check itself could not be run: the park names the typed
    cause the read carried and the two ways out. Without them, it names the
    siblings whose ordering edge was refused.
    """
    if drops:
        return _park_unavailable(session, run=run, ticket=ticket, drops=drops)
    overlaps = [r.overlap for r in refused]
    names = ", ".join(o.sibling.external_id for o in overlaps)
    lines = [
        f"{ticket.external_id} is about to start writing files that open tickets in the "
        "same landing tree also claim. Whichever lands second will conflict.",
        "",
        *(_describe(o) for o in overlaps),
        "",
        "Not ordered automatically:",
        *(f"- {r.overlap.sibling.external_id}: {r.reason}" for r in refused),
        "",
        f"Run anyway: start now; the agent is warned to keep its diff small in these files. "
        f"Wait: {ticket.external_id} waits for {names} to land, then starts from their work.",
    ]
    payload = SiblingOverlapPark(
        sibling_ids=[o.sibling.id for o in overlaps],
        sibling_external_ids=[o.sibling.external_id for o in overlaps],
    )
    return park_stage(
        session,
        run=run,
        ticket=ticket,
        title=f"{ticket.external_id} overlaps {names} on the same files",
        impact="\n".join(lines),
        reason=StageParkReason.SIBLING_OVERLAP,
        payload_json=payload.model_dump_json(),
    )


def _park_unavailable(
    session: Session, *, run: AgentRun, ticket: Ticket, drops: Mapping[ClaimDropReason, int]
) -> Approval:
    """Park because the overlap check could not be run, naming the cause it carried.

    Before this, the same failure dispatched the stage: the check returned an
    empty ordering, which reads exactly like a clear lane. The two ways out are
    the ones the UX record fixes, and there is no third.
    """
    lines = [
        f"The check that finds open tickets claiming the files {ticket.external_id} is "
        f"about to write could not be run: {describe_drops(drops)}.",
        "",
        "So nothing can say whether a sibling in this landing tree is about to write the "
        "same files, and whichever of them lands second would conflict. An unread answer "
        "is not an empty one, which is why the stage is here rather than running.",
        "",
        "Two ways out. Run anyway: retry now; the stage runs, and the check runs again on "
        "its next dispatch. Leave parked: the stage holds, blocked, until you order the "
        "siblings by hand (link this ticket to wait for them on the ticket page) and "
        "requeue it.",
    ]
    payload = SiblingOverlapPark(sibling_ids=[], sibling_external_ids=[])
    return park_stage(
        session,
        run=run,
        ticket=ticket,
        title=f"{ticket.external_id}: the sibling file-claim check could not be run",
        impact="\n".join(lines),
        reason=StageParkReason.SIBLING_OVERLAP,
        payload_json=payload.model_dump_json(),
    )


def _describe(overlap: SiblingOverlap) -> str:
    paths = [claim.path for claim in overlap.shared]
    shown = ", ".join(paths[:MAX_PATHS_SHOWN])
    extra = len(paths) - MAX_PATHS_SHOWN
    where = overlap.sibling.workflow_stage_key or overlap.sibling.state.value
    more = f" and {extra} more" if extra > 0 else ""
    return f"- {overlap.sibling.external_id} ({where}): {shown}{more}"
