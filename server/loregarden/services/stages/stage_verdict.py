"""One pessimistic StageVerdict from live judgeable signals.

Last-written does not win. A claimed pass cannot override a more pessimistic
judgeable signal. Unjudgeable inputs are not signals. No Session in
``derive_verdict``; ``collect_signals`` is the only composer.
"""

from __future__ import annotations

import importlib.util
import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any

from loregarden.agents.registry import SPEC_AGENT_ID
from loregarden.models.domain import (
    BlockKind,
    EvidenceStatus,
    ReadEvidenceStatus,
    StageReportStatus,
    StageType,
    Ticket,
    WorkflowStageDef,
)
from loregarden.services.evidence import (
    has_evidence,
    non_passing_checks_now,
    resolve_head_sha,
)
from loregarden.services.fix_coverage import missing_fix_coverage
from loregarden.services.gates.gate_prep import missing_review_kit
from loregarden.services.handoff_store import latest_handoff_doc
from loregarden.services.operation_criteria import pending_operation_criteria
from loregarden.services.operator_questions import gate_hold_detail, is_gate_stage
from loregarden.services.read_evidence import latest_stage_run, stage_read_evidence
from loregarden.services.spec_snapshot import run_spec_drift, unsettled_criteria_detail
from loregarden.services.stages.stage_report import StageReport
from loregarden.services.studio_routing import is_agentless_stage, took_light_route
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.ux_answers import missing_ux_answers
from loregarden.services.visual_qa_result import (
    missing_visual_qa_result,
    visual_qa_environment_fault,
)
from loregarden.services.workflow_service import resolve_ticket_stages
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlmodel import Session

logger = logging.getLogger(__name__)

#: Rank among judgeable signals. Index is the rank; max wins.
_RANK: tuple[StageReportStatus, ...] = (
    StageReportStatus.PASS,
    StageReportStatus.NEEDS_REWORK,
    StageReportStatus.FAIL,
    StageReportStatus.BLOCKED,
)

_ROUTING_PASS = "pass"
_ROUTING_REJECT = "reject"

#: The unresolved name of a run's own report claim: `report:<status>`.
REPORT_CLAIM_PREFIX = "report:"
_TOOL_REJECT_NAME = "tool:reject"
_UNJUDGEABLE_EVIDENCE_NAME = "evidence:unjudgeable"
_UX_ANSWERS_NAME = "ux_answers missing"
_FIX_COVERAGE_NAME = "fix_coverage missing"
_REVIEW_KIT_NAME = "review_kit missing"
_VISUAL_QA_NAME = "visual_qa_result missing"
_OPERATION_CRITERIA_NAME = "operation_criteria pending"
_OPERATOR_QUESTIONS_NAME = "operator_questions unanswered"
#: A waiver in the run's report does not clear these: the signal is live, read
#: from the transcript on every derive, and a live signal sets the status.
_READ_NOTHING_NAME = "read:nothing"
_READ_NO_TOOLS_NAME = "read:no_tools"
#: A pass from a run whose ticket gained or reworded a criterion after it was
#: dispatched: it did not answer for the new text (`spec_snapshot`).
_SPEC_CRITERIA_CHANGED_NAME = "spec:criteria_changed"
# Same path handoff_writer uses. Copied rather than imported: handoff_writer
# imports orchestration_callbacks, which imports this module.
_GATE_MODULE_RELPATH = "ci/scripts/gates/handoff_validation_check.py"


class _HandoffItemStatus(StrEnum):
    """Stored handoff checklist status. Incomplete means anything else."""

    COMPLETE = "complete"


class _HandoffItem(BaseModel):
    """One checklist row from a stored handoff document."""

    model_config = ConfigDict(extra="ignore")

    item_key: str = ""
    status: str = ""
    required: bool = True


class _HandoffEnvelope(BaseModel):
    """The ``handoff`` object inside a stored handoff document."""

    model_config = ConfigDict(extra="ignore")

    from_agent: str = ""
    to_agent: str = ""
    checklist: list[_HandoffItem] = []


class _CatalogItem(BaseModel):
    """One pair-catalog entry from the workspace gate module."""

    model_config = ConfigDict(extra="ignore")

    item_key: str = ""
    required: bool = True


@dataclass(frozen=True)
class VerdictSignal:
    """One judgeable (or unjudgeable-required) input to ``derive_verdict``.

    ``outcome=None`` is unjudgeable-required: omitted from the max among
    judgeable, named on unresolved, and a claimed pass cannot win.
    Producer identity is stamped at collect; it does not affect rank.

    ``item_key`` is the stable name the ledger keys on; ``detail`` is what the
    agent is told to do about it, and only a signal that can say something
    actionable carries one. The two are separate because the ledger needs a name
    that never moves and the agent needs a sentence that names a tool.

    ``is_claim`` marks the run's own reported status, reflected back as a signal
    so it can be out-ranked. It is still ledger-visible, but it is never sent to
    the agent as something to resolve: the agent wrote it, and appending it to
    the rework feedback appended a line under the finding that said nothing.
    """

    source: str
    item_key: str
    outcome: StageReportStatus | None
    producer_agent_id: str = ""
    producer_stage_key: str = ""
    detail: str = ""
    is_claim: bool = False
    #: Who can clear a `blocked` signal, when the signal knows. Carried onto the
    #: report so the block is classified by it rather than guessed from prose.
    block_kind: BlockKind | None = None


@dataclass(frozen=True)
class UnresolvedItem:
    """A stable name for a live pessimistic input, and how to resolve it."""

    name: str
    producer_agent_id: str = ""
    producer_stage_key: str = ""
    detail: str = ""
    is_claim: bool = False

    def as_told_to_the_agent(self) -> str:
        """What the sent-back agent reads for this item, or "" when nothing.

        Its own claim says nothing it did not write. Everything else is named,
        and a signal that knows how to be resolved says so instead.
        """
        if self.is_claim:
            return ""
        return self.detail.strip() or self.name


@dataclass(frozen=True)
class StageVerdict:
    """The derived status and the live unresolved names that produced it."""

    status: StageReportStatus
    unresolved: tuple[UnresolvedItem, ...]
    #: The kind of the blocking signal that won, when it named one.
    block_kind: BlockKind | None = None

    def after_settle(self, remaining: tuple[UnresolvedItem, ...]) -> StageVerdict:
        """Keep settle's remaining names; a live PASS with names becomes NEEDS_REWORK."""
        if not remaining:
            return self
        status = (
            StageReportStatus.NEEDS_REWORK if self.status is StageReportStatus.PASS else self.status
        )
        return replace(self, status=status, unresolved=remaining)


@dataclass(frozen=True)
class StageCompletion:
    """What a `complete_stage` claimed, and what the derivation made of it."""

    claimed: StageReportStatus
    verdict: StageVerdict

    @property
    def accepted(self) -> bool:
        """Whether the claim stood: a pass derived PASS, a reject derived a send-back.

        A reject that derives BLOCKED did not stand either: the stage blocks
        instead of routing where the caller asked.
        """
        if self.claimed is StageReportStatus.PASS:
            return self.verdict.status is StageReportStatus.PASS
        return self.verdict.status in (StageReportStatus.NEEDS_REWORK, StageReportStatus.FAIL)


def claim_from_tool_outcome(outcome: str) -> StageReportStatus:
    """Map MCP ``pass|reject`` to a claim. Reject is needs_rework, not fail."""
    if outcome == StageReportStatus.PASS:
        return StageReportStatus.PASS
    return StageReportStatus.NEEDS_REWORK


def routing_outcome(verdict: StageVerdict) -> str:
    """The only vocab bridge into ``resolve_next_stage_key`` / ``apply_stage_route``.

    ``pass`` iff the derived status is PASS; everything else is ``reject``.
    Derived fail/needs_rework/blocked must never be threaded as a routing when.
    """
    if verdict.status is StageReportStatus.PASS:
        return _ROUTING_PASS
    return _ROUTING_REJECT


def handoff_expected_for(stage_def: WorkflowStageDef) -> bool:
    """Whether this stage is a finishing agent (not parallel, not agentless).

    Documents the parallel case for tests. A missing handoff row is still not a
    veto; a row that exists is always judged.
    """
    return stage_def.stage_type != StageType.PARALLEL and not is_agentless_stage(stage_def)


def derive_verdict(signals: Sequence[VerdictSignal] | Iterable[VerdictSignal]) -> StageVerdict:
    """Most pessimistic judgeable signal wins. Last-written does not.

    Unjudgeable-required (``outcome=None``) is omitted from the max. A claimed
    pass cannot win against it. Absence of every judgeable signal is not a pass.
    """
    collected = tuple(signals)
    judgeable = tuple(signal for signal in collected if signal.outcome is not None)
    unjudgeable = tuple(signal for signal in collected if signal.outcome is None)
    if not judgeable:
        status = StageReportStatus.NEEDS_REWORK
    else:
        status = max(judgeable, key=lambda signal: _RANK.index(signal.outcome)).outcome
        if status is StageReportStatus.PASS and unjudgeable:
            status = StageReportStatus.NEEDS_REWORK
    producers: dict[str, VerdictSignal] = {}
    for signal in collected:
        if signal.item_key and signal.outcome is not StageReportStatus.PASS:
            producers.setdefault(signal.item_key, signal)
    names = sorted(producers)
    unresolved = (
        ()
        if status is StageReportStatus.PASS
        else tuple(
            UnresolvedItem(
                name=name,
                producer_agent_id=producers[name].producer_agent_id,
                producer_stage_key=producers[name].producer_stage_key,
                detail=producers[name].detail,
                is_claim=producers[name].is_claim,
            )
            for name in names
        )
    )
    block_kind = next(
        (
            signal.block_kind
            for signal in judgeable
            if signal.outcome is StageReportStatus.BLOCKED and signal.block_kind is not None
        ),
        None,
    )
    if status is not StageReportStatus.BLOCKED:
        block_kind = None
    return StageVerdict(status=status, unresolved=unresolved, block_kind=block_kind)


def collect_signals(
    session: Session,
    ticket: Ticket,
    *,
    report: StageReport | None,
    tool_outcome: StageReportStatus | None,
    stage_def: WorkflowStageDef,
    handoff_expected: bool,
    agent_id: str,
) -> list[VerdictSignal]:
    """Assemble live judgeable signals. The only composer.

    ``handoff_expected`` documents the parallel case; a missing row is never a
    veto, even for a finishing agent. A row that exists is always judged.
    """
    _ = handoff_expected
    signals: list[VerdictSignal] = []
    signals.extend(
        _claimed_signals(report, tool_outcome, agent_id=agent_id, stage_key=stage_def.key)
    )
    signals.extend(_handoff_signals(session, ticket, stage_key=stage_def.key))
    signals.extend(_evidence_signals(session, ticket, stage_def, agent_id=agent_id))
    if _claimed_pass_only(report, tool_outcome):
        signals.extend(
            _folded_pass_held_signals(session, ticket, agent_id, stage_key=stage_def.key)
        )
        signals.extend(_recorded_check_signals(session, ticket, agent_id, stage_def.key))
        if is_gate_stage(stage_def):
            signals.extend(_operator_question_signals(session, ticket, agent_id, stage_def.key))
    return signals


def _recorded_check_signals(
    session: Session, ticket: Ticket, agent_id: str, stage_key: str
) -> list[VerdictSignal]:
    """A pass is refused over a check recorded as not passing on the exact current tree.

    Exact tree: a clean checkout at the commit the check was stamped with. A run
    that changed files is judged on its new tree, by the next gate, never by a
    check recorded against the old one. A failed check sends the work back; one
    that could not run blocks for the environment, which no agent turn repairs.
    """
    signals: list[VerdictSignal] = []
    for record in non_passing_checks_now(session, ticket):
        status = record.meta.status
        where = record.artifact.commit_sha[:12]
        reason = record.meta.reason or "no reason was recorded"
        unavailable = status is EvidenceStatus.UNAVAILABLE
        signals.append(
            VerdictSignal(
                source="recorded_check",
                item_key=f"check:{record.artifact.evidence_kind} {status.value}",
                outcome=(
                    StageReportStatus.BLOCKED if unavailable else StageReportStatus.NEEDS_REWORK
                ),
                producer_agent_id=agent_id,
                producer_stage_key=stage_key,
                detail=(
                    f"{record.artifact.evidence_kind} is recorded as {status.value} at {where}, "
                    f"the exact tree this pass is about ({reason}). A pass cannot stand over it: "
                    + (
                        "the check could not run, so a person has to restore it."
                        if unavailable
                        else "fix what it reports; the next gate re-checks the changed tree."
                    )
                ),
                block_kind=BlockKind.HARNESS if unavailable else None,
            )
        )
    return signals


def _operator_question_signals(
    session: Session, ticket: Ticket, agent_id: str, stage_key: str
) -> list[VerdictSignal]:
    """The gate holds while a question below high confidence is unanswered.

    Blocked as `ANSWERS`, not sent back: no agent turn can answer it, and the
    questions are already in the inbox, so the block files no card of its own.
    """
    detail = gate_hold_detail(session, ticket)
    if not detail:
        return []
    return [
        VerdictSignal(
            source="operator_questions",
            item_key=_OPERATOR_QUESTIONS_NAME,
            outcome=StageReportStatus.BLOCKED,
            producer_agent_id=agent_id,
            producer_stage_key=stage_key,
            detail=detail,
            block_kind=BlockKind.ANSWERS,
        )
    ]


def report_with_verdict(
    report: StageReport,
    verdict: StageVerdict,
    *,
    current_stage: str,
) -> StageReport:
    """Stamp the derived status, and what to do about it, onto a report for persist.

    ``reroute_context`` is what the next turn of the agent reads, so each item
    renders itself for that reader (``as_told_to_the_agent``): its stable name,
    or the sentence naming the tool that resolves it, and nothing at all for the
    agent's own claim reflected back.
    """
    told = "\n".join(
        line for line in (item.as_told_to_the_agent() for item in verdict.unresolved) if line
    )
    existing = (report.reroute_context or "").strip()
    if told and existing:
        context = f"{existing}\n\n{told}"
    elif told:
        context = told
    else:
        context = existing
    reroute_to = report.reroute_to_stage
    claimed_pass = report.status == StageReportStatus.PASS
    # A blocked verdict goes nowhere: it waits for whoever can clear it, and a
    # reroute target would make a parallel lens read as a rejection to rerun.
    if claimed_pass and verdict.status not in (
        StageReportStatus.PASS,
        StageReportStatus.BLOCKED,
    ):
        reroute_to = _held_pass_target(verdict.unresolved, current_stage) or current_stage
    return replace(
        report,
        status=verdict.status.value,
        reroute_to_stage=reroute_to,
        reroute_context=context,
        blocked_kind=report.blocked_kind or verdict.block_kind,
    )


def _held_pass_target(unresolved: Sequence[UnresolvedItem], current_stage: str) -> str:
    """The stage a pass held by names belongs to, or "" when it is this one.

    A durable name is cleared only by the stage that raised it
    (``unresolved_ledger._may_clear``), so sending the work back to the stage
    that just ran — which cannot clear it — converts every pass into
    needs_rework and reroutes to that same stage, until the loop cap blocks the
    ticket. When the remaining names agree on one other stage, that stage is
    the target. A forward one is discarded by
    ``workflow_routing._validate_route_target`` and falls back as before, which
    is why this never routes the cursor onward.
    """
    owners = {item.producer_stage_key for item in unresolved}
    if len(owners) != 1:
        return ""
    owner = owners.pop()
    return "" if owner in ("", current_stage) else owner


def unresolved_section_lines(verdict: StageVerdict) -> list[str]:
    """Prompt lines for a live unresolved list, or empty when there is none."""
    if not verdict.unresolved:
        return []
    return [
        "",
        "## Unresolved items",
        *(f"- `{item.name}`" for item in verdict.unresolved),
    ]


def _claimed_signals(
    report: StageReport | None,
    tool_outcome: StageReportStatus | None,
    *,
    agent_id: str,
    stage_key: str,
) -> list[VerdictSignal]:
    signals: list[VerdictSignal] = []
    if report is not None:
        status = _report_status(report)
        item_key = f"{REPORT_CLAIM_PREFIX}{status.value}"
        signals.append(
            VerdictSignal(
                source="claimed",
                item_key=item_key,
                outcome=status,
                producer_agent_id=agent_id,
                producer_stage_key=stage_key,
                is_claim=True,
            )
        )
    if tool_outcome is StageReportStatus.PASS:
        signals.append(
            VerdictSignal(
                source="tool",
                item_key="tool:pass",
                outcome=StageReportStatus.PASS,
                producer_agent_id=agent_id,
                producer_stage_key=stage_key,
            )
        )
    elif tool_outcome is not None:
        signals.append(
            VerdictSignal(
                source="tool",
                item_key=_TOOL_REJECT_NAME,
                outcome=StageReportStatus.NEEDS_REWORK,
                producer_agent_id=agent_id,
                producer_stage_key=stage_key,
                is_claim=True,
            )
        )
    return signals


def _report_status(report: StageReport) -> StageReportStatus:
    try:
        return StageReportStatus(report.status)
    except ValueError:
        return StageReportStatus.NEEDS_REWORK


def _claimed_pass_only(report: StageReport | None, tool_outcome: StageReportStatus | None) -> bool:
    """Folded _pass_held predicates emit only when a claimed pass exists.

    A claimed fail/needs_rework/blocked is not upgraded to blocked by them.
    """
    has_pass = (report is not None and report.status == StageReportStatus.PASS) or (
        tool_outcome is StageReportStatus.PASS
    )
    if not has_pass:
        return False
    if report is not None and _report_status(report) is not StageReportStatus.PASS:
        return False
    if tool_outcome is not None and tool_outcome is not StageReportStatus.PASS:
        return False
    return True


def _handoff_signals(session: Session, ticket: Ticket, *, stage_key: str) -> list[VerdictSignal]:
    """Signals from the newest stored handoff, owned by the stage being judged.

    ``producer_stage_key`` is the stage whose transition read the handoff, not
    the stage ``from_agent`` happened to run: the live check is the same
    document query whoever runs this stage, exactly as a missing-evidence name
    is the same query. Leaving it empty bound the name to ``from_agent`` alone,
    so once a different agent took the stage over no run could ever clear it
    (`unresolved_ledger._may_clear`).
    """
    payload = latest_handoff_doc(session, ticket.id)
    if payload is None:
        return []
    try:
        envelope = _HandoffEnvelope.model_validate(payload.get("handoff"))
    except ValidationError:
        logger.warning("Ignoring malformed handoff document on ticket %s", ticket.external_id)
        return []
    signals: list[VerdictSignal] = []
    present: set[str] = set()
    for item in envelope.checklist:
        if not item.item_key:
            continue
        present.add(item.item_key)
        if not item.required:
            continue
        if item.status == _HandoffItemStatus.COMPLETE:
            continue
        signals.append(
            VerdictSignal(
                source="handoff",
                item_key=f"handoff:{item.item_key} incomplete",
                outcome=StageReportStatus.NEEDS_REWORK,
                producer_agent_id=envelope.from_agent,
                producer_stage_key=stage_key,
            )
        )
    catalog_keys = _required_catalog_keys(session, ticket, envelope.from_agent, envelope.to_agent)
    if catalog_keys is None:
        return signals
    for key in catalog_keys:
        if key in present:
            continue
        signals.append(
            VerdictSignal(
                source="handoff",
                item_key=f"handoff:{key} missing",
                outcome=StageReportStatus.NEEDS_REWORK,
                producer_agent_id=envelope.from_agent,
                producer_stage_key=stage_key,
            )
        )
    return signals


def _required_catalog_keys(
    session: Session, ticket: Ticket, from_agent: str, to_agent: str
) -> tuple[str, ...] | None:
    """Required catalog keys for this pair, or None if the catalog cannot load."""
    if not from_agent or not to_agent:
        return None
    workspace = workspace_for_ticket(session, ticket)
    if workspace is None or not workspace.repo_path:
        return None
    path = Path(workspace.repo_path) / _GATE_MODULE_RELPATH
    catalogs = _load_pair_catalogs(path)
    if catalogs is None:
        return None
    try:
        entries = catalogs[(from_agent, to_agent)]
    except (KeyError, TypeError):
        return None
    keys: list[str] = []
    for entry in entries:
        try:
            item = _CatalogItem.model_validate(entry)
        except ValidationError:
            continue
        if item.item_key and item.required:
            keys.append(item.item_key)
    return tuple(keys)


def _load_pair_catalogs(path: Path) -> Mapping[Any, Any] | None:
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("_loregarden_handoff_catalog", path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception:  # noqa: BLE001
        # workspace catalog is optional; unloadable means
        # skip absent-key detection (R3), not a crash of collect_signals
        logger.exception("Could not load handoff pair catalog from %s", path)
        return None
    try:
        catalogs = module.PAIR_CATALOGS
    except AttributeError:
        logger.warning("Handoff catalog module %s has no PAIR_CATALOGS", path)
        return None
    return catalogs


def _evidence_signals(
    session: Session, ticket: Ticket, stage_def: WorkflowStageDef, *, agent_id: str
) -> list[VerdictSignal]:
    required = [kind for kind in (stage_def.required_evidence or []) if kind]
    if not required:
        return []
    _, stages = resolve_ticket_stages(session, ticket)
    if stages and took_light_route(ticket, stages):
        return []
    head = resolve_head_sha(session, ticket)
    if not head:
        return [
            VerdictSignal(
                source="evidence",
                item_key=_UNJUDGEABLE_EVIDENCE_NAME,
                outcome=None,
                producer_agent_id=agent_id,
                producer_stage_key=stage_def.key,
                # Named, so the agent knows which proof it owes once HEAD resolves.
                detail=(
                    f"Required evidence ({', '.join(required)}) cannot be judged: this "
                    "ticket's commit (HEAD) could not be resolved, so no evidence can be "
                    "matched to it. Make sure the work is in a git checkout, then attach it "
                    "with loregarden_attach_evidence."
                ),
            )
        ]
    missing = [
        kind
        for kind in required
        if not has_evidence(session, ticket, commit_sha=head, evidence_kind=kind)
    ]
    return [
        VerdictSignal(
            source="evidence",
            item_key=f"evidence:{kind} missing",
            outcome=StageReportStatus.NEEDS_REWORK,
            producer_agent_id=agent_id,
            producer_stage_key=stage_def.key,
        )
        for kind in missing
    ]


def _visual_qa_signals(
    session: Session, ticket: Ticket, agent_id: str, *, stage_key: str
) -> list[VerdictSignal]:
    """The visual lane's hold, or its environment fault, or nothing.

    Agent-scoped to the visual lane: `parallel_stage.member_result` calls
    `collect_signals` with the LANE's agent id, so the other three reviewers in
    the same stage never see this. A non-capture the server confirms as a
    missing workspace declaration is BLOCKED for a person's hands rather than
    sent back: no rework round can commit another repository's file, and each
    one spent counts toward the loop cap (lg-tickets-reach-2970).
    """
    fault = visual_qa_environment_fault(session, ticket, agent_id=agent_id)
    if fault:
        return [
            VerdictSignal(
                source="visual_qa_result",
                item_key=_VISUAL_QA_NAME,
                outcome=StageReportStatus.BLOCKED,
                producer_agent_id=agent_id,
                producer_stage_key=stage_key,
                detail=fault,
                block_kind=BlockKind.HUMAN_ACTION,
            )
        ]
    missing = missing_visual_qa_result(session, ticket, agent_id=agent_id)
    if not missing:
        return []
    return [
        VerdictSignal(
            source="visual_qa_result",
            item_key=_VISUAL_QA_NAME,
            outcome=StageReportStatus.NEEDS_REWORK,
            producer_agent_id=agent_id,
            producer_stage_key=stage_key,
            detail=missing,
        )
    ]


def _folded_pass_held_signals(
    session: Session, ticket: Ticket, agent_id: str, *, stage_key: str
) -> list[VerdictSignal]:
    signals: list[VerdictSignal] = []
    # Both helpers return the reason as prose naming the tool that resolves it;
    # it travels as `detail` so the sent-back agent is told what to call.
    ux_missing = missing_ux_answers(session, ticket, agent_id=agent_id)
    if ux_missing:
        signals.append(
            VerdictSignal(
                source="ux_answers",
                item_key=_UX_ANSWERS_NAME,
                outcome=StageReportStatus.NEEDS_REWORK,
                producer_agent_id=agent_id,
                producer_stage_key=stage_key,
                detail=ux_missing,
            )
        )
    coverage_missing = missing_fix_coverage(session, ticket, agent_id=agent_id)
    if coverage_missing:
        signals.append(
            VerdictSignal(
                source="fix_coverage",
                item_key=_FIX_COVERAGE_NAME,
                outcome=StageReportStatus.NEEDS_REWORK,
                producer_agent_id=agent_id,
                producer_stage_key=stage_key,
                detail=coverage_missing,
            )
        )
    signals.extend(_visual_qa_signals(session, ticket, agent_id, stage_key=stage_key))
    kit_missing = missing_review_kit(session, ticket, stage_key=stage_key)
    if kit_missing:
        signals.append(
            VerdictSignal(
                source="review_kit",
                item_key=_REVIEW_KIT_NAME,
                outcome=StageReportStatus.NEEDS_REWORK,
                producer_agent_id=agent_id,
                producer_stage_key=stage_key,
                detail=kit_missing,
            )
        )
    signals.extend(_read_evidence_signals(session, ticket, agent_id, stage_key=stage_key))
    signals.extend(_spec_drift_signals(session, ticket, agent_id, stage_key=stage_key))
    if agent_id == SPEC_AGENT_ID and pending_operation_criteria(session, ticket):
        signals.append(
            VerdictSignal(
                source="operation_criteria",
                item_key=_OPERATION_CRITERIA_NAME,
                outcome=StageReportStatus.BLOCKED,
                producer_agent_id=agent_id,
                producer_stage_key=stage_key,
            )
        )
    return signals


def _read_evidence_signals(
    session: Session, ticket: Ticket, agent_id: str, *, stage_key: str
) -> list[VerdictSignal]:
    """A pass from a run that read none of the diff is not a pass (`read_evidence`).

    Read from the run's transcript, so nothing in its report changes it. A run
    with tool calls that read nothing is sent back to its own stage; one with no
    tool calls at all could not have read anything, and blocks as the harness.
    """
    evidence = stage_read_evidence(session, ticket, agent_id=agent_id, stage_key=stage_key)
    if evidence is None:
        return []
    if evidence.status is ReadEvidenceStatus.NONE:
        return [
            VerdictSignal(
                source="read_evidence",
                item_key=_READ_NOTHING_NAME,
                outcome=StageReportStatus.NEEDS_REWORK,
                producer_agent_id=agent_id,
                producer_stage_key=stage_key,
                detail=(
                    f"{evidence.summary()} Read the changed files (the Read tool, or "
                    "`git diff` over the ticket's range) before reporting a pass."
                ),
            )
        ]
    if evidence.status is ReadEvidenceStatus.NO_TOOLS:
        return [
            VerdictSignal(
                source="read_evidence",
                item_key=_READ_NO_TOOLS_NAME,
                outcome=StageReportStatus.BLOCKED,
                producer_agent_id=agent_id,
                producer_stage_key=stage_key,
                detail=evidence.summary(),
                block_kind=BlockKind.HARNESS,
            )
        ]
    return []


def _spec_drift_signals(
    session: Session, ticket: Ticket, agent_id: str, *, stage_key: str
) -> list[VerdictSignal]:
    """A pass on criteria the ticket no longer carries does not settle the new ones.

    Read from the newest run of this agent at this stage, which at completion is
    the run being judged. Its re-run is dispatched on the current criteria.
    """
    run = latest_stage_run(session, ticket, agent_id=agent_id, stage_key=stage_key)
    drift = run_spec_drift(session, ticket, run) if run is not None else None
    if drift is None or not drift.unsettles_criteria:
        return []
    return [
        VerdictSignal(
            source="spec_snapshot",
            item_key=_SPEC_CRITERIA_CHANGED_NAME,
            outcome=StageReportStatus.NEEDS_REWORK,
            producer_agent_id=agent_id,
            producer_stage_key=stage_key,
            detail=unsettled_criteria_detail(drift),
        )
    ]
