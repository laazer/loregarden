"""A closed ticket's workflow is closed, whichever writer closed it.

lg-workflow-integrity-88 read `done` with `test-break/blocked`: it was fixed by
hand while its pipeline sat on an interrupted run, and closing the ticket left
the stages where they were. 361 of 466 closed tickets on the live database had
an open stage. `db.closed_workflow_guard` closes them at flush; these prove it
does so for each kind of writer, and that reopening gives the work back.

Tickets are built through `TicketService`, so each carries the workflow
instance a real ticket has. A bare `Ticket()` has none, and every assertion
about its stages would pass without exercising anything.
"""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest
from loregarden.db.closed_workflow_guard import (
    CARD_CLOSED_WITH_TICKET,
    CLOSED_WITH_TICKET,
    close_stage_rows,
    open_stage_keys,
    reopen_stage_rows,
)
from loregarden.db.versions.closed_tickets_close_workflows import m_closed_tickets_close_workflows
from loregarden.models.domain import (
    STAGE_RERUNNING_APPROVAL_KINDS,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    BlockKind,
    StageStatus,
    Ticket,
    TicketState,
    UpdateTicketRequest,
    WorkflowInstance,
)
from loregarden.models.domain.block_kinds import BLOCKING_POINTER_PHRASE
from loregarden.services.closed_ticket_cards import (
    CLOSED_TICKETS_HOLD_NO_PENDING_CARDS,
    CLOSED_TICKETS_HOLD_NO_PENDING_HANDOVERS,
)
from loregarden.services.done_ticket_blocks import (
    DONE_TICKETS_CARRY_NO_BLOCK,
    WONT_DO_TICKETS_CARRY_NO_BLOCK,
)
from loregarden.services.invariant_registry import CLOSED_TICKETS_HAVE_CLOSED_WORKFLOWS
from loregarden.services.invariants import run_invariant
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.tickets.ticket_state_service import choose, derive
from loregarden.services.workflow_service import WorkflowService, resolve_ticket_stages
from loregarden.services.workflow_state import derive_workflow, parse_stage_map, set_stage_status
from sqlalchemy import text
from sqlmodel import Session, select
from tests.factories import make_task_in_tree


def _instance(session: Session, ticket: Ticket) -> WorkflowInstance:
    instance = session.exec(
        select(WorkflowInstance).where(WorkflowInstance.ticket_id == ticket.id)
    ).one()
    session.refresh(instance)
    return instance


def _statuses(session: Session, ticket: Ticket) -> dict[str, str]:
    return {row["key"]: row["status"] for row in json.loads(_instance(session, ticket).stages_json)}


def _block_a_stage(session: Session, ticket: Ticket, key: str) -> None:
    """Mid-pipeline and stuck: the shape lg-workflow-integrity-88 was in."""
    _, stages = resolve_ticket_stages(session, ticket)
    instance = _instance(session, ticket)
    first = min(stages, key=lambda s: s.order).key
    set_stage_status(ticket, instance, stages, first, StageStatus.DONE)
    set_stage_status(ticket, instance, stages, key, StageStatus.BLOCKED)
    ticket.workflow_stage_key = key
    ticket.workflow_stage_status = StageStatus.BLOCKED
    ticket.blocking_issues = "Agent run interrupted before completion"
    session.add_all([ticket, instance])
    session.commit()


def _second_stage(session: Session, ticket: Ticket) -> str:
    _, stages = resolve_ticket_stages(session, ticket)
    return sorted(stages, key=lambda s: s.order)[1].key


@pytest.fixture(name="stuck")
def stuck_fixture(db_session: Session) -> Ticket:
    ticket = make_task_in_tree(db_session, "closed workflow guard")
    _block_a_stage(db_session, ticket, _second_stage(db_session, ticket))
    assert open_stage_keys(_instance(db_session, ticket).stages_json), "fixture has nothing open"
    return ticket


# ---- each kind of writer ---------------------------------------------------


def _operator_closes(session: Session, ticket: Ticket) -> None:
    """The board, or `loregarden_update_ticket`: a manual `done`."""
    OrchestrationService(session).update_ticket_manual(
        ticket, UpdateTicketRequest(state=TicketState.DONE)
    )


def _superseded(session: Session, ticket: Ticket) -> None:
    """`supersede_ticket`: `wont_do`, with the reason in `blocking_issues`."""
    ticket.blocking_issues = "Superseded by lg-probe-2"
    choose(session, ticket, TicketState.WONT_DO, actor="agent")
    session.add(ticket)
    session.commit()


def _derived(session: Session, ticket: Ticket) -> None:
    """A recomputation: the rollup's door, which validates nothing."""
    derive(ticket, TicketState.DONE, actor="rollup")
    session.add(ticket)
    session.commit()


def _late_run_blocks_after_close(session: Session, ticket: Ticket) -> None:
    """A run that outlived its ticket's close reports its stage blocked."""
    _operator_closes(session, ticket)
    _, stages = resolve_ticket_stages(session, ticket)
    instance = _instance(session, ticket)
    set_stage_status(ticket, instance, stages, _second_stage(session, ticket), StageStatus.BLOCKED)
    session.add_all([ticket, instance])
    session.commit()


def _workflow_reset_after_close(session: Session, ticket: Ticket) -> None:
    """Re-attaching a template writes a fresh, all-pending stage map."""
    _operator_closes(session, ticket)
    WorkflowService(session).set_ticket_workflow_template(ticket, "loregarden-tdd")


def _instance_created_after_close(session: Session, ticket: Ticket) -> None:
    """`ensure_workflow_instance` attaching a workflow to a closed ticket."""
    _operator_closes(session, ticket)
    session.delete(_instance(session, ticket))
    session.commit()
    OrchestrationService(session).ensure_workflow_instance(ticket, commit=True)


WRITERS: dict[str, Callable[[Session, Ticket], None]] = {
    "operator closes": _operator_closes,
    "superseded": _superseded,
    "derived": _derived,
    "a late run blocks a stage": _late_run_blocks_after_close,
    "the workflow is reset": _workflow_reset_after_close,
    "an instance is created": _instance_created_after_close,
}


@pytest.mark.parametrize("writer", WRITERS.values(), ids=WRITERS.keys())
def test_every_writer_leaves_a_closed_ticket_with_a_closed_workflow(
    db_session: Session, stuck: Ticket, writer: Callable[[Session, Ticket], None]
):
    writer(db_session, stuck)
    db_session.refresh(stuck)

    assert stuck.state in (TicketState.DONE, TicketState.WONT_DO)
    assert open_stage_keys(_instance(db_session, stuck).stages_json) == []
    assert stuck.workflow_stage_status == _statuses(db_session, stuck)[stuck.workflow_stage_key]
    assert stuck.workflow_stage_status in (StageStatus.DONE, StageStatus.WONT_DO)


def test_the_closing_note_says_what_the_stage_was(db_session: Session, stuck: Ticket):
    """A `wont_do` with no note reads as an unexplained gap in the workflow pane."""
    blocked = stuck.workflow_stage_key
    _operator_closes(db_session, stuck)

    rows = {r["key"]: r for r in json.loads(_instance(db_session, stuck).stages_json)}
    assert rows[blocked]["note"] == f"{CLOSED_WITH_TICKET} (done) while blocked"


def test_supersession_keeps_its_reason(db_session: Session, stuck: Ticket):
    """On a `wont_do` ticket `blocking_issues` is the reason, not a stale block."""
    _superseded(db_session, stuck)
    db_session.refresh(stuck)
    assert stuck.blocking_issues == "Superseded by lg-probe-2"


# ---- reopening --------------------------------------------------------------


def test_reopening_gives_back_exactly_the_stages_closing_took(db_session: Session, stuck: Ticket):
    before = _statuses(db_session, stuck)
    _operator_closes(db_session, stuck)

    OrchestrationService(db_session).update_ticket_manual(
        stuck, UpdateTicketRequest(state=TicketState.BACKLOG)
    )
    after = _statuses(db_session, stuck)

    # Finished stages stay finished; every stage that was owed is owed again,
    # a blocked one as a fresh start rather than a block nobody is looking at.
    expected = {
        key: StageStatus.PENDING.value if status == StageStatus.BLOCKED.value else status
        for key, status in before.items()
    }
    assert after == expected


def test_reopening_leaves_a_pruned_stage_pruned(db_session: Session, stuck: Ticket):
    """Only the marker reopens a stage. An agent's prune is a decision."""
    _, stages = resolve_ticket_stages(db_session, stuck)
    pruned = sorted(stages, key=lambda s: s.order)[2].key
    instance = _instance(db_session, stuck)
    set_stage_status(stuck, instance, stages, pruned, StageStatus.WONT_DO, note="not needed")
    db_session.add_all([stuck, instance])
    db_session.commit()

    _operator_closes(db_session, stuck)
    OrchestrationService(db_session).update_ticket_manual(
        stuck, UpdateTicketRequest(state=TicketState.BACKLOG)
    )

    rows = {r["key"]: r for r in json.loads(_instance(db_session, stuck).stages_json)}
    assert rows[pruned] == {"key": pruned, "status": "wont_do", "note": "not needed"}


def test_an_open_tickets_own_cursor_write_is_left_alone(db_session: Session, stuck: Ticket):
    """Only a closed ticket's cursor is the guard's. A writer blocking an open
    ticket sets the cursor itself, and a state change must not undo it."""
    key = _second_stage(db_session, stuck)  # a query: it autoflushes, so ask first
    stuck.state = TicketState.IN_PROGRESS
    db_session.add(stuck)
    db_session.commit()
    stuck.state = TicketState.BLOCKED
    stuck.workflow_stage_key = key
    stuck.workflow_stage_status = StageStatus.AWAITING
    db_session.add(stuck)
    db_session.commit()
    db_session.refresh(stuck)

    assert stuck.workflow_stage_status == StageStatus.AWAITING


def test_a_note_an_open_stage_carried_survives_the_round_trip():
    rows = json.dumps([{"key": "plan", "status": "pending", "note": "waiting on design"}])
    closed = close_stage_rows(rows, TicketState.DONE)
    reopened = reopen_stage_rows(closed.stages_json)

    assert json.loads(reopened.stages_json) == json.loads(rows)
    assert (closed.keys, reopened.keys) == (("plan",), ("plan",))


# ---- the backlog ------------------------------------------------------------


def test_the_migration_closes_the_backlog_and_reopening_still_works(
    db_session: Session, stuck: Ticket
):
    """The live backlog is repaired by migration, with the guard's own note, so a
    ticket it closed reopens like any other."""
    db_session.execute(text("UPDATE tickets SET state='done' WHERE id=:t"), {"t": stuck.id})
    db_session.commit()
    m_closed_tickets_close_workflows(db_session.connection())
    db_session.commit()
    db_session.expire_all()

    assert open_stage_keys(_instance(db_session, stuck).stages_json) == []
    assert stuck.workflow_stage_status == StageStatus.WONT_DO
    assert run_invariant(db_session, CLOSED_TICKETS_HAVE_CLOSED_WORKFLOWS).found == 0

    OrchestrationService(db_session).update_ticket_manual(
        stuck, UpdateTicketRequest(state=TicketState.BACKLOG)
    )
    assert StageStatus.PENDING.value in _statuses(db_session, stuck).values()


def test_the_invariant_repairs_a_row_written_past_the_guard(db_session: Session, stuck: Ticket):
    """Raw SQL is the one writer the flush cannot see, so it stands in for the
    backlog: rows closed before the guard existed."""
    _operator_closes(db_session, stuck)
    db_session.execute(
        text("UPDATE workflow_instances SET stages_json=:j WHERE ticket_id=:t"),
        {"j": json.dumps([{"key": stuck.workflow_stage_key, "status": "blocked"}]), "t": stuck.id},
    )
    db_session.execute(
        text("UPDATE tickets SET workflow_stage_status='blocked' WHERE id=:t"), {"t": stuck.id}
    )
    db_session.commit()
    db_session.expire_all()

    first = run_invariant(db_session, CLOSED_TICKETS_HAVE_CLOSED_WORKFLOWS)
    second = run_invariant(db_session, CLOSED_TICKETS_HAVE_CLOSED_WORKFLOWS)

    assert (first.found, first.repaired) == (1, 1)
    assert second.found == 0
    db_session.refresh(stuck)
    assert stuck.workflow_stage_status == StageStatus.WONT_DO


# ---- a done ticket carries no block (lg-carry-product-2918) ------------------


def _block_written_after_close(session: Session, ticket: Ticket) -> None:
    """A writer that records a block on a ticket that is already done."""
    _operator_closes(session, ticket)
    ticket.blocking_issues = "'verify' was not started: missing diff. The history says what to do."
    ticket.block_kind = BlockKind.DECISION
    session.add(ticket)
    session.commit()


DONE_WRITERS: dict[str, Callable[[Session, Ticket], None]] = {
    **{name: writer for name, writer in WRITERS.items() if writer is not _superseded},
    "a block is written after the close": _block_written_after_close,
}


@pytest.mark.parametrize("writer", DONE_WRITERS.values(), ids=DONE_WRITERS.keys())
def test_every_writer_that_closes_a_ticket_done_clears_its_block(
    db_session: Session, stuck: Ticket, writer: Callable[[Session, Ticket], None]
):
    """lg-carry-product-887 was closed by hand over its readiness block and kept the words."""
    stuck.block_kind = BlockKind.DECISION
    db_session.add(stuck)
    db_session.commit()

    writer(db_session, stuck)
    db_session.refresh(stuck)

    assert stuck.state == TicketState.DONE
    assert (stuck.blocking_issues, stuck.block_kind) == ("", None)


def test_the_block_invariant_repairs_a_row_written_past_the_guard(
    db_session: Session, stuck: Ticket
):
    """Raw SQL stands in for the backlog: done tickets closed before the guard."""
    _operator_closes(db_session, stuck)
    db_session.execute(
        text("UPDATE tickets SET blocking_issues='stale', block_kind='decision' WHERE id=:t"),
        {"t": stuck.id},
    )
    db_session.commit()
    db_session.expire_all()

    first = run_invariant(db_session, DONE_TICKETS_CARRY_NO_BLOCK)
    second = run_invariant(db_session, DONE_TICKETS_CARRY_NO_BLOCK)

    assert (first.found, first.repaired) == (1, 1)
    assert second.found == 0
    db_session.refresh(stuck)
    assert (stuck.blocking_issues, stuck.block_kind) == ("", None)


# ---- a wont_do ticket keeps its reason, not its block -------------------------


def _pointer_written_after_supersession(session: Session, ticket: Ticket) -> None:
    """A late run records a block, pointer and all, on a ticket already superseded."""
    _superseded(session, ticket)
    ticket.blocking_issues = f"Stage 'verify' {BLOCKING_POINTER_PHRASE} for the rest."
    ticket.block_kind = BlockKind.WORK
    session.add(ticket)
    session.commit()


WONT_DO_WRITERS: dict[str, Callable[[Session, Ticket], None]] = {
    "superseded": _superseded,
    "a pointer is written after the supersession": _pointer_written_after_supersession,
}


@pytest.mark.parametrize("writer", WONT_DO_WRITERS.values(), ids=WONT_DO_WRITERS.keys())
def test_every_writer_that_closes_a_ticket_wont_do_clears_its_block_and_keeps_its_reason(
    db_session: Session, stuck: Ticket, writer: Callable[[Session, Ticket], None]
):
    """lg-hive-workplace-77 was superseded and kept `work` on its card."""
    stuck.block_kind = BlockKind.WORK
    db_session.add(stuck)
    db_session.commit()

    writer(db_session, stuck)
    db_session.refresh(stuck)

    assert stuck.state == TicketState.WONT_DO
    assert stuck.block_kind is None
    assert BLOCKING_POINTER_PHRASE not in stuck.blocking_issues
    expected = "Superseded by lg-probe-2" if writer is _superseded else ""
    assert stuck.blocking_issues == expected


@pytest.mark.parametrize(
    ("stored", "kept"),
    [
        ("Superseded by lg-probe-2", "Superseded by lg-probe-2"),
        (f"Stage 'implement' {BLOCKING_POINTER_PHRASE} for the rest.", ""),
    ],
    ids=["a reason is kept", "a pointer is cleared"],
)
def test_the_wont_do_invariant_repairs_a_row_written_past_the_guard(
    db_session: Session, stuck: Ticket, stored: str, kept: str
):
    """Raw SQL stands in for the backlog: lg-milestone-that-2596 and three more."""
    _superseded(db_session, stuck)
    db_session.execute(
        text("UPDATE tickets SET blocking_issues=:b, block_kind='work' WHERE id=:t"),
        {"t": stuck.id, "b": stored},
    )
    db_session.commit()
    db_session.expire_all()

    first = run_invariant(db_session, WONT_DO_TICKETS_CARRY_NO_BLOCK)
    second = run_invariant(db_session, WONT_DO_TICKETS_CARRY_NO_BLOCK)

    assert (first.found, first.repaired) == (1, 1)
    assert second.found == 0
    db_session.refresh(stuck)
    assert (stuck.blocking_issues, stuck.block_kind) == (kept, None)


# ---- a waived ticket derives waived (lg-carry-product-3275) ------------------


@pytest.fixture(name="unstarted")
def unstarted_fixture(db_session: Session) -> Ticket:
    """A real ticket with no stage ever finished.

    Not `stuck`: `_block_a_stage` marks its first stage DONE, and a ticket that
    finished a stage derives DONE however its tail was waived — which is the
    behaviour lg-carry-product-3275 AC3 keeps, not the one under test here.
    """
    ticket = make_task_in_tree(db_session, "waived ticket census")
    _, stages = resolve_ticket_stages(db_session, ticket)
    instance = _instance(db_session, ticket)
    assert StageStatus.DONE not in parse_stage_map(instance, stages).values()
    return ticket


@pytest.mark.parametrize("writer", WONT_DO_WRITERS.values(), ids=WONT_DO_WRITERS.keys())
def test_every_writer_that_closes_a_ticket_wont_do_leaves_it_deriving_wont_do(
    db_session: Session, unstarted: Ticket, writer: Callable[[Session, Ticket], None]
):
    """lg-carry-product-3275: a ticket closed wont_do had every open stage
    rewritten to wont_do by this guard, and `_derive_ticket_state` then read
    that map as DONE — so the ticket's state and its own derivation disagreed,
    and any writer that reconciled it without the `wont_do` refusal in `derive`
    would have flipped it. A census per writer, not one path: this is the test
    `waived_tickets_read_wont_do` names as `prevented_by`.
    """
    writer(db_session, unstarted)
    db_session.refresh(unstarted)

    _, stages = resolve_ticket_stages(db_session, unstarted)
    derived = derive_workflow(unstarted, _instance(db_session, unstarted), stages)

    assert unstarted.state == TicketState.WONT_DO
    assert derived.ticket_state == TicketState.WONT_DO


def test_a_superseded_tickets_reason_is_not_a_violation(db_session: Session, stuck: Ticket):
    _superseded(db_session, stuck)

    assert run_invariant(db_session, WONT_DO_TICKETS_CARRY_NO_BLOCK).found == 0


# ---- a closed ticket's stage cards close with it -----------------------------


def _card(
    session: Session, ticket: Ticket, kind: ApprovalKind, *, stage_key: str | None = None
) -> Approval:
    approval = Approval(
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        kind=kind,
        title="decide",
        stage_key=ticket.workflow_stage_key if stage_key is None else stage_key,
    )
    session.add(approval)
    session.commit()
    return approval


@pytest.mark.parametrize("writer", WRITERS.values(), ids=WRITERS.keys())
def test_every_writer_that_closes_a_ticket_closes_its_pending_stage_cards(
    db_session: Session, stuck: Ticket, writer: Callable[[Session, Ticket], None]
):
    """lg-carry-product-887 was closed over its verify decision, which stayed in the inbox."""
    cards = [_card(db_session, stuck, kind) for kind in STAGE_RERUNNING_APPROVAL_KINDS]

    writer(db_session, stuck)

    for card in cards:
        db_session.refresh(card)
        assert card.status == ApprovalStatus.IGNORED, card.kind
        assert card.resolved_by == CARD_CLOSED_WITH_TICKET
        assert stuck.external_id in json.loads(card.response_json)["ignored_reason"]


def test_a_card_answered_in_the_same_commit_stays_answered(db_session: Session, stuck: Ticket):
    """Answering "close it as done" closes the ticket in the unit of work that records it."""
    card = _card(db_session, stuck, ApprovalKind.BLOCK_DECISION)
    card.status = ApprovalStatus.APPROVED
    db_session.add(card)

    _operator_closes(db_session, stuck)

    db_session.refresh(card)
    assert card.status == ApprovalStatus.APPROVED


def test_a_card_no_answer_reruns_is_left_for_the_operator(db_session: Session, stuck: Ticket):
    """A stale gate can still be answered on a closed ticket, and operators clear them so."""
    card = _card(db_session, stuck, ApprovalKind.WORKFLOW_GATE)

    _operator_closes(db_session, stuck)

    db_session.refresh(card)
    assert card.status == ApprovalStatus.PENDING


def test_the_card_invariant_repairs_a_card_raised_after_the_close(
    db_session: Session, stuck: Ticket
):
    """A run that outlived its ticket raises its decision on a ticket already done."""
    _operator_closes(db_session, stuck)
    card = _card(db_session, stuck, ApprovalKind.BLOCK_DECISION)
    db_session.expire_all()

    first = run_invariant(db_session, CLOSED_TICKETS_HOLD_NO_PENDING_CARDS)
    second = run_invariant(db_session, CLOSED_TICKETS_HOLD_NO_PENDING_CARDS)

    assert (first.found, first.repaired) == (1, 1)
    assert second.found == 0
    db_session.refresh(card)
    assert card.status == ApprovalStatus.IGNORED


# ---- a closed ticket's stage-bound handovers close with it -------------------


@pytest.mark.parametrize("writer", WRITERS.values(), ids=WRITERS.keys())
def test_every_writer_that_closes_a_ticket_closes_its_stage_bound_handovers(
    db_session: Session, stuck: Ticket, writer: Callable[[Session, Ticket], None]
):
    """lg-durable-remote-3003 was done with "commit review.yaml before 'spec'" still pending."""
    card = _card(db_session, stuck, ApprovalKind.HUMAN_ACTION, stage_key="spec")

    writer(db_session, stuck)

    db_session.refresh(card)
    assert card.status == ApprovalStatus.IGNORED
    assert card.resolved_by == CARD_CLOSED_WITH_TICKET
    reason = json.loads(card.response_json)["ignored_reason"]
    assert stuck.external_id in reason
    assert "'spec'" in reason


def test_a_handover_with_no_stage_outlives_the_close(db_session: Session, stuck: Ticket):
    """A root's failed-publish card matters most once the root is done."""
    card = _card(db_session, stuck, ApprovalKind.HUMAN_ACTION, stage_key="")

    _operator_closes(db_session, stuck)

    db_session.refresh(card)
    assert card.status == ApprovalStatus.PENDING
    assert run_invariant(db_session, CLOSED_TICKETS_HOLD_NO_PENDING_HANDOVERS).found == 0


def test_the_handover_invariant_repairs_one_raised_after_the_close(
    db_session: Session, stuck: Ticket
):
    """A run that outlived its ticket hands work over on a ticket already done."""
    _operator_closes(db_session, stuck)
    card = _card(db_session, stuck, ApprovalKind.HUMAN_ACTION, stage_key="spec")
    db_session.expire_all()

    first = run_invariant(db_session, CLOSED_TICKETS_HOLD_NO_PENDING_HANDOVERS)
    second = run_invariant(db_session, CLOSED_TICKETS_HOLD_NO_PENDING_HANDOVERS)

    assert (first.found, first.repaired) == (1, 1)
    assert second.found == 0
    assert run_invariant(db_session, CLOSED_TICKETS_HOLD_NO_PENDING_CARDS).found == 0
    db_session.refresh(card)
    assert card.status == ApprovalStatus.IGNORED
