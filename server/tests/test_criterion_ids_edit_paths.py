"""An edit that sends criterion ids back keeps a reworded criterion's identity.

The ticket's reads (`TicketDetail`, the MCP brief) carry each criterion's id;
the edit (REST PATCH and MCP `loregarden_update_ticket`, one argument model)
sends them back beside the criteria; and a proof of the earlier wording then
reads as "reworded since proven" instead of disappearing into "no proof".
"""

from __future__ import annotations

import json

import pytest
from loregarden.api.tickets import TicketPatchRequest
from loregarden.mcp.ticket_edit_tools import normalize_update_ticket_args
from loregarden.mcp.tool_args import coerce_optional_bool
from loregarden.mcp.tools import TOOL_DEFINITIONS, execute_tool
from loregarden.models.domain import Ticket, UpdateTicketRequest
from loregarden.services.acceptance_criteria import load_criteria
from loregarden.services.criterion_ids import load_ids
from loregarden.services.criterion_review import gate_criteria_lines, review_criteria
from loregarden.services.operations.ticket_writes import TicketUpdateArgs, collect_update_fields
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.tickets.ticket_detail_view import ticket_detail
from loregarden.services.tickets.ticket_state_payload import ticket_body
from sqlmodel import Session
from tests.test_criterion_gate import CRITERIA, V3_SHAPE, _met, _ticket_on

A, B = CRITERIA
REWORDED = "Width is read on every arm, twice"


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session) -> Ticket:
    return _ticket_on(db_session, V3_SHAPE, through_gate=False)


def _ids(session: Session, ticket: Ticket) -> list[str]:
    session.refresh(ticket)
    return load_ids(ticket.criterion_ids_json)


def _edit(session: Session, ticket: Ticket, **args) -> None:
    """The path both transports take: the operation's args, then the one writer."""
    fields = collect_update_fields(ticket, TicketUpdateArgs(ticket_id=ticket.id, **args))
    OrchestrationService(session).update_ticket_manual(ticket, UpdateTicketRequest(**fields))
    session.commit()


def test_both_transports_accept_the_ids():
    schema = next(t for t in TOOL_DEFINITIONS if t["name"] == "loregarden_update_ticket")
    assert "acceptance_criterion_ids" in schema["inputSchema"]["properties"]
    assert "acceptance_criterion_ids" in TicketPatchRequest.model_fields
    payload = normalize_update_ticket_args(
        {"ticket_id": "lg-x-1", "acceptance_criteria": [A], "acceptance_criterion_ids": ["abc"]},
        coerce_string=lambda v, *, field: str(v),
        coerce_string_list=lambda v, *, field: [str(x) for x in v],
        coerce_int=lambda v, *, field: int(v),
        coerce_bool=coerce_optional_bool,
    )
    assert payload["acceptance_criterion_ids"] == ["abc"]


def test_the_reads_carry_each_criterion_s_id_in_order(db_session, ticket):
    ids = _ids(db_session, ticket)

    assert ticket_detail(db_session, ticket).acceptance_criterion_ids == ids
    assert ticket_body(ticket)["acceptance_criterion_ids"] == ids


def test_a_reworded_criterion_sent_with_its_id_keeps_it_and_its_proof_reads_as_stale(
    db_session, ticket
):
    a_id, b_id = _ids(db_session, ticket)
    _met(db_session, ticket, A, "server/tests/test_arms.py::test_reads_width")

    _edit(
        db_session, ticket, acceptance_criteria=[REWORDED, B], acceptance_criterion_ids=[a_id, b_id]
    )

    assert _ids(db_session, ticket) == [a_id, b_id]
    first = review_criteria(db_session, ticket)[0]
    assert (first.id, first.text, first.disposition, first.proven_wording) == (
        a_id,
        REWORDED,
        None,
        A,
    )
    assert f"- Reworded since proven: {REWORDED}" in gate_criteria_lines(db_session, ticket)


def test_a_reworded_criterion_sent_without_ids_is_a_new_one_with_no_proof(db_session, ticket):
    a_id, _ = _ids(db_session, ticket)
    _met(db_session, ticket, A, "server/tests/test_arms.py::test_reads_width")

    _edit(db_session, ticket, acceptance_criteria=[REWORDED, B])

    assert _ids(db_session, ticket)[0] != a_id
    assert review_criteria(db_session, ticket)[0].proven_wording == ""


def test_a_blank_row_drops_its_id_with_it(db_session, ticket):
    """The editor sends its rows as written; the server drops blanks, ids beside them."""
    a_id, b_id = _ids(db_session, ticket)

    _edit(
        db_session,
        ticket,
        acceptance_criteria=["  ", B, REWORDED],
        acceptance_criterion_ids=["", b_id, a_id],
    )

    assert load_criteria(ticket.acceptance_criteria_json) == [B, REWORDED]
    assert _ids(db_session, ticket) == [b_id, a_id]


def _mcp_edit(session: Session, ticket: Ticket, **args) -> None:
    """The real MCP path, argument normalisation included."""
    execute_tool(session, "loregarden_update_ticket", {"ticket_id": ticket.id, **args})


@pytest.mark.parametrize("encode", [list, json.dumps], ids=["list", "json-string"])
@pytest.mark.parametrize("new_id", ["", None], ids=["blank", "null"])
def test_mcp_keeps_a_reworded_criterion_s_id_and_gives_a_blank_one_a_fresh_id(
    db_session, ticket, encode, new_id
):
    a_id, b_id = _ids(db_session, ticket)

    _mcp_edit(
        db_session,
        ticket,
        acceptance_criteria=encode([REWORDED, "A third criterion", B]),
        acceptance_criterion_ids=encode([a_id, new_id, b_id]),
    )

    first, fresh, last = _ids(db_session, ticket)
    assert (first, last) == (a_id, b_id)
    assert fresh and fresh not in (a_id, b_id)
    assert load_criteria(ticket.acceptance_criteria_json) == [REWORDED, "A third criterion", B]


@pytest.mark.parametrize("encode", [list, json.dumps], ids=["list", "json-string"])
@pytest.mark.parametrize("blank_row_id", ["", "keeps-its-own"], ids=["no-id", "with-id"])
def test_mcp_drops_a_blank_criterion_together_with_its_id(db_session, ticket, encode, blank_row_id):
    a_id, b_id = _ids(db_session, ticket)

    _mcp_edit(
        db_session,
        ticket,
        acceptance_criteria=encode(["  ", B, REWORDED]),
        acceptance_criterion_ids=encode([blank_row_id, b_id, a_id]),
    )

    assert load_criteria(ticket.acceptance_criteria_json) == [B, REWORDED]
    assert _ids(db_session, ticket) == [b_id, a_id]


def test_mcp_still_drops_blanks_from_the_other_lists(db_session, ticket):
    _mcp_edit(
        db_session, ticket, acceptance_criteria=[A, "", B], out_of_scope=["", "Dark mode — later"]
    )

    db_session.refresh(ticket)
    assert load_criteria(ticket.acceptance_criteria_json) == [A, B]
    assert json.loads(ticket.out_of_scope_json) == ["Dark mode — later"]


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (
            {"acceptance_criteria": [REWORDED, B], "acceptance_criterion_ids": ["x"]},
            "1 entries for 2",
        ),
        ({"acceptance_criterion_ids": ["x"]}, "without acceptance_criteria"),
        (
            {
                "acceptance_criteria": [REWORDED],
                "acceptance_criterion_ids": ["x"],
                "mode": "append",
            },
            "only with mode 'replace'",
        ),
    ],
    ids=["count-mismatch", "no-criteria", "append"],
)
def test_ids_that_cannot_pair_with_the_criteria_are_refused_and_nothing_is_written(
    db_session, ticket, args, message
):
    before = (ticket.acceptance_criteria_json, _ids(db_session, ticket))

    with pytest.raises(ValueError, match=message):
        _edit(db_session, ticket, **args)

    db_session.rollback()
    db_session.refresh(ticket)
    assert (ticket.acceptance_criteria_json, load_ids(ticket.criterion_ids_json)) == before


def test_the_writer_refuses_ids_that_do_not_match_the_criteria_it_was_handed(db_session, ticket):
    """A caller building `UpdateTicketRequest` itself gets the same refusal."""
    with pytest.raises(ValueError, match="1 entries for 2"):
        OrchestrationService(db_session).update_ticket_manual(
            ticket, UpdateTicketRequest(acceptance_criteria=[A, B], acceptance_criterion_ids=["x"])
        )
