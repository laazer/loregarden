"""Invariants that hold a ticket to its scope: findings decided, criteria answered for.

`invariant_registry` imports these and schedules them in `INVARIANTS` like the rest.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import InvariantReentry
from loregarden.services.criteria_answered import CRITERIA_CHECKED_SINCE
from loregarden.services.finding_placement_checks import (
    follow_ups_under_their_source,
    unrecorded_children_of_a_run,
)
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.orphaned_findings import (
    defer_findings_whose_source_finished,
    findings_whose_source_finished,
)
from loregarden.services.undecided_finding_runs import undecided_findings_that_ran
from loregarden.services.unresolved_ledger import (
    detect_unaudited_open_shrink as _detect_open_shrink_findings,
)
from loregarden.services.unresolved_ledger import (
    repair_unaudited_open_shrink as _repair_open_shrink_findings,
)
from loregarden.services.unsettled_criteria_runs import done_tickets_with_unsettled_criteria
from sqlmodel import Session

UNDECIDED_FINDINGS_DO_NOT_RUN = Invariant(
    name="undecided_findings_do_not_run",
    ticket="lg-milestone-that-1216",
    statement="no open ticket a run filed is driven before triage promotes it",
    detect=undecided_findings_that_ran,
    # Report-only: the run already happened; promote or close is a person's call.
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 7),
    prevented_by="server/tests/test_discovered_work.py::test_no_dispatcher_can_start_an_undecided_finding",
    unrepaired_action="Decide it: loregarden_decide_finding, from its source ticket's spec or as an operator",
)


DONE_TICKETS_HAVE_SETTLED_CRITERIA = Invariant(
    name="done_tickets_have_settled_criteria",
    ticket="lg-milestone-that-1216",
    statement="no ticket finishes with an acceptance criterion neither met nor delegated",
    detect=done_tickets_with_unsettled_criteria,
    # Report-only: the ticket is done; whether to reopen it or hand the
    # criterion on is a person's call, and inventing a settlement would be a lie.
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=CRITERIA_CHECKED_SINCE,
    prevented_by="server/tests/test_criterion_gate.py::test_the_gate_is_not_entered_with_a_criterion_unanswered",
    unrepaired_action=(
        "Reopen it to verify, or settle the criterion with loregarden_settle_criterion "
        "(met with its tests, or delegated to the ticket that carries it)"
    ),
)


FINDINGS_OUTLIVE_THEIR_SOURCE = Invariant(
    name="findings_do_not_outlive_the_source_that_decides_them",
    ticket="lg-milestone-that-2606",
    statement="no open finding waits for a scope decision its source can no longer be asked for",
    detect=findings_whose_source_finished,
    # Repairable, and only one way: `defer`, which is what `scope_round` already
    # does for a round that decides nothing. Leaving it for a person is what the
    # bad state already was — the ticket is refused by every dispatcher until
    # somebody notices, and nothing surfaces it.
    repair=defer_findings_whose_source_finished,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 11, 12),
    expected_because=(
        "a source ticket legitimately finishes without re-entering a gate: its parent's "
        "rollup settles it, an operator closes it, or a sweep does. `round_due` fires on "
        "stage entry, so nothing can force the round once there are no stages left to enter"
    ),
)


FOLLOW_UPS_LEAVE_THEIR_SOURCE = Invariant(
    name="follow_ups_leave_their_source",
    ticket="lg-milestone-that-2604",
    statement="no open follow-up finding is still parented under its open source",
    detect=follow_ups_under_their_source,
    # Report-only: where it can go, or whether it is the source's own work, is a scope decision.
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 13),
    prevented_by=(
        "server/tests/test_finding_placement.py::test_no_writer_leaves_a_follow_up_under_its_source"
    ),
    unrepaired_action=(
        "Revise the decision (loregarden_decide_finding revise=true): amend, defer or drop, "
        "or move the finding beside its source."
    ),
)


RUN_FILINGS_ARE_FINDINGS = Invariant(
    name="run_filings_are_findings",
    ticket="lg-milestone-that-2605",
    statement=(
        "no open ticket was created under a ticket during a run on it without a finding row, "
        "unless the run decomposes it"
    ),
    detect=unrecorded_children_of_a_run,
    # Report-only: whether the child is a finding or real decomposition is a person's call.
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 13),
    prevented_by=(
        "server/tests/test_finding_placement.py"
        "::test_no_writer_creates_a_run_child_without_its_finding"
    ),
    unrepaired_action=(
        "Decide what the child is: move it beside its parent and decide its scope, or close it."
    ),
)


def _detect_unaudited_open_shrink(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=item.ticket_id,
            ticket_id=item.ticket_id,
            entered_at=item.entered_at,
            detail=item.detail,
        )
        for item in _detect_open_shrink_findings(session)
    ]


def _repair_unaudited_open_shrink(session: Session, violations: Sequence[Violation]) -> int:
    return _repair_open_shrink_findings(
        session, [item.ticket_id for item in violations if item.ticket_id]
    )


UNRESOLVED_OPEN_SHRINK_IS_AUDITED = Invariant(
    name="unresolved_open_shrink_is_audited",
    ticket="lg-verdict-outcome-136",
    statement=(
        "a name present on the previous unresolved_open snapshot and absent from the "
        "latest must have an unresolved_clear or unresolved_waiver row between them"
    ),
    detect=_detect_unaudited_open_shrink,
    repair=_repair_unaudited_open_shrink,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 10, 28),
    prevented_by=(
        "server/tests/test_stage_verdict_writers.py::test_every_unresolved_writer_persists"
    ),
)
