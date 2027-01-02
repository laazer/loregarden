"""A finding nobody observed is held for a person, not filed into its source's milestone.

The fix-churn audit of lg-carry-product-817 (2026-12-18) found 62 of its 169
children filed by runs of other 817 children, two generations deep, and 35%
of those closed won't-do against 7% of the rest: latent cases a reviewer
reasoned out of code, with no row in the bad state. Each became a child of the
milestone under review, so the milestone never closed. A filing now says what
shows the defect is live, or that it was reasoned; a reasoned one goes to the
workspace's triage milestone and enters a milestone only on a person's decision.
"""

from __future__ import annotations

import itertools
import json

import pytest
from loregarden.db.migration_utils import drop_columns_if_present, table_columns
from loregarden.db.versions.finding_observation import m_finding_observation
from loregarden.mcp.tools import execute_tool, normalize_tool_arguments
from loregarden.models.domain import (
    AgentRun,
    FindingDecision,
    Ticket,
    TicketDiscovery,
    WorkItemType,
)
from loregarden.services.discovered_work import has_owned_children, undecided
from loregarden.services.finding_triage import REASONED, TRIAGE_TAG, triage_home
from loregarden.services.scope_round import brief_line, decide_finding
from loregarden.services.tickets.ticket_tags import load_tags
from sqlalchemy import create_engine
from sqlmodel import Session, SQLModel, func, select
from tests.test_discovered_work import (  # noqa: F401 - fixture used by name
    FAMILY_CRITERION,
    family_fixture,
)

#: Titles far enough apart that the duplicate check leaves each filing be.
_TITLES = itertools.cycle(
    [
        "Merge queue drops a receipt on restart",
        "Sandbox snapshot leaks a temp directory",
        "Chat wake fires twice for one answer",
        "Capacity lease outlives its holder",
    ]
)


def _file(session: Session, run: AgentRun, parent: Ticket, **extra) -> dict:
    return json.loads(
        execute_tool(
            session,
            "loregarden_create_ticket",
            normalize_tool_arguments(
                "loregarden_create_ticket",
                {
                    "workspace_slug": "loregarden",
                    "title": next(_TITLES),
                    "acceptance_criteria": ["It works."],
                    "work_item_type": "bug",
                    "parent": parent.id,
                    **extra,
                },
            ),
            orchestrated=True,
            run_id=run.id,
        )
    )


def _row(session: Session, ticket_id: str) -> TicketDiscovery:
    return session.exec(
        select(TicketDiscovery).where(TicketDiscovery.filed_ticket_id == ticket_id)
    ).one()


def _tickets(session: Session) -> int:
    return session.exec(select(func.count()).select_from(Ticket)).one()


def test_a_run_filing_that_says_nothing_about_observation_is_refused_and_writes_nothing(
    db_session, family
):
    parent, _child, run = family
    before = _tickets(db_session)

    with pytest.raises(ValueError, match="observation"):
        _file(db_session, run, parent)

    assert _tickets(db_session) == before


def test_a_reasoned_finding_is_filed_in_the_triage_milestone_not_its_sources(db_session, family):
    parent, child, run = family

    filed = _file(db_session, run, parent, observation=REASONED)

    ticket = db_session.get(Ticket, filed["id"])
    home = db_session.get(Ticket, ticket.parent_ticket_id)
    assert home.id != parent.id
    assert home.work_item_type is WorkItemType.MILESTONE
    assert TRIAGE_TAG in load_tags(home.tags_json)
    assert home.workflow_disabled
    assert home.external_id in filed["placed"]
    row = _row(db_session, ticket.id)
    assert row.observed is False
    assert row.source_ticket_id == child.id
    # Still a finding of its source, which decides it before its gate.
    assert undecided(db_session, ticket.id) is not None
    assert db_session.exec(select(Ticket).where(Ticket.parent_ticket_id == parent.id)).all() == [
        child
    ]


def test_a_finding_with_a_live_observation_is_filed_beside_its_source_as_before(db_session, family):
    parent, child, run = family
    evidence = "run_8812 failed: ticket_discoveries row 41 has no relation"

    filed = _file(db_session, run, child, observation=evidence)

    ticket = db_session.get(Ticket, filed["id"])
    assert ticket.parent_ticket_id == parent.id
    row = _row(db_session, ticket.id)
    assert row.observed is True
    assert row.observation == evidence
    assert not has_owned_children(db_session, child.id)


def test_reasoned_findings_share_one_triage_milestone_per_workspace(db_session, family):
    parent, _child, run = family

    first = _file(db_session, run, parent, observation=REASONED)
    second = _file(db_session, run, parent, observation="Reasoned, not observed.")

    one = db_session.get(Ticket, first["id"])
    two = db_session.get(Ticket, second["id"])
    assert one.parent_ticket_id == two.parent_ticket_id
    assert triage_home(db_session, "loregarden").id == one.parent_ticket_id


def test_a_reasoned_task_is_filed_as_a_bug_the_triage_milestone_can_hold(db_session, family):
    parent, _child, run = family

    filed = _file(db_session, run, parent, observation=REASONED, work_item_type="task")

    assert db_session.get(Ticket, filed["id"]).work_item_type is WorkItemType.BUG


def test_a_run_may_not_decide_a_reasoned_finding_follow_up(db_session, family):
    parent, _child, run = family
    ticket = db_session.get(Ticket, _file(db_session, run, parent, observation=REASONED)["id"])

    with pytest.raises(ValueError, match="person"):
        decide_finding(
            db_session,
            ticket,
            FindingDecision.FOLLOW_UP,
            reason="the milestone needs it",
            decided_by="run:spec-run",
            criterion=FAMILY_CRITERION,
        )

    assert undecided(db_session, ticket.id) is not None
    assert ticket.parent_ticket_id != parent.id


def test_a_run_may_still_defer_or_drop_a_reasoned_finding(db_session, family):
    parent, _child, run = family
    ticket = db_session.get(Ticket, _file(db_session, run, parent, observation=REASONED)["id"])
    home_id = ticket.parent_ticket_id

    decide_finding(
        db_session, ticket, FindingDecision.DEFER, reason="latent", decided_by="run:spec-run"
    )

    db_session.refresh(ticket)
    assert ticket.parent_ticket_id == home_id


def test_a_persons_follow_up_moves_a_reasoned_finding_into_its_sources_milestone(
    db_session, family
):
    parent, _child, run = family
    ticket = db_session.get(Ticket, _file(db_session, run, parent, observation=REASONED)["id"])

    decide_finding(
        db_session,
        ticket,
        FindingDecision.FOLLOW_UP,
        reason="seen on the live database after all",
        decided_by="operator",
        criterion=FAMILY_CRITERION,
    )

    db_session.refresh(ticket)
    assert ticket.parent_ticket_id == parent.id
    assert has_owned_children(db_session, parent.id)


def _move(session: Session, ticket: Ticket, parent: Ticket, *, orchestrated: bool) -> None:
    execute_tool(
        session,
        "loregarden_update_ticket",
        normalize_tool_arguments(
            "loregarden_update_ticket", {"ticket_id": ticket.id, "parent": parent.id}
        ),
        orchestrated=orchestrated,
    )


def test_an_agent_may_not_move_a_reasoned_finding_out_of_triage_and_a_person_may(
    db_session, family
):
    parent, _child, run = family
    ticket = db_session.get(Ticket, _file(db_session, run, parent, observation=REASONED)["id"])
    home_id = ticket.parent_ticket_id

    with pytest.raises(ValueError, match="person"):
        _move(db_session, ticket, parent, orchestrated=True)
    db_session.refresh(ticket)
    assert ticket.parent_ticket_id == home_id

    _move(db_session, ticket, parent, orchestrated=False)
    db_session.refresh(ticket)
    assert ticket.parent_ticket_id == parent.id


def test_the_scope_round_brief_marks_a_reasoned_finding(db_session, family):
    parent, _child, run = family
    ticket = db_session.get(Ticket, _file(db_session, run, parent, observation=REASONED)["id"])

    line = brief_line(_row(db_session, ticket.id), ticket)

    assert "reasoned, not observed" in line
    assert "follow_up" in line


def test_the_migration_adds_the_columns_and_reruns_as_a_no_op():
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with engine.begin() as conn:
        drop_columns_if_present(conn, "ticket_discoveries", ["observed", "observation"])
        m_finding_observation(conn)
        m_finding_observation(conn)
        columns = table_columns(conn, "ticket_discoveries")
        assert {"observed", "observation"} <= set(columns)
