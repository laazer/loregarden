"""GET /api/tickets/{id}/sibling_claims: the ticket page's shared-files card."""

from __future__ import annotations

import json
from unittest import mock

import pytest
from loregarden.agents.plan_context import ARTIFACT_KIND as PLAN_KIND
from loregarden.models.domain import AgentRun, Ticket, TicketState, WorkItemType
from loregarden.models.domain.enums import utcnow
from loregarden.services.tickets.ticket_dependencies import TicketDependencyService
from loregarden.testing.factories import make_artifact, make_ticket
from sqlmodel import Session, select

LAND = "server/loregarden/services/land_ticket.py"


@pytest.fixture(name="tree")
def tree_fixture(client, isolated_db):
    """The seeded ticket planning LAND and a.py, and three open siblings under one milestone."""
    with Session(isolated_db) as session:
        ticket = session.exec(select(Ticket)).first()
        milestone = make_ticket(
            session,
            workspace_id=ticket.workspace_id,
            external_id="ms-claims-view",
            work_item_type=WorkItemType.MILESTONE,
        )
        ticket.parent_ticket_id = milestone.id
        session.add(ticket)
        session.commit()
        siblings = {
            name: make_ticket(
                session,
                workspace_id=ticket.workspace_id,
                external_id=f"sib-{name}",
                title=f"Sibling {name}",
                parent_ticket_id=milestone.id,
                state=TicketState.IN_PROGRESS,
            )
            for name in ("a", "b", "c")
        }
        ids = {name: t.id for name, t in siblings.items()} | {"ticket": ticket.id}
        external = ticket.external_id
    return client, isolated_db, ids, external


def _plan(session: Session, ticket_id: str, files: object) -> None:
    make_artifact(
        session,
        ticket_id=ticket_id,
        kind=PLAN_KIND,
        title="Plan",
        content={"approach": "x", "modules_touched": files},
    )


def _changed(session: Session, ticket_id: str, *paths: str) -> None:
    ticket = session.get(Ticket, ticket_id)
    session.add(
        AgentRun(
            run_code=f"changed-{ticket.external_id}",
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            agent_id="backend_implementer",
            stage_key="implement",
            changed_paths_json=json.dumps(list(paths)),
            changed_paths_recorded_at=utcnow(),
        )
    )
    session.commit()


def _plan_naming_no_file(session: Session, ticket_id: str) -> None:
    """A plan with no `modules_touched` key: 99 of the 123 operative plans that
    name no readable file (read-only, 2026-12-07)."""
    make_artifact(
        session, ticket_id=ticket_id, kind=PLAN_KIND, title="Plan", content={"approach": "x"}
    )


def test_a_ticket_claiming_nothing_says_so(tree):
    client, _db, ids, _ = tree

    reply = client.get(f"/api/tickets/{ids['ticket']}/sibling_claims")

    assert reply.status_code == 200
    body = reply.json()
    assert body["claimed_paths"] == 0
    assert body["siblings"] == []
    assert body["outcome"] == "empty"
    assert body["drops"] == {}


def test_each_sibling_lists_the_shared_files_strongest_claim_first(tree):
    client, db, ids, external = tree
    with Session(db) as session:
        _plan(session, ids["ticket"], [LAND, "a.py", "server/only_mine.py"])
        _plan(session, ids["a"], ["a.py", LAND, "server/unrelated.py"])
        _changed(session, ids["a"], LAND)

    # The shareable id resolves too, as on the ticket route.
    reply = client.get(f"/api/tickets/{external}/sibling_claims").json()

    assert reply["claimed_paths"] == 3
    assert reply["siblings"] == [
        {
            "ticket_id": ids["a"],
            "external_id": "sib-a",
            "title": "Sibling a",
            "state": "in_progress",
            "ordered": False,
            "paths": [
                {"path": LAND, "source": "observed"},
                {"path": "a.py", "source": "planned"},
            ],
        }
    ]


def test_siblings_not_yet_ordered_lead(tree):
    client, db, ids, _ = tree
    with Session(db) as session:
        _plan(session, ids["ticket"], [LAND])
        for name in ("a", "b", "c"):
            _plan(session, ids[name], [LAND])
        TicketDependencyService(session).add_dependency(ids["ticket"], ids["a"])

    reply = client.get(f"/api/tickets/{ids['ticket']}/sibling_claims").json()

    assert [(s["external_id"], s["ordered"]) for s in reply["siblings"]] == [
        ("sib-b", False),
        ("sib-c", False),
        ("sib-a", True),
    ]


def test_an_unknown_ticket_is_not_found(client):
    assert client.get("/api/tickets/no-such-ticket-9/sibling_claims").status_code == 404


# ===========================================================================
# R10 — the outcome and the drops are fields on a 200, never a 500
# ===========================================================================


def test_a_plan_that_named_no_readable_file_answers_200_with_the_typed_cause(tree):
    """R10.2. The wrong answer is a 500: the request succeeded and the answer is
    typed as unknown, and an operator who has learned to dismiss the error
    styling would dismiss this. 123 of 339 operative plans are in this state.
    """
    client, db, ids, _ = tree
    with Session(db) as session:
        _plan_naming_no_file(session, ids["ticket"])
        _plan(session, ids["a"], [LAND])

    reply = client.get(f"/api/tickets/{ids['ticket']}/sibling_claims")

    assert reply.status_code == 200
    body = reply.json()
    assert body["outcome"] == "unavailable"
    assert body["drops"] == {"plan_names_no_files": 1}
    assert body["siblings"] == []


def test_an_overlap_is_found_and_a_dropped_sibling_is_still_disclosed(tree):
    """R10.1/R10.3. FOUND may carry drops: the answer is partial, not absent,
    and `drops` holds only the reasons that fired."""
    client, db, ids, _ = tree
    with Session(db) as session:
        _plan(session, ids["ticket"], [LAND])
        _plan(session, ids["a"], [LAND])
        _plan(session, ids["b"], 42)

    body = client.get(f"/api/tickets/{ids['ticket']}/sibling_claims").json()

    assert body["outcome"] == "found"
    assert body["drops"] == {"plan_shape_unknown": 1}
    assert [s["external_id"] for s in body["siblings"]] == ["sib-a"]


def test_a_reason_that_did_not_fire_is_absent_and_never_a_zero(tree):
    """R10.3. A `{"run_paths_unreadable": 0}` entry renders as a disclosure of a
    drop that never happened, and `reason in drops` stops meaning anything."""
    client, db, ids, _ = tree
    with Session(db) as session:
        _plan(session, ids["ticket"], [LAND])
        for name in ("a", "b", "c"):
            _plan(session, ids[name], [LAND])

    body = client.get(f"/api/tickets/{ids['ticket']}/sibling_claims").json()

    assert body["outcome"] == "found"
    assert body["drops"] == {}
    assert 0 not in body["drops"].values()


def test_claimed_paths_is_no_longer_the_state_signal(tree):
    """R10/R11.1. `claimed_paths == 0` is what the card branches on today, which
    is how a typed unavailable 200 falls through to the empty copy. The field
    stays — a zero here can now arrive under an UNAVAILABLE outcome."""
    client, db, ids, _ = tree
    with Session(db) as session:
        _plan_naming_no_file(session, ids["ticket"])

    body = client.get(f"/api/tickets/{ids['ticket']}/sibling_claims").json()

    assert body["claimed_paths"] == 0
    assert body["outcome"] == "unavailable"


def test_an_untyped_failure_still_raises_and_still_reaches_the_cards_error_branch(tree):
    """R10 constraint. The error branch means the request failed and nothing is
    known; UNAVAILABLE means a 200 whose answer is typed as unknown. Folding
    them would let an unavailable 200 inherit the styling the operator has
    learned to dismiss. A failure outside the claims seam must not be absorbed
    into a typed 200."""
    client, db, ids, _ = tree
    with Session(db) as session:
        _plan(session, ids["ticket"], [LAND])
        _plan(session, ids["a"], [LAND])

    with (
        mock.patch(
            "loregarden.services.sibling_claims_view.already_ordered",
            side_effect=RuntimeError("the database is locked"),
        ),
        pytest.raises(RuntimeError, match="the database is locked"),
    ):
        client.get(f"/api/tickets/{ids['ticket']}/sibling_claims")


# ===========================================================================
# R7 — the unmeasured field is None, never a guessed 0
# ===========================================================================


def test_no_open_siblings_is_a_measured_zero(tree):
    """R7.1. 0 means *this ticket has no open siblings* — a fact, which only a
    completed enumeration can state."""
    client, db, ids, _ = tree
    with Session(db) as session:
        _plan(session, ids["ticket"], [LAND])
        for name in ("a", "b", "c"):
            sibling = session.get(Ticket, ids[name])
            sibling.state = TicketState.DONE
            session.add(sibling)
        session.commit()

    body = client.get(f"/api/tickets/{ids['ticket']}/sibling_claims").json()

    assert body["siblings_considered"] == 0
    assert body["outcome"] == "empty"


def test_a_failed_sibling_enumeration_is_null_and_not_a_guessed_zero(tree):
    """R7.2. The JSON body carries `null` — not `0`, and not an absent key. A
    `Field(default=0)` satisfies every type check and defeats the requirement;
    an absent key lets the client's `?? 0` supply the same wrong answer."""
    client, db, ids, _ = tree
    with Session(db) as session:
        _plan(session, ids["ticket"], [LAND])

    with mock.patch(
        "loregarden.services.path_claims.subtree_root", side_effect=RuntimeError("no root")
    ):
        reply = client.get(f"/api/tickets/{ids['ticket']}/sibling_claims")

    assert reply.status_code == 200
    assert '"siblings_considered":null' in reply.text.replace(" ", "")
    body = reply.json()
    assert "siblings_considered" in body
    assert body["siblings_considered"] is None
    assert body["outcome"] == "unavailable"
    assert body["drops"] == {"sibling_enumeration_failed": 1}


def test_the_count_of_siblings_contributing_no_claims_is_measured_or_null(tree):
    """R7.1 for the second nullable count: 2 of the 3 open siblings have no plan
    yet, which is legitimate — and still means the comparison ran against
    nothing for those two (UX record tie-break)."""
    client, db, ids, _ = tree
    with Session(db) as session:
        _plan(session, ids["ticket"], [LAND])
        _plan(session, ids["a"], [LAND])

    body = client.get(f"/api/tickets/{ids['ticket']}/sibling_claims").json()

    assert body["siblings_considered"] == 3
    assert body["siblings_contributing_no_claims"] == 2
