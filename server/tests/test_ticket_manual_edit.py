"""The operator's direct edits: priority and compatibility posture."""

from __future__ import annotations

import pytest
from loregarden.models.domain import Ticket, UpdateTicketRequest
from loregarden.models.domain.enums import CompatibilityPosture
from loregarden.services.tickets.ticket_manual_edit import _apply_operator_edits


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
