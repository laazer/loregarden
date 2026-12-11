"""The one `cycles` block three ticket projections share.

`lg-cycles-one-2852` AC5. `loregarden_get_ticket`,
`loregarden_get_ticket_by_external` and the ticket page's detail all carry a
piece's cycles. Those are separate projections and they have already drifted
once — `acceptance_criteria` went missing from one of them and nothing
noticed — so there is one builder here rather than three assemblies of the
same fields. "Both have the field" is not "both answer the same".

Its own module because it is the only place that needs both halves of the
unit: `cycle_accounting` for the figure and the subtree sum,
`cycle_calibration` for the tokens-per-cycle diagnostic beside them. Putting
it in either would make that module import the other.

**One read, no per-ticket query.** `get_ticket` is the hottest tool in the
system, and this block carries a subtree aggregate. The subtree's tickets come
from one walk per tree level, every piece's runs from one grouped query, and
the workflow resolution is primed for the whole set — so the query count does
not grow with the subtree. The runs are fetched once and used twice: for the
cycle arithmetic and for the token ratio.

Nothing here writes. Both projections are declared reads, and adding a
per-read write to the hottest tool in the system is how `tickets.updated_at`
started moving with no event behind it.
"""

from __future__ import annotations

from loregarden.models.domain import Ticket
from loregarden.models.domain.cycle_schemas import PieceCyclesView
from loregarden.services.cycle_accounting import aggregate, cycles_for_tickets
from loregarden.services.cycle_calibration import tokens_per_cycle_of
from loregarden.services.hierarchy_service import descendants_by_root
from loregarden.services.stages.stage_attempts import runs_by_ticket
from sqlmodel import Session


def cycles_view(session: Session, ticket: Ticket) -> PieceCyclesView:
    """This piece's cycles, its subtree's, and what a trip has cost it.

    A piece's own trips and its subtree's are two different numbers: reporting
    only the sum hides what the parent itself cost, and reporting only its own
    hides the work behind it.
    """
    pieces = [ticket, *descendants_by_root(session, [ticket.id])[ticket.id]]
    runs = runs_by_ticket(session, [piece.id for piece in pieces])
    measured = cycles_for_tickets(session, pieces, runs=runs)
    own = measured[ticket.id]
    subtree = aggregate(list(measured.values()))
    return PieceCyclesView(
        cycles=own.cycles,
        attempts=own.attempts,
        attemptable_stages=own.attemptable_stages,
        reason=own.reason,
        tokens_per_cycle=tokens_per_cycle_of(own, runs.get(ticket.id, [])),
        subtree_cycles=subtree.cycles,
        subtree_piece_count=subtree.piece_count,
        subtree_unknown_pieces=subtree.unknown_pieces,
    )


def cycles_payload(session: Session, ticket: Ticket) -> dict[str, object]:
    """The same block as JSON, for the agents' brief.

    ``mode="json"`` so `reason` serialises as its value — a payload that
    flattened the enum, or `None` cycles, to 0.0 on the way out would throw
    away the null-vs-zero distinction at the last step, which is where every
    other defect of that shape on this ticket has lived.
    """
    return cycles_view(session, ticket).model_dump(mode="json")


__all__ = ["cycles_payload", "cycles_view"]
