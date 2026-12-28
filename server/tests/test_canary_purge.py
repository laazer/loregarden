"""Purging a ticket's rows leaves no friction loop without the filings that made it.

`friction_evidence` names its ticket and goes with it; `friction_loops` names no
ticket, so the schema walk never reaches it. On 2026-12-16 the nightly canary
purge left two loops filed from `lor-nightly-canary-2-223` with no evidence.
"""

from __future__ import annotations

import json

from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import Ticket
from loregarden.models.domain.friction_enums import FrictionExit, FrictionRole
from loregarden.models.domain.friction_tables import FrictionEvidence, FrictionLoop
from loregarden.services.friction.orphans import FRICTION_LOOPS_KEEP_THEIR_EVIDENCE
from loregarden.services.tickets.ticket_rows import purge_ticket_rows
from sqlmodel import Session, select
from tests.friction_helpers import (  # noqa: F401 - fixtures by name
    RECORD_TOOL,
    initiative_fixture,
    milestone_fixture,
    outside_ticket_fixture,
    record_values,
    ticket_fixture,
    workspace_fixture,
)


def _file(session: Session, ticket: Ticket, loop: str) -> str:
    values = record_values(ticket_id=ticket.external_id, loop=loop)
    return json.loads(execute_tool(session, RECORD_TOOL, values))["loop_key"]


def _loop_keys(session: Session) -> set[str]:
    return set(session.exec(select(FrictionLoop.loop_key)).all())


def test_purging_a_canary_drops_the_friction_loops_only_it_filed(
    db_session: Session, ticket: Ticket, outside_ticket: Ticket
):
    _file(db_session, outside_ticket, "Only the canary ever hit this loop.")
    shared = _file(db_session, outside_ticket, "Both tickets hit this loop.")
    assert _file(db_session, ticket, "Both tickets hit this loop.") == shared

    purge_ticket_rows(db_session, [outside_ticket.id])

    assert _loop_keys(db_session) == {shared}
    evidence = db_session.exec(select(FrictionEvidence)).all()
    assert [row.ticket_id for row in evidence] == [ticket.id]
    assert FRICTION_LOOPS_KEEP_THEIR_EVIDENCE.detect(db_session) == []


def test_the_invariant_drops_a_loop_left_without_evidence(db_session: Session, ticket: Ticket):
    """The repair for a deleter that forgot: what the canary purge left on live."""
    kept = _file(db_session, ticket, "A loop that keeps its filing.")
    db_session.add(
        FrictionLoop(
            loop_key="bare",
            loop="A loop whose filing was deleted.",
            role=FrictionRole.RETRY,
            proposed_exit=FrictionExit.MECHANICAL_CHECK,
            why_not_earlier="",
            outside_judge="",
            improvement_metric="",
            proposed_owner_workspace="loregarden",
        )
    )
    db_session.commit()

    violations = FRICTION_LOOPS_KEEP_THEIR_EVIDENCE.detect(db_session)
    assert [v.detail.endswith("A loop whose filing was deleted.") for v in violations] == [True]
    assert FRICTION_LOOPS_KEEP_THEIR_EVIDENCE.repair(db_session, violations) == 1
    assert _loop_keys(db_session) == {kept}
