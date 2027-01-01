"""A `visual_qa` lane's claimed pass is held until a conforming record exists.

AC12 of lg-carry-product-885, with AC2(b)'s session-level half. The mechanism is
the one `missing_ux_answers` already uses: `stage_verdict.collect_signals` folds
a `missing_*` check in for a CLAIMED PASS only, and `parallel_stage.member_result`
calls it with the LANE's `agent_id` — so the check is agent-scoped and the other
three reviewers never see it.

The scoping is the half worth testing hardest. A check written without it charges
`architecture_reviewer`, `static_qa` and `security_reviewer` with owing a browser
capture they never took, and every review stage in every product workspace stops.

**lg-carry-product-2709 adds R10 here: the lane is held on the AMENDMENT.** A
captured verdict on a ticket that has a surface now also owes the as-built block
on the design record, written through `ux_answers.amend_with_built_surface` and
through nothing else. Every test below pairs the new hold with the honest way out
of it in the same module, because the module's own history is a hold that had
none (lg-nightly-canary-3001).

**lg-carry-product-2946 adds the twelfth hold: the evidence must EXIST.** A
capture id was shape-checked and never opened, so a well-formed invented string
discharged the one rule that ties the lane's verdict to pixels anybody else can
open. The hold reads the PER-TICKET store through `review_kit.capture_exists`
(`captures_root()/<ticket.id>/<capture_id>`), and every test of it comes in a
pair: the fabricated id is held, and the stored id is not. The second half is
not optional here — the fix this ticket originally prescribed resolved a FLAT
`captures_root()/<capture_id>`, which passes every negative test and holds all
25 honest live records forever.

That is also why `_record` now writes the captures it cites: a lane that
recorded an id attached the screenshot first, so the honest default is a store
that answers, and `store_evidence=False` is how a test asks for the defect.

New symbols are reached as `ux_answers.X` and `review_kit.capture_exists`, so
this module keeps collecting — and keeps guarding the eleven existing holds —
while the implementation is red.
"""

from __future__ import annotations

import ast
import inspect
import json
import textwrap
from pathlib import Path
from typing import get_args, get_origin
from uuid import uuid4

import pytest
from loregarden.agents.registry import VISUAL_QA_AGENT_ID
from loregarden.mcp.operation_tools import OPERATION_TOOLS, operation_tool_schema
from loregarden.mcp.tool_ids import McpTool
from loregarden.mcp.tools import execute_tool
from loregarden.mcp.visual_qa_tools import VISUAL_QA_TOOL_DEFINITIONS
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
from loregarden.services import parallel_stage, ux_answers
from loregarden.services import visual_qa_result as visual_qa_result_module
from loregarden.services.review_kit import captures_root
from loregarden.services.rework_feedback import rework_reroute_count
from loregarden.services.stages.stage_report import StageReport
from loregarden.services.stages.stage_verdict import collect_signals, derive_verdict
from loregarden.services.ux_answers import latest_ux_answers
from loregarden.services.visual_qa_result import (
    Capture,
    FidelityClaim,
    VisualQaOutcome,
    VisualQaResult,
    latest_visual_qa_result,
    missing_visual_qa_result,
    visual_qa_environment_fault,
)
from loregarden.services.workflow_state import initial_stages_json
from sqlmodel import Session, select
from tests.test_visual_qa_result_record import PNG, _payload, capture_ids_cited, store_captures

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


def _store_captures(ticket: Ticket, *capture_ids: str) -> None:
    """`store_captures` by ticket, since every call here already holds one.

    The store is PER-TICKET (`captures_root()/<ticket.id>/<capture_id>`), and the
    writer lives beside the canonical payload in
    `test_visual_qa_result_record.py` so every module that records a captured
    verdict stores its captures the one way.
    """
    store_captures(ticket.id, *capture_ids)


def _record(session: Session, ticket: Ticket, *, store_evidence: bool = True, **overrides) -> str:
    """Record a verdict, and by default store the captures it references.

    Storing them is the honest default, because a lane that recorded a capture
    id attached the screenshot first (lg-carry-product-2946): with
    `store_evidence=False` the record names ids nothing ever wrote, which is
    the defect that ticket closes and the setup every test of the new hold
    needs.
    """
    payload = _payload(**overrides)
    payload["ticket_id"] = ticket.external_id
    if store_evidence:
        _store_captures(ticket, *capture_ids_cited(payload))
    return execute_tool(session, RECORD_TOOL, payload)


# ---- the tool is reachable -----------------------------------------------------------


def test_the_record_tool_is_registered_and_so_reachable():
    """A tool in neither table is unreachable, and silently so: the lane is told
    to call something that does not answer, and every round reads as the agent
    refusing to comply.

    Changed on purpose by lg-carry-product-2941: this asserted membership in
    `EXTENDED_TOOLS`, which is the mechanism that ticket replaces. The tool is
    now an operation, and `tests/test_record_tools_as_operations.py` holds the
    two tables disjoint so a name in both cannot keep its old handler.
    """
    assert RECORD_TOOL in OPERATION_TOOLS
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


def _declare_capture_runner(session: Session, ticket: Ticket) -> None:
    """Commit the visual-qa capture runner the lane photographs with."""
    workspace = session.get(Workspace, ticket.workspace_id)
    repo = Path(workspace.repo_path)
    client = repo / "client"
    (client / "scripts").mkdir(parents=True, exist_ok=True)
    (client / "package.json").write_text(
        json.dumps({"scripts": {"visual-qa": "node scripts/visual-qa.mjs"}}),
        encoding="utf-8",
    )
    (client / "scripts" / "visual-qa.mjs").write_text(
        "console.log('visual-qa')\n", encoding="utf-8"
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
    _declare_capture_runner(db_session, ticket)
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
    _declare_capture_runner(db_session, ticket)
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
    execute_tool(
        session,
        "loregarden_record_ux_answers",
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


def test_the_remedy_both_held_messages_name_actually_clears_both_holds(
    db_session: Session, ticket: Ticket
):
    """R5 of lg-carry-product-3026: the act the holds name must be performable.

    Both messages end "re-record the design answers, then report pass again".
    They are the only way out of the two holds above, and at bc9a104e3 neither
    could be taken: `ux_answers_operations._record` computes the new row's
    revision with `next_ux_revision`, which reads through `latest_ux_answers`,
    which raises on the unreadable row — so the record tool refuses the remedy
    with the same `ValueError` that caused the hold. The lazy read alone leaves
    this true while every test of the read is green; that is the half-fix this
    test exists to prevent.

    **It goes through the `UX_ANSWERS_RECORD` operation on purpose.** A
    hand-built `Artifact` row never calls `next_ux_revision`, so a test written
    that way passes under the defect and proves nothing about the remedy.

    Both catch sites are asserted directly — `_no_user_facing_surface`'s, folded
    into `missing_visual_qa_result`, and `_amendment_owed`'s — because they are
    two separate `except ValueError` branches and fixing one leaves the other
    holding the lane. The assertions are on live behaviour: the "before" half
    only checks the substance both messages share, not their wording.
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

    before_surface = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)
    before_amendment = visual_qa_result_module._amendment_owed(db_session, ticket)
    assert "no longer validate" in before_surface, before_surface
    assert "no longer validate" in before_amendment, before_amendment

    _record_no_visible_change(db_session, ticket)

    assert missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID) == ""
    assert visual_qa_result_module._amendment_owed(db_session, ticket) == ""


def test_the_re_recorded_row_is_the_one_read_back_rather_than_the_unreadable_one(
    db_session: Session, ticket: Ticket
):
    """The remedy's other half: the re-record must WIN the ranking.

    A `next_ux_revision` that stops raising by answering a constant lets the
    write succeed and leaves the new row tying, or losing to, the unreadable row
    it was meant to supersede — the holds then come back on the next read and
    the agent is told to do again the thing it just did. The stored bad row
    claims revision 4, so only `max(raw revision) + 1` puts the remedy above it.
    """
    db_session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=ArtifactKind.UX_ANSWERS,
            title="UX answers",
            content_json=json.dumps({"not_a_field": "forbidden by the model", "revision": 4}),
        )
    )
    db_session.commit()

    _record_no_visible_change(db_session, ticket)

    latest = latest_ux_answers(db_session, ticket)
    assert latest is not None
    assert latest.revision == 5
    assert latest.no_change_reason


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


# =====================================================================================
# lg-carry-product-2709 R10: the lane is held on the amendment, and only honestly.
# =====================================================================================

#: The three answers, with the mode and the authority bound R4 and R6 make owed,
#: so this is a design output that carries NO `no_change_reason` — a ticket with
#: a surface, which is the only ticket the new hold is about.
_SURFACE_DESIGN = {
    "question": "Which lane looked at this card editor, and what did it see?",
    "action": "Open the lane's captures from the review row",
    "real_data": "4 lanes over 204 recorded visual_qa runs on the sandbox snapshot",
    "primary_target": "client/src/pages/CardEditor.tsx",
    "related_targets": [],
    "mode": "operate",
    "signature_move": ["the layer panel's depth shading"],
    "standard_components": ["Button", "Select", "ModalShell"],
    "global_system_effect": "scoped_adaptation",
    "global_system_note": (
        "Approved by the product owner against revision 4; reaches the card editor only."
    ),
}

_BUILT = {
    "recorded_from": "client/src/pages/CardEditor.tsx",
    "measured_values": [{"name": "layer row height", "value": "28px"}],
    "disposition": "ship",
    "requested_fixes": [],
    "standard_components_only": True,
    "non_standard_found": [],
}


def _record_a_surface(session: Session, ticket: Ticket, **overrides) -> None:
    execute_tool(
        session,
        "loregarden_record_ux_answers",
        {"ticket_id": ticket.external_id, **_SURFACE_DESIGN, **overrides},
    )


def _amend(session: Session, ticket: Ticket, **overrides) -> None:
    built = ux_answers.BuiltSurface.model_validate({**_BUILT, **overrides})
    ux_answers.amend_with_built_surface(session, ticket, built)


def _lane_held(session: Session, ticket: Ticket) -> str:
    return missing_visual_qa_result(session, ticket, agent_id=VISUAL_QA_AGENT_ID)


# ---- the hold ------------------------------------------------------------------------


@pytest.mark.parametrize("outcome", [VisualQaOutcome.PASS, VisualQaOutcome.FINDINGS])
def test_a_captured_verdict_with_no_amendment_on_the_surface_record_is_held(
    db_session: Session, ticket: Ticket, outcome: VisualQaOutcome
):
    """R10. The record said what would be built; without the amendment nothing
    says what was, and the two do not sit at one address after all.

    Both captured outcomes, because `captured` is "not not_captured" and a hold
    written as `outcome is VisualQaOutcome.PASS` passes the one-case version of
    this test and then lets every `findings` verdict through unamended — which
    is the verdict that most needs its measured values recorded.
    """
    _record_a_surface(db_session, ticket)
    _record(db_session, ticket, outcome=outcome)

    held = _lane_held(db_session, ticket)

    assert held, f"a captured verdict ({outcome.value}) owes the as-built block"


def test_the_amendment_hold_names_the_tool_and_the_built_surface_block(
    db_session: Session, ticket: Ticket
):
    """R10: "the message names `loregarden_record_visual_qa_result` and the
    `built_surface` block".

    A hold that says only "the amendment is missing" sends the lane looking for
    a tool it has to guess at — and the one it would guess,
    `loregarden_attach_artifact`, is refused for this kind by design.
    """
    _record_a_surface(db_session, ticket)
    _record(db_session, ticket)

    held = _lane_held(db_session, ticket)

    assert RECORD_TOOL in held, held
    assert "built_surface" in held, held


def test_the_amendment_hold_comes_after_the_existing_ones(db_session: Session, ticket: Ticket):
    """R10: "gains one hold AFTER its existing ones".

    A record that breaks an older rule and also lacks the amendment must report
    the older rule. Ordering the new check first tells the lane to amend a
    record whose template does not even resolve, and the real fault goes unsaid
    for a round.
    """
    _record_a_surface(db_session, ticket)
    _record(db_session, ticket, instance_template="tinkercg/not-declared-anywhere")

    held = _lane_held(db_session, ticket)

    assert "tinkercg/not-declared-anywhere" in held, held
    assert "built_surface" not in held, held


# ---- the honest ways out -------------------------------------------------------------


def test_an_amended_surface_record_lets_the_lane_pass(db_session: Session, ticket: Ticket):
    """The way out, and the mutant-killer for an unconditional hold.

    Without this, every assertion above would also pass against a check that
    holds the visual lane on every ticket forever — which is the shape of the
    outage this module already records once.
    """
    _record_a_surface(db_session, ticket)
    _record(db_session, ticket)
    _amend(db_session, ticket)

    assert _lane_held(db_session, ticket) == ""
    verdict = _lane_verdict(db_session, ticket, VISUAL_QA_AGENT_ID)
    assert verdict.status is StageReportStatus.PASS, verdict


def test_a_not_captured_record_owes_no_amendment(db_session: Session, ticket: Ticket):
    """R10: "A `not_captured` record … still passes with no amendment owed".

    Nothing was looked at, so there is nothing measured to amend with, and
    `BuiltSurface` refuses a block with no measured value. The non-capture's own
    hold or environment fault is what answers for it.
    """
    _record_a_surface(db_session, ticket)
    _declare_runner(db_session, ticket)
    _declare_capture_runner(db_session, ticket)
    _record_not_captured(db_session, ticket, [".loregarden/review.yaml"])

    held = _lane_held(db_session, ticket)

    assert "built_surface" not in held, held


def test_a_no_change_reason_ticket_owes_no_amendment(db_session: Session, ticket: Ticket):
    """R10: "a ticket whose design output carries `no_change_reason` … still
    passes with no amendment owed".

    The same agreement `_no_user_facing_surface` already keeps with
    `missing_ux_answers`: both read the output's own claim about itself, and a
    new hold that disagreed would hold every backend ticket's review stage.
    """
    _record_no_visible_change(db_session, ticket)

    assert _lane_held(db_session, ticket) == ""
    assert visual_qa_environment_fault(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID) == ""


def test_a_ticket_with_no_design_output_at_all_owes_no_amendment(
    db_session: Session, ticket: Ticket
):
    """The hold has to have an honest way out, and on this ticket it has none.

    `amend_with_built_surface` RAISES when there is no record to amend (R8), and
    the `ui-design` stage can be skipped. So a hold that fires on an absent
    record asks the lane for something no tool can give it — the outage shape
    `missing_visual_qa_result` is already corrected for once. The design stage's
    own check is what holds a UI ticket that recorded nothing.
    """
    _record(db_session, ticket)

    held = _lane_held(db_session, ticket)

    assert "built_surface" not in held, held


def test_the_amendment_hold_is_scoped_to_the_visual_lane(db_session: Session, ticket: Ticket):
    """The scoping this module tests hardest, asserted for the new hold too.

    The other three lanes read no design record and take no capture; charging
    them with an amendment is three honest passes turned into three rework
    rounds on every review stage in every product workspace.
    """
    _record_a_surface(db_session, ticket)
    _record(db_session, ticket)

    for agent_id in OTHER_LANES:
        assert missing_visual_qa_result(db_session, ticket, agent_id=agent_id) == "", agent_id


# ---- the lane reaches the record through one writer and sends no design field --------


def test_recording_a_captured_result_with_a_built_block_amends_the_design_record(
    db_session: Session, ticket: Ticket
):
    """R10's other half: the lane's own tool is how the amendment happens.

    A `built_surface` the lane can validate but not SEND is a hold with no way
    out, the same defect as a model field the tool's schema omits.
    """
    _record_a_surface(db_session, ticket)

    _record(db_session, ticket, built_surface=dict(_BUILT))

    amended = latest_ux_answers(db_session, ticket)
    assert amended.built_surface is not None
    assert amended.revision == 1
    assert _lane_held(db_session, ticket) == ""


def test_the_amendment_leaves_the_design_fields_the_design_stage_wrote(
    db_session: Session, ticket: Ticket
):
    """R8 seen from the lane's side: the record it reports on is unchanged."""
    _record_a_surface(db_session, ticket)

    _record(db_session, ticket, built_surface=dict(_BUILT))

    amended = latest_ux_answers(db_session, ticket)
    assert amended.primary_target == "client/src/pages/CardEditor.tsx"
    assert amended.mode is ux_answers.SurfaceMode.OPERATE
    assert amended.signature_move == ["the layer panel's depth shading"]


@pytest.mark.parametrize(
    "field",
    [
        "question",
        "primary_target",
        "related_targets",
        "mode",
        "signature_move",
        "standard_components",
        "global_system_effect",
        "global_system_note",
        "revision",
    ],
)
def test_the_lane_sending_a_design_field_with_its_built_block_is_refused(
    db_session: Session, ticket: Ticket, field: str
):
    """R10's last clause, one parametrisation per field a lane might reach for.

    `ux_answers` is a writer-owned reserved kind precisely so the agent a reader
    judges cannot mint the row that satisfies it. The lane legitimately writes
    that kind now, so the thing standing between it and editing its own contract
    is that its door takes no design field — asserted per field rather than
    once, because a schema that leaks one leaks exactly one.
    """
    _record_a_surface(db_session, ticket)

    with pytest.raises(ValueError):
        _record(db_session, ticket, built_surface=dict(_BUILT), **{field: "forged"})


def test_a_foreign_argument_is_refused_with_the_guidance_that_names_where_it_belongs(
    db_session: Session, ticket: Ticket
):
    """AC10(b) of lg-carry-product-2941, pinned by no test before it.

    The parametrised test above asserts only `ValueError`, and the args model's
    inherited `extra="forbid"` refuses a foreign argument with "Extra inputs are
    not permitted" — which satisfies that test while losing the three things the
    curated refusal tells the lane: which argument it sent, that the as-built
    block is `built_surface`, and that every design field belongs to the design
    stage's own tool. A refusal the lane cannot act on costs it a whole round.
    """
    _record_a_surface(db_session, ticket)

    with pytest.raises(ValueError) as caught:
        _record(db_session, ticket, built_surface=dict(_BUILT), mode="operate")

    refusal = str(caught.value)
    assert ticket.external_id in refusal, refusal
    assert "mode" in refusal, refusal
    assert "built_surface" in refusal, refusal
    assert "loregarden_record_ux_answers" in refusal, refusal


def test_a_refused_amendment_stores_neither_the_amendment_nor_the_verdict(
    db_session: Session, ticket: Ticket
):
    """AC10(a). The in-handler refusal that looks redundant once validation moved
    into `run_operation`, and is not.

    The operate-buildability rule reads the design output's `mode` and the built
    block TOGETHER, so it can only fail where the two meet — inside
    `amend_with_built_surface`. It is raised BEFORE the verdict artifact is
    attached, so a refused amendment leaves neither row: an implementer who
    moves the attach above the amend, or drops the re-raise, passes every other
    test in this module and leaves a verdict whose amendment never landed.
    """
    _record_a_surface(db_session, ticket)
    built = {key: value for key, value in _BUILT.items() if key != "standard_components_only"}

    with pytest.raises(ValueError) as caught:
        _record(db_session, ticket, built_surface=built)

    refusal = str(caught.value)
    assert refusal.startswith(f"Visual QA result for {ticket.external_id} not recorded: "), refusal
    assert "standard_components_only" in refusal, refusal
    assert latest_visual_qa_result(db_session, ticket) is None, "no verdict row"
    amended = latest_ux_answers(db_session, ticket)
    assert amended is not None and amended.built_surface is None, "no amendment row"
    assert amended.revision == 0


def test_no_design_field_appears_in_the_visual_lanes_tool_schema():
    """The static half of the same rule, which no payload test can reach.

    A field absent from `inputSchema` is a field the lane is never told it may
    send. This is the assertion that fails if someone adds `mode` to the visual
    tool "for convenience".
    """
    schema = operation_tool_schema(RECORD_TOOL)["properties"]
    design_fields = {
        "question",
        "action",
        "real_data",
        "no_change_reason",
        "primary_target",
        "related_targets",
        "mode",
        "signature_move",
        "standard_components",
        "global_system_effect",
        "global_system_note",
        "state_copy",
        "error_state",
        "thresholds",
        "tie_breaks",
        "revision",
    }

    assert design_fields.isdisjoint(schema), sorted(design_fields & set(schema))
    assert "built_surface" in schema, "the lane must be able to send what it is held to"


# =====================================================================================
# lg-carry-product-2946: the evidence requirement opens the store, not just the shape.
# =====================================================================================

#: Three distinct ids, so each field can be the only one missing. The record's
#: evidence list and its two `Capture` sides are three separate places a
#: fabricated id can hide, and a check wired to one of them passes a test
#: written against another.
EVIDENCE_ONLY_ID = "c" * 32 + ".png"
#: The two sides, reused from the canonical payload.
SIDE_IDS = ("a" * 32 + ".png", "b" * 32 + ".png")
ALL_IDS = (EVIDENCE_ONLY_ID, *SIDE_IDS)

#: Which field each id reaches the record through, for the AC1 parametrisation.
ID_FIELDS = {
    EVIDENCE_ONLY_ID: "evidence_capture_ids",
    SIDE_IDS[0]: "reference.capture_id",
    SIDE_IDS[1]: "implementation.capture_id",
}


def _record_citing_three(session: Session, ticket: Ticket, *, stored: tuple[str, ...], **overrides):
    """A conforming captured record naming all three ids, with ``stored`` written.

    The record is identical in every case; only the STORE differs. That is the
    whole of this ticket: the record cannot tell you which of its ids anybody
    can open.
    """
    _store_captures(ticket, *stored)
    return _record(
        session,
        ticket,
        store_evidence=False,
        evidence_capture_ids=[EVIDENCE_ONLY_ID],
        **overrides,
    )


# ---- AC1: the hold fires on evidence nothing wrote -----------------------------------


@pytest.mark.parametrize("missing", ALL_IDS, ids=list(ID_FIELDS.values()))
def test_a_capture_id_no_file_answers_holds_the_lane(
    db_session: Session, ticket: Ticket, missing: str
):
    """AC1, once per field the ids arrive through.

    Parametrised rather than written once because a check wired into
    `evidence_capture_ids` alone passes the single-field version of this test
    and leaves both dimensioned captures — the two the fidelity claim is ABOUT
    — pointing at nothing. The other two ids are stored, so the hold cannot be
    passing for the generic "no record" reason.
    """
    present = tuple(stored for stored in ALL_IDS if stored != missing)
    _record_citing_three(db_session, ticket, stored=present)

    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert held, f"{ID_FIELDS[missing]} names an id nothing wrote"
    assert missing in held, held


@pytest.mark.parametrize("missing", ALL_IDS, ids=list(ID_FIELDS.values()))
def test_the_lanes_claimed_pass_comes_back_needs_rework(
    db_session: Session, ticket: Ticket, missing: str
):
    """AC1's consequence, through the verdict the stage actually reads.

    `missing_visual_qa_result` returning a string is only half the mechanism:
    `collect_signals` has to fold it in. Asserted separately so a hold that is
    computed and dropped cannot read as green.
    """
    present = tuple(stored for stored in ALL_IDS if stored != missing)
    _record_citing_three(db_session, ticket, stored=present)

    verdict = _lane_verdict(db_session, ticket, VISUAL_QA_AGENT_ID)

    assert verdict.status is StageReportStatus.NEEDS_REWORK
    detail = " ".join(item.detail for item in verdict.unresolved)
    assert missing in detail, detail


def test_the_hold_names_only_the_ids_nothing_answers(db_session: Session, ticket: Ticket):
    """Kills the implementation that lists every id it checked.

    A detail naming all three sends the lane to re-attach two screenshots that
    are already stored, and the next reader cannot tell which one was the
    fault. One rework round per id the message is wrong about.
    """
    _record_citing_three(db_session, ticket, stored=SIDE_IDS)

    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert EVIDENCE_ONLY_ID in held, held
    for present in SIDE_IDS:
        assert present not in held, held


@pytest.mark.parametrize("outcome", [VisualQaOutcome.PASS, VisualQaOutcome.FINDINGS])
def test_both_captured_outcomes_are_checked(
    db_session: Session, ticket: Ticket, outcome: VisualQaOutcome
):
    """`captured` is "not not_captured". A check written as
    `outcome is VisualQaOutcome.PASS` passes every other test here and lets
    every `findings` verdict cite evidence nobody can open — the verdict whose
    evidence matters most, because somebody is about to act on it."""
    _record_citing_three(db_session, ticket, stored=(), outcome=outcome)

    assert missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)


# ---- AC2: the hold goes through the PER-TICKET store ---------------------------------


def test_a_capture_stored_flat_at_the_store_root_is_still_missing(
    db_session: Session, ticket: Ticket
):
    """AC2's mechanism, and the mutation that matters most on this ticket.

    The store is `captures_root()/<ticket.id>/<capture_id>`
    (`review_kit._store_capture`). The fix the ticket ORIGINALLY prescribed
    resolved `captures_root()/<capture_id>`, which measured 188/188 live ids
    missing — a hold every honest record can never clear. A flat
    implementation passes this file's negative tests and fails here and at
    AC3's positive test, which is the pair that tells the two apart.
    """
    (captures_root()).mkdir(parents=True, exist_ok=True)
    for capture_id in ALL_IDS:
        (captures_root() / capture_id).write_bytes(PNG)
    _record_citing_three(db_session, ticket, stored=())

    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert held, "a capture at the store's root is not this ticket's capture"
    for capture_id in ALL_IDS:
        assert capture_id in held, held


def test_a_capture_stored_under_another_ticket_is_still_missing(
    db_session: Session, ticket: Ticket
):
    """One ticket's evidence is not another's, through the hold this time.

    Kills an implementation that searches the store rather than asking
    `capture_exists` for this ticket.
    """
    other = captures_root() / str(uuid4())
    other.mkdir(parents=True)
    (other / EVIDENCE_ONLY_ID).write_bytes(PNG)
    _record_citing_three(db_session, ticket, stored=SIDE_IDS)

    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert EVIDENCE_ONLY_ID in held, held


# ---- AC3: a record whose captures are all there is not held --------------------------


def test_a_record_whose_every_capture_is_stored_is_not_held(db_session: Session, ticket: Ticket):
    """AC3, mandatory rather than optional: the ONLY test that fails under the
    flat store the ticket originally prescribed.

    Without it the suite is green against a hold that no honest record can ever
    clear, which is the failure this module's own docstring names — a hold with
    no honest way out is not a standard, it is an outage.
    """
    _record_citing_three(db_session, ticket, stored=ALL_IDS)

    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert held == "" or not [cited for cited in ALL_IDS if cited in held], held
    assert _lane_verdict(db_session, ticket, VISUAL_QA_AGENT_ID).status is StageReportStatus.PASS


def test_the_canonical_record_the_rest_of_this_module_uses_is_not_held(
    db_session: Session, ticket: Ticket
):
    """The same guarantee for `_record`'s default, which every earlier test in
    this file relies on. A new hold that fired here would turn the eleven
    existing holds' way out into no way out at all."""
    _record(db_session, ticket)

    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert held == "", held


# ---- AC4: validation stays pure ------------------------------------------------------


def test_a_record_whose_captures_were_pruned_still_validates(db_session: Session, ticket: Ticket):
    """AC4's behavioural half, and the reason the check is not a validator.

    `latest_visual_qa_result` RAISES on a record that no longer validates. An
    existence check inside a validator would therefore convert an honest past
    record into a raise the day its captures are pruned: the verdict becomes
    unreadable instead of held, and the lane is told its record is malformed
    rather than that its screenshots are gone.
    """
    _record(db_session, ticket)
    for capture_id in capture_ids_cited(_payload()):
        (captures_root() / ticket.id / capture_id).unlink()

    stored = latest_visual_qa_result(db_session, ticket)

    assert stored is not None, "a pruned store must not make a recorded verdict unreadable"
    assert stored.outcome is VisualQaOutcome.PASS
    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)
    assert held, "the pruned captures are reported as a hold instead"
    assert "no longer validates" not in held, held


def test_the_recording_tool_still_accepts_a_record_whose_captures_are_absent(
    db_session: Session, ticket: Ticket
):
    """The write path is untouched (AC4, and the ticket's out-of-scope list).

    The check runs at read time, in the hold. A refusal at write time would
    also be a refusal for a lane whose attach and record arrive in the other
    order, and it would move the existence question into the validator this
    criterion keeps it out of.
    """
    _record(db_session, ticket, store_evidence=False)

    assert latest_visual_qa_result(db_session, ticket) is not None


# ---- AC5: an absent optional capture side is skipped, never dereferenced -------------


def _not_claimed_payload(**overrides) -> dict:
    """A CAPTURED record with no fidelity claim: both `Capture` sides absent."""
    return {
        "reference": None,
        "implementation": None,
        "fidelity": FidelityClaim.NOT_CLAIMED,
        "compared_regions": [],
        "evidence_capture_ids": [EVIDENCE_ONLY_ID],
        **overrides,
    }


def test_a_record_with_no_fidelity_claim_is_checked_on_its_evidence_alone(
    db_session: Session, ticket: Ticket
):
    """AC5. `reference` and `implementation` are None here, so an
    implementation that reads `result.reference.capture_id` raises
    `AttributeError` INSIDE a verdict — a lane held by a crash, with no detail
    naming anything."""
    _record(db_session, ticket, store_evidence=False, **_not_claimed_payload())

    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert EVIDENCE_ONLY_ID in held, held


def test_a_record_with_no_fidelity_claim_and_its_evidence_stored_is_not_held(
    db_session: Session, ticket: Ticket
):
    """The same shape's way out: the absent sides are skipped, not counted missing."""
    _store_captures(ticket, EVIDENCE_ONLY_ID)
    _record(db_session, ticket, store_evidence=False, **_not_claimed_payload())

    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert held == "", held


def test_a_not_captured_record_raises_nothing_and_keeps_its_own_hold(
    db_session: Session, ticket: Ticket
):
    """AC5's other shape. A `not_captured` carries no captures at all and is
    answered by an earlier branch; this asserts the new check cannot reach it
    and crash on the absent sides."""
    _record_not_captured(db_session, ticket, [".loregarden/review.yaml"])

    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert held, "a non-capture keeps its own hold"
    assert ".loregarden/review.yaml" in held, held


# ---- AC6: where the new check sits among the others ----------------------------------


def test_an_unresolvable_instance_template_is_reported_before_the_missing_evidence(
    db_session: Session, ticket: Ticket
):
    """AC6's first half. A record that breaks the older rule must be told about
    THAT: a lane sent to re-attach screenshots for a record whose template does
    not resolve spends a round and comes back to the same wall."""
    _record_citing_three(
        db_session, ticket, stored=(), instance_template="tinkercg/not-declared-anywhere"
    )

    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert "tinkercg/not-declared-anywhere" in held, held
    for capture_id in ALL_IDS:
        assert capture_id not in held, held


def test_the_missing_evidence_is_reported_before_the_amendment_is_owed(
    db_session: Session, ticket: Ticket
):
    """AC6's second half, which `_amendment_owed`'s own docstring states as a
    rule: do not send the lane to amend a record whose more basic fault went
    unsaid for a round.

    The surface record here owes its `built_surface`, so both holds are live.
    """
    _record_a_surface(db_session, ticket)
    _record_citing_three(db_session, ticket, stored=())

    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert EVIDENCE_ONLY_ID in held, held
    assert "built_surface" not in held, held


def test_an_amendment_is_still_owed_once_the_evidence_is_there(db_session: Session, ticket: Ticket):
    """The ordering is a sequence, not a replacement. Kills an implementation
    that returns the evidence hold unconditionally and never reaches
    `_amendment_owed` again."""
    _record_a_surface(db_session, ticket)
    _record_citing_three(db_session, ticket, stored=ALL_IDS)

    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert "built_surface" in held, held


# ---- AC7: the other three lanes are unaffected ---------------------------------------


@pytest.mark.parametrize("agent_id", OTHER_LANES)
def test_the_other_three_lanes_are_not_charged_with_a_missing_capture(
    db_session: Session, ticket: Ticket, agent_id: str
):
    """AC7, per lane. A reviewer that starts no browser attaches no screenshot,
    so a check written without the agent scoping turns three honest passes into
    three rework rounds on every review stage in every product workspace."""
    _record_citing_three(db_session, ticket, stored=())

    assert missing_visual_qa_result(db_session, ticket, agent_id=agent_id) == "", agent_id
    assert _lane_verdict(db_session, ticket, agent_id).status is StageReportStatus.PASS


# ---- AC9: the hold's copy ------------------------------------------------------------


def test_the_hold_names_the_ticket_the_ids_and_both_tools(db_session: Session, ticket: Ticket):
    """AC9. Two tools, because they are two different acts: nothing stores a
    capture except an attach with a review-kit screenshots block, and nothing
    re-records the verdict except the lane's own record tool. A hold naming
    only the second asks the lane to re-record ids that still answer to
    nothing.
    """
    _record_citing_three(db_session, ticket, stored=())

    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert ticket.external_id in held, held
    assert EVIDENCE_ONLY_ID in held, held
    assert McpTool.ATTACH_EVIDENCE.value in held, held
    assert RECORD_TOOL in held, held


def test_the_hold_does_not_recite_the_workspace_declarations(db_session: Session, ticket: Ticket):
    """AC9's wording model is `_amendment_owed`, not `_hold`.

    `_hold` appends what the workspace declares and is missing, which answers
    "the lane had nothing to drive". This hold's answer is "the record points
    at bytes that are not there", and a workspace-declarations clause here
    would send the lane to commit an instances.yaml it already has.
    """
    _record_citing_three(db_session, ticket, stored=())

    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert EVIDENCE_ONLY_ID in held, held
    assert "declares" not in held, held
    assert "instances.yaml" not in held, held


# ---- AC10: every missing id, with no truncation --------------------------------------


def test_two_missing_ids_are_both_named(db_session: Session, ticket: Ticket):
    """AC10's named case. A detail that stops at the first id costs one rework
    round per id it hid."""
    _record_citing_three(db_session, ticket, stored=(SIDE_IDS[0],))

    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert EVIDENCE_ONLY_ID in held, held
    assert SIDE_IDS[1] in held, held


def test_the_largest_realistic_record_lists_every_missing_id(db_session: Session, ticket: Ticket):
    """AC10 at the measured ceiling: 15 distinct ids is the largest single live
    record (34 `visual_qa_result` artifacts, 25 carrying ids, 188 distinct ids,
    read-only on the live database 2026-12-07).

    All 15 named is about 540 characters, shorter than the holds already in
    this module — so a cap, or an "and N more", would be hiding ids for no
    saving. Fifteen rather than two because a cap is usually written at 5 or
    10 and a two-id test cannot see it.
    """
    many = [f"{index:032x}.png" for index in range(15)]
    _store_captures(ticket, *SIDE_IDS)
    _record(db_session, ticket, store_evidence=False, evidence_capture_ids=many)

    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    for capture_id in many:
        assert capture_id in held, f"{capture_id} was not named: {held}"
    assert "more" not in held.lower(), held


def test_the_same_record_gets_the_same_hold_twice(db_session: Session, ticket: Ticket):
    """Determinism, which a set-ordered id list quietly breaks. The detail is
    read back by whoever opens the ticket's blocking issues, and a message that
    reorders between verdicts reads as a changing fault."""
    _record_citing_three(db_session, ticket, stored=())

    first = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)
    second = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert first, "nothing to be deterministic about otherwise"
    assert first == second, (first, second)


def test_a_captured_verdict_on_a_no_surface_ticket_is_still_judged_on_its_evidence(
    db_session: Session, ticket: Ticket
):
    """The exemption covers "nobody looked", never a verdict — the agreement
    this module already keeps for every other hold.

    The weakness: a check placed on the far side of `_no_user_facing_surface`
    would let a lane that recorded a captured pass citing invented ids through
    on every backend-only ticket, which is most tickets. A verdict is judged on
    what it claims, whatever the design stage said about the surface.
    """
    _record_no_visible_change(db_session, ticket)
    _record_citing_three(db_session, ticket, stored=())

    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert EVIDENCE_ONLY_ID in held, held


# =====================================================================================
# AC12: the capture-bearing field list is pinned against the model.
# =====================================================================================
#
# The defect this ticket closes was a capture id nobody opened. The way it comes
# BACK is by addition: a thirteenth field arrives on `VisualQaResult` carrying a
# capture id, `_missing_evidence` keeps reading the three it knows, and every
# test above still passes — because every test above names its own ids. The new
# field's ids are shape-checked and never opened, which is exactly where this
# ticket started.
#
# So the enumeration at the call site stays explicit (AC12 rejects replacing it
# with an annotation walk inside the hold: the verdict's coverage must be
# readable where the verdict is written), and the guard lives here instead,
# derived from the model two ways that have to agree.

#: The capture-bearing fields at HEAD. Written down so the pin fails LOUDLY on a
#: model change rather than quietly agreeing with whatever the model now says:
#: a test that only compares the derivation with the hold would pass if a field
#: were added to both and would never be read again.
CAPTURE_BEARING_AT_HEAD = frozenset({"reference", "implementation", "evidence_capture_ids"})

#: Fields the hold is right NOT to read, asserted by name. `not_captured` is the
#: trap in the derivation (see `_capture_bearing_fields`); the other two are
#: ordinary fields, and they kill the vacuous oracle that answers "all of them".
NOT_CAPTURE_BEARING = ("not_captured", "outcome", "viewports")


def _capture_bearing_fields(model: type[VisualQaResult]) -> frozenset[str]:
    """Every field of ``model`` that can carry a capture id, from its annotations.

    Two shapes, because the model has two: an optional `Capture` side, and a
    `list[str]` whose name ends `_capture_ids`. Derived rather than listed, which
    is the whole point of this half — a second hand-written list would drift in
    lockstep with the first and prove nothing.

    `not_captured: NotCaptured | None` must NOT match, and it is the specific
    wrong turn available here: "Capture" is a substring of "NotCaptured", so a
    derivation written against the annotation's *text* reports a field the hold
    is right to ignore and the pin goes red against correct code. Matching is on
    the TYPE.
    """
    bearing = set()
    for name, field in model.model_fields.items():
        annotation = field.annotation
        if annotation is Capture or Capture in get_args(annotation):
            bearing.add(name)
        elif name.endswith("_capture_ids") and get_origin(annotation) is list:
            bearing.add(name)
    return frozenset(bearing)


def _fields_the_hold_reads(model: type[VisualQaResult] = VisualQaResult) -> frozenset[str]:
    """Which of ``model``'s fields `_missing_evidence` actually dereferences.

    Read out of the source rather than by instrumenting a call, because a call
    only tells you what one record's shape reached: a field read behind
    `if side is not None` is invisible on a record that leaves it unset, and a
    record that sets everything cannot distinguish "read" from "read and
    discarded". The attribute accesses on `result` are the enumeration AC12
    keeps explicit, so they are what the pin compares.
    """
    tree = ast.parse(textwrap.dedent(inspect.getsource(visual_qa_result_module._missing_evidence)))
    return frozenset(
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "result"
        and node.attr in model.model_fields
    )


def _unchecked_capture_fields(model: type[VisualQaResult]) -> frozenset[str]:
    """Capture-bearing fields of ``model`` that the hold never opens."""
    return _capture_bearing_fields(model) - _fields_the_hold_reads(model)


def _pin_failure(model: type[VisualQaResult]) -> str:
    """The message the pin fails with, naming the fields nobody opens.

    A bare `assert derived == read` names neither side on failure, and the next
    reader's first question is which field it is. AC12 asks for the name.
    """
    unchecked = sorted(_unchecked_capture_fields(model))
    if not unchecked:
        return ""
    return (
        f"{model.__name__} carries capture ids in {', '.join(unchecked)}, which "
        "services/visual_qa_result._missing_evidence never opens: those ids are "
        "shape-checked and never read back, which is the defect "
        "lg-carry-product-2946 closed. Add the field to the enumeration in "
        "`_missing_evidence` and give it a test above."
    )


class _ResultWithAnotherSide(VisualQaResult):
    """The drift, as a subclass: a fourth capture-bearing field, unwired.

    A subclass and not an edit to the shipped model, per AC12 — a test that
    mutated `VisualQaResult.model_fields` in place would leak into every other
    test in the session, and one that edited the model would be a behaviour
    change dressed as a guard.
    """

    second_pass: Capture | None = None


class _ResultWithAnotherList(VisualQaResult):
    """The same drift through the other shape the derivation has to see."""

    extra_capture_ids: list[str] = []


def test_the_hold_opens_every_capture_bearing_field_the_model_has():
    """AC12. The two readings of the model agree, and both agree with HEAD.

    Three assertions and not one: the derivation pinned against the written-down
    set kills a derivation that silently stopped matching anything, the hold's
    reading pinned against the same set kills an enumeration that lost a field,
    and the difference is what the guard actually reports.
    """
    derived = _capture_bearing_fields(VisualQaResult)
    read = _fields_the_hold_reads()

    # The named message first: on a field added to the model and not the hold,
    # this is the assertion whose text says which field and what to do, and a
    # bare set comparison firing ahead of it would bury that.
    assert not _unchecked_capture_fields(VisualQaResult), _pin_failure(VisualQaResult)
    assert derived == CAPTURE_BEARING_AT_HEAD, derived
    assert read == CAPTURE_BEARING_AT_HEAD, read


@pytest.mark.parametrize("field_name", NOT_CAPTURE_BEARING)
def test_neither_reading_claims_a_field_that_carries_no_capture(field_name: str):
    """Kills the two oracles that pass by answering "everything".

    A derivation matching on the annotation's text reports `not_captured`
    (because "Capture" is inside "NotCaptured") and the pin fails against
    correct code; a hold-reading that returns the whole of `model_fields`
    reports nothing missing however much drifts. Both are caught by naming
    fields that must appear in neither answer.
    """
    assert field_name in VisualQaResult.model_fields, "the field name itself has gone stale"
    assert field_name not in _capture_bearing_fields(VisualQaResult)
    assert field_name not in _fields_the_hold_reads()


@pytest.mark.parametrize(
    ("model", "added"),
    [
        (_ResultWithAnotherSide, "second_pass"),
        (_ResultWithAnotherList, "extra_capture_ids"),
    ],
    ids=["a Capture side", "a _capture_ids list"],
)
def test_the_pin_fails_and_names_a_capture_bearing_field_added_to_the_model_only(
    model: type[VisualQaResult], added: str
):
    """The guard is demonstrated firing, because a guard that cannot fail is worse
    than none — and once per shape, since a derivation wired to one of them
    passes the other's version of this test.

    `added` is capture-bearing and unwired, so it must show up in the difference
    AND in the message; the three fields the hold does read must not, or the
    report sends the next reader to re-check code that is correct.
    """
    assert added in _capture_bearing_fields(model)
    assert _unchecked_capture_fields(model) == {added}

    message = _pin_failure(model)

    assert added in message, message
    for correct in CAPTURE_BEARING_AT_HEAD:
        assert correct not in message, message


def test_the_hold_reads_no_field_the_model_does_not_have(db_session: Session, ticket: Ticket):
    """The pin's own blind spot: the AST reading filters by `model_fields`, so an
    enumeration naming a field that no longer exists would be dropped silently
    and the hold would raise at verdict time instead.

    Asserted twice over — the names are a subset of the model's fields, and the
    hold actually runs over a real record without raising.
    """
    assert _fields_the_hold_reads() <= frozenset(VisualQaResult.model_fields)

    _record_citing_three(db_session, ticket, stored=())

    assert missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)


def test_the_missing_ids_are_listed_in_the_order_the_record_carries_them(
    db_session: Session, ticket: Ticket
):
    """Kills the mutant the two-call determinism test above cannot see.

    A `set(cited)` in place of the order-preserving dedup is stable WITHIN one
    process, so asking for the same hold twice agrees with itself and the suite
    stays green — while two verdicts computed by different server processes
    disagree about the same record, and the detail is persisted as a blocking
    issue somebody compares. The record's own order (evidence, then reference,
    then implementation) is the only reading that is stable across processes.
    """
    _record_citing_three(db_session, ticket, stored=())

    held = missing_visual_qa_result(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    positions = [held.index(capture_id) for capture_id in ALL_IDS]
    assert positions == sorted(positions), held


# =====================================================================================
# lg-carry-product-3292 AC4: adding a third review surface loosens no existing lane.
# =====================================================================================


def test_a_non_capture_from_a_workspace_that_declares_nothing_is_still_an_environment_fault(
    db_session: Session, ticket: Ticket
):
    """The half of `visual_qa_environment_fault` that must NOT move.

    lg-carry-product-3292 adds `VisualReviewSurface.TERMINAL` and replaces the
    two `is RENDERED_ASSET` comparisons with a question asked on the enum. The
    temptation while doing it is to widen the fault so an honest `not_captured`
    stops being the lane's own hold — which would release a review stage with
    nobody having looked, the one distinction this module exists to keep.

    So the genuine fault is pinned here, directly on the function rather than
    through the verdict: a workspace that declares no instance template really
    did give the lane nothing to drive, and that is the environment's fault,
    named with the file to commit and not sent back for rework.
    """
    _undeclare_instance(db_session, ticket)
    _record_not_captured(db_session, ticket, [".loregarden/instances.yaml"])

    fault = visual_qa_environment_fault(db_session, ticket, agent_id=VISUAL_QA_AGENT_ID)

    assert "tinkercg" in fault, fault
    assert ".loregarden/instances.yaml" in fault, fault
    assert "not sent back for rework" in fault, fault
