"""Landing survey findings on tickets: read-back, the cap, done tickets, hierarchy."""

from __future__ import annotations

import json
from unittest import mock

import pytest
from loregarden.mcp.survey_tools import TOOL_DEFINITIONS
from loregarden.mcp.tool_ids import McpTool
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import (
    Approval,
    Artifact,
    Ticket,
    TicketState,
    UpdateTicketRequest,
    WorkItemType,
)
from loregarden.models.domain.survey_enums import (
    SurveyEpistemic,
    SurveyFindingClaim,
    SurveyTicketAction,
)
from loregarden.models.domain.survey_tables import SurveyPassTicket, SurveySource
from loregarden.services.acceptance_criteria import load_criteria, serialize_criteria
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.reference_survey.errors import SurveyError, TicketWriteMismatch
from loregarden.services.reference_survey.record import (
    finding_evidence,
    record_evidence,
    record_finding,
    retract_finding,
)
from loregarden.services.reference_survey.schemas import (
    EvidenceIn,
    FindingIn,
    RetractIn,
    TicketWriteIn,
)
from loregarden.services.reference_survey.ticket_writer import (
    DOCUMENT_TITLE,
    POINTER_HEADER,
    SELF_DEFECT_TAG,
    publish_retraction,
    write_findings_to_ticket,
)
from loregarden.services.tickets.ticket_tags import load_tags
from sqlmodel import Session, col, select
from tests.factories import make_ticket
from tests.survey_support import build_world, running_pass, second_workspace, serve, write_tree


@pytest.fixture(name="ctx")
def ctx_fixture(isolated_db, tmp_path):
    session = Session(isolated_db)
    world = build_world(session)
    source, survey_pass = running_pass(
        session, world, write_tree(tmp_path / "clone", {"src/gate.py": "x"})
    )
    ev = record_evidence(
        session,
        EvidenceIn(
            source_id=source.id, pass_id=survey_pass.id, epistemic=SurveyEpistemic.OBSERVED,
            operation="read src/gate.py", corpus=["src/gate.py"],
        ),
    )  # fmt: skip
    finding = record_finding(
        session,
        FindingIn(
            source_id=source.id, pass_id=survey_pass.id, claim=SurveyFindingClaim.ASSERTION,
            epistemic=SurveyEpistemic.OBSERVED, statement="Their gate recomputes the verdict.", evidence_ids=[ev.id],
        ),
    )  # fmt: skip
    yield session, world, survey_pass, finding
    session.close()


def _write(session, survey_pass, finding, **kw):
    if "create" in kw:
        kw.setdefault("criteria", ["It works."])
    body = {
        "pass_id": survey_pass.id,
        "finding_ids": [finding.id],
        "block": "The host recomputes the verdict.",
    } | kw
    return write_findings_to_ticket(session, TicketWriteIn(**body))


def _doc(session, ticket_id):
    row = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket_id, Artifact.title == DOCUMENT_TITLE)
        .order_by(col(Artifact.created_at).desc())
    ).first()
    return json.loads(row.content_json)["body"]


def _with_criteria(session, ticket_id, n):
    ticket = session.get(Ticket, ticket_id)
    ticket.acceptance_criteria_json = serialize_criteria([f"existing {i}" for i in range(n)])
    session.add(ticket)
    session.commit()
    return ticket


def test_append_writes_criteria_document_and_pointer_and_reads_them_back(ctx):
    session, world, survey_pass, finding = ctx
    _with_criteria(session, world.feature_id, 1)
    first = _write(
        session,
        survey_pass,
        finding,
        ticket=world.feature_ext,
        criteria=["The verdict is recomputed by the host."],
    )
    assert first.action is SurveyTicketAction.APPENDED
    ticket = session.get(Ticket, world.feature_id)
    assert load_criteria(ticket.acceptance_criteria_json) == [
        "existing 0",
        "The verdict is recomputed by the host.",
    ]
    body = _doc(session, ticket.id)
    assert body.startswith("## Prior art — widget (https://github.com/acme/widget, MIT, @abc1234d)")
    evidence_id = finding_evidence(session, finding.id)[0].id
    assert f"**Observed**: Their gate recomputes the verdict. (evidence `{evidence_id}`)" in body
    assert ticket.description.count(POINTER_HEADER) == 1
    assert first.document_artifact_id in ticket.description

    second = _write(
        session, survey_pass, finding, ticket=world.feature_ext, block="A second block."
    )
    ticket = session.get(Ticket, world.feature_id)
    assert _doc(session, ticket.id).startswith(body)
    assert ticket.description.count(POINTER_HEADER) == 1
    assert second.document_artifact_id in ticket.description
    assert first.document_artifact_id not in ticket.description
    links = session.exec(
        select(SurveyPassTicket).where(SurveyPassTicket.pass_id == survey_pass.id)
    ).all()
    assert [link.verified for link in links] == [True, True]


def test_criteria_dropped_by_the_write_path_are_caught_not_trusted(ctx):
    """The PATCH trap: a write that answers success and drops the criteria."""
    session, world, survey_pass, finding = ctx
    _with_criteria(session, world.feature_id, 1)
    real = OrchestrationService.update_ticket_manual

    def drops_criteria(self, ticket, body: UpdateTicketRequest):
        return real(self, ticket, body.model_copy(update={"acceptance_criteria": None}))

    with mock.patch.object(OrchestrationService, "update_ticket_manual", drops_criteria):
        with pytest.raises(TicketWriteMismatch, match="criteria read back differ"):
            _write(
                session,
                survey_pass,
                finding,
                ticket=world.feature_ext,
                criteria=["A new criterion."],
            )
    cards = session.exec(
        select(Approval).where(Approval.title.contains("Survey write did not land"))
    ).all()
    assert len(cards) == 1
    assert session.exec(select(SurveyPassTicket)).all() == []


def test_criteria_append_up_to_the_cap(ctx):
    session, world, survey_pass, finding = ctx
    target = _with_criteria(session, world.feature_id, 11)
    result = _write(session, survey_pass, finding, ticket=world.feature_ext, criteria=["One more."])
    assert (result.action, result.ticket.id) == (SurveyTicketAction.APPENDED, target.id)
    assert len(load_criteria(session.get(Ticket, target.id).acceptance_criteria_json)) == 12


def test_criteria_past_the_cap_are_refused_and_nothing_is_written(ctx):
    """630 "— continued" siblings were filed this way by 2026-12-17; 4 were ever done."""
    session, world, survey_pass, finding = ctx
    target = _with_criteria(session, world.feature_id, 12)
    before = len(session.exec(select(Ticket)).all())
    with pytest.raises(SurveyError, match="without criteria.*unstarted child.*create"):
        _write(session, survey_pass, finding, ticket=world.feature_ext, criteria=["One more."])
    assert len(session.exec(select(Ticket)).all()) == before
    assert len(load_criteria(session.get(Ticket, target.id).acceptance_criteria_json)) == 12
    assert session.exec(select(SurveyPassTicket)).all() == []
    # The finding itself still lands, on the ticket it bears on.
    doc_only = _write(session, survey_pass, finding, ticket=world.feature_ext)
    assert (doc_only.action, doc_only.ticket.id) == (SurveyTicketAction.APPENDED, target.id)


def test_criteria_aimed_at_a_done_ticket_are_refused_but_the_block_lands(ctx):
    session, world, survey_pass, finding = ctx
    done = _with_criteria(session, world.feature_id, 3)
    done.state = TicketState.DONE
    session.add(done)
    session.commit()
    before = len(session.exec(select(Ticket)).all())
    with pytest.raises(SurveyError, match="is done"):
        _write(session, survey_pass, finding, ticket=world.feature_ext, criteria=["Follow-up."])
    assert len(session.exec(select(Ticket)).all()) == before
    assert len(load_criteria(session.get(Ticket, done.id).acceptance_criteria_json)) == 3
    doc_only = _write(session, survey_pass, finding, ticket=world.feature_ext)
    assert (doc_only.action, doc_only.ticket.id) == (SurveyTicketAction.APPENDED, done.id)


def test_hierarchy_is_checked_before_anything_is_created(ctx):
    session, world, survey_pass, finding = ctx
    before = len(session.exec(select(Ticket)).all())
    with pytest.raises(SurveyError, match="Resolve the parent before creating"):
        _write(
            session, survey_pass, finding,
            create={"title": "Brand new gate thing", "parent": world.feature_ext, "work_item_type": "feature", "description": "d"},
        )  # fmt: skip
    assert len(session.exec(select(Ticket)).all()) == before


def test_creating_beside_a_similar_open_ticket_needs_a_reason(ctx):
    session, world, survey_pass, finding = ctx
    spec = {
        "title": "Typed reference sources, again",
        "parent": world.feature_ext,
        "work_item_type": "capability",
        "description": "d",
    }
    with pytest.raises(SurveyError, match="lg-survey-f-2"):
        _write(session, survey_pass, finding, create=spec)
    created = _write(session, survey_pass, finding, create=spec, force_new_reason="different layer")
    assert created.action is SurveyTicketAction.CREATED
    assert created.ticket.parent_ticket_id == world.feature_id
    assert any("different layer" in note for note in created.notes)


def test_a_defect_in_our_own_tooling_is_filed_as_a_tagged_bug(ctx):
    session, world, survey_pass, finding = ctx
    result = _write(
        session, survey_pass, finding, self_defect=True,
        create={
            "title": "sandbox.sh launches Vite under whatever node is on PATH",
            "parent": world.feature_ext, "work_item_type": "bug", "description": "Node 14 dies on ??=.",
        },
    )  # fmt: skip
    assert result.action is SurveyTicketAction.SELF_DEFECT
    assert result.ticket.work_item_type is WorkItemType.BUG
    assert SELF_DEFECT_TAG in load_tags(result.ticket.tags_json)


def test_a_retraction_is_appended_to_every_ticket_that_carries_the_finding(ctx):
    session, world, survey_pass, finding = ctx
    _write(session, survey_pass, finding, ticket=world.feature_ext)
    before = _doc(session, world.feature_id)
    retracted = retract_finding(
        session, RetractIn(finding_id=finding.id, reason="the runner lives in client/scripts")
    )
    assert publish_retraction(session, retracted) == [world.feature_ext]
    after = _doc(session, world.feature_id)
    assert after.startswith(before)
    assert f"## Retracted — finding `{finding.id}`" in after
    assert "the runner lives in client/scripts" in after


def test_a_retracted_finding_cannot_be_landed(ctx):
    session, world, survey_pass, finding = ctx
    retract_finding(session, RetractIn(finding_id=finding.id, reason="wrong"))
    with pytest.raises(SurveyError, match="retracted"):
        _write(session, survey_pass, finding, ticket=world.feature_ext)


def test_one_pass_lands_findings_in_every_workspace_its_source_serves(ctx):
    session, world, survey_pass, finding = ctx
    blobert = second_workspace(session, world)
    source = session.get(SurveySource, survey_pass.source_id)
    serve(session, source, blobert.id, question="Their asset pipeline?")
    milestone = make_ticket(
        session, workspace_id=blobert.id, external_id="blob-m-1", title="Assets",
        work_item_type=WorkItemType.MILESTONE,
    )  # fmt: skip
    feature = make_ticket(
        session, workspace_id=blobert.id, external_id="blob-f-2", title="Asset import",
        work_item_type=WorkItemType.FEATURE, parent_ticket_id=milestone.id,
    )  # fmt: skip

    # Append: the external id is found in whichever workspace holds it.
    there = _write(
        session, survey_pass, finding, ticket="blob-f-2", criteria=["Imports are validated."]
    )
    assert (there.ticket.id, there.ticket.workspace_id) == (feature.id, blobert.id)
    here = _write(session, survey_pass, finding, ticket=world.feature_ext)
    assert here.ticket.workspace_id == world.workspace_id

    # Create: with two workspaces served, the new ticket's workspace must be named.
    spec = {
        "title": "Validate imported meshes",
        "parent": "blob-f-2",
        "work_item_type": "capability",
        "description": "d",
    }
    with pytest.raises(SurveyError, match="name create.workspace_slug"):
        _write(session, survey_pass, finding, create=spec)
    with pytest.raises(SurveyError, match="not one of this source's workspaces"):
        _write(session, survey_pass, finding, create=spec | {"workspace_slug": "nowhere"})
    created = _write(session, survey_pass, finding, create=spec | {"workspace_slug": "blobert"})
    assert (created.ticket.workspace_id, created.ticket.parent_ticket_id) == (
        blobert.id,
        feature.id,
    )


def test_a_ticket_outside_the_sources_workspaces_is_not_found(ctx):
    session, world, survey_pass, finding = ctx
    elsewhere = second_workspace(session, world, "elsewhere")
    make_ticket(session, workspace_id=elsewhere.id, external_id="else-1", title="x")
    with pytest.raises(SurveyError, match="No ticket 'else-1' in loregarden"):
        _write(session, survey_pass, finding, ticket="else-1")


def _adopt(session, survey_pass, finding, title, **spec):
    return _write(
        session, survey_pass, finding,
        create={"title": title, "work_item_type": "feature", "description": "Their palette."} | spec,
    )  # fmt: skip


def test_a_new_ticket_without_criteria_is_refused_and_leaves_no_empty_home(ctx):
    session, world, survey_pass, finding = ctx
    before = len(session.exec(select(Ticket)).all())
    spec = {"title": "Command palette", "description": "d"}

    with pytest.raises(ValueError, match="at least one acceptance criterion"):
        _write(session, survey_pass, finding, create=spec, criteria=[])
    assert len(session.exec(select(Ticket)).all()) == before

    made = _write(session, survey_pass, finding, create=spec, criteria=["It ranks by recency."])
    assert made.criteria_added == ["It ranks by recency."]
    stored = session.get(Ticket, made.ticket.id)
    assert load_criteria(stored.acceptance_criteria_json) == ["It ranks by recency."]


def test_a_finding_no_ticket_owns_is_filed_under_adopt_from_its_source(ctx):
    session, world, survey_pass, finding = ctx
    first = _adopt(session, survey_pass, finding, "Command palette with fuzzy ranking")
    second = _adopt(session, survey_pass, finding, "Split-pane terminal layout")

    assert first.action is SurveyTicketAction.CREATED
    feature = session.get(Ticket, first.ticket.parent_ticket_id)
    home = session.get(Ticket, feature.parent_ticket_id)
    assert (feature.title, feature.work_item_type) == ("Adopt from widget", WorkItemType.FEATURE)
    assert (home.title, home.work_item_type) == (
        "Adopt from other projects",
        WorkItemType.MILESTONE,
    )
    assert first.ticket.work_item_type is WorkItemType.CAPABILITY, "a feature cannot hold a feature"
    assert second.ticket.parent_ticket_id == feature.id, "one feature per source, made once"
    assert len(session.exec(select(Ticket).where(Ticket.title == home.title)).all()) == 1


def test_a_parentless_bug_stays_a_bug_and_another_source_gets_its_own_feature(ctx, tmp_path):
    session, world, survey_pass, finding = ctx
    bug = _adopt(session, survey_pass, finding, "Their gate misreads a zero", work_item_type="bug")
    assert bug.ticket.work_item_type is WorkItemType.BUG

    other_source, other_pass = running_pass(
        session, world, write_tree(tmp_path / "other", {"a.py": "x"}),
        url="https://github.com/acme/gadget",
    )  # fmt: skip
    ev = record_evidence(
        session,
        EvidenceIn(
            source_id=other_source.id, pass_id=other_pass.id, epistemic=SurveyEpistemic.OBSERVED,
            operation="read a.py", corpus=["a.py"],
        ),
    )  # fmt: skip
    other_finding = record_finding(
        session,
        FindingIn(
            source_id=other_source.id, pass_id=other_pass.id, claim=SurveyFindingClaim.ASSERTION,
            epistemic=SurveyEpistemic.OBSERVED, statement="A virtualised log view.", evidence_ids=[ev.id],
        ),
    )  # fmt: skip
    other = _adopt(session, other_pass, other_finding, "Virtualised log viewer")
    mine = session.get(Ticket, bug.ticket.parent_ticket_id)
    theirs = session.get(Ticket, other.ticket.parent_ticket_id)
    assert theirs.id != mine.id, "same name 'widget', different URL: separate features"
    assert theirs.parent_ticket_id == mine.parent_ticket_id, "both under the one home"


def test_the_mcp_tool_files_a_parentless_finding_under_its_source(ctx):
    """The agent's client enforces the advertised schema, not the server, so the
    schema must not require a parent either."""
    session, world, survey_pass, finding = ctx
    write_tool = next(t for t in TOOL_DEFINITIONS if t["name"] == McpTool.SURVEY_WRITE)
    create_schema = write_tool["inputSchema"]["properties"]["create"]
    assert "parent" not in create_schema["required"]
    raw = execute_tool(
        session,
        "loregarden_survey_write",
        {
            "pass_id": survey_pass.id,
            "finding_ids": [finding.id],
            "block": "Their palette ranks by recency and fuzzy score.",
            "criteria": ["It works."],
            "create": {"title": "Command palette", "description": "Adopt their palette."},
        },
        orchestrated=True,
        run_id="",
    )
    created = session.exec(select(Ticket).where(Ticket.title == "Command palette")).one()
    parent = session.get(Ticket, created.parent_ticket_id)
    assert parent.title == "Adopt from widget", raw[:400]
