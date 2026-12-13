"""Invariant: no gate waits for a person when the sign-off rule lets automation answer it.

Automation answers a gate at one moment: when the run that raised it completes
(`run_completion`, through `autopilot_sign_off.signer_for_gate`). Only the
initiative autopilot's sweep re-checks a parked gate afterwards, and only on a
ticket it dispatched. So a gate raised while the rule said "a person" kept
waiting for one after the rule changed, or after the evidence the rule reads
arrived. On 2026-12-09 three canary Quality Gates did exactly that: raised before
#1226 taught the rule the product template's `operator-sign-off` key, each then
resolved to "criteria checked", and none was signed; two canaries were headed
for their 8-hour timeout.

This answers them on the next reconcile pass, with the same rule and the same
history record a run's end writes. It never answers a gate a live orchestration
is parked on (that loop answers its own), a gate whose stage has moved on (the
stale-card invariant closes those), a canary whose night is over (a failed one is
kept as it stopped, for diagnosis), or anything but operator judgment.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    CanaryStatus,
    InvariantReentry,
    StageStatus,
    Ticket,
)
from loregarden.services.autopilot_sign_off import (
    GateSigner,
    gate_is_operator_judgment_only,
    record_sign_off,
    signer_for_gate,
)
from loregarden.services.canary_guard import canary_run_for
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.orchestration import ApprovalService
from loregarden.services.runs.run_concurrency import find_active_orchestration_run
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


def _signer_for_parked_gate(
    session: Session, approval: Approval
) -> tuple[Ticket, GateSigner] | None:
    """The ticket and the signer for a parked gate automation may answer, or None."""
    ticket = session.get(Ticket, approval.ticket_id) if approval.ticket_id else None
    if ticket is None:
        return None
    if (
        ticket.workflow_stage_key != approval.stage_key
        or ticket.workflow_stage_status is not StageStatus.AWAITING
    ):
        return None
    if find_active_orchestration_run(session, ticket.id) is not None:
        return None
    if _settled_canary(session, ticket):
        return None
    if not gate_is_operator_judgment_only(approval):
        return None
    signer = signer_for_gate(session, ticket, None, approval)
    return None if signer is None else (ticket, signer)


def _settled_canary(session: Session, ticket: Ticket) -> bool:
    """A canary whose night is over: a failed one is kept as it stopped, for diagnosis."""
    canary = canary_run_for(session, ticket)
    return canary is not None and canary.status is not CanaryStatus.RUNNING


def _pending_gates(session: Session) -> Sequence[Approval]:
    return session.exec(
        select(Approval).where(
            Approval.kind == ApprovalKind.WORKFLOW_GATE,
            Approval.status == ApprovalStatus.PENDING,
            col(Approval.ticket_id).is_not(None),
        )
    ).all()


def gates_automation_may_sign(session: Session) -> list[Violation]:
    """Pending gates on parked tickets whose sign-off rule now names a signer."""
    violations: list[Violation] = []
    for approval in _pending_gates(session):
        found = _signer_for_parked_gate(session, approval)
        if found is None:
            continue
        ticket, signer = found
        violations.append(
            Violation(
                subject_id=approval.id,
                ticket_id=ticket.id,
                # When the rule began to allow it is not recorded; the gate is the bound.
                entered_at=approval.created_at,
                detail=(
                    f"gate on '{approval.stage_key}' of {ticket.external_id} waits for a "
                    f"person, though {signer.kind.value} may sign it"
                ),
            )
        )
    return violations


def sign_parked_gates(session: Session, violations: Sequence[Violation]) -> int:
    """Sign each gate that still qualifies; re-checks each one first."""
    signed = 0
    for violation in violations:
        approval = session.get(Approval, violation.subject_id)
        if approval is None or approval.status is not ApprovalStatus.PENDING:
            continue
        found = _signer_for_parked_gate(session, approval)
        if found is None:
            continue
        ticket, signer = found
        try:
            ApprovalService(session).resolve(approval.id, approved=True)
        except ValueError:
            # The gate stays pending in the inbox, where a person can still answer
            # it, and the next pass tries again.
            session.rollback()
            logger.warning(
                "Signing parked gate %s on %s refused; left for a person",
                approval.id,
                ticket.external_id,
                exc_info=True,
            )
            continue
        session.refresh(approval)
        record_sign_off(session, ticket, None, approval, signer)
        signed += 1
    return signed


PARKED_GATES_ARE_SIGNED_WHEN_THE_RULE_ALLOWS = Invariant(
    name="parked_gates_are_signed_when_the_rule_allows",
    ticket="lg-workflow-integrity-3200",
    statement=(
        "no pending operator-judgment gate on a parked ticket is one the sign-off rule "
        "lets automation answer"
    ),
    detect=gates_automation_may_sign,
    repair=sign_parked_gates,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 9),
    expected_because=(
        "the sign-off rule is evaluated when a run parks; a rule change, or a criteria "
        "check that lands after the park, makes a gate signable that nothing re-checks"
    ),
)
