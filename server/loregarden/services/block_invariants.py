"""Invariants over a blocked ticket: its block settled, classified by its true cause,
and lifted when that cause clears.

`invariant_registry` lists them in `INVARIANTS`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import (
    InvariantReentry,
    Ticket,
)
from loregarden.services.block_settlement import settle_unclassified_blocks, unclassified_blocks
from loregarden.services.capacity_block_resume import (
    cleared_capacity_violations,
    resume_cleared_capacity_blocks,
)
from loregarden.services.capacity_blocks import (
    capacity_block_violations,
    refile_capacity_violations,
)
from loregarden.services.gates.gate_parked_sweep import block_parked, parked_by_gate
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.live_run_refusal_blocks import tickets_blocked_by_a_live_run_refusal
from loregarden.services.sibling_overlap_strands import (
    tickets_stranded_by_a_refused_overlap_wait,
)
from loregarden.services.unavailable_gate_blocks import (
    refile_as_harness,
    work_blocks_from_unavailable_gates,
)
from sqlmodel import Session


def _tickets(session: Session, violations: Sequence[Violation]) -> list[Ticket]:
    tickets = (session.get(Ticket, v.subject_id) for v in violations)
    return [ticket for ticket in tickets if ticket is not None]


def _unsettled_blocks(session: Session) -> list[Violation]:
    """`entered_at` is the ticket's `updated_at`: a block has no timestamp of its own."""
    return [
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=ticket.updated_at,
            detail=f"{ticket.external_id} on '{ticket.workflow_stage_key}': "
            f"{ticket.blocking_issues}",
        )
        for ticket in unclassified_blocks(session)
    ]


def _settle_blocks(session: Session, violations: Sequence[Violation]) -> int:
    return settle_unclassified_blocks(session, _tickets(session, violations))


def _gate_parked(session: Session) -> list[Violation]:
    """`entered_at` is when the parking orchestration finished."""
    return [
        Violation(
            subject_id=item.ticket.id,
            ticket_id=item.ticket.id,
            entered_at=item.run.finished_at,
            detail=f"{item.ticket.external_id} parked at '{item.ticket.workflow_stage_key}' "
            f"by an exhausted gate ({item.run.run_code})",
        )
        for item in parked_by_gate(session)
    ]


def _block_gate_parked(session: Session, violations: Sequence[Violation]) -> int:
    wanted = {v.subject_id for v in violations}
    return block_parked(
        session, [item for item in parked_by_gate(session) if item.ticket.id in wanted]
    )


EVERY_BLOCK_IS_SETTLED = Invariant(
    name="every_block_is_settled",
    ticket="lg-workflow-integrity-802",
    statement="every blocked ticket has a block kind and a recorded repair decision",
    detect=_unsettled_blocks,
    repair=_settle_blocks,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 9, 24),
    prevented_by=(
        "server/tests/test_block_settlement.py"
        "::test_every_writer_claiming_to_settle_actually_calls_the_helper"
    ),
)


EXHAUSTED_GATES_BLOCK = Invariant(
    name="exhausted_gates_block_their_ticket",
    ticket="lg-milestone-that-1432",
    statement=(
        "no ticket waits at a pending stage behind an orchestration an exhausted gate "
        "ended SUCCEEDED"
    ),
    detect=_gate_parked,
    repair=_block_gate_parked,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 10, 23),
    prevented_by=(
        "server/tests/test_transition_gate_reroute.py"
        "::test_autofix_agent_fallback_retries_inline_then_pauses_after_max_attempts"
    ),
)


NO_TICKET_IS_BLOCKED_BY_A_LIVE_RUN = Invariant(
    name="no_ticket_is_blocked_by_a_live_run_refusal",
    ticket="lg-milestone-that-1216",
    statement=("no ticket is blocked because a start met an orchestration already doing the work"),
    detect=tickets_blocked_by_a_live_run_refusal,
    # Report-only: restarting a drive spends agent turns, and whether the
    # subtree should run on is the operator's call (1216's should not have).
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 7),
    prevented_by=(
        "server/tests/test_child_run_wait.py"
        "::test_the_pass_waits_for_the_other_run_and_judges_the_child_by_it"
    ),
    unrepaired_action=(
        "The run it names finished the work. Requeue the ticket, then start its drive "
        "again if its subtree should run on"
    ),
)


NO_TICKET_IS_STRANDED_BY_A_REFUSED_OVERLAP_WAIT = Invariant(
    name="no_ticket_is_stranded_by_a_refused_overlap_wait",
    ticket="lg-workflow-integrity-2861",
    statement=(
        "no ticket is blocked because a Wait on an overlapping sibling was refused as a loop"
    ),
    detect=tickets_stranded_by_a_refused_overlap_wait,
    # Report-only: the ticket goes first, and that means restarting its drive,
    # which spends agent turns on work the operator may have set aside.
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 1),
    prevented_by=(
        "server/tests/test_sibling_overlap_park.py"
        "::test_wait_on_a_sibling_already_waiting_for_the_ticket_lets_it_go_first"
    ),
    unrepaired_action=(
        "The sibling it names already waits for this ticket. Requeue the ticket at its "
        "blocked stage, then start its orchestration so it runs first"
    ),
)


def _unavailable_gate_work_blocks(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=block.ticket.id,
            ticket_id=block.ticket.id,
            entered_at=block.classified_at,
            detail=f"blocked as work on '{block.stage_key}', where the gate never ran",
        )
        for block in work_blocks_from_unavailable_gates(session)
    ]


def _refile_as_harness(session: Session, violations: Sequence[Violation]) -> int:
    return refile_as_harness(session, [violation.subject_id for violation in violations])


UNAVAILABLE_GATES_ARE_NOT_WORK = Invariant(
    name="unavailable_gates_are_not_work_blocks",
    ticket="lg-machine-resource-2112",
    statement=(
        "no ticket is blocked as work by a gate that never ran: an UNAVAILABLE gate graded "
        "nothing, so its block is the machine's (harness)"
    ),
    detect=_unavailable_gate_work_blocks,
    repair=_refile_as_harness,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 4),
    prevented_by=(
        "server/tests/test_unavailable_gate_is_not_work.py"
        "::test_an_unavailable_gate_blocks_as_harness_with_the_true_reason"
    ),
)


CAPACITY_WAITS_ARE_NOT_WORK = Invariant(
    name="capacity_waits_are_not_work_blocks",
    ticket="lg-milestone-that-1431",
    statement=(
        "no ticket is blocked as work by a run that never got machine capacity: no agent "
        "looked at the work, so the block is the machine's (harness)"
    ),
    detect=capacity_block_violations,
    repair=refile_capacity_violations,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 6),
    prevented_by=(
        "server/tests/test_orchestration_capacity.py"
        "::test_a_run_that_could_not_get_capacity_blocks_as_harness_not_work"
    ),
)


CAPACITY_BLOCKS_RESUME = Invariant(
    name="capacity_blocks_resume_when_the_line_clears",
    ticket="lg-machine-resource-2621",
    statement=(
        "no ticket a capacity wait blocked stays blocked, with nothing driving it, once no "
        "lease is waiting for capacity"
    ),
    detect=cleared_capacity_violations,
    repair=resume_cleared_capacity_blocks,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 11, 13),
    expected_because=(
        "a busy machine blocks a stage legitimately: the line stalls behind long holders "
        "(a pre-push suite, a docker stack) and clears when they finish"
    ),
)
