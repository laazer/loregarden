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
from pathlib import Path
from uuid import uuid4

import pytest
from loregarden.agents.registry import VISUAL_QA_AGENT_ID
from loregarden.mcp.tool_registry import EXTENDED_TOOLS
from loregarden.mcp.ux_answers_tools import HANDLERS as UX_HANDLERS
from loregarden.mcp.visual_qa_tools import HANDLERS, VISUAL_QA_TOOL_DEFINITIONS
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    Artifact,
    ArtifactKind,
    BlockKind,
    OrchestrationRun,
    OrchestrationRunStatus,
    ParallelAgentSpec,
    RunStatus,
    StageReportStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    Workspace,
)
from loregarden.services import parallel_stage
from loregarden.services.rework_feedback import rework_reroute_count
from loregarden.services.stage_report import StageReport
from loregarden.services.stage_verdict import collect_signals, derive_verdict
from loregarden.services.visual_qa_result import (
    FidelityClaim,
    VisualQaOutcome,
    latest_visual_qa_result,
    missing_visual_qa_result,
    visual_qa_environment_fault,
)
from loregarden.services.workflow_state import initial_stages_json
from sqlmodel import Session, select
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


def _record_not_captured(session: Session, ticket: Ticket, missing: list[str]) -> str:
    return _record(
        session,
        ticket,
        outcome=VisualQaOutcome.NOT_CAPTURED,
        not_captured={"workspace_slug": "tinkercg", "missing": missing},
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


def _declare_runner(session: Session, ticket: Ticket) -> None:
    """Commit tinkercg's Review-page runner too."""
    workspace = session.get(Workspace, ticket.workspace_id)
    (Path(workspace.repo_path) / ".loregarden" / "review.yaml").write_text(
        json.dumps({"launch": {"command": ["npm", "run", "dev"]}}), encoding="utf-8"
    )


def _undeclare_instance(session: Session, ticket: Ticket) -> None:
    """Take tinkercg's only instance template away, so the lane has nothing to drive."""
    workspace = session.get(Workspace, ticket.workspace_id)
    (Path(workspace.repo_path) / ".loregarden" / "instances.yaml").unlink()


def test_a_not_captured_record_does_not_let_the_lane_pass(db_session: Session, ticket: Ticket):
    """The criterion's reason for existing. A workspace with no instance gives
    the lane nothing to drive, so it cannot capture — and that must read as an
    explicit non-pass, never a silent green. The server confirms the instance is
    missing, so the non-pass is a block for a person's hands, not a rework
    round (lg-tickets-reach-2970).
    """
    _undeclare_instance(db_session, ticket)
    _record_not_captured(
        db_session, ticket, [".loregarden/review.yaml", ".loregarden/instances.yaml"]
    )

    verdict = _lane_verdict(db_session, ticket, VISUAL_QA_AGENT_ID)

    assert verdict.status is StageReportStatus.BLOCKED
    assert verdict.block_kind is BlockKind.HUMAN_ACTION
    detail = " ".join(item.detail for item in verdict.unresolved)
    assert "tinkercg" in detail, detail
    assert ".loregarden/instances.yaml" in detail, detail
    # The lane also claimed review.yaml, which the lane never uses: the fault
    # names what the server found missing, not what the lane claimed.
    assert ".loregarden/review.yaml" not in detail, detail


@pytest.mark.parametrize("runner", [False, True], ids=["instance-only", "instance-and-runner"])
def test_a_not_captured_where_the_workspace_declares_an_instance_stays_a_rework_hold(
    db_session: Session, ticket: Ticket, runner: bool
):
    """The lane could have captured, so its non-capture is its own to redo.

    With no review.yaml too: that is loregarden's own shape (built-in instance
    templates, no runner), where the lane has captured eleven times. Owing the
    runner blocked lg-work-model-2925 and two others for a file the lane never
    launches.
    """
    if runner:
        _declare_runner(db_session, ticket)
    _record_not_captured(db_session, ticket, [".loregarden/review.yaml"])

    verdict = _lane_verdict(db_session, ticket, VISUAL_QA_AGENT_ID)

    assert verdict.status is StageReportStatus.NEEDS_REWORK
    assert verdict.block_kind is None
    assert visual_qa_environment_fault(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID) == ""


def test_the_environment_fault_is_scoped_to_the_visual_lane(db_session: Session, ticket: Ticket):
    _record_not_captured(db_session, ticket, [".loregarden/review.yaml"])

    for agent_id in OTHER_LANES:
        assert visual_qa_environment_fault(db_session, ticket, agent_id=agent_id) == ""


# ---- routing the review stage on a non-capture (lg-tickets-reach-2970) ------------------


def _pass_stdout() -> str:
    payload = {"status": "pass", "confidence": 0.9}
    return f"<<<LOREGARDEN_STAGE_REPORT>>>\n{json.dumps(payload)}\n<<<END_STAGE_REPORT>>>\n"


def _members(session: Session, ticket: Ticket, *, rejecting: str = ""):
    """Every lane of the review stage as reconcile judges it, each claiming pass
    except ``rejecting``, which sends the work back to implement."""
    results = []
    for spec in _review_stage().parallel_agents:
        if spec.agent_id == rejecting:
            report = StageReport(
                status="needs_rework",
                confidence=0.9,
                reroute_to_stage="implement",
                reroute_context="the empty state is unhandled",
            )
            results.append(
                parallel_stage.ParallelMemberResult(
                    spec.agent_id,
                    failure=f"{spec.agent_id}: {report.reroute_context}",
                    report=report,
                )
            )
            continue
        results.append(
            parallel_stage.member_result(
                spec.agent_id,
                status=RunStatus.SUCCEEDED,
                stdout=_pass_stdout(),
                stderr="",
                session=session,
                ticket=ticket,
                stage_def=_review_stage(),
            )
        )
    return results


def _reconcile_review(session: Session, ticket: Ticket, results):
    orch_run = OrchestrationRun(
        run_code=f"orch_{uuid4().hex[:6]}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        status=OrchestrationRunStatus.RUNNING,
    )
    session.add(orch_run)
    session.commit()
    session.refresh(orch_run)
    return parallel_stage.reconcile_parallel_stage(session, ticket, orch_run, REVIEW, results)


def _human_action_cards(session: Session, ticket: Ticket) -> list[Approval]:
    return list(
        session.exec(
            select(Approval).where(
                Approval.ticket_id == ticket.id, Approval.kind == ApprovalKind.HUMAN_ACTION
            )
        ).all()
    )


@pytest.mark.parametrize("rejecting", ["", "static_qa"])
def test_a_missing_declaration_blocks_once_and_never_spends_a_rework_round(
    db_session: Session, ticket: Ticket, rejecting: str
):
    """AC1 and AC2: no reroute, the counter stays put, one card names the fix.

    With a genuine rejection from another lane too: rework would re-run the
    review into the same missing file, so the block still comes first and the
    rejection rides along in its message.
    """
    _undeclare_instance(db_session, ticket)
    _record_not_captured(db_session, ticket, [".loregarden/instances.yaml"])

    ok, _ = _reconcile_review(db_session, ticket, _members(db_session, ticket, rejecting=rejecting))

    db_session.refresh(ticket)
    assert ok is False
    # Neither the review stage (where a held pass reruns) nor implement (where
    # a rejection goes) is charged a round.
    assert rework_reroute_count(db_session, ticket, REVIEW) == 0
    assert rework_reroute_count(db_session, ticket, "implement") == 0
    assert ticket.workflow_stage_key == REVIEW
    assert ticket.state is TicketState.BLOCKED
    assert ticket.block_kind is BlockKind.HUMAN_ACTION
    cards = _human_action_cards(db_session, ticket)
    assert len(cards) == 1, cards
    assert "tinkercg" in cards[0].impact
    assert ".loregarden/instances.yaml" in cards[0].impact
    if rejecting:
        assert rejecting in cards[0].impact, "the other lane's rejection is kept for the resume"


def test_a_non_capture_the_workspace_could_have_captured_is_still_sent_back(
    db_session: Session, ticket: Ticket
):
    """AC3: today's behaviour for any other non-capture — the lane's held pass
    reruns the review stage, and that round is counted."""
    _record_not_captured(db_session, ticket, [".loregarden/review.yaml"])

    ok, _ = _reconcile_review(db_session, ticket, _members(db_session, ticket))

    db_session.refresh(ticket)
    assert ok is True
    assert ticket.state is not TicketState.BLOCKED
    assert rework_reroute_count(db_session, ticket, REVIEW) == 1
    assert _human_action_cards(db_session, ticket) == []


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


def test_a_non_capture_on_a_ticket_with_nothing_to_see_does_not_hold_or_block_the_lane(
    db_session: Session, ticket: Ticket
):
    """lg-nightly-canary-3001, 2026-12-06: a backend-only ticket whose lane recorded
    `not_captured` ("no user-facing surface") in a workspace with no runner.

    The design stage had already said nobody can see a change, so the lane owed
    no capture, and a non-capture claims nothing about a surface. It was blocked
    anyway, for a review.yaml a backend-only ticket never needs.
    """
    _record_no_visible_change(db_session, ticket)
    _record_not_captured(db_session, ticket, ["no user-facing surface on this ticket"])

    assert missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID) == ""
    assert visual_qa_environment_fault(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID) == ""
    verdict = _lane_verdict(db_session, ticket, VISUAL_QA_AGENT_ID)
    assert verdict.status is StageReportStatus.PASS, verdict


def test_the_review_stage_of_a_no_surface_ticket_with_a_non_capture_goes_through(
    db_session: Session, ticket: Ticket
):
    _record_no_visible_change(db_session, ticket)
    _record_not_captured(db_session, ticket, [".loregarden/review.yaml"])

    ok, _ = _reconcile_review(db_session, ticket, _members(db_session, ticket))

    db_session.refresh(ticket)
    assert ok is True
    assert ticket.state is not TicketState.BLOCKED
    assert _human_action_cards(db_session, ticket) == []


def test_a_captured_verdict_on_a_ticket_with_nothing_to_see_is_still_judged(
    db_session: Session, ticket: Ticket
):
    """The exemption covers "nobody looked", never a verdict: a captured record
    on a no-surface ticket is held on what it claims, like any other."""
    _record_no_visible_change(db_session, ticket)
    _record(db_session, ticket, instance_template="tinkercg/not-declared-anywhere")

    detail = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert "tinkercg/not-declared-anywhere" in detail, detail


def test_an_unreadable_design_output_keeps_a_non_capture_a_block(
    db_session: Session, ticket: Ticket
):
    db_session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=ArtifactKind.UX_ANSWERS,
            title="UX answers",
            content_json=json.dumps({"question": "?", "not_a_field": "forbidden by the model"}),
        )
    )
    db_session.commit()
    _undeclare_instance(db_session, ticket)
    _record_not_captured(db_session, ticket, [".loregarden/instances.yaml"])

    assert visual_qa_environment_fault(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)
    assert missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)
