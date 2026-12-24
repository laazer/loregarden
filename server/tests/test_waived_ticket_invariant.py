"""The re-entry invariant for a waived ticket whose state derived back to done.

lg-carry-product-3275. The detector keys on the guard's own record of WHY the
stages closed — a `closed_workflow_guard.CLOSED_WITH_TICKET` + `(wont_do)` stage
note — and never on the shape the waiving leaves behind. `all required resolved
and none DONE` matches 584 live rows, 139 of them with work on main and 46
aggregator parents correctly DONE; a repair over that shape would waive
delivered work, which is worse than the state it repairs (finding 12ee00f2,
2026-12-12, kept verbatim).

The derivation's own tests are in `test_waived_ticket_state.py`.
"""

from __future__ import annotations

import json
from datetime import date
from uuid import uuid4

import pytest
from loregarden.db.closed_workflow_guard import CLOSED_WITH_TICKET
from loregarden.models.domain import (
    InvariantReentry,
    StageStatus,
    Ticket,
    TicketState,
    UpdateTicketRequest,
    WorkflowInstance,
)
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.invariants import run_invariant
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.tickets.ticket_state_service import choose
from loregarden.services.workflow_invariants import WAIVED_TICKETS_READ_WONT_DO
from loregarden.services.workflow_service import resolve_ticket_stages
from loregarden.services.workflow_state import parse_stage_map, set_stage_status
from loregarden.testing.factories import make_task_in_tree
from sqlalchemy import text
from sqlmodel import Session, select


def _instance(session: Session, ticket: Ticket) -> WorkflowInstance:
    instance = session.exec(
        select(WorkflowInstance).where(WorkflowInstance.ticket_id == ticket.id)
    ).one()
    session.refresh(instance)
    return instance


def _supersede(session: Session, ticket: Ticket) -> None:
    ticket.blocking_issues = "Superseded by lg-probe-2"
    choose(session, ticket, TicketState.WONT_DO, actor="agent")
    session.add(ticket)
    session.commit()


@pytest.fixture(name="unstarted")
def unstarted_fixture(db_session: Session) -> Ticket:
    """A real ticket with a real workflow instance and no stage ever finished."""
    ticket = make_task_in_tree(db_session, f"waived invariant {uuid4()}")
    _, stages = resolve_ticket_stages(db_session, ticket)
    assert StageStatus.DONE not in parse_stage_map(_instance(db_session, ticket), stages).values()
    return ticket


# ---- AC7 / AC8: the re-entry invariant --------------------------------------
#
# The detector keys on the guard's own record of WHY the stages closed. The
# shape it leaves behind (`all required resolved and none DONE`) is reached by
# at least two histories and the row does not say which, so a shape-keyed
# repair waives delivered work — worse than the state it repairs.

_AC6_TEST = (
    "server/tests/test_closed_workflow_guard.py"
    "::test_every_writer_that_closes_a_ticket_wont_do_leaves_it_deriving_wont_do"
)

#: The day the derivation clause lands. A `since` before it would read the whole
#: pre-fix backlog as re-entry and escalate a bug per row on the first pass.
_CLAUSE_LANDED = date(2026, 12, 15)


def _waived_then_derived_back(session: Session, ticket: Ticket, **columns: object) -> None:
    """Waive the ticket through the real guard, then put it back to `done`.

    Raw SQL is the one writer the flush cannot see, so it stands in for the
    history the invariant exists for: a row that reached the state past the
    guard. The guard's close note is already on every stage row.
    """
    _supersede(session, ticket)
    assignments = ", ".join(f"{name}=:{name}" for name in columns)
    session.execute(
        text(f"UPDATE tickets SET state='done'{', ' + assignments if columns else ''} WHERE id=:t"),
        {"t": ticket.id, **columns},
    )
    session.commit()
    session.expire_all()


def test_the_invariant_is_registered_with_a_defect_reentry_and_a_prevention_test():
    """AC7. `prevented_by` is the claim a re-entry falsifies, and it must name
    the per-writer census rather than any one path's test."""
    assert WAIVED_TICKETS_READ_WONT_DO in INVARIANTS
    assert WAIVED_TICKETS_READ_WONT_DO.reentry is InvariantReentry.DEFECT
    assert WAIVED_TICKETS_READ_WONT_DO.ticket == "lg-carry-product-3275"
    assert WAIVED_TICKETS_READ_WONT_DO.prevented_by == _AC6_TEST
    assert WAIVED_TICKETS_READ_WONT_DO.since >= _CLAUSE_LANDED
    assert WAIVED_TICKETS_READ_WONT_DO.repair is not None


def test_the_invariant_repairs_a_row_written_past_the_guard(db_session: Session, unstarted: Ticket):
    """AC7. Found once, repaired once, and nothing left for a second pass."""
    _waived_then_derived_back(db_session, unstarted)

    first = run_invariant(db_session, WAIVED_TICKETS_READ_WONT_DO)
    second = run_invariant(db_session, WAIVED_TICKETS_READ_WONT_DO)

    assert (first.found, first.repaired) == (1, 1)
    assert second.found == 0
    db_session.refresh(unstarted)
    assert unstarted.state == TicketState.WONT_DO
    # The repair writes the state; it does not erase the evidence. A repair that
    # dropped the note would converge by making the detector blind.
    assert any(
        row.get("note", "").startswith(f"{CLOSED_WITH_TICKET} (wont_do)")
        for row in json.loads(_instance(db_session, unstarted).stages_json)
    )


def test_a_properly_waived_ticket_is_not_a_violation(db_session: Session, unstarted: Ticket):
    """AC7/AC8. 115 live tickets carry this note and all 115 read `wont_do`. A
    detector that reported them would churn every one on every pass."""
    _supersede(db_session, unstarted)

    assert run_invariant(db_session, WAIVED_TICKETS_READ_WONT_DO).found == 0


def test_the_detector_ignores_the_stage_map_shape_without_the_guards_note(
    db_session: Session, unstarted: Ticket
):
    """AC8, and the finding of 2026-12-12 kept verbatim. `all required resolved
    and none DONE` matches 584 live rows — 139 with work on main and 46
    aggregator parents correctly DONE — so the shape alone must never be the
    detector. Here an agent pruned every stage with its own note and the ticket
    was closed `done`: identical shape, different history."""
    _, stages = resolve_ticket_stages(db_session, unstarted)
    instance = _instance(db_session, unstarted)
    for stage in stages:
        set_stage_status(
            unstarted, instance, stages, stage.key, StageStatus.WONT_DO, note="not needed"
        )
    db_session.add_all([unstarted, instance])
    db_session.commit()
    db_session.execute(text("UPDATE tickets SET state='done' WHERE id=:t"), {"t": unstarted.id})
    db_session.commit()
    db_session.expire_all()

    assert run_invariant(db_session, WAIVED_TICKETS_READ_WONT_DO).found == 0


def test_the_detector_ignores_a_ticket_the_guard_closed_done(
    db_session: Session, unstarted: Ticket
):
    """AC8. The note names the state it closed with. A detector matching
    `CLOSED_WITH_TICKET` alone reports every ticket the guard ever closed."""
    OrchestrationService(db_session).update_ticket_manual(
        unstarted, UpdateTicketRequest(state=TicketState.DONE)
    )
    db_session.commit()
    db_session.expire_all()

    notes = [
        row.get("note", "") for row in json.loads(_instance(db_session, unstarted).stages_json)
    ]
    assert any(note.startswith(f"{CLOSED_WITH_TICKET} (done)") for note in notes)
    assert run_invariant(db_session, WAIVED_TICKETS_READ_WONT_DO).found == 0


@pytest.mark.parametrize(
    ("columns", "why"),
    [
        ({"state_locked": 1}, "an operator decided this state"),
        ({"landed_sha": "abc1234", "on_base_sha": ""}, "the work was delivered to a branch"),
        ({"landed_sha": "", "on_base_sha": "def5678"}, "the work is on the base"),
    ],
    ids=["state_locked", "landed_sha", "on_base_sha"],
)
def test_the_detector_excludes_a_decided_or_delivered_row(
    db_session: Session, unstarted: Ticket, columns: dict[str, object], why: str
):
    """AC8. Each exclusion asserted on its own, so a detector that implements one
    and forgets the others does not pass on the strength of the first."""
    _waived_then_derived_back(db_session, unstarted, **columns)

    assert run_invariant(db_session, WAIVED_TICKETS_READ_WONT_DO).found == 0, why
    db_session.refresh(unstarted)
    assert unstarted.state == TicketState.DONE


def test_the_detector_reports_a_row_whose_sha_columns_are_empty_strings(
    db_session: Session, unstarted: Ticket
):
    """AC8's negative case, and the trap the spec names. Both sha columns are
    `''` and never NULL over 3,936 live tickets, so a detector filtering with
    `is_(None)` reports zero over a database holding hundreds — and the
    exclusion test above passes either way, because an `is_(None)` filter
    excludes everything. The columns are set explicitly to `''` here so the
    assertion is about the filter rather than about the model's default."""
    _waived_then_derived_back(db_session, unstarted, landed_sha="", on_base_sha="")
    db_session.refresh(unstarted)
    assert (unstarted.landed_sha, unstarted.on_base_sha) == ("", "")

    assert run_invariant(db_session, WAIVED_TICKETS_READ_WONT_DO).found == 1


# ---- The note is not the guard's alone -------------------------------------


def test_an_agents_skip_reason_cannot_spoof_the_guards_waived_note(db_session: Session):
    """A stage note is NOT written only by `closed_workflow_guard`.

    `OrchestrationCallbackService.skip_stage` stores its caller's free-text
    `reason` verbatim (truncated to 500) as that stage's `note`, in the same
    `stages_json` rows the detector reads — and `agents/stage_context.py:94`
    tells every stage agent to call it with a reason. So an agent's reason
    beginning with the guard's marker plants the exact string the detector
    keys on, on a ticket that is open and running. The DEFECT repair then
    writes WONT_DO over live work on the next reconcile pass.
    """
    from tests.test_stage_pruning import OPTIONAL_STAGE, _setup

    ticket, _instance_row, _stages, orch_run = _setup(db_session, external_id="waived-note-spoof")
    OrchestrationCallbackService(db_session).skip_stage(
        orch_run,
        ticket,
        stage_key=OPTIONAL_STAGE,
        reason=f"{CLOSED_WITH_TICKET} (wont_do) while pending — upstream dependency dropped it",
    )
    db_session.commit()
    db_session.expire_all()
    db_session.refresh(ticket)
    assert ticket.state is TicketState.IN_PROGRESS

    result = run_invariant(db_session, WAIVED_TICKETS_READ_WONT_DO)

    db_session.refresh(ticket)
    assert result.found == 0, "an agent-written skip reason is not the guard's own record"
    assert ticket.state is TicketState.IN_PROGRESS, "a live ticket was waived by the reconciler"
