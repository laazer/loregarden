"""A review reject reaches the stage that produced the work it rejects.

Every judging lane runs the same settle: `admitted` decides whether the reject
stands, then `report_with_verdict` stamps the derived verdict, which may also be
holding the lane on something of its own (a missing visual QA record, an
unresolved ledger item). blob-sprite-studio-226 is the case these pin: visual
review rejected one sprite sheet and named `generate`, but its report carried no
blocking finding, so the reject did not stand; the pass it settled as was held
on the lane's own record, which sends the work back to the lane itself. The lane
then read its own redraw direction under "report pass again", re-filed the same
reject, and `generate` never ran.
"""

from __future__ import annotations

import pytest
from loregarden.models.domain import StageReportStatus, StageType, WorkflowStageDef
from loregarden.services.finding_bar import JUDGING_AGENTS, admitted, unadmitted_reason
from loregarden.services.stages.stage_report import Finding, StageReport
from loregarden.services.stages.stage_verdict import (
    VerdictSignal,
    derive_verdict,
    report_with_verdict,
)

BLOCKING = Finding(
    summary="idle v0005 paints the face in the suit's shade tone",
    blocking=True,
    trigger="render the idle sheet's south row",
    path="sprite preview -> idle v0005 frames 0-3",
    impact="the character strobes and does not read as one person",
    judgment="a judgment of a drawing; no test can show it",
)

#: Where each review lane sits and the stage whose work it judges. A parallel
#: review lens judges the implementer's diff; a single review stage in a product
#: workflow judges the stage that generated the asset.
_REVIEW = WorkflowStageDef(key="review", name="Review", stage_type=StageType.PARALLEL)
_VISUAL_REVIEW = WorkflowStageDef(key="visual-review", name="Visual review")
_VERIFY = WorkflowStageDef(key="verify", name="Verify", stage_type=StageType.VERIFY)
_GATE = WorkflowStageDef(key="gate", name="Gate", stage_type=StageType.GATE)

REVIEW_LANES = [
    *[(agent_id, _REVIEW, "implement") for agent_id in sorted(JUDGING_AGENTS)],
    ("visual_qa", _VISUAL_REVIEW, "generate"),
    # A workspace's own agent on a judging stage type is judged by the stage.
    ("custom_verifier", _VERIFY, "implement"),
    ("custom_gatekeeper", _GATE, "implement"),
]


def _reject(producer: str, findings: list[Finding]) -> StageReport:
    return StageReport(
        status=StageReportStatus.NEEDS_REWORK.value,
        confidence=0.9,
        reroute_to_stage=producer,
        reroute_context="Regenerate ONE sheet: idle.",
        findings=findings,
    )


def _settle(agent_id: str, stage: WorkflowStageDef, report: StageReport) -> StageReport:
    """The completion path's settle for a lane also held on a record of its own."""
    settled, _ = admitted(report, agent_id=agent_id, stage=stage)
    assert settled is not None
    verdict = derive_verdict(
        [
            VerdictSignal(
                source="claimed",
                item_key=f"report:{settled.status}",
                outcome=StageReportStatus(settled.status),
                producer_agent_id=agent_id,
                producer_stage_key=stage.key,
                is_claim=True,
            ),
            VerdictSignal(
                source="evidence",
                item_key="visual_qa_result missing",
                outcome=StageReportStatus.NEEDS_REWORK,
                producer_agent_id=agent_id,
                producer_stage_key=stage.key,
                detail="Call loregarden_record_visual_qa_result, then report pass again.",
            ),
        ]
    )
    return report_with_verdict(settled, verdict, current_stage=stage.key)


@pytest.mark.parametrize(("agent_id", "stage", "producer"), REVIEW_LANES)
def test_a_standing_reject_reroutes_to_its_producer_even_while_the_lane_is_held(
    agent_id, stage, producer
):
    settled = _settle(agent_id, stage, _reject(producer, [BLOCKING]))

    assert settled.status == StageReportStatus.NEEDS_REWORK.value
    assert settled.reroute_to_stage == producer


@pytest.mark.parametrize(("agent_id", "stage", "producer"), REVIEW_LANES)
def test_a_reject_that_did_not_stand_tells_the_held_lane_why(agent_id, stage, producer):
    settled = _settle(agent_id, stage, _reject(producer, []))

    # Held on the lane's own record, so it is the lane that runs again...
    assert settled.reroute_to_stage == stage.key
    # ...and it reads why its reject went nowhere, and where it had asked to go.
    context = settled.reroute_context or ""
    assert unadmitted_reason([]) in context
    assert f"'{producer}'" in context
    assert "Regenerate ONE sheet: idle." in context


def test_a_reject_that_did_not_stand_and_named_no_stage_says_so():
    report = StageReport(
        status=StageReportStatus.FAIL.value,
        confidence=0.9,
        reroute_to_stage=None,
        reroute_context="",
    )

    settled, reason = admitted(report, agent_id="visual_qa", stage=_VISUAL_REVIEW)

    assert settled is not None and settled.status == StageReportStatus.PASS.value
    assert settled.reroute_to_stage is None
    assert reason in (settled.reroute_context or "")
