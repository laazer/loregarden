"""A review, verify or gate reject stands only on a finding that shows its defect.

A judging stage sent work back on anything it found concerning: the gatekeeper's
prompt told it to treat every ticket as not ready by default and to prefer
rework, and lg-agent-prompt-196 went back to implement nine times. CLAUDE.md
already says a reject needs a named unmet criterion and a defect no criterion
covers is filed and passed; nothing enforced it.

The bar, from Festival's review loops (findings per round converged 6→2→1,
13→1, 4→0): a blocking finding states a reachable **trigger**, the execution
**path** from there to the defect, and the **impact** on a person using the
system. A `fail`/`needs_rework` report from a judging stage with no such finding
is not a reject: the stage proceeds as passed, and the history records why
(`reject_not_admitted`). A finding that does not block says where it went
(`FindingDisposition`) and is recorded (`findings_recorded`), never dropped.

A blocking finding also names a test that fails at the commit it rejects, or
says why no test can show the defect (`reject_tests`). The shape is checked
here, purely; running the test happens once per run, at completion, and the
outcome is on record, so a re-judged lane reads it back (`settled_as_recorded`).

Judging is decided by who ran (`JUDGING_AGENTS`) or the stage's type (verify,
gate). `admitted` is pure, so the parallel-stage reconciler can re-judge a lane
as often as it likes; `admit_run_report` records, once per run, at completion.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace

from loregarden.mcp.tool_ids import McpTool
from loregarden.models.domain import (
    AgentRun,
    DomainEvent,
    EventType,
    OrchestrationRun,
    RecheckStatus,
    StageReportStatus,
    StageType,
    Ticket,
    WorkflowStageDef,
)
from loregarden.models.domain.orchestrator_decisions import OrchestratorDecision
from loregarden.models.domain.provenance import Provenance
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.reject_tests import (
    RejectTestCheck,
    check_reject_tests,
    record_reject_tests,
    refuted_reason,
    standing,
)
from loregarden.services.stages.stage_report import Finding, StageReport, parse_stage_report
from loregarden.services.workflow_service import resolve_ticket_stages
from sqlmodel import Session, select

#: The agents whose reject must show its defect: the verifier, the gatekeepers,
#: and every review lens.
JUDGING_AGENTS = frozenset(
    {
        "verifier",
        "gatekeeper",
        "ac_gatekeeper",
        "architecture_reviewer",
        "static_qa",
        "security_reviewer",
        "gdscript_reviewer",
        "python_reviewer",
        "visual_qa",
    }
)

_JUDGING_STAGE_TYPES = frozenset({StageType.VERIFY, StageType.GATE})
_REJECTS = frozenset({StageReportStatus.FAIL, StageReportStatus.NEEDS_REWORK})


def is_judging(agent_id: str, stage: WorkflowStageDef | None) -> bool:
    return agent_id in JUDGING_AGENTS or (
        stage is not None and stage.stage_type in _JUDGING_STAGE_TYPES
    )


def unadmitted_reason(findings: list[Finding]) -> str:
    """Why these findings do not make a reject, or "" when one blocking finding is complete."""
    blocking = [finding for finding in findings if finding.blocking]
    if not blocking:
        return "it named no blocking finding"
    if any(not finding.missing_parts() for finding in blocking):
        return ""
    gaps = "; ".join(
        f"'{finding.summary or 'an unnamed finding'}' gives no {', '.join(finding.missing_parts())}"
        for finding in blocking
    )
    return f"no blocking finding was complete ({gaps})"


def admitted(
    report: StageReport | None, *, agent_id: str, stage: WorkflowStageDef | None
) -> tuple[StageReport | None, str]:
    """`report` as it settles the stage, and why its reject was not admitted ("" if it was).

    Only a judging stage's `fail`/`needs_rework` is examined. One that is not
    admitted settles as a pass: nothing to reroute to, no criteria named unmet.
    """
    if report is None or report.status not in _REJECTS or not is_judging(agent_id, stage):
        return report, ""
    reason = unadmitted_reason(report.findings)
    if not reason:
        return report, ""
    return _as_pass(report, reason), reason


def _as_pass(report: StageReport, reason: str) -> StageReport:
    """A reject that did not stand: a pass, with nothing to reroute to and no criteria unmet.

    The reject's own direction stays in ``reroute_context``, led by why it did
    not stand. A pass the verdict then holds goes back to this same lane, and
    that context is all the re-run reads: without the reason, the lane is handed
    its own redraw direction under "report pass again", re-files the same
    reject, and the work it named never reaches the stage that produced it
    (blob-sprite-studio-226 spent two visual-review rounds that way).
    """
    asked = report.reroute_to_stage
    went = f"did not go back to '{asked}'" if asked else "was not sent back"
    note = (
        f"Your {report.status} did not stand as a reject ({reason}), so it {went} and "
        "settled as a pass. To send this work back, report the reject again with what "
        "that reason says is missing."
    )
    existing = (report.reroute_context or "").strip()
    return replace(
        report,
        status=StageReportStatus.PASS.value,
        reroute_to_stage=None,
        reroute_to_agent=None,
        reroute_context=f"{note}\n\n{existing}" if existing else note,
        unmet_criteria=[],
    )


@dataclass(frozen=True)
class PriorFinding:
    """One blocking finding a review lane's last reject stood on, as a recheck round sees it.

    `id` (`P1`, `P2`, …) is how the prompt shows it and how the report answers it.
    """

    id: str
    finding: Finding


def recheck_answers(
    report: StageReport | None, priors: list[PriorFinding]
) -> list[tuple[PriorFinding, RecheckStatus, str]]:
    """Each prior finding with what the report said about it, and the reviewer's note."""
    answers = {recheck.id: recheck for recheck in report.rechecks} if report else {}
    rows = []
    for prior in priors:
        answer = answers.get(prior.id)
        if answer is None:
            rows.append((prior, RecheckStatus.UNANSWERED, ""))
        else:
            status = RecheckStatus.RESOLVED if answer.resolved else RecheckStatus.UNRESOLVED
            rows.append((prior, status, answer.note))
    return rows


def rechecked(
    report: StageReport | None, priors: list[PriorFinding]
) -> tuple[StageReport | None, str]:
    """`report` as it settles a recheck round, and why its reject was not admitted.

    A recheck round asks one question: did the rework resolve each prior
    finding? So a reject stands only when it names a prior finding unresolved;
    whatever the reviewer newly found is recorded as not blocking, never a new
    reject in this round. Pure, like `admitted`.
    """
    if report is None or not priors:
        return report, ""
    report = replace(
        report, findings=[replace(finding, blocking=False) for finding in report.findings]
    )
    if report.status not in _REJECTS:
        return report, ""
    if any(status is RecheckStatus.UNRESOLVED for _, status, _ in recheck_answers(report, priors)):
        return report, ""
    reason = "in a recheck round a reject names a prior finding unresolved, and it named none"
    return _as_pass(report, reason), reason


def settle_review(
    report: StageReport | None,
    *,
    agent_id: str,
    stage: WorkflowStageDef | None,
    priors: list[PriorFinding],
) -> tuple[StageReport | None, str]:
    """The bar a judging report meets: the recheck rule when it has prior findings, else `admitted`."""
    if priors:
        return rechecked(report, priors)
    return admitted(report, agent_id=agent_id, stage=stage)


@dataclass(frozen=True)
class StageRegistry:
    """Where a review finding's classifier is wired: the stage's own registration.

    A `SynthesizerRegistry` keyed by stage key, which is the stable id a review
    finding has. The stage's REGISTERED agent/skill entry, never the run's
    dispatched one: a run sent to a pinned agent would otherwise record who ran
    rather than where the classifier is wired, which is the thing the producer
    cannot answer about itself. A stage this registry does not know resolves to
    the empty string — the omission, recorded rather than invented.
    """

    stages: Mapping[str, WorkflowStageDef]

    def registered_at(self, synthesizer_id: str) -> str:
        stage = self.stages.get(synthesizer_id)
        if stage is None:
            return ""
        entry = ".".join(part for part in (stage.agent_id, stage.skill_name) if part)
        return f"workflow_stage.{stage.key}.{entry}" if entry else f"workflow_stage.{stage.key}"


def _stamped(finding: Finding, run: AgentRun | None, stage: WorkflowStageDef | None) -> Provenance:
    """The finding's provenance as the control plane can honestly state it.

    `inferred_by` keeps the agent's answer when it gave one — that is the field
    the agent-facing schema deliberately offers — and falls back to the run's
    agent. `confidence` is the agent's or absent. `registered_at` comes from
    the registry and OVERWRITES whatever the finding carried: a site that
    reached the dataclass by any route is a producer naming its own wiring.
    """
    carried = finding.provenance
    registry = StageRegistry({stage.key: stage} if stage is not None else {})
    key = stage.key if stage is not None else (run.stage_key if run is not None else "")
    return Provenance(
        inferred_by=(carried.inferred_by if carried and carried.inferred_by else "")
        or (run.agent_id if run is not None else ""),
        registered_at=registry.registered_at(key),
        confidence=carried.confidence if carried else None,
    )


def finding_record(finding: Finding, run: AgentRun | None, stage: WorkflowStageDef | None) -> dict:
    """A finding as the history's evidence carries it, provenance stamped at admission.

    `run` and `stage` are required, not defaulted: a default would let a caller
    that passed neither record a finding with no site at all, through the
    ordinary path nobody re-reads.
    """
    record = asdict(finding)
    record["disposition"] = finding.disposition.value if finding.disposition else None
    record["provenance"] = asdict(_stamped(finding, run, stage))
    return record


def _stage(session: Session, ticket: Ticket, stage_key: str) -> WorkflowStageDef | None:
    _, stages = resolve_ticket_stages(session, ticket)
    return next((stage for stage in stages if stage.key == stage_key), None)


#: The decisions this module records about one run.
_RUN_DECISIONS = frozenset(
    {
        OrchestratorDecision.REJECT_NOT_ADMITTED,
        OrchestratorDecision.FINDINGS_RECORDED,
        OrchestratorDecision.RECHECK_RECORDED,
        OrchestratorDecision.REJECT_TESTS_RECORDED,
    }
)


def _run_decisions(session: Session, run_id: str) -> list[dict]:
    events = session.exec(
        select(DomainEvent.payload_json)
        .where(DomainEvent.run_id == run_id)
        .where(DomainEvent.type == EventType.ORCHESTRATOR_DECISION)
    ).all()
    payloads = [json.loads(payload or "{}") for payload in events]
    return [payload for payload in payloads if payload.get("decision") in _RUN_DECISIONS]


def _already_recorded(session: Session, run: AgentRun) -> bool:
    """Whether a decision of this module is already on record for `run`.

    A run completes once, but a reattaching server can settle a run again;
    the record is kept to one.
    """
    return bool(_run_decisions(session, run.id))


def settled_as_recorded(
    session: Session, run_id: str, report: StageReport | None
) -> StageReport | None:
    """``report`` as its run's recorded decision settled it.

    The pure bar cannot run a test, so a lane re-judged after completion reads
    back what running them found: a reject not admitted is a pass, and a
    finding whose test was refuted does not block.
    """
    if report is None or report.status not in _REJECTS:
        return report
    for payload in _run_decisions(session, run_id):
        decision = payload.get("decision")
        if decision == OrchestratorDecision.REJECT_NOT_ADMITTED:
            # Decisions recorded before the reason was stored carry only the sentence.
            reason = payload.get("unadmitted_reason") or "its recorded decision did not admit it"
            return _as_pass(report, reason)
        if decision == OrchestratorDecision.REJECT_TESTS_RECORDED:
            refuted = {note.get("test") for note in payload.get("refuted") or []}
            return replace(
                report,
                findings=[
                    replace(f, blocking=False) if f.blocking and f.test in refuted else f
                    for f in report.findings
                ],
            )
    return report


def _orch_run_of(session: Session, run: AgentRun) -> OrchestrationRun | None:
    if not run.orchestration_run_id:
        return None
    return session.get(OrchestrationRun, run.orchestration_run_id)


def _test_bar(
    session: Session, ticket: Ticket, run: AgentRun, report: StageReport
) -> tuple[StageReport, RejectTestCheck, str]:
    """Run the tests ``report``'s blocking findings name: the report as it stands, and why not."""
    check = check_reject_tests(
        session, ticket, report.findings, orch_run=_orch_run_of(session, run)
    )
    findings = standing(report.findings, check)
    if unadmitted_reason(findings):
        reason = refuted_reason(check)
        return _as_pass(replace(report, findings=findings), reason), check, reason
    return replace(report, findings=findings), check, ""


def record_unadmitted_reject(
    session: Session,
    ticket: Ticket,
    *,
    agent_id: str,
    stage: WorkflowStageDef | None,
    run: AgentRun | None,
    claimed: str,
    reason: str,
    findings: list[Finding],
) -> None:
    """The stage and the run, not their ids: the findings recorded here carry
    provenance, and `finding_record` resolves it from both."""
    stage_key = stage.key if stage is not None else (run.stage_key if run is not None else "")
    record_orchestrator_decision(
        session,
        ticket,
        decision=OrchestratorDecision.REJECT_NOT_ADMITTED,
        stage_key=stage_key,
        run_id=run.id if run is not None else None,
        reason=(
            f"{agent_id} reported {claimed} on '{stage_key}', which is not a reject: {reason}. "
            "A blocking finding states its trigger, the path to the defect and the impact, "
            "and names a test failing at the rejected commit or why no test can show it; "
            "the stage proceeds as passed and its findings are on record."
        ),
        evidence={
            "claimed": claimed,
            "unadmitted_reason": reason,
            "findings": [finding_record(f, run, stage) for f in findings],
        },
    )


def admit_run_report(
    session: Session,
    ticket: Ticket,
    run: AgentRun,
    report: StageReport | None,
    *,
    priors: list[PriorFinding],
) -> StageReport | None:
    """`settle_review`, with the decision recorded once for `run`.

    Records `reject_not_admitted` when a reject did not stand, and
    `recheck_recorded` for a recheck round, else `findings_recorded` when the
    report carried findings that do not block.
    """
    if priors and report is not None:
        return _admit_recheck(
            session, ticket, run, report, priors, _stage(session, ticket, run.stage_key)
        )
    if report is None or not report.findings and report.status not in _REJECTS:
        return report
    stage = _stage(session, ticket, run.stage_key)
    if not is_judging(run.agent_id, stage):
        return report
    settled, reason = admitted(report, agent_id=run.agent_id, stage=stage)
    if _already_recorded(session, run):
        return settled_as_recorded(session, run.id, settled)
    if not reason and settled is not None and settled.status in _REJECTS:
        settled, check, reason = _test_bar(session, ticket, run, settled)
        if not reason:
            record_reject_tests(
                session,
                ticket,
                agent_id=run.agent_id,
                stage_key=run.stage_key,
                run_id=run.id,
                criteria=settled.unmet_criteria,
                check=check,
            )
    if reason:
        record_unadmitted_reject(
            session,
            ticket,
            agent_id=run.agent_id,
            stage=stage,
            run=run,
            claimed=report.status,
            reason=reason,
            findings=report.findings,
        )
        return settled
    non_blocking = [finding for finding in report.findings if not finding.blocking]
    if non_blocking:
        record_orchestrator_decision(
            session,
            ticket,
            decision=OrchestratorDecision.FINDINGS_RECORDED,
            stage_key=run.stage_key,
            run_id=run.id,
            reason=(
                f"{run.agent_id} recorded {len(non_blocking)} finding(s) on '{run.stage_key}' "
                "that do not block, each with where it went."
            ),
            evidence={"findings": [finding_record(f, run, stage) for f in non_blocking]},
        )
    return settled


def _admit_recheck(
    session: Session,
    ticket: Ticket,
    run: AgentRun,
    report: StageReport,
    priors: list[PriorFinding],
    stage: WorkflowStageDef | None,
) -> StageReport | None:
    settled, reason = rechecked(report, priors)
    if _already_recorded(session, run):
        return settled
    rows = recheck_answers(report, priors)
    counts = {status: sum(1 for _, s, _ in rows if s is status) for status in RecheckStatus}
    record_orchestrator_decision(
        session,
        ticket,
        decision=OrchestratorDecision.RECHECK_RECORDED,
        stage_key=run.stage_key,
        run_id=run.id,
        reason=(
            f"{run.agent_id} rechecked {len(rows)} prior finding(s) on '{run.stage_key}': "
            + ", ".join(f"{counts[status]} {status.value}" for status in RecheckStatus)
            + (
                f"; {len(report.findings)} new finding(s) recorded as not blocking."
                if report.findings
                else "."
            )
        ),
        evidence={
            "claimed": report.status,
            "rechecks": [
                {
                    "id": prior.id,
                    "summary": prior.finding.summary,
                    "status": status.value,
                    "note": note,
                }
                for prior, status, note in rows
            ],
            "new_findings": (
                [finding_record(f, run, stage) for f in settled.findings] if settled else []
            ),
        },
    )
    if reason:
        record_unadmitted_reject(
            session,
            ticket,
            agent_id=run.agent_id,
            stage=stage,
            run=run,
            claimed=report.status,
            reason=reason,
            findings=report.findings,
        )
    return settled


def reject_not_shown_message(check: RejectTestCheck, *, then: str) -> str:
    """What an agent whose reject's tests all pass is told, ending in what to do ``then``."""
    return (
        f"This reject does not stand: {refuted_reason(check)}. A blocking finding names "
        "a test that fails at this commit: write it so it reproduces the defect, run it "
        f"to watch it fail, and {then}. If no test can show the defect, say why in the "
        "finding's judgment instead. If the defect is not there, pass."
    )


class RejectNotShown(ValueError):
    """A judging agent's reject named tests, and none of them fails.

    A ValueError so both tool boundaries turn it into an ``isError`` result
    carrying this message, with nothing written, while the agent is still live
    to fix the test or pass.
    """


def refuse_unshown_reject(
    session: Session,
    ticket: Ticket,
    stage: WorkflowStageDef,
    run: AgentRun | None,
    *,
    outcome: str,
    findings: list[Finding] | None,
) -> None:
    """Raise when a reject's blocking findings stand only on tests that do not fail.

    The agent is the stage run's, else the stage's own, as `complete_stage` reads it.

    Only the tests are judged here. A reject whose findings are incomplete is
    `tool_outcome`'s, which settles it as a pass. A reject that stands has its
    tests recorded here, against the criteria its report block names if it
    printed one by now; completion then finds the record and runs nothing again.
    """
    agent_id = (run.agent_id if run else "") or stage.agent_id or ""
    if findings is None or outcome == StageReportStatus.PASS or not is_judging(agent_id, stage):
        return
    if unadmitted_reason(findings):
        return
    check = check_reject_tests(
        session, ticket, findings, orch_run=_orch_run_of(session, run) if run else None
    )
    if unadmitted_reason(standing(findings, check)):
        raise RejectNotShown(
            reject_not_shown_message(check, then=f"call {McpTool.COMPLETE_STAGE.value} again")
        )
    report = parse_stage_report(run.stdout or "") if run else None
    record_reject_tests(
        session,
        ticket,
        agent_id=agent_id,
        stage_key=stage.key,
        run_id=run.id if run else None,
        criteria=report.unmet_criteria if report else [],
        check=check,
    )


def tool_outcome(
    session: Session,
    ticket: Ticket,
    stage: WorkflowStageDef,
    run: AgentRun | None,
    *,
    agent_id: str,
    outcome: str,
    findings: list[Finding],
) -> str:
    """`outcome` of an agent's `complete_stage`, or a pass when its reject does not stand.

    The tool path's twin of `admit_run_report`: a judging agent's reject needs
    a complete blocking finding in the call's `findings`; one that has none is
    recorded and the stage completes as passed.
    """
    if outcome == StageReportStatus.PASS or not is_judging(agent_id, stage):
        return outcome
    reason = unadmitted_reason(findings)
    if not reason:
        return outcome
    record_unadmitted_reject(
        session,
        ticket,
        agent_id=agent_id,
        stage=stage,
        run=run,
        claimed="reject",
        reason=reason,
        findings=findings,
    )
    return StageReportStatus.PASS.value


def settle_stage_claim(
    session: Session,
    ticket: Ticket,
    stage: WorkflowStageDef,
    run: AgentRun | None,
    *,
    agent_id: str,
    outcome: str,
    findings: list[Finding] | None,
) -> tuple[StageReport | None, str]:
    """The run's report and the tool's `outcome`, each as it settles a `complete_stage`.

    `findings` is None for an internal caller (a person's inbox reject), whose
    outcome is not examined; an agent's call passes its list, empty or not.
    """
    report, _ = admitted(
        parse_stage_report(run.stdout or "") if run else None, agent_id=agent_id, stage=stage
    )
    if findings is not None:
        outcome = tool_outcome(
            session, ticket, stage, run, agent_id=agent_id, outcome=outcome, findings=findings
        )
    return report, outcome
