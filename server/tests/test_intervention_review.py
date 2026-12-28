"""The weekly intervention review files or updates a ticket for the week's largest recurring cause.

lg-tickets-reach-2988:
- AC1: a weekly run reads the past 7 days of the intervention metric and files
  or updates a ticket for the largest recurring cause, with the counts.
- AC2: it never files a duplicate of an open ticket covering that cause, checked
  against lg-tickets-reach-2986's guard links.
- AC3: a week with nothing recurring above the threshold files nothing, and its
  run record says so.

Interventions here are real approvals a person resolved, so the counts come from
the metric's own classification (`interventions_in_window`).
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from unittest import mock
from uuid import uuid4

import pytest
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    BlockKind,
    DomainEvent,
    EventType,
    InterventionCause,
    InterventionReviewRun,
    InterventionSource,
    ReviewOutcome,
    Ticket,
    TicketState,
    Workspace,
    utcnow,
)
from loregarden.services import intervention_review
from loregarden.services.acceptance_criteria import load_criteria
from loregarden.services.intervention_guard import (
    MILESTONE_LEGACY_ID,
    guard_resolved_approval,
)
from loregarden.services.intervention_metric import Intervention, InterventionAttribution
from loregarden.services.intervention_review import (
    MIN_INTERVENTIONS,
    review_due,
    review_workspace,
    tally_causes,
)
from loregarden.services.merge_queue_cards import QUEUE_CARD_PREFIX
from loregarden.services.reconciliation import PERIODIC_STEPS, reconcile_once
from loregarden.services.tickets.ticket_ids import resolve as resolve_ticket_id
from sqlmodel import Session, select
from tests.factories import make_workspace_ticket


@pytest.fixture(name="workspace")
def workspace_fixture(db_session: Session) -> Workspace:
    return db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()


def _tickets(session: Session, n: int) -> list[Ticket]:
    return [make_workspace_ticket(session, f"lg-reviewed-{uuid4().hex[:8]}") for _ in range(n)]


def _resolved(
    session: Session,
    ticket: Ticket,
    kind: ApprovalKind,
    *,
    title: str = "card",
    age: timedelta = timedelta(hours=1),
) -> Approval:
    """A card a person resolved, raised ``age`` ago."""
    at = utcnow() - age
    approval = Approval(
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        kind=kind,
        title=title,
        stage_key="implement",
        status=ApprovalStatus.APPROVED,
        created_at=at,
        resolved_at=at,
        resolved_by="",
    )
    session.add(approval)
    session.commit()
    session.refresh(approval)
    return approval


def _spread(session: Session, tickets: list[Ticket], kind: ApprovalKind, count: int, **kw) -> None:
    for i in range(count):
        _resolved(session, tickets[i % len(tickets)], kind, **kw)


def _runs(session: Session, workspace: Workspace) -> list[InterventionReviewRun]:
    return list(
        session.exec(
            select(InterventionReviewRun).where(InterventionReviewRun.workspace_id == workspace.id)
        ).all()
    )


def _filed(session: Session) -> list[str]:
    """Tickets a review filed, read from the run records that name them."""
    return list(
        session.exec(
            select(InterventionReviewRun.ticket_id).where(
                InterventionReviewRun.outcome == ReviewOutcome.FILED
            )
        ).all()
    )


# ---- AC1: the largest recurring cause is filed, with its counts ---------------------------


def test_the_largest_recurring_cause_is_filed_with_its_counts(
    db_session: Session, workspace: Workspace
):
    tickets = _tickets(db_session, 3)
    _spread(db_session, tickets, ApprovalKind.BLOCK_DECISION, 6)
    _spread(db_session, tickets[:2], ApprovalKind.WORKFLOW_GATE, 5)

    run = review_workspace(db_session, workspace)

    assert run.outcome is ReviewOutcome.FILED
    assert (run.cause, run.cause_count, run.cause_tickets) == (InterventionCause.DECISION, 6, 3)
    assert run.interventions >= 11
    filed = db_session.get(Ticket, run.ticket_id)
    assert filed is not None
    assert "6 decision interventions on 3 tickets" in filed.description
    assert load_criteria(filed.acceptance_criteria_json), "a filed ticket says when it is done"
    milestone = resolve_ticket_id(db_session, MILESTONE_LEGACY_ID, workspace_id=workspace.id)
    assert milestone is not None and filed.parent_ticket_id == milestone.id
    for ticket in tickets:
        assert ticket.external_id in filed.description


def test_a_later_week_updates_the_ticket_it_filed_in_place(
    db_session: Session, workspace: Workspace
):
    tickets = _tickets(db_session, 2)
    _spread(db_session, tickets, ApprovalKind.BLOCK_DECISION, 5)
    first = review_workspace(db_session, workspace)
    _spread(db_session, tickets, ApprovalKind.BLOCK_DECISION, 3)

    second = review_workspace(db_session, workspace)

    assert second.outcome is ReviewOutcome.UPDATED
    assert second.ticket_id == first.ticket_id
    assert len(_filed(db_session)) == 1
    ticket = db_session.get(Ticket, second.ticket_id)
    assert ticket is not None
    assert ticket.description.count("## Weekly intervention review") == 1
    assert "8 decision interventions on 2 tickets" in ticket.description
    assert "5 decision interventions" not in ticket.description


def _block_episode(
    session: Session,
    ticket: Ticket,
    *,
    ago: timedelta = timedelta(days=3),
    lasted: timedelta = timedelta(hours=1),
) -> None:
    """A block that outlived REPAIR_GRACE: an intervention row nothing can attribute.

    Far enough from the approvals above that `CARD_PAIRING` does not treat it as
    their card, so it reaches the window as its own row.
    """
    start = utcnow() - ago
    for payload, at in (
        ({"state": "blocked", "actor": "workflow", "block_kind": BlockKind.HARNESS.value}, start),
        ({"state": "in_progress", "actor": "workflow"}, start + lasted),
    ):
        session.add(
            DomainEvent(
                type=EventType.TICKET_STATE_CHANGED,
                workspace_id=ticket.workspace_id,
                ticket_id=ticket.id,
                payload_json=json.dumps(payload),
                created_at=at,
            )
        )
    session.commit()


def test_the_weekly_count_and_its_share_are_attributable_rows_only(
    db_session: Session, workspace: Workspace
):
    """AC7: every caller of the count that changed is migrated in the same change.

    `review_workspace` now tallies attributable rows only, but it still records
    `interventions` and computes the share in the guard ticket's own counts
    block from `window.interventions`, which carries the block-sourced rows the
    headline refuses. So the numerator is the person count and the denominator
    is the mixed count: the review persists a human-intervention count built
    from records that cannot distinguish a person from the harness, and the
    percentage it writes into an operator-facing ticket is understated.

    The window here is 10 rows and splits 7 attributable / 3 unattributable, NOT
    6/4: besides the 6 decision cards below, the seeded loregarden workspace
    carries one pending `WORKFLOW_GATE` approval (`services/seed.py`), and a
    pending card is a person intervention by decision —
    `test_intervention_metric.py::test_pending_cards_count_because_a_person_was_asked`.
    Of the 4 block episodes only 3 reach the window; the duplicate on
    `tickets[0]` is ended by its twin inside `REPAIR_GRACE`. So the migrated
    answer is 7 and 86%, against the unmigrated 10 and 60% — the assertions
    below still fail on code that reads the mixed population.
    """
    tickets = _tickets(db_session, 3)
    _spread(db_session, tickets, ApprovalKind.BLOCK_DECISION, 6)
    for ticket in (*tickets, tickets[0]):
        _block_episode(db_session, ticket)

    run = review_workspace(db_session, workspace)

    assert run.outcome is ReviewOutcome.FILED
    assert (run.cause, run.cause_count) == (InterventionCause.DECISION, 6)
    assert run.interventions == 7, "the recorded weekly count is the attributable rows only"
    filed = db_session.get(Ticket, run.ticket_id)
    assert filed is not None
    assert "86% of all 7" in filed.description, (
        "the share is taken over the same population as its numerator"
    )


def test_interventions_older_than_a_week_are_not_counted(db_session: Session, workspace: Workspace):
    tickets = _tickets(db_session, 2)
    _spread(db_session, tickets, ApprovalKind.BLOCK_DECISION, 6, age=timedelta(days=8))

    run = review_workspace(db_session, workspace)

    assert run.outcome is ReviewOutcome.NOTHING_RECURRING
    assert run.cause is not InterventionCause.DECISION


# ---- AC2: no duplicate of an open ticket covering the cause -------------------------------


def _guard_for_landing(session: Session, ticket: Ticket) -> Ticket:
    """A guard ticket 2986 filed when a person resolved a merge-queue card."""
    card = _resolved(session, ticket, ApprovalKind.HUMAN_ACTION, title=f"{QUEUE_CARD_PREFIX}x")
    result = guard_resolved_approval(session, card)
    guard = session.get(Ticket, result.guard_ticket_id)
    assert guard is not None
    return guard


def test_an_open_guard_ticket_for_the_cause_is_updated_not_duplicated(
    db_session: Session, workspace: Workspace
):
    tickets = _tickets(db_session, 2)
    guard = _guard_for_landing(db_session, tickets[0])
    prose = guard.description
    _spread(
        db_session,
        tickets,
        ApprovalKind.HUMAN_ACTION,
        MIN_INTERVENTIONS,
        title=f"{QUEUE_CARD_PREFIX}stopped",
    )

    run = review_workspace(db_session, workspace)

    assert run.outcome is ReviewOutcome.UPDATED
    assert run.cause is InterventionCause.LANDING
    assert run.ticket_id == guard.id
    assert _filed(db_session) == []
    db_session.refresh(guard)
    assert guard.description.startswith(prose.rstrip()), "the guard's own prose is kept"
    assert "## Weekly intervention review" in guard.description


def test_a_closed_guard_does_not_cover_the_cause(db_session: Session, workspace: Workspace):
    tickets = _tickets(db_session, 2)
    guard = _guard_for_landing(db_session, tickets[0])
    guard.state = TicketState.DONE
    db_session.add(guard)
    db_session.commit()
    _spread(
        db_session,
        tickets,
        ApprovalKind.HUMAN_ACTION,
        MIN_INTERVENTIONS,
        title=f"{QUEUE_CARD_PREFIX}stopped",
    )

    run = review_workspace(db_session, workspace)

    assert run.outcome is ReviewOutcome.FILED
    assert run.ticket_id != guard.id


def test_a_closed_review_ticket_is_followed_by_a_new_one(db_session: Session, workspace: Workspace):
    tickets = _tickets(db_session, 2)
    _spread(db_session, tickets, ApprovalKind.BLOCK_DECISION, 5)
    first = review_workspace(db_session, workspace)
    closed = db_session.get(Ticket, first.ticket_id)
    assert closed is not None
    closed.state = TicketState.DONE
    db_session.add(closed)
    db_session.commit()

    second = review_workspace(db_session, workspace)

    assert second.outcome is ReviewOutcome.FILED
    assert second.ticket_id != first.ticket_id


# ---- AC3: a quiet week files nothing and says so ------------------------------------------


def test_a_week_below_the_threshold_files_nothing_and_says_so(
    db_session: Session, workspace: Workspace
):
    tickets = _tickets(db_session, 2)
    _spread(db_session, tickets, ApprovalKind.BLOCK_DECISION, MIN_INTERVENTIONS - 1)

    run = review_workspace(db_session, workspace)

    assert run.outcome is ReviewOutcome.NOTHING_RECURRING
    assert run.ticket_id is None
    assert _filed(db_session) == []
    assert (run.cause, run.cause_count) == (InterventionCause.DECISION, MIN_INTERVENTIONS - 1)
    assert f"no cause reached {MIN_INTERVENTIONS}" in run.detail
    assert "decision" in run.detail


def test_a_cause_on_one_ticket_only_is_not_recurring(db_session: Session, workspace: Workspace):
    (ticket,) = _tickets(db_session, 1)
    _spread(db_session, [ticket], ApprovalKind.BLOCK_DECISION, MIN_INTERVENTIONS + 3)

    run = review_workspace(db_session, workspace)

    assert run.outcome is ReviewOutcome.NOTHING_RECURRING
    assert _filed(db_session) == []


def test_a_week_with_no_interventions_records_a_run(db_session: Session, workspace: Workspace):
    for seeded in db_session.exec(select(Approval)).all():
        db_session.delete(seeded)
    db_session.commit()

    run = review_workspace(db_session, workspace)

    assert run.outcome is ReviewOutcome.NOTHING_RECURRING
    assert run.cause is None
    assert "no interventions" in run.detail
    assert _runs(db_session, workspace) == [run]


def test_unrecorded_blocks_are_never_the_cause():
    def _iv(cause: InterventionCause, ticket: str) -> Intervention:
        return Intervention(
            ticket_id=ticket,
            at=utcnow(),
            cause=cause,
            source=InterventionSource.BLOCK,
            # A constructor migration, not a behaviour change: `Intervention`
            # now carries its attribution, and a block-sourced row's is always
            # UNATTRIBUTABLE. The assertion below is unchanged — `tally_causes`
            # still refuses UNRECORDED_BLOCK as a candidate on its own merits,
            # which is what this test is about.
            attribution=InterventionAttribution.UNATTRIBUTABLE,
            record_id=uuid4().hex,
            detail="",
        )

    tallies = tally_causes(
        [_iv(InterventionCause.UNRECORDED_BLOCK, f"t{i}") for i in range(9)]
        + [_iv(InterventionCause.GATE, f"t{i}") for i in range(5)]
    )

    assert [t.cause for t in tallies] == [InterventionCause.GATE]


# ---- cadence, scheduling and failure -------------------------------------------------------


def test_a_review_is_due_weekly(db_session: Session, workspace: Workspace):
    assert review_due(db_session, workspace)
    run = review_workspace(db_session, workspace)
    assert not review_due(db_session, workspace)

    run.created_at = utcnow() - timedelta(days=7, minutes=1)
    db_session.add(run)
    db_session.commit()

    assert review_due(db_session, workspace)


def test_the_reconcile_pass_runs_it_once_a_week(db_session: Session, workspace: Workspace):
    step = next(s for s in PERIODIC_STEPS if s.name == "review_interventions_weekly")
    assert step.at_startup is False

    assert "review_interventions_weekly" not in reconcile_once(db_session)
    after_first = len(_runs(db_session, workspace))
    reconcile_once(db_session)

    assert after_first == 1
    assert len(_runs(db_session, workspace)) == 1


def test_a_refused_filing_is_recorded_logged_and_retried_within_the_hour(
    db_session: Session, workspace: Workspace, caplog: pytest.LogCaptureFixture
):
    tickets = _tickets(db_session, 2)
    _spread(db_session, tickets, ApprovalKind.BLOCK_DECISION, 5)

    with (
        mock.patch.object(
            intervention_review.TicketService,
            "create_ticket",
            side_effect=ValueError("workspace refuses new tickets"),
        ),
        caplog.at_level(logging.WARNING, logger=intervention_review.__name__),
    ):
        run = review_workspace(db_session, workspace)

    assert run.outcome is ReviewOutcome.FAILED
    assert "workspace refuses new tickets" in run.detail
    assert _filed(db_session) == []
    assert any("workspace refuses new tickets" in r.getMessage() for r in caplog.records)
    assert not review_due(db_session, workspace)
    run.created_at = utcnow() - timedelta(hours=1, minutes=1)
    db_session.add(run)
    db_session.commit()
    assert review_due(db_session, workspace)
