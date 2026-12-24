"""Only a file two working siblings both name is worth a wait (blob-sprite-studio-218)."""

from __future__ import annotations

import json

import pytest
from loregarden.models.domain import (
    AgentRun,
    OrchestratorDecision,
    RunStatus,
    Ticket,
    TicketDependency,
    TicketState,
    WorkItemType,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.dependency_hold import holding_prerequisites, record_hold
from loregarden.services.dependency_release import releasable_tickets
from loregarden.services.invariant_registry import HELD_TICKETS_RESUME
from loregarden.services.overlap_holds import (
    OVERLAP_WAITS_STAND_ON_A_SHARED_FILE,
    drop_waits,
    tickets_with_waits_to_drop,
)
from loregarden.services.path_claims import sibling_overlaps
from loregarden.services.reconciliation import PERIODIC_STEPS
from loregarden.services.sibling_order_edges import ORDER_CREATED_BY
from loregarden.services.sibling_overlap_order import order_after_overlapping_siblings
from loregarden.services.tickets.ticket_dependencies import TicketDependencyService
from loregarden.testing.factories import make_ticket
from sqlmodel import Session, select
from tests.history_helpers import decision_kinds
from tests.plan_claim_helpers import attach_plan

TESTS = "asset_generation/web/backend/tests/"
FAKE = f"{TESTS}fake_codex.py"
CONFIG = "asset_generation/web/backend/core/config.py"


@pytest.fixture(name="pair")
def pair_fixture(db_session: Session) -> tuple[Ticket, Ticket]:
    """Two in-progress siblings: the one that claims first, and the newcomer."""
    seeded = db_session.exec(select(Ticket)).first()
    milestone = make_ticket(
        db_session,
        workspace_id=seeded.workspace_id,
        external_id="ms-holds",
        work_item_type=WorkItemType.MILESTONE,
    )
    first, second = (
        make_ticket(
            db_session,
            workspace_id=seeded.workspace_id,
            external_id=f"holds-{name}",
            parent_ticket_id=milestone.id,
            state=TicketState.IN_PROGRESS,
        )
        for name in ("first", "second")
    )
    return first, second


def _set(session: Session, ticket: Ticket, **fields: object) -> None:
    ticket.sqlmodel_update(fields)
    session.add(ticket)
    session.commit()


def _link(session: Session, ticket: Ticket, sibling: Ticket, by: str = ORDER_CREATED_BY) -> None:
    TicketDependencyService(session).add_dependency(ticket.id, sibling.id, created_by=by)


def _waits_on(session: Session, ticket: Ticket) -> set[str]:
    return set(
        session.exec(
            select(TicketDependency.depends_on_ticket_id).where(
                TicketDependency.ticket_id == ticket.id
            )
        ).all()
    )


def _repair(session: Session) -> int:
    return drop_waits(session, tickets_with_waits_to_drop(session))


@pytest.mark.parametrize(
    ("theirs", "ours"),
    [([FAKE], [TESTS]), ([TESTS], [FAKE]), ([TESTS], [TESTS])],
    ids=["ours-is-the-folder", "theirs-is-the-folder", "both-are"],
)
def test_sharing_only_a_folder_warns_and_does_not_wait(db_session, pair, theirs, ours):
    first, second = pair
    attach_plan(db_session, first, theirs)
    attach_plan(db_session, second, ours)

    assert _waits_on(db_session, second) == set()
    assert [o.sibling.id for o in sibling_overlaps(db_session, second).overlaps] == [first.id]


def test_a_file_both_name_is_waited_for_and_only_it_is_named(db_session, pair):
    first, second = pair
    attach_plan(db_session, first, [CONFIG, FAKE])
    attach_plan(db_session, second, [CONFIG, TESTS])
    assert _waits_on(db_session, second) == {first.id}

    TicketDependencyService(db_session).remove_dependency(second.id, first.id)
    [ordered] = order_after_overlapping_siblings(db_session, second, stage_key="plan").ordered
    assert [claim.path for claim in ordered.shared] == [CONFIG]


@pytest.mark.parametrize("state", [TicketState.BLOCKED, TicketState.PARKED])
def test_a_stopped_sibling_is_not_waited_for_until_it_resumes(db_session, pair, state):
    first, second = pair
    attach_plan(db_session, first, [CONFIG])
    _set(db_session, first, state=state)
    attach_plan(db_session, second, [CONFIG])
    assert _waits_on(db_session, second) == set()

    _set(db_session, first, state=TicketState.IN_PROGRESS)
    order_after_overlapping_siblings(db_session, second, stage_key="implement")
    assert _waits_on(db_session, second) == {first.id}


def test_the_218_waits_are_dropped_and_the_ticket_resumes(db_session, pair):
    """218 as it stood: one wait over a tests folder, one on a sibling that blocked."""
    folder_only, second = pair
    blocked = make_ticket(
        db_session,
        workspace_id=second.workspace_id,
        external_id="holds-blocked",
        parent_ticket_id=second.parent_ticket_id,
        state=TicketState.IN_PROGRESS,
    )
    attach_plan(db_session, folder_only, [FAKE])
    attach_plan(db_session, blocked, [CONFIG])
    attach_plan(db_session, second, [CONFIG, TESTS])
    _link(db_session, second, folder_only)
    assert _waits_on(db_session, second) == {folder_only.id, blocked.id}
    record_hold(db_session, second, holding_prerequisites(db_session, second), stage_key="plan")
    _set(db_session, blocked, state=TicketState.BLOCKED)

    [violation] = tickets_with_waits_to_drop(db_session)
    assert "holds-blocked (blocked)" in violation.detail
    assert drop_waits(db_session, [violation]) == 1

    assert _waits_on(db_session, second) == set()
    assert OrchestratorDecision.DROPPED_OVERLAP_WAITS.value in decision_kinds(db_session, second.id)
    assert second in releasable_tickets(db_session)
    order_after_overlapping_siblings(db_session, second, stage_key="plan")
    assert _waits_on(db_session, second) == set(), "the dispatch check must not put them back"
    assert tickets_with_waits_to_drop(db_session) == []


def test_a_wait_over_a_shared_file_is_kept_when_another_is_dropped(db_session, pair):
    shares, second = pair
    other = make_ticket(
        db_session,
        workspace_id=second.workspace_id,
        external_id="holds-other",
        parent_ticket_id=second.parent_ticket_id,
        state=TicketState.IN_PROGRESS,
    )
    attach_plan(db_session, shares, [CONFIG])
    attach_plan(db_session, other, [FAKE])
    attach_plan(db_session, second, [CONFIG, TESTS])
    _link(db_session, second, other)

    assert _repair(db_session) == 1
    assert _waits_on(db_session, second) == {shares.id}


def test_a_wait_a_person_linked_is_kept(db_session, pair):
    first, second = pair
    attach_plan(db_session, first, [FAKE])
    _set(db_session, first, state=TicketState.BLOCKED)
    _link(db_session, second, first, by="approval:a-person-chose-wait")

    assert _repair(db_session) == 0
    assert _waits_on(db_session, second) == {first.id}


@pytest.mark.parametrize(
    "finished",
    [{"state": TicketState.DONE}, {"landed_sha": "a" * 40}],
    ids=["done-not-landed", "landed"],
)
def test_a_wait_on_finished_work_is_left_to_the_hold(db_session, pair, finished):
    """Dropping it would start this ticket on a base without the sibling's work."""
    first, second = pair
    attach_plan(db_session, first, [CONFIG])
    attach_plan(db_session, second, [TESTS])
    _link(db_session, second, first)
    _set(db_session, first, **finished)

    assert _repair(db_session) == 0
    assert _waits_on(db_session, second) == {first.id}


@pytest.mark.parametrize("unread", ["first", "second"])
def test_a_wait_is_kept_while_either_sides_files_were_not_all_read(db_session, pair, unread):
    first, second = pair
    attach_plan(db_session, first, [FAKE])
    attach_plan(db_session, second, [TESTS])
    _link(db_session, second, first)
    owner = first if unread == "first" else second
    db_session.add(
        AgentRun(
            run_code="unreadable",
            ticket_id=owner.id,
            workspace_id=owner.workspace_id,
            agent_id="backend_implementer",
            stage_key="implement",
            status=RunStatus.SUCCEEDED,
            changed_paths_json=json.dumps({"not": "a list"}),
            changed_paths_recorded_at=utcnow(),
        )
    )
    db_session.commit()

    assert _repair(db_session) == 0
    assert _waits_on(db_session, second) == {first.id}


def test_a_closed_ticket_keeps_its_waits_as_history(db_session, pair):
    first, second = pair
    _link(db_session, second, first)
    _set(db_session, first, state=TicketState.BLOCKED)
    _set(db_session, second, state=TicketState.DONE)

    assert _repair(db_session) == 0


def test_the_waits_are_dropped_before_held_tickets_are_resumed():
    """After it, a freed ticket would sit until the next pass."""
    names = [step.name for step in PERIODIC_STEPS]
    assert names.index(OVERLAP_WAITS_STAND_ON_A_SHARED_FILE.name) < names.index(
        HELD_TICKETS_RESUME.name
    )
