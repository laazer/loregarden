"""Recording a wrong result is EVIDENCE. It moves nothing.

Ticket `lg-carry-product-896` · spec `9ccf9540` R5 (acceptance criterion 5).

AC5 is a prohibition, and a prohibition is the one kind of criterion that
passes by accident: every other test in this ticket would be green on a build
that also reopened the ticket it was filed against. So each assertion here names
the thing that must NOT have moved, and all of them are asserted DIRECTLY on the
row after the filing — never inferred from "no transition module was touched",
which is a claim about the diff and not about the behaviour.

The ticket the fixture files against is DONE and settled, which is the only
state where "did this reopen it" is a question with teeth: a filing against a
backlog ticket cannot reopen anything.

The source-level half — that no workflow, stage-map or routing module is edited
at all — is R5.3 and is checked from the branch diff at verify. The import
census below is this suite's share of it: the record service must not be able to
reach a transition path even by accident.
"""

from __future__ import annotations

import ast

import pytest
from loregarden.models.domain import CriterionSettlement, DomainEvent, EventType, Ticket
from loregarden.models.domain.wrong_result_tables import WrongResult
from sqlmodel import func, select
from tests.source_ast import PACKAGE, parse_source
from tests.test_wrong_result_record import file_wrong_result
from tests.wrong_result_helpers import (  # noqa: F401 - fixtures by name
    initiative_fixture,
    milestone_fixture,
    ticket_fixture,
    workspace_fixture,
)

#: Every path a transition could come out of. A filing that imported one of
#: these could move a ticket without any test here noticing, because the move
#: would happen through a module this suite does not read.
_TRANSITION_MARKERS = (
    "workflow_state",
    "ticket_state_service",
    "stage_transition",
    "orchestration",
    "rework_feedback",
    "subtree_auto_run",
    "ticket_rollup",
)


@pytest.fixture(name="before")
def before_fixture(db_session, ticket: Ticket) -> dict:
    """Everything AC5 says a filing must leave alone, read before the filing."""
    settlements = db_session.exec(
        select(CriterionSettlement).where(CriterionSettlement.ticket_id == ticket.id)
    ).all()
    return {
        "tickets": db_session.exec(select(func.count()).select_from(Ticket)).one(),
        "state": ticket.state,
        "revision": ticket.revision,
        "stage_key": ticket.workflow_stage_key,
        "settlements": sorted(
            (row.criterion, row.disposition, row.settled_by, row.id) for row in settlements
        ),
        "state_changes": db_session.exec(
            select(func.count())
            .select_from(DomainEvent)
            .where(DomainEvent.type == EventType.TICKET_STATE_CHANGED)
        ).one(),
    }


def test_a_filing_leaves_the_ticket_exactly_as_it_found_it(db_session, ticket, before):
    """R5.1. Five things, each asserted directly, each named in the criterion.

    `revision` is the one worth saying out loud: a build that "refreshed" the
    ticket row while attaching the record would leave the state and the stage
    untouched and still bump the revision, which every consumer of the ticket
    reads as an edit a person made.
    """
    file_wrong_result(db_session, ticket)
    db_session.refresh(ticket)

    assert db_session.exec(select(func.count()).select_from(Ticket)).one() == before["tickets"]
    assert ticket.state == before["state"]
    assert ticket.revision == before["revision"]
    assert ticket.workflow_stage_key == before["stage_key"]


def test_a_filing_leaves_every_criterion_settlement_for_that_ticket_unchanged(
    db_session, ticket, before
):
    """R5.1. Count AND contents: a settlement rewritten in place keeps the count.

    This is the assertion the criterion was written for — the record names the
    criterion a ticket claimed to satisfy, so the tempting next step is to mark
    that settlement no-longer-met, and that step is forbidden. The wrong result
    is a second, independent record beside the settlement, not an amendment to it.
    """
    file_wrong_result(db_session, ticket)

    settlements = db_session.exec(
        select(CriterionSettlement).where(CriterionSettlement.ticket_id == ticket.id)
    ).all()
    assert (
        sorted((row.criterion, row.disposition, row.settled_by, row.id) for row in settlements)
        == before["settlements"]
    )


def test_a_filing_emits_no_state_change_event_for_the_ticket(db_session, ticket, before):
    """R5.2. An event is how every other consumer learns a ticket moved.

    A filing that emitted one would wake the drive thread, the roll-up and the
    dashboards on a ticket that did not change — and the ticket's own row would
    still pass the test above.
    """
    file_wrong_result(db_session, ticket)

    state_changes = db_session.exec(
        select(func.count())
        .select_from(DomainEvent)
        .where(
            DomainEvent.type == EventType.TICKET_STATE_CHANGED,
            DomainEvent.ticket_id == ticket.id,
        )
    ).one()
    assert state_changes == 0
    everywhere = db_session.exec(
        select(func.count())
        .select_from(DomainEvent)
        .where(DomainEvent.type == EventType.TICKET_STATE_CHANGED)
    ).one()
    assert everywhere == before["state_changes"], (
        "a filing moved some OTHER ticket, which the per-ticket count above cannot see"
    )


def test_a_filing_against_a_done_and_landed_ticket_leaves_it_done(db_session, ticket):
    """R5 example. The three real records of AC4 are all filed against closed work.

    If a filing could reopen one of them it would do so on the live database,
    against tickets other work is already built on top of.
    """
    assert ticket.state.value == "done"

    file_wrong_result(db_session, ticket, criterion="")

    db_session.refresh(ticket)
    assert ticket.state.value == "done"
    assert db_session.exec(select(func.count()).select_from(WrongResult)).one() == 1


def test_the_record_service_imports_no_transition_path():
    """R5.3's share here. The prohibition is enforced by what the table is not wired into.

    Checked on the imports rather than on the behaviour, because a transition
    reached conditionally — on a particular discovery route, say — would pass
    every behavioural test above and fire on the one filing nobody tested.
    """
    offenders: dict[str, set[str]] = {}
    for source in sorted((PACKAGE / "services" / "wrong_result").rglob("*.py")):
        tree = parse_source(source.read_text(encoding="utf-8"))
        modules = {
            getattr(node, "module", "") or ""
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
        }
        hit = {m for m in modules if any(marker in m for marker in _TRANSITION_MARKERS)}
        if hit:
            offenders[source.name] = hit

    assert offenders == {}, f"the record service can reach a transition path: {offenders}"
