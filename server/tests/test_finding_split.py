"""A piece split off a ticket's own scope by the role writing it is its parent's work.

27 findings filed by 2026-12-17 were pieces of their source's own scope, split
off because the source's criteria were at the 12-criterion cap or it was too
broad for one pass. Each was deferred, and the source closed without it.
"""

from __future__ import annotations

import pytest
from loregarden.db.migration_utils import drop_columns_if_present, table_columns
from loregarden.db.versions.finding_split_scope import m_finding_split_scope
from loregarden.models.domain import FindingDecision, Ticket, TicketDiscovery
from loregarden.services.acceptance_criteria import (
    AcceptanceCriteriaCapError,
    guard_criteria_growth,
    serialize_criteria,
)
from loregarden.services.discovered_work import owned_children, undecided
from sqlalchemy import create_engine
from sqlmodel import Session, SQLModel, select
from tests.test_finding_intake import _file
from tests.test_scope_round import _decide
from tests.test_scope_round_after_gate import (  # noqa: F401 — the fixtures, by name
    _run,
    source_fixture,
)

PIECE = "Measure the verified-locations brief's cost on two dispatched implement runs"
PIECE_BODY = "Split off the source's AC8, which no implement stage of it can satisfy from inside."
CARRIES = "AC8: the cost measurement, past the 12-criterion cap"


def _row(session: Session, filed: dict) -> TicketDiscovery:
    return session.exec(
        select(TicketDiscovery).where(TicketDiscovery.filed_ticket_id == filed["id"])
    ).one()


def _split(session: Session, source: Ticket, agent: str = "spec", **extra) -> dict:
    run = _run(session, source, agent, f"{agent}-1")
    return _file(
        session,
        run,
        PIECE,
        PIECE_BODY,
        parent=source.parent_ticket_id,
        split_from_scope=CARRIES,
        **extra,
    )


def test_a_split_piece_is_decided_follow_up_as_it_is_filed_and_its_parent_waits(db_session, source):
    filed = _split(db_session, source)

    row = _row(db_session, filed)
    assert row.decision is FindingDecision.FOLLOW_UP
    assert row.split_scope == CARRIES
    assert row.decided_by.startswith("run:")
    assert undecided(db_session, filed["id"]) is None
    waits_for = db_session.exec(owned_children(source.parent_ticket_id)).all()
    assert filed["id"] in {t.id for t in waits_for}


def test_a_split_needs_no_criterion_on_a_parent_that_states_none(db_session, source):
    parent = db_session.get(Ticket, source.parent_ticket_id)
    parent.acceptance_criteria_json = serialize_criteria([])
    db_session.add(parent)
    db_session.commit()

    assert _row(db_session, _split(db_session, source)).decision is FindingDecision.FOLLOW_UP


@pytest.mark.parametrize("agent", ["ticket_scoper", "planner", "ui-design-decision"])
def test_every_scope_writing_role_may_split(db_session, source, agent):
    assert _row(db_session, _split(db_session, source, agent)).split_scope == CARRIES


def test_a_reviewer_may_not_split_and_nothing_is_filed(db_session, source):
    before = len(db_session.exec(select(Ticket)).all())

    with pytest.raises(ValueError, match="roles that write"):
        _split(db_session, source, "architecture_reviewer")

    assert len(db_session.exec(select(Ticket)).all()) == before


def test_a_source_with_no_parent_cannot_split(db_session, source):
    source.parent_ticket_id = None
    db_session.add(source)
    db_session.commit()

    with pytest.raises(ValueError, match="no parent"):
        _split(db_session, source)


def test_no_run_can_re_decide_a_split_piece(db_session, source):
    piece = db_session.get(Ticket, _split(db_session, source)["id"])
    spec = _run(db_session, source, "spec", "spec-2")

    with pytest.raises(ValueError, match="still waiting for its scope decision"):
        _decide(db_session, spec, piece, "defer", revise=True)

    assert _row(db_session, {"id": piece.id}).decision is FindingDecision.FOLLOW_UP


def test_an_operator_may_defer_a_split_piece(db_session, source):
    piece = db_session.get(Ticket, _split(db_session, source)["id"])

    assert _decide(db_session, None, piece, "defer", revise=True)["decision"] == "defer"


def test_pieces_split_off_one_source_are_not_refused_as_each_others_repeats(db_session, source):
    _split(db_session, source)

    second = _split(db_session, source)

    assert _row(db_session, second).split_scope == CARRIES


def test_the_cap_refusal_names_the_split_route():
    with pytest.raises(AcceptanceCriteriaCapError, match="split_from_scope"):
        guard_criteria_growth([f"c{i}" for i in range(12)], [f"c{i}" for i in range(13)])


def test_the_migration_adds_the_column_and_reruns_as_a_no_op():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with engine.begin() as conn:
        drop_columns_if_present(conn, "ticket_discoveries", ["split_scope"])
        m_finding_split_scope(conn)
        m_finding_split_scope(conn)
        assert "split_scope" in table_columns(conn, "ticket_discoveries")
