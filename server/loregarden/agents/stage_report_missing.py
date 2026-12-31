"""The stage-report `Stop` hook's completeness check: a pass waits for what its stage must record.

A pass that left out a required handoff item, a piece of evidence, the UX answers or
the visual QA result is turned into rework by the verdict once the run has ended
(`stage_verdict.collect_signals`), and the stage starts again to write one record. In
the 30 days to 2026-12-30 that was most of the repeats at triage, ui-design and the
visual lane. The agent that did the work can write it in a minute, so the hook asks
while the turn is open, by the same rules and in the same words.
"""

from __future__ import annotations

from pathlib import Path

from loregarden.agents.stage_report_criteria import THEN, ledger
from loregarden.services.agent_group_runs import judged_stage_def
from loregarden.services.stages.stage_report import StageReport
from loregarden.services.stages.stage_verdict import unrecorded_for_pass
from loregarden.services.workflow_service import resolve_ticket_stages


def missing_records_refusal(db_path: Path, run_id: str, report: StageReport) -> str | None:
    """Why run ``run_id``'s pass cannot end the turn, or None when it can.

    A name the report waives is left to the verdict, which decides whether it may.
    """
    waived = {waiver.name for waiver in report.waivers}
    with ledger(db_path, run_id) as (session, run, ticket):
        _, stages = resolve_ticket_stages(session, ticket)
        stage = next((each for each in stages if each.key == run.stage_key), None)
        if stage is None:
            return None
        missing = [
            signal.detail or f"{signal.item_key}: {signal.remedy}"
            for signal in unrecorded_for_pass(
                session,
                ticket,
                report=report,
                stage_def=judged_stage_def(stages, stage, run=run),
                agent_id=run.agent_id,
            )
            if signal.item_key not in waived
        ]
    if not missing:
        return None
    listed = "\n".join(f"- {each}" for each in missing)
    return (
        f"Your pass leaves out what this stage has to record:\n{listed}\n\n"
        "Record each now. Only what is true: if the work behind one is not done, do it, or "
        f"report needs_rework and say what is left. Then {THEN}."
    )
