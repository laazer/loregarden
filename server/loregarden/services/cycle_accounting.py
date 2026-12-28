"""Cycles per piece, per assembly and per initiative — the unit everything inherits.

`lg-cycles-one-2852` AC1. One cycle is one full trip through a piece's
workflow:

    cycles = counted stage attempts / attemptable stage count

The numerator is `services.stages.stage_attempts`. The denominator is the stages of
the piece's **own resolved `WorkflowInstance`** whose definition names at least
one agent.

Two readings of "the stages in that piece's workflow" were available, and only
one makes both of AC1's pinned numbers true at once — a straight-through trip
is 1.0, and a two-stage bounce in a ten-stage workflow adds 0.2. An agentless
marker stage (``done``) produces no run, so dividing by *every* stage makes a
clean trip 0.9. Hence: attemptable. Measured over the live database under this
rule, 400 of 624 finished tickets come out at exactly 1.0 and the rest fall on
1/9 increments (the default template has 9 attemptable stages of 10).

The divisor comes from the **instance**, never from the current template. A
studio publish bumps a template's version, and a finished piece pinned to the
old one has to keep the cycles it actually cost — otherwise every historical
figure moves whenever anyone edits a workflow.

Three things this module deliberately does not do:

* **Round.** A sum over an initiative's pieces would accumulate the error into
  the appetite comparison. Rounding is presentation.
* **Fold an unknown piece in as zero.** An aggregate reports `unknown_pieces`
  beside its sum — `run_token_usage`'s rule applied to cycles — so a reader
  can see how much of the answer is real.
* **Query per ticket in an aggregate.** `get_ticket` is the hottest tool in the
  system and carries a subtree figure, so the aggregates prime the workflow
  resolution for the whole set (`stage_resolution_memo`) and fetch every
  piece's runs in one grouped query.
"""

from __future__ import annotations

from dataclasses import dataclass

from loregarden.models.domain import AgentRun, Ticket, WorkflowStageDef
from loregarden.models.domain.cycle_schemas import CyclesUnknown
from loregarden.services.hierarchy_service import descendants_by_root
from loregarden.services.initiative_coverage import initiative_coverage
from loregarden.services.stages.stage_attempts import StageAttempts, count_attempts, runs_by_ticket
from loregarden.services.workflow_service import (
    prime_workflow_instances,
    resolve_ticket_stages,
    stage_resolution_memo,
)
from sqlmodel import Session


@dataclass(frozen=True)
class PieceCycles:
    """One piece's trips through its workflow.

    ``cycles`` is ``None`` only when `reason` says why — there is nothing to
    attempt. A piece that exists and has run nothing is ``0.0``: it really has
    made zero trips, and 18 of 624 live finished tickets are already in exactly
    that state, so 0.0 is a value the data holds rather than an invented one.
    """

    ticket_id: str
    cycles: float | None
    attempts: int
    attemptable_stages: int
    reason: CyclesUnknown | None = None
    #: The runs that counted, for `cycle_calibration.tokens_per_cycle`.
    counted_run_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class SubtreeCycles:
    """Cycles summed over a set of pieces, and how complete that sum is.

    ``cycles`` is ``0.0`` and never ``None`` for an empty aggregate: the plan
    payload's ``cycles_spent`` is a non-null float, and an initiative covering
    nothing has really spent nothing.
    """

    cycles: float
    piece_count: int
    unknown_pieces: int


def names_an_agent(stage: WorkflowStageDef) -> bool:
    """Whether this stage is attemptable: a run on it is a trip through it.

    Keyed on "names an agent", not on `terminal` or on position. An approval
    gate sits mid-workflow and names nobody, and keeping it in the divisor
    would make a clean trip cost less than 1.0 for a stage no agent ever runs.
    """
    if stage.agent_id.strip():
        return True
    return any(lane.agent_id.strip() for lane in stage.parallel_agents)


def attemptable_stage_keys(session: Session, ticket: Ticket) -> list[str]:
    """The keys of the piece's own resolved workflow that name an agent."""
    _, stages = resolve_ticket_stages(session, ticket)
    return [stage.key for stage in stages if names_an_agent(stage)]


def _from_attempts(ticket_id: str, counted: StageAttempts, divisor: int) -> PieceCycles:
    if divisor == 0:
        # Not 0.0, and not a ZeroDivisionError on a piece an operator can
        # reach: "nobody attempted anything" and "there is nothing to attempt"
        # are different facts (D8).
        return PieceCycles(
            ticket_id=ticket_id,
            cycles=None,
            attempts=counted.total,
            attemptable_stages=0,
            reason=CyclesUnknown.NO_ATTEMPTABLE_STAGES,
            counted_run_ids=counted.counted_run_ids,
        )
    return PieceCycles(
        ticket_id=ticket_id,
        cycles=counted.total / divisor,
        attempts=counted.total,
        attemptable_stages=divisor,
        counted_run_ids=counted.counted_run_ids,
    )


def cycles_for_tickets(
    session: Session,
    tickets: list[Ticket],
    *,
    runs: dict[str, list[AgentRun]] | None = None,
) -> dict[str, PieceCycles]:
    """Every ticket's cycles, in a query count that does not grow per ticket.

    The scope primes each piece's workflow instance in one query and holds the
    workspace and template rows for the block; the runs come in one grouped
    query. What is left is arithmetic.

    ``runs`` lets a caller that already fetched them — the ticket payload
    builder prices the piece's tokens from the same rows — reuse that fetch
    rather than issue a second grouped query on the hottest read in the system.
    """
    if not tickets:
        return {}
    ids = [ticket.id for ticket in tickets]
    runs = runs if runs is not None else runs_by_ticket(session, ids)
    measured: dict[str, PieceCycles] = {}
    with stage_resolution_memo():
        prime_workflow_instances(session, ids)
        for ticket in tickets:
            keys = attemptable_stage_keys(session, ticket)
            counted = count_attempts(runs.get(ticket.id, []), keys)
            measured[ticket.id] = _from_attempts(ticket.id, counted, len(keys))
    return measured


def piece_cycles(session: Session, ticket_id: str) -> PieceCycles:
    """One piece's cycles. Reads only: nothing on the ticket is touched."""
    ticket = session.get(Ticket, ticket_id)
    if ticket is None:
        raise LookupError(f"Ticket not found: {ticket_id}")
    keys = attemptable_stage_keys(session, ticket)
    counted = count_attempts(runs_by_ticket(session, [ticket_id]).get(ticket_id, []), keys)
    return _from_attempts(ticket_id, counted, len(keys))


def aggregate(measured: list[PieceCycles]) -> SubtreeCycles:
    """Sum the pieces that have a figure; count the ones that do not."""
    known = [piece.cycles for piece in measured if piece.cycles is not None]
    return SubtreeCycles(
        cycles=sum(known),
        piece_count=len(measured),
        unknown_pieces=len(measured) - len(known),
    )


def subtree_cycles(session: Session, ticket_id: str) -> SubtreeCycles:
    """An assembly's cycles: its own trips plus every descendant's.

    Ticket trees nest deeper than one level, so this walks the whole subtree
    (`hierarchy_service.descendants_by_root`) rather than the direct children.
    """
    root = session.get(Ticket, ticket_id)
    if root is None:
        raise LookupError(f"Ticket not found: {ticket_id}")
    pieces = [root, *descendants_by_root(session, [ticket_id])[ticket_id]]
    return aggregate(list(cycles_for_tickets(session, pieces).values()))


def initiative_cycles(session: Session, initiative_id: str) -> SubtreeCycles:
    """An initiative's cycles, over the pieces `initiative_coverage` covers.

    That walk is the one every initiative reader shares: roots are children
    *and* members, each root brings its subtree, and no ticket appears twice —
    which is what stops an overlapping member double-counting the spend against
    the appetite. A second walk written here would have to reproduce all three.

    The initiative itself is not one of its own pieces. It binds to no
    workspace, so it resolves no stages, and folding it in would add a phantom
    unknown piece to every initiative — a figure an operator would read as "one
    piece could not be measured" when nothing is wrong.
    """
    covered = [
        ticket
        for ticket in initiative_coverage(session, initiative_id).tickets()
        if ticket.id != initiative_id
    ]
    return aggregate(list(cycles_for_tickets(session, covered).values()))


__all__ = [
    "CyclesUnknown",
    "PieceCycles",
    "SubtreeCycles",
    "aggregate",
    "attemptable_stage_keys",
    "cycles_for_tickets",
    "initiative_cycles",
    "names_an_agent",
    "piece_cycles",
    "subtree_cycles",
]
