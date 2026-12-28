"""Acceptance criteria carry stable ids, and settlements are keyed by them.

`criterion_id_guard` gives each criterion its id at flush, whichever writer
stored the text; `criterion_ledger` finds a settlement by that id and the text
it proved; the migration backfills both for rows from before.
"""

from __future__ import annotations

import json

import pytest
from loregarden.db.versions.stable_criterion_ids import m_stable_criterion_ids
from loregarden.models.domain import CriterionSettlement, Ticket
from loregarden.services.acceptance_criteria import serialize_criteria
from loregarden.services.criterion_ids import assign_ids, carry_ids, load_ids
from loregarden.services.criterion_ledger import settlements_of, unsettled
from sqlalchemy import text
from sqlmodel import Session, select
from tests.test_criterion_gate import CRITERIA, V3_SHAPE, _met, _ticket_on

A, B = CRITERIA
C = "Retries are bounded"


def _ids(session: Session, ticket: Ticket) -> list[str]:
    session.refresh(ticket)
    return load_ids(ticket.criterion_ids_json)


def _store(session: Session, ticket: Ticket, criteria: list[str]) -> None:
    ticket.acceptance_criteria_json = serialize_criteria(criteria)
    session.add(ticket)
    session.commit()


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session) -> Ticket:
    """Two criteria, flushed: each has its id."""
    return _ticket_on(db_session, V3_SHAPE, through_gate=False)


def test_a_ticket_s_criteria_each_get_an_id_when_stored(db_session, ticket):
    ids = _ids(db_session, ticket)

    assert len(ids) == 2
    assert len(set(ids)) == 2


def test_an_unchanged_criterion_keeps_its_id_through_a_reorder_a_reword_and_an_append(
    db_session, ticket
):
    a_id, b_id = _ids(db_session, ticket)

    _store(db_session, ticket, [B, "Width is read on every arm, twice", C])

    b_now, reworded, added = _ids(db_session, ticket)
    assert b_now == b_id
    assert reworded not in (a_id, b_id)
    assert added not in (a_id, b_id, reworded)


def test_a_write_over_an_expired_attribute_still_keeps_the_ids(db_session, ticket):
    """After a commit nothing is loaded, so the guard reads the stored row, not history."""
    a_id, b_id = _ids(db_session, ticket)
    db_session.expire(ticket)

    _store(db_session, ticket, [B, A])

    assert _ids(db_session, ticket) == [b_id, a_id]


def test_a_carried_id_keeps_a_reworded_criterion_s_identity(db_session, ticket):
    a_id, b_id = _ids(db_session, ticket)

    ticket.acceptance_criteria_json = serialize_criteria([A, "Errors name the arm and why"])
    carry_ids(ticket, [a_id, b_id])
    db_session.add(ticket)
    db_session.commit()

    assert _ids(db_session, ticket) == [a_id, b_id]


def test_a_carried_id_the_ticket_never_had_is_a_new_criterion(db_session, ticket):
    a_id, b_id = _ids(db_session, ticket)

    ticket.acceptance_criteria_json = serialize_criteria([A, "Errors name the arm and why"])
    carry_ids(ticket, [a_id, "not-its-own"])
    db_session.add(ticket)
    db_session.commit()

    now = _ids(db_session, ticket)
    assert now[0] == a_id
    assert now[1] not in (b_id, "not-its-own")


def test_ids_written_by_hand_are_rewritten_from_the_criteria(db_session, ticket):
    """Only the guard owns the column: a writer cannot desynchronize it."""
    ids = _ids(db_session, ticket)

    ticket.criterion_ids_json = json.dumps(["x"])
    db_session.add(ticket)
    db_session.commit()

    assert _ids(db_session, ticket) == ids


def test_a_settlement_survives_a_reorder_and_is_stale_after_a_reword(db_session, ticket):
    _met(db_session, ticket, A, "server/tests/test_arms.py::test_reads_width")

    _store(db_session, ticket, [B, A])
    assert set(settlements_of(db_session, ticket)) == {A}

    reworded = "Width is read on every arm, twice"
    _store(db_session, ticket, [B, reworded])
    assert settlements_of(db_session, ticket) == {}
    assert unsettled(db_session, ticket) == [B, reworded]
    row = db_session.exec(
        select(CriterionSettlement).where(CriterionSettlement.ticket_id == ticket.id)
    ).one()
    assert row.criterion == A, "the stale row still says which wording it proved"


def test_a_reworded_criterion_that_kept_its_id_is_not_answered_by_the_old_proof(db_session, ticket):
    """Its identity carried, but the proof answers the old words: stale, settle it again."""
    a_id, b_id = _ids(db_session, ticket)
    _met(db_session, ticket, A, "server/tests/test_arms.py::test_reads_width")
    reworded = "Width is read on every arm, twice"
    ticket.acceptance_criteria_json = serialize_criteria([reworded, B])
    carry_ids(ticket, [a_id, b_id])
    db_session.add(ticket)
    db_session.commit()

    assert settlements_of(db_session, ticket) == {}
    assert unsettled(db_session, ticket) == [reworded, B]


def test_settling_again_after_a_reword_replaces_the_stale_proof(db_session, ticket):
    a_id, _ = _ids(db_session, ticket)
    _met(db_session, ticket, A, "server/tests/test_arms.py::test_reads_width")
    reworded = "Width is read on every arm, twice"
    ticket.acceptance_criteria_json = serialize_criteria([reworded, B])
    carry_ids(ticket, [a_id, None])
    db_session.add(ticket)
    db_session.commit()

    _met(db_session, ticket, reworded, "server/tests/test_arms.py::test_reads_width_twice")

    rows = db_session.exec(
        select(CriterionSettlement).where(CriterionSettlement.ticket_id == ticket.id)
    ).all()
    assert [(r.criterion_id, r.criterion) for r in rows] == [(a_id, reworded)]
    assert set(settlements_of(db_session, ticket)) == {reworded}


def test_a_criterion_removed_and_written_again_is_answered_by_its_old_proof(db_session, ticket):
    """The same words are the same claim: a new id, and the row for those words follows it."""
    _met(db_session, ticket, A, "server/tests/test_arms.py::test_reads_width")
    _store(db_session, ticket, [B])
    _store(db_session, ticket, [B, A])

    _met(db_session, ticket, A, "server/tests/test_arms.py::test_reads_width")

    assert set(settlements_of(db_session, ticket)) == {A}
    assert len(db_session.exec(select(CriterionSettlement)).all()) == 1


def test_a_settlement_written_beside_the_criteria_edit_gets_the_new_criterion_s_id(
    db_session, ticket
):
    """One flush, no declared relationship: nothing orders the ticket's UPDATE first."""
    db_session.add(
        CriterionSettlement(
            ticket_id=ticket.id, criterion="Added with its proof", reason="test_y pins it"
        )
    )
    ticket.acceptance_criteria_json = serialize_criteria([A, B, "Added with its proof"])
    db_session.add(ticket)
    db_session.commit()

    assert set(settlements_of(db_session, ticket)) == {"Added with its proof"}


def test_assign_ids_reuses_a_duplicate_text_s_ids_in_order():
    assert assign_ids(["x", "x"], before_texts=["x", "x"], before_ids=["1", "2"]) == ["1", "2"]


# ---- the migration ------------------------------------------------------------


@pytest.fixture(name="unmigrated")
def unmigrated_fixture(db_session: Session, ticket: Ticket) -> Ticket:
    """A row as it stood before ids: criteria, no ids, a settlement by text and an orphan."""
    _met(db_session, ticket, A, "server/tests/test_arms.py::test_reads_width")
    conn = db_session.connection()
    conn.execute(
        text("UPDATE tickets SET criterion_ids_json = '[]' WHERE id = :id"), {"id": ticket.id}
    )
    conn.execute(text("UPDATE criterion_settlements SET criterion_id = NULL"))
    conn.execute(
        text(
            "INSERT INTO criterion_settlements (id, ticket_id, criterion, disposition, tests_json, "
            "commit_sha, by_split, person_ask, settled_by, settled_at, reason) VALUES "
            "('orphan', :tid, 'A criterion reworded long ago', 'met', '[]', '', 0, '', 'run:v', "
            "CURRENT_TIMESTAMP, 'r')"
        ),
        {"tid": ticket.id},
    )
    db_session.commit()
    return ticket


def test_the_migration_gives_criteria_ids_and_points_settlements_at_them(db_session, unmigrated):
    conn = db_session.connection()
    m_stable_criterion_ids(conn)
    m_stable_criterion_ids(conn)
    db_session.commit()

    ids = _ids(db_session, unmigrated)
    assert len(ids) == 2
    rows = {
        r.criterion: r.criterion_id
        for r in db_session.exec(
            select(CriterionSettlement).where(CriterionSettlement.ticket_id == unmigrated.id)
        )
    }
    assert rows == {A: ids[0], "A criterion reworded long ago": None}
    assert set(settlements_of(db_session, unmigrated)) == {A}
