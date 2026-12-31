"""Write an approval's outcome into the workflow.

Two shapes, and they are opposites. A gate asks "is this stage's work good?",
so approving marks the stage DONE (or reroutes it with rework). A park asks
"should this stage start at all, given the machine it would run on?", so
approving sends it back to PENDING to actually run. Each returns whether the
orchestration should resume; deciding *that* — and scheduling it — stays with
`ApprovalService`, which owns the approval's lifecycle.

Lifted out of `orchestration.py` when the landing hook (768) pushed that
module past its size cap; the appliers were the cohesive piece that needed
nothing from the service but its session and its orchestration.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from loregarden.models.domain import (
    STAGE_RERUNNING_APPROVAL_KINDS,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    StageStatus,
    Ticket,
    WorkflowInstance,
    WorkflowStageDef,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.rejected_gate_park import park_for_rework
from loregarden.services.rework_feedback import GIVEN_BY_PERSON, record_rework_feedback
from loregarden.services.rework_pause import pause_retry_stage
from loregarden.services.runs.run_rule_check_settlement import accept_held_work
from loregarden.services.sibling_overlap_resolution import (
    CHECK_UNAVAILABLE_HOLD,
    WAIT_REFUSED_PREFIX,
    is_sibling_overlap_park,
    names_no_sibling,
    wait_for_siblings,
)
from loregarden.services.tickets.ticket_dependencies import DependencyCycleError
from loregarden.services.unresolved_ledger import (
    HUMAN_AGENT_ID,
    LedgerActor,
    persisted_open_names,
    waive,
)
from loregarden.services.workflow_routing import apply_stage_route
from loregarden.services.workflow_state import set_stage_status
from sqlmodel import Session

if TYPE_CHECKING:
    # Only as a type: `orchestration` imports this module, and the appliers
    # need nothing from the service at runtime but two resolvers on it.
    from loregarden.services.orchestration import OrchestrationService

logger = logging.getLogger(__name__)


def refuse_rerunning_a_closed_ticket(session: Session, approval: Approval) -> None:
    """Refuse, before anything is recorded, an answer that would re-run a closed ticket's stage.

    The answer's own effect runs after the approval row commits, so a ticket
    that cannot take it (`done -> in_progress` is not a chosen move) used to fail
    the request with the answer already stored: the card read "Overridden" beside
    a "Resolve approval failed" toast (lg-conversation-that-2733). A `wont_do`
    ticket did take it, and was silently revived. Ignore stays open: it closes
    the card without moving the ticket.
    """
    if approval.kind not in STAGE_RERUNNING_APPROVAL_KINDS or not approval.ticket_id:
        return
    ticket = session.get(Ticket, approval.ticket_id)
    if ticket is None or ticket.state not in CLOSED_TICKET_STATES:
        return
    raise ValueError(
        f"{ticket.external_id} is {ticket.state.value}, so this answer has no stage to act on. "
        "Reopen the ticket (move it to backlog) to act on it, or ignore the question to close it."
    )


def apply_park_resolution(
    session: Session,
    orchestration: OrchestrationService,
    ticket: Ticket,
    approval: Approval,
    *,
    approved: bool,
    response_text: str,
) -> bool:
    """Resolve a parked stage. True when the orchestration should resume.

    Routed through `apply_gate_resolution` — as it was until this was fixed — a
    click meant to unstick a broken checkout marked the stage complete without
    it ever running, and the workflow advanced past it.

    Approving arms the one-shot waiver `_consume_dispatch_waiver` spends at the
    next dispatch. Without it the stage re-dispatches, meets the same failing
    check, and parks again.

    Rejecting blocks in place and does NOT reroute. The reject route exists to
    send unsatisfactory *work* back to an earlier stage; a `core.bare` checkout
    is not a defect in the plan, and re-running the planner would fix nothing
    while consuming a rework round.

    Rejecting a sibling-overlap park is "wait" instead: the ticket is linked to
    wait for the siblings and the stage goes back to PENDING, where the
    dependency hold keeps it until they land (`services.sibling_overlap_park`).
    A park raised because the check could not run names no sibling, so its
    reject holds the stage blocked instead: requeueing it would only park again.
    """
    instance, stages = orchestration._resolve_stages(ticket)
    if not instance or not stages or not approval.stage_key:
        return False

    resume = approved
    if approved:
        set_stage_status(ticket, instance, stages, approval.stage_key, StageStatus.PENDING)
        ticket.dispatch_waiver_stage_key = approval.stage_key
        ticket.dispatch_waiver_approval_id = approval.id
        ticket.blocking_issues = ""
    else:
        waits, refusal = _wait_for_siblings_instead(session, ticket, approval)
        if waits:
            set_stage_status(ticket, instance, stages, approval.stage_key, StageStatus.PENDING)
            ticket.blocking_issues = ""
            resume = True
        else:
            set_stage_status(ticket, instance, stages, approval.stage_key, StageStatus.BLOCKED)
            ticket.blocking_issues = refusal or response_text.strip() or approval.impact

    session.add(ticket)
    session.add(instance)
    session.commit()
    return resume


def _wait_for_siblings_instead(
    session: Session, ticket: Ticket, approval: Approval
) -> tuple[bool, str]:
    """Whether a rejected park made ``ticket`` wait for its siblings, and why not if it could not.

    Only a *rejected* overlap park waits. An ignored one is a person dismissing
    a stale card, and linking edges on their behalf would order work nobody chose.
    """
    if not is_sibling_overlap_park(approval) or approval.status is not ApprovalStatus.REJECTED:
        return False, ""
    if names_no_sibling(approval):
        return False, CHECK_UNAVAILABLE_HOLD
    try:
        wait_for_siblings(session, ticket, approval)
    except DependencyCycleError as exc:
        logger.warning("could not make %s wait for its siblings: %s", ticket.external_id, exc)
        return False, f"{WAIT_REFUSED_PREFIX} {exc}"
    return True, ""


def _retry_pause(
    session: Session,
    orchestration: OrchestrationService,
    ticket: Ticket,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    approval: Approval,
) -> None:
    """ "Retry without waiving": re-dispatch where another round can change the verdict."""
    retry_key = pause_retry_stage(session, ticket, approval, stages)
    if retry_key == approval.stage_key:
        set_stage_status(ticket, instance, stages, approval.stage_key, StageStatus.PENDING)
        return
    apply_stage_route(
        ticket,
        instance,
        stages,
        orchestration._resolve_transitions(ticket),
        from_key=approval.stage_key,
        outcome="reject",
        next_stage_key=retry_key,
        blocking_issues=(
            f"Rework pause on '{approval.stage_key}' retried by a person: "
            f"'{retry_key}' gets another round on the open items."
        ),
    )


def _record_gate_note(session: Session, ticket: Ticket, approval: Approval, context: str) -> None:
    """Keep what a person said at the gate where the stage it went back to reads it.

    `blocking_issues` holds it too, but only until that stage starts:
    `_prepare_stage_start` clears the column before the agent's prompt is built,
    so the note reached nobody (blob-core-absorption-155). Commits.
    """
    record_rework_feedback(
        session,
        ticket,
        target_stage=ticket.workflow_stage_key,
        from_stage=approval.stage_key,
        context=context,
        given_by=GIVEN_BY_PERSON,
    )


def _send_back(
    session: Session,
    orchestration: OrchestrationService,
    ticket: Ticket,
    instance: WorkflowInstance,
    stages: list[WorkflowStageDef],
    approval: Approval,
    *,
    rework_route_key: str,
    response_text: str,
) -> None:
    """A rejected gate: route the work back, and park the ticket for a person to start it."""
    reject_message = response_text.strip() or "Human rejected approval"
    transitions = orchestration._resolve_transitions(ticket)
    try:
        apply_stage_route(
            ticket,
            instance,
            stages,
            transitions,
            from_key=approval.stage_key,
            outcome="reject",
            next_stage_key=rework_route_key,
            blocking_issues=reject_message,
        )
    except ValueError:
        # No reject transition and no preceding stage to fall back to
        # (already first-in-order) — hard-block in place.
        logger.warning(
            "No rework route from stage %s on ticket %s; blocking in place",
            approval.stage_key,
            ticket.external_id,
            exc_info=True,
        )
        ticket.blocking_issues = reject_message
        set_stage_status(ticket, instance, stages, approval.stage_key, StageStatus.BLOCKED)
    session.add(ticket)
    session.add(instance)
    if response_text.strip():
        _record_gate_note(
            session, ticket, approval, f"A person rejected '{approval.stage_key}': {reject_message}"
        )
    park_for_rework(session, ticket, approval)


def apply_gate_resolution(
    session: Session,
    orchestration: OrchestrationService,
    ticket: Ticket,
    approval: Approval,
    *,
    approved: bool,
    rework_route_key: str,
    response_text: str,
    settle_rework_pause: Callable[[Ticket, Approval], None],
) -> bool:
    """Resolve a gate. True when the orchestration should resume.

    ``settle_rework_pause`` is called for a REWORK_PAUSE approval before the
    workflow is touched — giving the pause its loop budget back is the
    approval's own bookkeeping, and stays with the caller.
    """
    instance, stages = orchestration._resolve_stages(ticket)
    if not instance or not stages or not approval.stage_key:
        return False

    if approval.kind is ApprovalKind.REWORK_PAUSE:
        settle_rework_pause(ticket, approval)

    if approved and rework_route_key:
        note = response_text.strip() or (
            "Formalize the prototype changes made during this verification "
            "with production-quality implementation and tests."
        )
        said = f"'{approval.stage_key}' gate approved with rework: {note}"
        transitions = orchestration._resolve_transitions(ticket)
        apply_stage_route(
            ticket,
            instance,
            stages,
            transitions,
            from_key=approval.stage_key,
            outcome="reject",
            next_stage_key=rework_route_key,
            blocking_issues=said,
        )
        session.add(ticket)
        session.add(instance)
        _record_gate_note(session, ticket, approval, said)
    elif approved:
        if approval.kind is ApprovalKind.REWORK_PAUSE:
            # Cleared BEFORE the status write, not after: `set_stage_status`
            # reconciles ticket.state on the way out, and
            # `_derive_ticket_state` returns BLOCKED for any ticket whose
            # `blocking_issues` is set while the cursor sits on a
            # BLOCKED/RUNNING/AWAITING stage. Clearing afterwards leaves the
            # state derived from a pause the operator has just resolved —
            # invisible when the next stage happens to be PENDING, and wrong
            # the moment it is a gate.
            ticket.blocking_issues = ""
            reason = response_text.strip()
            open_names = persisted_open_names(session, ticket)
            if reason:
                human = LedgerActor(agent_id=HUMAN_AGENT_ID, stage_key="")
                for name in open_names:
                    waive(session, ticket, name, reason, human)
            elif open_names:
                _retry_pause(session, orchestration, ticket, instance, stages, approval)
                session.add(ticket)
                session.add(instance)
                session.commit()
                return True
            accept_held_work(session, ticket, approval.stage_key)
        set_stage_status(ticket, instance, stages, approval.stage_key, StageStatus.DONE)
    else:
        _send_back(
            session,
            orchestration,
            ticket,
            instance,
            stages,
            approval,
            rework_route_key=rework_route_key,
            response_text=response_text,
        )

    session.add(ticket)
    session.add(instance)
    session.commit()
    return approved
