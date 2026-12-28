"""The operator's direct edits: content, priority and compatibility posture."""

from __future__ import annotations

import pytest
from loregarden.models.domain import Ticket, TicketState, UpdateTicketRequest
from loregarden.models.domain.enums import CompatibilityPosture
from loregarden.services.acceptance_criteria import serialize_checked, serialize_criteria
from loregarden.services.criterion_ids import take_carried_ids
from loregarden.services.tickets.ticket_growth_guard import MAX_DESCRIPTION_CHARS
from loregarden.services.tickets.ticket_manual_edit import (
    CRITERIA_FROZEN_MESSAGE,
    _apply_operator_edits,
)
from loregarden.services.tickets.ticket_tags import serialize_tags

CRITERIA = ["the page loads", "the button saves"]


def _ticket(**fields) -> Ticket:
    return Ticket(
        external_id="lg-1", workspace_id="ws", title="t", priority=3, revision=4, **fields
    )


def test_a_new_priority_is_applied_and_counts_as_an_edit() -> None:
    ticket = _ticket()

    _apply_operator_edits(ticket, UpdateTicketRequest(priority=1))

    assert (ticket.priority, ticket.revision, ticket.last_updated_by) == (1, 5, "human")


def test_the_same_priority_sent_back_is_not_an_edit() -> None:
    ticket = _ticket()

    _apply_operator_edits(ticket, UpdateTicketRequest(priority=3))

    assert (ticket.priority, ticket.revision) == (3, 4)


@pytest.mark.parametrize("priority", [0, 4])
def test_a_priority_outside_one_to_three_is_refused_and_changes_nothing(priority: int) -> None:
    ticket = _ticket()

    with pytest.raises(ValueError):
        _apply_operator_edits(ticket, UpdateTicketRequest(priority=priority))

    assert (ticket.priority, ticket.revision) == (3, 4)


def test_a_posture_is_set_and_an_omitted_one_is_left_alone() -> None:
    ticket = _ticket()

    _apply_operator_edits(
        ticket, UpdateTicketRequest(compatibility_posture=CompatibilityPosture.PUBLIC.value)
    )
    assert ticket.compatibility_posture == CompatibilityPosture.PUBLIC.value

    _apply_operator_edits(ticket, UpdateTicketRequest(title="renamed"))
    assert ticket.compatibility_posture == CompatibilityPosture.PUBLIC.value


def _written(**fields) -> Ticket:
    """A ticket with every content field already set, so an omitted one can be seen kept."""
    return _ticket(
        description="the old description",
        acceptance_criteria_json=serialize_criteria(CRITERIA),
        out_of_scope_json=serialize_criteria(["the mobile layout"]),
        no_diff_reason="config only",
        tags_json=serialize_tags(["ui"]),
        **fields,
    )


_FIELDS = (
    "title",
    "description",
    "acceptance_criteria_json",
    "out_of_scope_json",
    "no_diff_reason",
    "tags_json",
)


def _content(ticket: Ticket) -> tuple[str, ...]:
    return (
        ticket.title,
        ticket.description,
        ticket.acceptance_criteria_json,
        ticket.out_of_scope_json,
        ticket.no_diff_reason,
        ticket.tags_json,
    )


@pytest.mark.parametrize(
    ("edit", "field", "stored"),
    [
        ({"description": "the new description"}, "description", "the new description"),
        (
            {"acceptance_criteria": ["the page loads fast"]},
            "acceptance_criteria_json",
            serialize_criteria(["the page loads fast"]),
        ),
        ({"out_of_scope": ["the tablet layout"]}, "out_of_scope_json", '["the tablet layout"]'),
        ({"no_diff_reason": "  docs only  "}, "no_diff_reason", "docs only"),
        ({"tags": ["backend"]}, "tags_json", serialize_tags(["backend"])),
    ],
)
def test_each_content_field_is_written_alone_and_counts_as_an_edit(
    edit: dict, field: str, stored: str
) -> None:
    ticket = _written()
    before = dict(zip(_FIELDS, _content(ticket), strict=True))

    _apply_operator_edits(ticket, UpdateTicketRequest(**edit))

    after = dict(zip(_FIELDS, _content(ticket), strict=True))
    assert after[field] == stored
    assert {name: value for name, value in after.items() if name != field} == {
        name: value for name, value in before.items() if name != field
    }
    assert (ticket.revision, ticket.last_updated_by) == (5, "human")


@pytest.mark.parametrize("title", ["", "   "])
def test_a_blank_title_is_refused_and_changes_nothing(title: str) -> None:
    ticket = _written()
    before = _content(ticket)

    with pytest.raises(ValueError, match="Title cannot be empty"):
        _apply_operator_edits(ticket, UpdateTicketRequest(title=title, description="other"))

    assert (_content(ticket), ticket.revision) == (before, 4)


def test_a_description_crossing_the_cap_is_refused_before_anything_is_assigned() -> None:
    ticket = _written()
    before = _content(ticket)

    with pytest.raises(ValueError):
        _apply_operator_edits(
            ticket,
            UpdateTicketRequest(title="renamed", description="x" * (MAX_DESCRIPTION_CHARS + 1)),
        )

    assert (_content(ticket), ticket.revision) == (before, 4)


def test_ids_sent_with_the_criteria_are_carried_to_the_next_flush() -> None:
    ticket = _written()

    _apply_operator_edits(
        ticket,
        UpdateTicketRequest(acceptance_criteria=CRITERIA, acceptance_criterion_ids=["c1", None]),
    )

    assert take_carried_ids(ticket) == ["c1", None]


@pytest.mark.parametrize(
    "edit",
    [
        {"acceptance_criteria": ["the page loads"]},
        {"checked_acceptance_criteria": ["the page loads"]},
    ],
)
def test_a_done_tickets_criteria_and_checks_are_frozen(edit: dict) -> None:
    ticket = _written(
        state=TicketState.DONE,
        checked_criteria_json=serialize_checked(CRITERIA, CRITERIA),
    )
    before = (_content(ticket), ticket.checked_criteria_json)

    with pytest.raises(ValueError, match="frozen on a done ticket") as refused:
        _apply_operator_edits(ticket, UpdateTicketRequest(title="renamed", **edit))

    assert str(refused.value) == CRITERIA_FROZEN_MESSAGE
    assert ((_content(ticket), ticket.checked_criteria_json), ticket.revision) == (before, 4)


def test_a_done_ticket_takes_its_criteria_sent_back_unchanged_and_a_reopen_may_change_them() -> (
    None
):
    ticket = _written(state=TicketState.DONE)

    _apply_operator_edits(ticket, UpdateTicketRequest(acceptance_criteria=CRITERIA))
    assert ticket.revision == 4

    _apply_operator_edits(
        ticket,
        UpdateTicketRequest(acceptance_criteria=["the page loads"], state=TicketState.IN_PROGRESS),
    )
    assert ticket.acceptance_criteria_json == serialize_criteria(["the page loads"])
