"""A visual review of rendered images, where no instance runs and no viewport applies.

A sprite batch's change is a set of images. Its `visual_qa` lane reviewed them
(blob-sprite-studio-226, 2026-12-04: one sheet rejected, seven clean) and could
not record it: a captured record needed an instance template that resolves and a
desktop and a phone viewport, so the only record that wrote was `not_captured`,
a non-pass, and the ticket bounced three rounds without the rejected sheet ever
being sent back.

The stage declares `review_surface: rendered_asset`; the record says the same in
`surface`. Every test that lets a rendered record through is paired with one that
holds a record whose surface the stage did not declare, in both directions,
because the declaration is what keeps a web-page lane from choosing its own
exemption from the browser.
"""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from loregarden.agents.registry import VISUAL_QA_AGENT_ID
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import (
    StageReportStatus,
    StageStatus,
    Ticket,
    TicketState,
    VisualReviewSurface,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    Workspace,
)
from loregarden.services.stages.stage_report import StageReport
from loregarden.services.stages.stage_verdict import collect_signals, derive_verdict
from loregarden.services.visual_qa_result import (
    FidelityClaim,
    VisualQaOutcome,
    VisualQaResult,
    missing_visual_qa_result,
    stage_review_surface,
    visual_qa_environment_fault,
)
from loregarden.services.workflow_state import initial_stages_json
from pydantic import ValidationError
from sqlmodel import Session
from tests.test_visual_qa_result_record import _payload, capture_ids_cited, store_captures

REVIEW = "visual-review"
RECORD_TOOL = "loregarden_record_visual_qa_result"


def _rendered_payload(**overrides) -> dict:
    """A rendered-asset record that passes every validator: no instance, no viewport."""
    payload = _payload(
        workspace_slug="spriteworks",
        surface=VisualReviewSurface.RENDERED_ASSET,
        instance_template="",
        viewports=[],
        fidelity=FidelityClaim.NOT_CLAIMED,
        reference=None,
        implementation=None,
        compared_regions=["idle contact sheet at 1x", "office lineup at 0.203"],
    )
    payload.update(overrides)
    return payload


def _stages(surface: VisualReviewSurface) -> list[WorkflowStageDef]:
    return [
        WorkflowStageDef(key="generate", name="Generate", order=1, agent_id="sprite-artist"),
        WorkflowStageDef(
            key=REVIEW,
            name="Visual review",
            order=2,
            agent_id=VISUAL_QA_AGENT_ID,
            review_surface=surface,
        ),
        WorkflowStageDef(key="done", name="Done", order=3, terminal=True),
    ]


def _make_ticket(session: Session, repo_path: str, surface: VisualReviewSurface) -> Ticket:
    """A ticket parked on a visual-review stage declaring ``surface``.

    The workspace declares NO instance template, as blobert's primary checkout
    did: a rendered-asset review must pass without one, and a web-page review
    must still be held for it.
    """
    stages = _stages(surface)
    template = WorkflowTemplate(
        slug=f"vq-rendered-{uuid4()}",
        name="Sprite batch",
        stages_json=json.dumps([stage.model_dump(mode="json") for stage in stages]),
        transitions_json=json.dumps(
            [
                {"from": "generate", "to": REVIEW, "when": "pass"},
                {"from": REVIEW, "to": "done", "when": "pass"},
            ]
        ),
    )
    session.add(template)
    session.commit()
    workspace = Workspace(
        slug="spriteworks",
        name="Spriteworks",
        repo_path=repo_path,
        workflow_template_id=template.id,
    )
    session.add(workspace)
    session.commit()
    ticket = Ticket(
        external_id=f"spr-vq-{uuid4().hex[:8]}",
        workspace_id=workspace.id,
        title="Sprite batch: rework one character",
        state=TicketState.IN_PROGRESS,
        workflow_stage_key=REVIEW,
        workflow_stage_status=StageStatus.RUNNING,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            current_stage_key=REVIEW,
            stages_json=initial_stages_json(stages),
        )
    )
    session.commit()
    return ticket


@pytest.fixture(name="rendered_ticket")
def rendered_ticket_fixture(db_session: Session, tmp_path) -> Ticket:
    return _make_ticket(db_session, str(tmp_path), VisualReviewSurface.RENDERED_ASSET)


@pytest.fixture(name="web_ticket")
def web_ticket_fixture(db_session: Session, tmp_path) -> Ticket:
    return _make_ticket(db_session, str(tmp_path), VisualReviewSurface.WEB_PAGE)


def _record(session: Session, ticket: Ticket, payload: dict) -> str:
    payload = dict(payload, ticket_id=ticket.external_id)
    store_captures(ticket.id, *capture_ids_cited(payload))
    return execute_tool(session, RECORD_TOOL, payload)


def _lane_status(session: Session, ticket: Ticket) -> StageReportStatus:
    stage = next(s for s in _stages(stage_review_surface(session, ticket)) if s.key == REVIEW)
    return derive_verdict(
        collect_signals(
            session,
            ticket,
            report=StageReport(
                status="pass", confidence=0.9, reroute_to_stage=None, reroute_context=""
            ),
            tool_outcome=None,
            stage_def=stage,
            handoff_expected=False,
            agent_id=VISUAL_QA_AGENT_ID,
        )
    ).status


def _refused(payload: dict) -> str:
    with pytest.raises((ValidationError, ValueError)) as caught:
        VisualQaResult.model_validate(payload)
    return str(caught.value)


# ---- the record ----------------------------------------------------------------------


def test_a_rendered_asset_record_needs_no_instance_and_no_viewport():
    result = VisualQaResult.model_validate(_rendered_payload())

    assert result.surface is VisualReviewSurface.RENDERED_ASSET
    assert result.instance_template == ""
    assert result.viewports == []


def test_a_rendered_asset_record_naming_an_instance_is_refused():
    """An instance on an image review is a claim about a browser nobody drove."""
    message = _refused(_rendered_payload(instance_template="spriteworks/editor"))

    assert "spriteworks/editor" in message, message


def test_a_rendered_asset_record_carrying_viewports_is_refused():
    message = _refused(
        _rendered_payload(
            viewports=[{"label": "desktop", "width_css_px": 1440, "height_css_px": 900}]
        )
    )

    assert "viewport" in message, message


def test_a_rendered_asset_record_that_names_nothing_compared_is_refused():
    """With no viewport to size the review, the named images are what it compared."""
    message = _refused(_rendered_payload(compared_regions=[]))

    assert "compared_regions" in message, message


def test_a_captured_web_page_record_still_needs_its_instance():
    """`instance_template` gained a default for rendered records; a web-page
    verdict without one is still refused, as it was when the field was required."""
    message = _refused(_payload(instance_template=""))

    assert "instance template" in message, message


def test_a_rendered_asset_record_keeps_every_other_rule():
    """The browser rules stand aside, nothing else does: a severity line is still owed."""
    message = _refused(_rendered_payload(severities=[]))

    assert "severity" in message, message


def test_a_record_written_before_surface_existed_reads_as_a_web_page():
    payload = _payload()
    payload.pop("surface", None)

    assert VisualQaResult.model_validate(payload).surface is VisualReviewSurface.WEB_PAGE


# ---- the hold ------------------------------------------------------------------------


def test_a_rendered_review_passes_on_a_workspace_with_no_instance_template(
    db_session: Session, rendered_ticket: Ticket
):
    """The blob-sprite-studio-226 case: nothing to launch, and nothing owed for it."""
    _record(db_session, rendered_ticket, _rendered_payload())

    assert missing_visual_qa_result(db_session, rendered_ticket, agent_id=VISUAL_QA_AGENT_ID) == ""
    assert _lane_status(db_session, rendered_ticket) is StageReportStatus.PASS


def test_a_rendered_review_with_findings_is_a_recorded_verdict_not_a_hold(
    db_session: Session, rendered_ticket: Ticket
):
    """A reject must be recordable, or the sheet it rejects is never sent back."""
    _record(
        db_session,
        rendered_ticket,
        _rendered_payload(
            outcome=VisualQaOutcome.FINDINGS,
            severities=[
                {"severity": "p0", "count": 1},
                {"severity": "p1", "none_found": True},
                {"severity": "p2", "none_found": True},
            ],
        ),
    )

    assert missing_visual_qa_result(db_session, rendered_ticket, agent_id=VISUAL_QA_AGENT_ID) == ""


def test_a_web_page_record_on_a_rendered_stage_is_held(
    db_session: Session, rendered_ticket: Ticket
):
    _record(
        db_session,
        rendered_ticket,
        _payload(workspace_slug="spriteworks", instance_template="spriteworks/web"),
    )

    detail = missing_visual_qa_result(db_session, rendered_ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert "web_page" in detail and "rendered_asset" in detail, detail
    assert _lane_status(db_session, rendered_ticket) is StageReportStatus.NEEDS_REWORK


def test_a_lane_cannot_declare_its_own_way_out_of_the_browser(
    db_session: Session, web_ticket: Ticket
):
    """The stage says web page; a rendered-asset record from the lane is held."""
    _record(db_session, web_ticket, _rendered_payload())

    detail = missing_visual_qa_result(db_session, web_ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert "rendered_asset" in detail and "web_page" in detail, detail
    assert _lane_status(db_session, web_ticket) is StageReportStatus.NEEDS_REWORK


def test_a_non_capture_on_a_rendered_stage_is_the_lanes_hold_not_the_environments(
    db_session: Session, rendered_ticket: Ticket
):
    """No instance is needed, so a missing instances.yaml cannot excuse the lane:
    the hold is a rework round that tells it how to record a rendered review."""
    _record(
        db_session,
        rendered_ticket,
        {
            "workspace_slug": "spriteworks",
            "outcome": VisualQaOutcome.NOT_CAPTURED,
            "console_errors": [],
            "not_captured": {
                "workspace_slug": "spriteworks",
                "missing": [".loregarden/instances.yaml"],
            },
        },
    )

    assert (
        visual_qa_environment_fault(db_session, rendered_ticket, agent_id=VISUAL_QA_AGENT_ID) == ""
    )
    detail = missing_visual_qa_result(db_session, rendered_ticket, agent_id=VISUAL_QA_AGENT_ID)
    assert "surface=rendered_asset" in detail, detail
    assert _lane_status(db_session, rendered_ticket) is StageReportStatus.NEEDS_REWORK


def test_a_ticket_with_no_readable_stage_is_reviewed_as_a_web_page(
    db_session: Session, rendered_ticket: Ticket
):
    """The stricter surface: an unreadable stage map costs a capture, never excuses one."""
    rendered_ticket.workflow_stage_key = "no-such-stage"
    db_session.add(rendered_ticket)
    db_session.commit()

    assert stage_review_surface(db_session, rendered_ticket) is VisualReviewSurface.WEB_PAGE
