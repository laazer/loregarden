"""Surveys never write more of a ticket than its author did (`reference_survey.scope_share`)."""

from __future__ import annotations

import pytest
from loregarden.models.domain import Ticket, WorkItemType
from loregarden.models.domain.survey_enums import SurveyEpistemic, SurveyFindingClaim
from loregarden.models.domain.survey_tables import SurveyPassTicket
from loregarden.services.acceptance_criteria import load_criteria, serialize_criteria
from loregarden.services.reference_survey.errors import SurveyError
from loregarden.services.reference_survey.record import record_evidence, record_finding
from loregarden.services.reference_survey.schemas import EvidenceIn, FindingIn, TicketWriteIn
from loregarden.services.reference_survey.scope_share import SurveyShare, survey_share
from loregarden.services.reference_survey.ticket_writer import write_findings_to_ticket
from sqlmodel import Session, select
from tests.survey_support import build_world, running_pass, write_tree


@pytest.fixture(name="ctx")
def ctx_fixture(isolated_db, tmp_path):
    with Session(isolated_db) as session:
        world = build_world(session)
        passes = [
            _pass_with_findings(session, world, tmp_path / name, f"https://github.com/acme/{name}")
            for name in ("one", "two")
        ]
        yield session, world, passes


def _pass_with_findings(session, world, root, url):
    source, survey_pass = running_pass(
        session, world, write_tree(root, {"src/gate.py": "x"}), url=url
    )
    evidence = record_evidence(
        session,
        EvidenceIn(
            source_id=source.id,
            pass_id=survey_pass.id,
            epistemic=SurveyEpistemic.OBSERVED,
            operation="read src/gate.py",
            corpus=["src/gate.py"],
        ),
    )
    findings = [
        record_finding(
            session,
            FindingIn(
                source_id=source.id,
                pass_id=survey_pass.id,
                claim=SurveyFindingClaim.ASSERTION,
                epistemic=SurveyEpistemic.OBSERVED,
                statement=f"Finding {n}.",
                evidence_ids=[evidence.id],
            ),
        ).id
        for n in range(2)
    ]
    return survey_pass.id, findings


def _write(session, world, survey, *criteria):
    pass_id, finding_ids = survey
    return write_findings_to_ticket(
        session,
        TicketWriteIn(
            pass_id=pass_id,
            finding_ids=finding_ids,
            ticket=world.feature_ext,
            criteria=list(criteria),
            block="What they do.",
        ),
    )


def _own(session, world, n, **fields) -> Ticket:
    ticket = session.get(Ticket, world.feature_id)
    ticket.acceptance_criteria_json = serialize_criteria([f"own {i}" for i in range(n)])
    for name, value in fields.items():
        setattr(ticket, name, value)
    session.add(ticket)
    session.commit()
    return ticket


def _stored(session, world) -> list[str]:
    return load_criteria(session.get(Ticket, world.feature_id).acceptance_criteria_json)


def test_surveys_may_match_a_tickets_own_criteria_and_not_pass_them(ctx):
    """The limit holds across passes and across one pass's several writes."""
    session, world, (first, second) = ctx
    _own(session, world, 3)
    _write(session, world, first, "s1")
    _write(session, world, first, "s2")
    _write(session, world, second, "s3")
    assert survey_share(session, session.get(Ticket, world.feature_id)) == SurveyShare(3, 3)

    for survey in (first, second):
        with pytest.raises(SurveyError, match="3 acceptance criteria of its own.*without criteria"):
            _write(session, world, survey, "s4")
    assert _stored(session, world) == ["own 0", "own 1", "own 2", "s1", "s2", "s3"]


def test_a_refused_write_leaves_nothing_and_the_finding_lands_without_criteria(ctx):
    session, world, (first, _) = ctx
    _own(session, world, 1)
    with pytest.raises(SurveyError):
        _write(session, world, first, "s1", "s2")
    assert _stored(session, world) == ["own 0"]
    assert session.exec(select(SurveyPassTicket)).all() == []
    assert _write(session, world, first).criteria_added == []


def test_a_bug_takes_no_survey_criteria(ctx):
    session, world, (first, _) = ctx
    _own(session, world, 5, work_item_type=WorkItemType.BUG)
    with pytest.raises(SurveyError, match="is a bug, whose scope is its defect"):
        _write(session, world, first, "s1")
    assert len(_stored(session, world)) == 5
    assert _write(session, world, first).criteria_added == []


def test_a_criterion_already_there_is_not_counted_as_added(ctx):
    session, world, (first, _) = ctx
    _own(session, world, 1)
    _write(session, world, first, "s1")
    assert _write(session, world, first, "s1").criteria_added == []


def test_trimming_a_ticket_makes_no_room_for_the_next_pass(ctx):
    session, world, (first, second) = ctx
    _own(session, world, 2)
    _write(session, world, first, "s1", "s2")
    _own(session, world, 2)
    assert survey_share(session, session.get(Ticket, world.feature_id)).outgrown
    with pytest.raises(SurveyError):
        _write(session, world, second, "s3")
