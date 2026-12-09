"""A parked gate the sign-off rule now lets automation answer is signed on the reconcile pass.

The 2026-12-09 canaries: each Quality Gate was raised while the rule still read
the product template's `operator-sign-off` as a person's, and nothing looked at
it again once the rule changed. Built on `test_criteria_sign_off`'s real
criteria check, so the signer here is the one a run's end would get.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from loregarden.models.domain import (
    Approval,
    ApprovalStatus,
    CanaryStatus,
    OrchestrationRun,
    OrchestrationRunStatus,
    OrchestratorDecision,
    StageStatus,
    Ticket,
    WorkspaceCanaryRun,
)
from loregarden.services.criteria_sign_off import RESOLVED_BY_CRITERIA
from loregarden.services.parked_gate_sign_off import (
    PARKED_GATES_ARE_SIGNED_WHEN_THE_RULE_ALLOWS as INVARIANT,
)
from sqlmodel import Session, select
from tests.test_criteria_sign_off import (  # noqa: F401 — fixtures used by name
    TEMPLATE_SIGN_OFF,
    _checked,
    _gatekeeper_passed_and_asked,
    checkout_fixture,
    env_fixture,
    head_fixture,
    ticket_fixture,
)
from tests.test_criterion_gate import _decisions, _orch_run


def _park(session: Session, ticket: Ticket, approval: Approval) -> None:
    """The run that raised the gate is over and the ticket waits at the gate's stage."""
    for run in session.exec(
        select(OrchestrationRun).where(OrchestrationRun.ticket_id == ticket.id)
    ).all():
        run.status = OrchestrationRunStatus.SUCCEEDED
        session.add(run)
    ticket.workflow_stage_key = approval.stage_key
    ticket.workflow_stage_status = StageStatus.AWAITING
    session.add(ticket)
    session.commit()


def _signable_parked_gate(session: Session, ticket: Ticket) -> Approval:
    """Checked, asked under the template's key, and left unsigned: the canaries' state."""
    _checked(session, ticket)
    approval = _gatekeeper_passed_and_asked(session, ticket, TEMPLATE_SIGN_OFF)
    _park(session, ticket, approval)
    return approval


def _repair(session: Session) -> int:
    assert INVARIANT.repair is not None
    return INVARIANT.repair(session, INVARIANT.detect(session))


def test_a_parked_gate_the_rule_now_signs_is_signed_and_recorded(
    db_session: Session, ticket: Ticket, head: Path
) -> None:
    approval = _signable_parked_gate(db_session, ticket)

    assert [v.subject_id for v in INVARIANT.detect(db_session)] == [approval.id]
    assert _repair(db_session) == 1

    db_session.refresh(approval)
    assert approval.status == ApprovalStatus.APPROVED
    assert approval.resolved_by == RESOLVED_BY_CRITERIA
    signed = [
        p
        for p in _decisions(db_session, ticket)
        if OrchestratorDecision.SIGNED_OFF_ON_CRITERIA.value in p
    ]
    assert len(signed) == 1 and approval.id in signed[0]
    assert INVARIANT.detect(db_session) == []


def test_a_gate_the_rule_leaves_to_a_person_stays_pending(
    db_session: Session, ticket: Ticket, head: Path
) -> None:
    """No criteria check: the signer is None, so the gate is a person's."""
    approval = _gatekeeper_passed_and_asked(db_session, ticket, TEMPLATE_SIGN_OFF)
    _park(db_session, ticket, approval)

    assert INVARIANT.detect(db_session) == []
    db_session.refresh(approval)
    assert approval.status == ApprovalStatus.PENDING


def test_a_gate_a_live_orchestration_is_parked_on_is_left_to_that_loop(
    db_session: Session, ticket: Ticket, head: Path
) -> None:
    _signable_parked_gate(db_session, ticket)
    _orch_run(db_session, ticket)  # RUNNING

    assert INVARIANT.detect(db_session) == []


def test_a_gate_whose_stage_moved_on_is_not_signed(
    db_session: Session, ticket: Ticket, head: Path
) -> None:
    """The stale-card close answers that one; signing it would move a stage it no longer names."""
    _signable_parked_gate(db_session, ticket)
    ticket.workflow_stage_status = StageStatus.RUNNING
    db_session.add(ticket)
    db_session.commit()

    assert INVARIANT.detect(db_session) == []


def test_repair_rechecks_a_gate_that_stopped_qualifying(
    db_session: Session, ticket: Ticket, head: Path
) -> None:
    approval = _signable_parked_gate(db_session, ticket)
    violations = INVARIANT.detect(db_session)
    _orch_run(db_session, ticket)  # a run started between detect and repair

    assert INVARIANT.repair is not None
    assert INVARIANT.repair(db_session, violations) == 0
    db_session.refresh(approval)
    assert approval.status == ApprovalStatus.PENDING


@pytest.mark.parametrize(
    ("status", "signed"), [(CanaryStatus.RUNNING, True), (CanaryStatus.FAILED, False)]
)
def test_a_canary_is_signed_while_its_night_runs_and_left_once_it_failed(
    db_session: Session, ticket: Ticket, head: Path, status: CanaryStatus, signed: bool
) -> None:
    """A running canary is the case this exists for; a failed one is kept as it stopped."""
    approval = _signable_parked_gate(db_session, ticket)
    db_session.add(
        WorkspaceCanaryRun(
            workspace_id=ticket.workspace_id,
            night="2026-12-09",
            status=status,
            canary_ticket_id=ticket.id,
            canary_ticket_external_id=ticket.external_id,
        )
    )
    db_session.commit()

    assert [v.subject_id for v in INVARIANT.detect(db_session)] == ([approval.id] if signed else [])
