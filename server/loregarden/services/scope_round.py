"""The scope round: a ticket's spec owner decides every finding filed against it.

Findings reach a ticket from its review lanes, its test-break, its gate. The
reviewer who found one is the wrong person to decide whether it is this
ticket's work. That decision is the spec's, because the spec is what says
what this ticket's work *is*. Before this, the reviewer decided by default,
since "file a ticket and pass" had one outcome: a new ticket.

So before a ticket enters a gate, a terminal stage or a stage that implements
with findings undecided, its spec stage is reopened, and only that stage. The spec agent decides each
finding (`decide_finding`), and its pass is the round's end:

- With no ``AMEND``, the stages after spec stay done and the ticket goes on
  to the stage it was about to enter. A round that changes nothing costs one
  spec run.
- An ``AMEND`` adds a criterion, which the code does not meet yet. So the
  stage that implements reopens, and every stage after it. Test design does
  not: the implementer writes the new criterion's test first (`amend_brief`),
  and verify and review judge it. Before, each of the 45 amending rounds in
  30 days also cost a test-design run.

A built ticket reopens only for a finding that breaks something it answers for
(`late_findings`). Any other stays filed, and the ticket goes on.

No round opens once the gate has passed. A ticket whose gate stage is done
has answered for every criterion it is held to, and a finding filed at or
after the gate is a defect no criterion covers: a new ticket (CLAUDE.md,
*Knowing when a ticket is done*). So the control plane defers it, the
history says so, and the ticket finishes. A spec run may not amend such a
ticket either; an operator still may. On lg-carry-product-896 the round
before `done` amended the gatekeeper's own non-blocking finding in as a
criterion and sent a signed ticket round the whole pipeline again.

Rounds converge for two reasons. `MAX_AMEND_ROUNDS` bounds how many times a
ticket may widen itself. And a round whose brief repeats the last one's word
for word is what a spec agent that decides nothing looks like, so its findings
are deferred, recorded on the ticket's history, and the ticket goes on.
"""

from __future__ import annotations

import logging

from loregarden.agents.registry import IMPLEMENTER_AGENTS, SPEC_AGENT_ID
from loregarden.models.domain import (
    FindingDecision,
    OrchestrationRun,
    OrchestratorDecision,
    StageStatus,
    Ticket,
    TicketDiscovery,
    TicketState,
    UpdateTicketRequest,
    WorkflowInstance,
    WorkflowStageDef,
    utcnow,
)
from loregarden.models.domain.stage_types import StageType
from loregarden.services.acceptance_criteria import load_criteria
from loregarden.services.criterion_names import resolve_criterion
from loregarden.services.discovered_work import undecided, undecided_findings_of
from loregarden.services.finding_triage import (
    REASONED,
    in_triage,
    is_reasoned,
    refuse_run_follow_up,
)
from loregarden.services.hierarchy_service import reparent_ticket
from loregarden.services.late_findings import LATE_RULE, broken_by, is_built
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.rework_feedback import latest_rework_context, record_rework_feedback
from loregarden.services.studio_routing import is_terminal_stage
from loregarden.services.workflow_service import resolve_ticket_stages, workflow_instance_for
from loregarden.services.workflow_state import (
    next_executable_stage,
    parse_stage_map,
    reconcile_workflow_state,
    set_stage_status,
)
from pydantic import TypeAdapter
from sqlmodel import Session, col, func, select

logger = logging.getLogger(__name__)
_PATHS = TypeAdapter(list[str])

#: Rounds in which a ticket may amend its own criteria. One round is the spec
#: missing an instance of its own class; a second is a reviewer seeing what
#: the first amendment exposed. Past that, a finding is a follow-up, a
#: deferral or a drop: the ticket has said what it is.
MAX_AMEND_ROUNDS = 2

#: Who defers findings a spec would not decide.
DEFERRED_BY = "control_plane"


class ScopeRoundStuck(ValueError):
    """A round asked for the same decisions twice against the same tree."""


def spec_stage(stages: list[WorkflowStageDef]) -> WorkflowStageDef | None:
    """The stage the spec agent runs, which owns the ticket's scope."""
    return next((s for s in stages if s.agent_id == SPEC_AGENT_ID), None)


def gate_passed_before(
    stage_map: dict[str, StageStatus], stages: list[WorkflowStageDef], target: WorkflowStageDef
) -> bool:
    """Whether the last gate-type stage before ``target`` is done: the ticket was signed."""
    gates = [s for s in stages if s.stage_type == StageType.GATE and s.order < target.order]
    if not gates:
        return False
    last = max(gates, key=lambda s: s.order)
    return stage_map.get(last.key) is StageStatus.DONE


def _gate_passed(session: Session, ticket: Ticket, target: WorkflowStageDef) -> bool:
    instance = workflow_instance_for(session, ticket.id)
    if instance is None:
        return False
    _, stages = resolve_ticket_stages(session, ticket)
    return gate_passed_before(parse_stage_map(instance, stages), stages, target)


def _finishing_after_gate(
    session: Session, ticket: Ticket, stages: list[WorkflowStageDef], target: WorkflowStageDef
) -> bool:
    """Whether ``target`` is the terminal stage of a ticket whose gate has passed."""
    return (
        target.stage_type != StageType.GATE
        and is_terminal_stage(target)
        and _gate_passed(session, ticket, target)
    )


def _implements(stage: WorkflowStageDef) -> bool:
    """Whether ``stage`` can run an agent that writes the ticket's code."""
    agents = {stage.agent_id, *(route.agent_id for route in stage.classify_routes)}
    return bool(agents & IMPLEMENTER_AGENTS)


def round_due(
    session: Session, ticket: Ticket, stages: list[WorkflowStageDef], target: WorkflowStageDef
) -> bool:
    """Whether ``ticket`` must decide its findings before it enters ``target``.

    A gate or terminal stage, and a stage that runs an implementer: a finding
    decided only at the gate reopens implement when it is amended, after the
    rework that could have carried it. In the 30 days to 2026-12-30, 17 of the
    51 tickets that amended had run implement while the finding was undecided.

    Never after the gate passed: those findings are deferred instead
    (`defer_after_gate`), because a signed ticket's scope is settled.
    """
    if (
        target.stage_type != StageType.GATE
        and not is_terminal_stage(target)
        and not _implements(target)
    ):
        return False
    spec = spec_stage(stages)
    if spec is None or spec.order >= target.order:
        return False
    if not undecided_findings_of(session, ticket):
        return False
    return not _finishing_after_gate(session, ticket, stages, target)


def brief_line(discovery: TicketDiscovery, filed: Ticket) -> str:
    """One finding as the scope round lists it, with what limits its decision."""
    paths = own_work_paths(discovery)
    own = f" — names files this ticket changed: {', '.join(paths[:3])}" if paths else ""
    reasoned = (
        f" — {REASONED}: only a person may decide it follow_up" if is_reasoned(discovery) else ""
    )
    return f"- {filed.external_id}: {filed.title}{own}{reasoned}"


def _brief(session: Session, ticket: Ticket, target: WorkflowStageDef) -> str:
    findings = undecided_findings_of(session, ticket)
    listed = "\n".join(brief_line(discovery, filed) for discovery, filed in findings)
    if _is_built(session, ticket):
        return (
            f"Scope round before '{target.key}': runs filed {len(findings)} finding(s) against "
            f"{ticket.external_id}, and its spec decides whether each reopens it.\n\n"
            f"{listed}\n\n"
            f"{LATE_RULE}\n\n"
            "Read each one (loregarden_get_ticket) and decide it with loregarden_decide_finding: "
            "amend (give the criterion and what it breaks), follow_up (its parent's work; give "
            "the parent's criterion it is needed for), defer or drop. Report pass when every "
            "finding is decided."
        )
    return (
        f"Scope round before '{target.key}': runs filed {len(findings)} finding(s) against "
        f"{ticket.external_id}, and its spec decides whether each is this ticket's work.\n\n"
        f"{listed}\n\n"
        "Read each one (loregarden_get_ticket) and decide it with loregarden_decide_finding: "
        "amend (it is this ticket's work; give the criterion), follow_up (its parent's work; "
        "give the parent's criterion it is needed for), "
        "defer (not this tree's work) or drop. Findings about the tests, guards or "
        "fixtures this ticket built are its own work: amend. A finding marked as naming "
        "files this ticket changed cannot be deferred while it can still be amended. Add anything you rule out of "
        "scope to the ticket's out_of_scope list with the reason. Report pass when every "
        "finding is decided."
    )


def open_round(
    session: Session,
    ticket: Ticket,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    target: WorkflowStageDef,
) -> None:
    """Reopen the spec stage alone, with the findings as its brief. Does not commit.

    Raises `ScopeRoundStuck` when the previous round asked for exactly this:
    every finding it listed is still undecided and none was added, so that
    spec decided nothing. The brief is compared, not the tree: a round's
    progress is its decisions, which change the brief and not the code.
    """
    spec = spec_stage(stages)
    if spec is None:
        raise ValueError(f"{ticket.external_id}'s workflow has no spec stage")
    brief = _brief(session, ticket, target)
    if latest_rework_context(session, ticket, spec.key) == brief:
        # The same findings, still undecided, after a round asked for them:
        # that spec decided nothing, and asking again will not differ.
        raise ScopeRoundStuck(
            f"{ticket.external_id}'s spec stage was asked to decide these findings and decided "
            "none of them. Decide them with loregarden_decide_finding, then requeue."
        )
    record_rework_feedback(
        session, ticket, target_stage=spec.key, from_stage=target.key, context=brief
    )
    set_stage_status(ticket, instance, stages, spec.key, StageStatus.PENDING, note="scope round")
    reconcile_workflow_state(ticket, instance, stages, persist=False)
    session.add_all([ticket, instance])


def _amend_rounds(session: Session, source_id: str) -> int:
    return session.exec(
        select(func.count(func.distinct(TicketDiscovery.decided_by))).where(
            TicketDiscovery.source_ticket_id == source_id,
            TicketDiscovery.decision == FindingDecision.AMEND,
            col(TicketDiscovery.decided_by).startswith("run:"),
        )
    ).one()


def implementing_stage(stages: list[WorkflowStageDef]) -> WorkflowStageDef | None:
    """The first stage after spec that writes the ticket's code, if the workflow has one."""
    spec = spec_stage(stages)
    if spec is None:
        return None
    after = (s for s in stages if s.order > spec.order and _implements(s))
    return min(after, key=lambda s: s.order, default=None)


def _is_built(session: Session, ticket: Ticket) -> bool:
    instance = workflow_instance_for(session, ticket.id)
    if instance is None:
        return False
    _, stages = resolve_ticket_stages(session, ticket)
    return is_built(parse_stage_map(instance, stages), implementing_stage(stages))


def _reopen_for_amend(orch: OrchestrationService, source: Ticket) -> None:
    """The implementing stage and all after it back to pending; the others keep their status.

    With no stage that implements, everything after spec reopens.
    """
    instance = workflow_instance_for(orch.session, source.id)
    _, stages = resolve_ticket_stages(orch.session, source)
    spec = spec_stage(stages)
    if instance is None or spec is None:
        return
    implementing = implementing_stage(stages)
    first = implementing.order if implementing else spec.order + 1
    for stage in sorted(stages, key=lambda s: s.order):
        if stage.order >= first:
            set_stage_status(source, instance, stages, stage.key, StageStatus.PENDING)
    orch.session.add_all([source, instance])


def _amend(
    orch: OrchestrationService,
    discovery: TicketDiscovery,
    source: Ticket | None,
    criterion: str,
    breaks: str,
    decided_by: str,
    *,
    late: bool,
) -> str:
    """Hold ``source`` to ``criterion`` and reopen it, or say why not. Returns what it breaks."""
    if source is None:
        raise ValueError("the ticket this finding was filed against no longer exists")
    if not criterion.strip():
        raise ValueError("amend needs the criterion the source ticket will be held to")
    session = orch.session
    _refuse_amend_after_gate(session, source, decided_by)
    rounds = _amend_rounds(session, discovery.source_ticket_id)
    if (
        decided_by.startswith("run:")
        and rounds >= MAX_AMEND_ROUNDS
        and not _same_round(session, discovery.source_ticket_id, decided_by)
    ):
        raise ValueError(
            f"{source.external_id} has amended its scope in {rounds} rounds, the most a "
            "ticket may. Decide this finding follow_up, defer or drop."
        )
    broken = f" Breaks {broken_by(source, breaks)}." if late else ""
    criteria = load_criteria(source.acceptance_criteria_json)
    orch.update_ticket_manual(
        source, UpdateTicketRequest(acceptance_criteria=[*criteria, criterion.strip()])
    )
    _reopen_for_amend(orch, source)
    return broken


def _ships_with(session: Session, source: Ticket, finding: Ticket) -> str:
    """Raise a deferred defect in a built ticket's own files, and say so for the record."""
    _raise_shipped(session, finding)
    return f" {source.external_id} ships with it, so it is raised to priority 1."


def decide_finding(
    session: Session,
    finding: Ticket,
    decision: FindingDecision,
    *,
    reason: str,
    decided_by: str,
    criterion: str = "",
    breaks: str = "",
    revise: bool = False,
) -> TicketDiscovery:
    """Record the scope decision on one finding and apply it. Commits.

    ``criterion`` is required for AMEND: it is what the source ticket will be
    held to. FOLLOW_UP requires it too, naming the parent's criterion the
    finding is needed for (`_parent_criterion_served`). ``decided_by`` is ``run:<id>`` for a spec run, which is what
    `MAX_AMEND_ROUNDS` counts. ``breaks`` is what the finding breaks, which a spec
    run must name to amend a built ticket (`late_findings`).

    ``revise`` changes a decision already made: a wrong `follow_up` had no way
    back but closing the finding and filing it again (lg-milestone-that-2604).
    The row keeps who changed it, why, and what it was.
    """
    if not reason.strip():
        raise ValueError("A reason is required: it is the record of why this was decided.")
    discovery = undecided(session, finding.id)
    previous = ""
    if discovery is None:
        discovery = _revisable(session, finding, decision, revise=revise)
        previous = (
            f" (revised from {discovery.decision.value if discovery.decision else 'undecided'}"
            f" by {discovery.decided_by or 'unknown'}: {discovery.decision_reason})"
        )
    orch = OrchestrationService(session)
    source = session.get(Ticket, discovery.source_ticket_id)
    needed_for = ""
    late = decided_by.startswith("run:") and source is not None and _is_built(session, source)
    if decision is FindingDecision.FOLLOW_UP:
        refuse_run_follow_up(finding, discovery, decided_by)
        needed_for = _parent_criterion_served(session, finding, source, criterion)
        _beside_its_source(session, finding, source)
    if previous and finding.state is TicketState.WONT_DO and decision in _OPEN_DECISIONS:
        # It was dropped; real work again, so it is open and its state is derived.
        orch.update_ticket_manual(
            finding, UpdateTicketRequest(state=TicketState.BACKLOG, auto_state=True)
        )
        finding.blocking_issues = ""
        session.add(finding)
    _refuse_deferring_own_work(session, finding, discovery, source, decision, decided_by)
    if decision is FindingDecision.AMEND:
        needed_for = _amend(orch, discovery, source, criterion, breaks, decided_by, late=late)
    if decision in (FindingDecision.AMEND, FindingDecision.DROP):
        orch.update_ticket_manual(finding, UpdateTicketRequest(state=TicketState.WONT_DO))
        finding.blocking_issues = (
            f"Folded into {source.external_id} as a criterion — {reason}"
            if decision is FindingDecision.AMEND
            else f"Dropped by scope decision — {reason}"
        )
        session.add(finding)
    if late and decision is FindingDecision.DEFER and own_work_paths(discovery):
        needed_for = _ships_with(session, source, finding)
    discovery.decision = decision
    discovery.decided_at = utcnow()
    discovery.decided_by = decided_by
    discovery.decision_reason = reason.strip() + needed_for + previous
    session.add(discovery)
    session.commit()
    if previous:
        logger.warning(
            "Scope decision on %s revised to %s by %s%s",
            finding.external_id,
            decision.value,
            decided_by,
            previous,
        )
    return discovery


def _source_gate_passed(session: Session, source: Ticket) -> bool:
    _, stages = resolve_ticket_stages(session, source)
    terminal = max((s for s in stages if is_terminal_stage(s)), key=lambda s: s.order, default=None)
    return terminal is not None and _gate_passed(session, source, terminal)


def _amend_open(session: Session, source: Ticket, decided_by: str) -> bool:
    """Whether a spec run deciding now could amend for the asking.

    Not once the ticket is built or signed, and not past the round cap.
    """
    if _is_built(session, source) or _source_gate_passed(session, source):
        return False
    return _amend_rounds(session, source.id) < MAX_AMEND_ROUNDS or _same_round(
        session, source.id, decided_by
    )


def _raise_shipped(session: Session, finding: Ticket) -> None:
    """Priority 1 for a defect its source ticket ships with."""
    if finding.priority > 1:
        OrchestrationService(session).update_ticket_manual(finding, UpdateTicketRequest(priority=1))


def own_work_paths(discovery: TicketDiscovery) -> list[str]:
    """The files of its source ticket's own work this finding named when it was filed."""
    return _PATHS.validate_json(discovery.own_work_paths_json or "[]")


def _refuse_deferring_own_work(
    session: Session,
    finding: Ticket,
    discovery: TicketDiscovery,
    source: Ticket | None,
    decision: FindingDecision,
    decided_by: str,
) -> None:
    """A spec run may not defer a defect in its own ticket's work while it can still amend it.

    Deferring one shipped the ticket with a defect its spec had been told about:
    62 of the 160 own-work findings filed by 2026-12-17 were deferred. Once the ticket
    is built, or past the gate or the amend cap, defer stands (`late_findings`); an
    operator may always defer.
    """
    if decision is not FindingDecision.DEFER or source is None:
        return
    paths = own_work_paths(discovery)
    if (
        not paths
        or not decided_by.startswith("run:")
        or not _amend_open(session, source, decided_by)
    ):
        return
    shown = ", ".join(paths[:5]) + (f" and {len(paths) - 5} more" if len(paths) > 5 else "")
    raise ValueError(
        f"{finding.external_id} names files {source.external_id}'s own runs changed ({shown}): "
        "it is a defect in this ticket's own work. Amend it with the criterion the work fails, "
        "or follow_up if the parent owns the fix. Defer is for work outside this tree; drop "
        "if it is not a defect."
    )


def _refuse_amend_after_gate(session: Session, source: Ticket | None, decided_by: str) -> None:
    """A spec run may not widen a ticket whose gate has passed; an operator may."""
    if source is None or not decided_by.startswith("run:"):
        return
    if _source_gate_passed(session, source):
        raise ValueError(
            f"{source.external_id}'s gate has passed: every criterion it is held to was "
            "answered for and signed, so a finding filed now is a defect no criterion covers, "
            "and its own ticket. Decide it follow_up, defer or drop; an operator may still amend."
        )


#: Decisions under which a finding is work that stays open.
_OPEN_DECISIONS = (FindingDecision.FOLLOW_UP, FindingDecision.DEFER)


def _revisable(
    session: Session, finding: Ticket, decision: FindingDecision, *, revise: bool
) -> TicketDiscovery:
    """The decided finding row ``revise`` may change, or why it may not."""
    decided = session.exec(
        select(TicketDiscovery)
        .where(
            TicketDiscovery.filed_ticket_id == finding.id,
            col(TicketDiscovery.decision).is_not(None),
        )
        .order_by(col(TicketDiscovery.filed_at).desc())
    ).first()
    if decided is None or decided.decision is None:
        raise ValueError(f"{finding.external_id} is not a finding waiting for a scope decision")
    if not revise:
        raise ValueError(
            f"{finding.external_id} was already decided {decided.decision.value}; to change "
            "that, decide it again with revise=true and say why."
        )
    if decided.decision is decision:
        raise ValueError(f"{finding.external_id} is already decided {decision.value}.")
    if decided.decision is FindingDecision.AMEND:
        raise ValueError(
            f"{finding.external_id} was folded into its source as a criterion. Remove that "
            "criterion from the source first; a revision cannot take it back."
        )
    if finding.state is TicketState.DONE:
        raise ValueError(f"{finding.external_id} is done; its scope is no longer a decision.")
    return decided


def _parent_criterion_served(
    session: Session, finding: Ticket, source: Ticket | None, criterion: str
) -> str:
    """The parent's criterion a follow-up is needed for, as recorded with the decision.

    A follow-up holds the source's parent open until it is done, and nothing
    else stood behind that: on 2026-11-18, 17 open follow-ups held four parents
    of init-pre-tinkercg-3, seven of them under lg-code-knowledge-273, a
    milestone that states no criteria at all. A finding the parent needs is
    needed for something the parent is held to, so the decision names it,
    resolved like a reviewer's `unmet_criteria` (`resolve_criterion`). One
    that names nothing the parent is held to is real work the parent does not
    wait for: `defer`.
    """
    parent = (
        session.get(Ticket, source.parent_ticket_id) if source and source.parent_ticket_id else None
    )
    if parent is None:
        held = source.external_id if source else "its source"
        raise ValueError(
            f"{held} has no parent to own a follow-up of it. Decide "
            f"{finding.external_id} amend, defer or drop."
        )
    criteria = load_criteria(parent.acceptance_criteria_json)
    if not criteria:
        raise ValueError(
            f"follow_up holds {parent.external_id} open until {finding.external_id} is done, and "
            f"{parent.external_id} states no acceptance criteria, so nothing it is held to can "
            "need this. Decide it defer (it stays filed, and nothing waits on it), or give "
            f"{parent.external_id} the criterion first (loregarden_update_ticket) if it truly "
            "waits on this."
        )
    served = resolve_criterion(criteria, criterion) if criterion.strip() else None
    if served is None:
        named = (
            f"{criterion.strip()!r} is not one of them" if criterion.strip() else "none was given"
        )
        raise ValueError(
            f"follow_up holds {parent.external_id} open until {finding.external_id} is done, so "
            f"it must name the criterion of {parent.external_id} it is needed for, as "
            f"`criterion`, and {named}. Its criteria: "
            + "; ".join(c[:80] for c in criteria)
            + ". If it serves none of them, decide it defer: it stays filed, and nothing waits on it."
        )
    return f" Needed for {parent.external_id}'s criterion: {served[:200]}"


def _beside_its_source(session: Session, finding: Ticket, source: Ticket | None) -> None:
    """Move a follow-up out from under its source, to the parent that owns it.

    Under its source, a follow-up is the source's owned child, and a parent
    never runs its own stages: lg-milestone-that-1420 sat at verify with 1431
    under it. Filings now go beside their source (`place_finding`); this is
    for one filed before that, or by hand. A reasoned finding waits in triage
    (`finding_triage`), and a person's follow_up moves it beside its source too.
    """
    if source is None:
        return
    if finding.parent_ticket_id != source.id and not in_triage(session, finding):
        return
    if source.parent_ticket_id is None:
        raise ValueError(
            f"{source.external_id} has no parent to own a follow-up of it. Decide "
            f"{finding.external_id} amend, defer or drop."
        )
    try:
        reparent_ticket(session, finding, source.parent_ticket_id)
    except ValueError as exc:
        raise ValueError(
            f"follow_up would leave {finding.external_id} under {source.external_id}, so "
            f"{source.external_id} could never run its own stages again, and it cannot "
            f"move to {source.external_id}'s parent: {exc}. Decide it amend, defer or drop, "
            "or file it again beside its source."
        ) from exc


def _same_round(session: Session, source_id: str, decided_by: str) -> bool:
    """Whether ``decided_by`` already amended in this round: its later amends are free."""
    return (
        session.exec(
            select(TicketDiscovery.id).where(
                TicketDiscovery.source_ticket_id == source_id,
                TicketDiscovery.decision == FindingDecision.AMEND,
                TicketDiscovery.decided_by == decided_by,
            )
        ).first()
        is not None
    )


def _defer_undecided(session: Session, ticket: Ticket, target: WorkflowStageDef) -> None:
    """Defer every finding the spec would not decide, and say so on the history. Commits."""
    findings = undecided_findings_of(session, ticket)
    for _, filed in findings:
        decide_finding(
            session,
            filed,
            FindingDecision.DEFER,
            reason=(
                "Deferred by the control plane: the spec was asked twice to decide it and "
                "decided nothing. A person can still promote it."
            ),
            decided_by=DEFERRED_BY,
        )
    record_orchestrator_decision(
        session,
        ticket,
        decision=OrchestratorDecision.DEFERRED_UNDECIDED_FINDINGS,
        stage_key=target.key,
        reason=(
            f"The spec decided none of {len(findings)} findings in two scope rounds, so they "
            f"were deferred and {ticket.external_id} went on to '{target.key}'."
        ),
        evidence={"findings": [filed.external_id for _, filed in findings]},
    )
    session.commit()


def defer_after_gate(session: Session, ticket: Ticket, target: WorkflowStageDef) -> None:
    """Defer every undecided finding of a ticket whose gate passed, and say so. Commits.

    Each finding stays filed as its own ticket that nothing waits on; a person
    can still promote one (`decide_finding` with ``revise``).
    """
    findings = undecided_findings_of(session, ticket)
    own_work = []
    for discovery, filed in findings:
        paths = own_work_paths(discovery)
        shipped = (
            f" It names files {ticket.external_id} changed ({', '.join(paths[:3])}), so the "
            "ticket shipped with this defect: it is raised to priority 1."
            if paths
            else ""
        )
        decide_finding(
            session,
            filed,
            FindingDecision.DEFER,
            reason=(
                f"Deferred by the control plane: filed after {ticket.external_id}'s gate passed, "
                "so it is a defect no criterion covers and stays its own ticket. A person can "
                f"still promote it.{shipped}"
            ),
            decided_by=DEFERRED_BY,
        )
        if paths:
            own_work.append(filed.external_id)
            _raise_shipped(session, filed)
    record_orchestrator_decision(
        session,
        ticket,
        decision=OrchestratorDecision.DEFERRED_AFTER_GATE,
        stage_key=target.key,
        reason=(
            f"{len(findings)} finding(s) filed after {ticket.external_id}'s gate passed were "
            f"deferred as their own tickets, and it went on to '{target.key}' without reopening "
            "spec."
        ),
        evidence={
            "findings": [filed.external_id for _, filed in findings],
            "own_work": own_work,
        },
    )
    session.commit()


def open_round_or_defer(
    session: Session,
    ticket: Ticket,
    target: WorkflowStageDef,
) -> None:
    """Open a round before ``target``, or defer its findings when the last round decided none.

    Shared by both drivers, so the builtin loop and an external harness hand the
    ticket back to its spec by the same rule. A spec that decides nothing twice
    will not decide on a third ask either, and the findings are not this
    ticket's work until someone decides they are, so they are deferred rather
    than holding the ticket for a person.
    """
    instance = workflow_instance_for(session, ticket.id)
    _, stages = resolve_ticket_stages(session, ticket)
    if instance is None:
        raise ValueError(f"{ticket.external_id} has no workflow instance")
    try:
        open_round(session, ticket, instance, stages, target)
    except ScopeRoundStuck:
        session.rollback()
        _defer_undecided(session, ticket, target)
        return
    session.commit()


def open_round_if_due(session: Session, orch_run: OrchestrationRun, ticket: Ticket) -> bool:
    """Open a round if the stage this ticket runs next needs one. Never blocks: False.

    Kept returning a bool, and taking the run, so both drivers' "blocked?" step
    reads the same as the criteria check that follows it (`criterion_gate`).

    The step both drivers take before choosing a stage. When a round opens,
    the spec stage is the next pending one, so the caller's own pick finds it.
    """
    instance = workflow_instance_for(session, ticket.id)
    _, stages = resolve_ticket_stages(session, ticket)
    if instance is None or not stages:
        return False
    target_key = next_executable_stage(stages, parse_stage_map(instance, stages))
    target = next((s for s in stages if s.key == target_key), None)
    if target is None:
        return False
    if undecided_findings_of(session, ticket) and _finishing_after_gate(
        session, ticket, stages, target
    ):
        defer_after_gate(session, ticket, target)
        return False
    if not round_due(session, ticket, stages, target):
        return False
    open_round_or_defer(session, ticket, target)
    return False
