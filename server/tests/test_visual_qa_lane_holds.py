"""A `visual_qa` lane's claimed pass is held until a conforming record exists.

AC12 of lg-carry-product-885, with AC2(b)'s session-level half. The mechanism is
the one `missing_ux_answers` already uses: `stage_verdict.collect_signals` folds
a `missing_*` check in for a CLAIMED PASS only, and `parallel_stage.member_result`
calls it with the LANE's `agent_id` — so the check is agent-scoped and the other
three reviewers never see it.

The scoping is the half worth testing hardest. A check written without it charges
`architecture_reviewer`, `static_qa` and `security_reviewer` with owing a browser
capture they never took, and every review stage in every product workspace stops.
"""

from __future__ import annotations

import json
import textwrap
from uuid import uuid4

import pytest
from loregarden.agents.registry import VISUAL_QA_AGENT_ID
from loregarden.mcp.tool_registry import EXTENDED_TOOLS
from loregarden.mcp.ux_answers_tools import HANDLERS as UX_HANDLERS
from loregarden.mcp.visual_qa_tools import HANDLERS, VISUAL_QA_TOOL_DEFINITIONS
from loregarden.models.domain import (
    Artifact,
    ArtifactKind,
    ParallelAgentSpec,
    StageReportStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    Workspace,
)
from loregarden.services.stage_report import StageReport
from loregarden.services.stage_verdict import collect_signals, derive_verdict
from loregarden.services.visual_qa_result import (
    FidelityClaim,
    VisualQaOutcome,
    latest_visual_qa_result,
    missing_visual_qa_result,
)
from loregarden.services.workflow_state import initial_stages_json
from sqlmodel import Session
from tests.test_visual_qa_result_record import _payload

REVIEW = "review"
OTHER_LANES = ("architecture_reviewer", "static_qa", "security_reviewer")
RECORD_TOOL = "loregarden_record_visual_qa_result"

STAGES = [
    WorkflowStageDef(key="implement", name="Implement", order=1, agent_id="backend_implementer"),
    WorkflowStageDef(
        key=REVIEW,
        name="Code Review",
        order=2,
        stage_type="parallel",
        agent_id="architecture_reviewer",
        parallel_agents=[
            ParallelAgentSpec(agent_id="architecture_reviewer"),
            ParallelAgentSpec(agent_id="static_qa"),
            ParallelAgentSpec(agent_id="security_reviewer"),
            ParallelAgentSpec(agent_id=VISUAL_QA_AGENT_ID),
        ],
    ),
    WorkflowStageDef(key="done", name="Done", order=3, terminal=True),
]


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session, tmp_path) -> Ticket:
    # tinkercg declares one instance template, so `tinkercg/web` RESOLVES for
    # this workspace. Without a declared template every assertion below would
    # pass for the wrong reason: the lane would be held because nothing
    # resolves, not because of the rule under test.
    declared = tmp_path / ".loregarden"
    declared.mkdir()
    (declared / "instances.yaml").write_text(
        textwrap.dedent(
            """
            version: 1
            templates:
              - name: web
                kind: server
                command: ["python3", "-m", "http.server", "{port}"]
            """
        ),
        encoding="utf-8",
    )
    workspace = Workspace(slug="tinkercg", name="TinkerCG", repo_path=str(tmp_path))
    template = WorkflowTemplate(
        slug=f"vq-tpl-{uuid4()}",
        name="Vq",
        stages_json=json.dumps([stage.model_dump(mode="json") for stage in STAGES]),
        transitions_json=json.dumps(
            [
                {"from": "implement", "to": REVIEW, "when": "pass"},
                {"from": REVIEW, "to": "done", "when": "pass"},
            ]
        ),
    )
    db_session.add(template)
    db_session.commit()
    workspace.workflow_template_id = template.id
    db_session.add(workspace)
    db_session.commit()
    ticket = Ticket(
        external_id=f"tin-vq-{uuid4().hex[:8]}",
        workspace_id=workspace.id,
        title="Card editor: the frontend layer panel shows an empty state",
        state=TicketState.IN_PROGRESS,
        workflow_stage_key=REVIEW,
        workflow_stage_status=StageStatus.RUNNING,
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)
    db_session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            current_stage_key=REVIEW,
            stages_json=initial_stages_json(STAGES),
        )
    )
    db_session.commit()
    return ticket


def _review_stage() -> WorkflowStageDef:
    return next(stage for stage in STAGES if stage.key == REVIEW)


def _lane_verdict(session: Session, ticket: Ticket, agent_id: str):
    """The verdict for one lane of the review stage reporting pass.

    This is the call `parallel_stage.member_result` makes, with the lane's own
    `agent_id` — not the stage's.
    """
    return derive_verdict(
        collect_signals(
            session,
            ticket,
            report=StageReport(
                status="pass", confidence=0.9, reroute_to_stage=None, reroute_context=""
            ),
            tool_outcome=None,
            stage_def=_review_stage(),
            handoff_expected=False,
            agent_id=agent_id,
        )
    )


def _record(session: Session, ticket: Ticket, **overrides) -> str:
    payload = _payload(**overrides)
    payload["ticket_id"] = ticket.external_id
    return HANDLERS[RECORD_TOOL](session, payload)


# ---- the tool is reachable -----------------------------------------------------------


def test_the_record_tool_is_registered_and_so_reachable():
    """A tool absent from `EXTENDED_TOOLS` is unreachable, and silently so: the
    lane is told to call something that does not answer, and every round reads
    as the agent refusing to comply."""
    assert RECORD_TOOL in EXTENDED_TOOLS
    assert [definition["name"] for definition in VISUAL_QA_TOOL_DEFINITIONS] == [RECORD_TOOL]


def test_the_tool_refuses_a_bad_payload_at_write_time_and_stores_nothing(
    db_session: Session, ticket: Ticket
):
    """Validated on write, as `record_ux_answers` is: a half-read record that
    fails only when the verdict reads it back blames the wrong stage."""
    with pytest.raises(ValueError) as caught:
        _record(db_session, ticket, severities=[])

    assert ticket.external_id in str(caught.value)
    assert latest_visual_qa_result(db_session, ticket) is None


def test_a_good_payload_round_trips(db_session: Session, ticket: Ticket):
    _record(db_session, ticket)

    stored = latest_visual_qa_result(db_session, ticket)
    assert stored is not None
    assert stored.outcome is VisualQaOutcome.PASS
    assert stored.fidelity is FidelityClaim.FULL_PAGE


# ---- AC12: the three ways a claimed pass is held -------------------------------------


def test_a_visual_lane_pass_with_no_record_comes_back_needs_rework(
    db_session: Session, ticket: Ticket
):
    verdict = _lane_verdict(db_session, ticket, VISUAL_QA_AGENT_ID)

    assert verdict.status is StageReportStatus.NEEDS_REWORK
    detail = " ".join(item.detail for item in verdict.unresolved)
    assert RECORD_TOOL in detail, detail


def test_the_held_detail_names_the_tool_and_what_the_workspace_is_missing(
    db_session: Session, ticket: Ticket
):
    """AC12 asks for a detail "naming the tool to call and what the workspace is
    missing". A hold whose reason is "no record" tells the lane to try harder."""
    detail = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert RECORD_TOOL in detail
    assert "tinkercg" in detail
    assert ".loregarden" in detail, detail


def test_a_record_that_fails_a_validator_is_held_rather_than_read_as_absent(
    db_session: Session, ticket: Ticket
):
    """Plants a stored record the model now refuses, the way `latest_ux_answers`
    raises rather than answering "no record".

    "It failed" and "there is nothing" must not collapse into one answer: the
    second reads as a lane that has not reported yet, and the first is a lane
    that reported something dishonest.
    """
    from loregarden.models.domain import ArtifactKind
    from loregarden.services.orchestration_callbacks import OrchestrationCallbackService

    broken = _payload(severities=[])
    broken.pop("console_errors")
    OrchestrationCallbackService(db_session).attach_artifact(
        ticket,
        kind=ArtifactKind.VISUAL_QA_RESULT,
        title="Visual QA result",
        content=broken,
    )

    detail = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert detail
    assert "console_errors" in detail or "no longer validate" in detail, detail
    assert _lane_verdict(db_session, ticket, VISUAL_QA_AGENT_ID).status is (
        StageReportStatus.NEEDS_REWORK
    )


def test_a_not_captured_record_does_not_let_the_lane_pass(db_session: Session, ticket: Ticket):
    """The criterion's reason for existing. tinkercg and loremaker have no
    runner yet (out of scope), so the lane's first real dispatch there cannot
    capture — and that must read as an explicit non-pass, never a silent green.
    """
    _record(
        db_session,
        ticket,
        outcome=VisualQaOutcome.NOT_CAPTURED,
        not_captured={
            "workspace_slug": "tinkercg",
            "missing": [".loregarden/review.yaml", ".loregarden/instances.yaml"],
        },
        instance_template="",
        reference=None,
        implementation=None,
        fidelity=FidelityClaim.NOT_CLAIMED,
        compared_regions=[],
        viewports=[],
        evidence_capture_ids=[],
        baseline=None,
        severities=[],
    )

    verdict = _lane_verdict(db_session, ticket, VISUAL_QA_AGENT_ID)

    assert verdict.status is StageReportStatus.NEEDS_REWORK
    detail = " ".join(item.detail for item in verdict.unresolved)
    assert ".loregarden/review.yaml" in detail, detail


def test_a_conforming_record_lets_the_visual_lane_pass(db_session: Session, ticket: Ticket):
    """Kills the mutant that holds the lane unconditionally. Without this, every
    test above passes against a lane that can never be satisfied."""
    _record(db_session, ticket)

    assert _lane_verdict(db_session, ticket, VISUAL_QA_AGENT_ID).status is (StageReportStatus.PASS)


# ---- AC12: the other three lanes are unaffected --------------------------------------


@pytest.mark.parametrize("agent_id", OTHER_LANES)
def test_the_other_three_review_lanes_pass_with_no_visual_record(
    db_session: Session, ticket: Ticket, agent_id: str
):
    """The agent scoping, asserted per lane rather than once.

    A reviewer that starts no browser cannot produce a capture, so a stage-wide
    check turns three honest passes into three rework rounds.
    """
    assert missing_visual_qa_result(db_session, ticket, agent_id=agent_id) == ""
    assert _lane_verdict(db_session, ticket, agent_id).status is StageReportStatus.PASS


def test_a_lane_that_did_not_claim_pass_is_not_also_told_about_the_record(
    db_session: Session, ticket: Ticket
):
    """`collect_signals` folds these checks in for a CLAIMED PASS only. A lane
    reporting needs_rework must keep its own reason rather than gaining a
    second, unrelated one."""
    verdict = derive_verdict(
        collect_signals(
            db_session,
            ticket,
            report=StageReport(
                status="needs_rework",
                confidence=0.8,
                reroute_to_stage="implement",
                reroute_context="the empty state is missing",
            ),
            tool_outcome=None,
            stage_def=_review_stage(),
            handoff_expected=False,
            agent_id=VISUAL_QA_AGENT_ID,
        )
    )

    details = " ".join(item.detail for item in verdict.unresolved)
    assert RECORD_TOOL not in details, details


# ---- AC2(b): the named template must resolve for the TICKET'S workspace --------------


def test_a_record_naming_a_template_the_workspace_does_not_declare_is_held(
    db_session: Session, ticket: Ticket
):
    """AC2(b)'s session half. The model refuses a template qualified for another
    workspace (unit-tested); this refuses one that is correctly qualified and
    simply does not exist for tinkercg, which only the registry can answer."""
    _record(db_session, ticket, instance_template="tinkercg/not-declared-anywhere")

    detail = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert "tinkercg/not-declared-anywhere" in detail, detail
    assert _lane_verdict(db_session, ticket, VISUAL_QA_AGENT_ID).status is (
        StageReportStatus.NEEDS_REWORK
    )


# ---- out of scope, asserted so it stays out ------------------------------------------


def test_no_fifth_evidence_kind_is_added():
    """Named out of scope, and the obvious wrong turn here.

    The lane's structured verdict sits BESIDE `real_surface` evidence rather
    than replacing it, the way `ux_answers` sits beside the design stage's
    other output. A fifth kind would make `required_evidence` on every template
    a decision nobody made.
    """
    from loregarden.services.evidence import EVIDENCE_KINDS

    assert set(EVIDENCE_KINDS) == {
        "test_red_green",
        "real_surface",
        "verify_verdict",
        "full_suite_green",
    }


def test_the_record_references_captures_the_existing_store_already_holds(
    db_session: Session, ticket: Ticket
):
    """No second capture store: the id shape is `review_kit`'s own.

    `ingest_review_kit` already copies a screenshot into
    `settings.review_captures_dir` and replaces the path with a capture_id, so
    AC7 is met by REFERENCING those ids. A second store would mean two answers
    to "where are this ticket's captures?" and a review page serving whichever
    it happened to ask.
    """
    from loregarden.services.review_kit import _CAPTURE_ID

    _record(db_session, ticket)

    stored = latest_visual_qa_result(db_session, ticket)
    assert stored.evidence_capture_ids
    for capture_id in stored.evidence_capture_ids:
        assert _CAPTURE_ID.match(capture_id), capture_id


# ---- a ticket with no user-facing change ---------------------------------------------


def _record_no_visible_change(session: Session, ticket: Ticket) -> None:
    """The design output of a ticket nobody can see a change in (AC10's own definition)."""
    UX_HANDLERS["loregarden_record_ux_answers"](
        session,
        {
            "ticket_id": ticket.external_id,
            "no_change_reason": (
                "Adds a server-side validator; no client file changes and nothing on screen moves"
            ),
        },
    )


def test_a_ticket_whose_design_output_says_nothing_is_visible_does_not_hold_the_lane(
    db_session: Session, ticket: Ticket
):
    """A backend-only ticket's visual lane has nothing to look at, and no honest
    record it can write.

    AC10 settles what a UI ticket is: a design output that does NOT carry
    `no_change_reason`. The design stage therefore has an honest answer for a
    ticket nobody can see a change in, and `missing_ux_answers` accepts it. The
    lane has no such answer: `missing_visual_qa_result` fires on every ticket,
    and the only two records that clear it are a `not_captured` (false here —
    the workspace declares an instance template) and a captured verdict, which
    `VisualQaResult._check_findings` refuses unless it cites
    `decided_copy_compared`, copy this ticket's design stage never decided.

    So every non-UI ticket's review stage comes back NEEDS_REWORK on every round
    until the rework cap jams it — in loregarden, whose v3 review stage has
    carried this lane since 0123, as well as in tinkercg and loremaker.
    """
    _record_no_visible_change(db_session, ticket)

    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert held == "", held


def test_an_unreadable_design_output_holds_the_lane_and_names_the_record(
    db_session: Session, ticket: Ticket
):
    """ "Nobody can see a change" and "nobody can read the record" are not one claim.

    The exemption above reads `no_change_reason` off the design output. A
    recorded output that no longer validates says nothing either way, so the
    lane keeps owing its capture rather than being excused by a corrupt row —
    and the hold names the record it could not read, because asking this agent
    for a capture without saying why would send it looking in the wrong place.
    """
    db_session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=ArtifactKind.UX_ANSWERS,
            title="UX answers",
            content_json=json.dumps({"question": "?", "not_a_field": "forbidden by the model"}),
        )
    )
    db_session.commit()

    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert held, "an unreadable design output must not excuse the lane"
    assert "no longer validate" in held, held
    assert "cannot be read" in held, held
