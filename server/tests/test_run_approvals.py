"""A finished run leaves no approval card waiting for it (lg-intervention-guards-3115)."""

from __future__ import annotations

import ast
import pathlib

import pytest
from loregarden.models.domain import AgentRun, Approval, ApprovalKind, ApprovalStatus, RunStatus
from loregarden.models.domain.status_groups import TERMINAL_RUN_STATUSES
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.runs import run_state
from loregarden.services.runs.run_approvals import RUN_ENDED
from loregarden.services.waiting_approval_invariant import FINISHED_RUNS_LEAVE_NO_WAITING_APPROVAL
from sqlmodel import Session, select
from tests.factories import make_agent_run, make_workspace
from tests.source_ast import parse_path

_SOURCE_ROOT = pathlib.Path(__file__).resolve().parents[1] / "loregarden"
_FINAL_NAMES = {status.name for status in TERMINAL_RUN_STATUSES}


@pytest.fixture(name="run")
def run_fixture(db_session: Session) -> AgentRun:
    workspace = make_workspace(db_session)
    return make_agent_run(
        db_session,
        workspace_id=workspace.id,
        run_code="RUN-WAITING-CARDS",
        stage_key="implement",
        status=RunStatus.AWAITING_PERMISSION,
    )


def _card(session: Session, run: AgentRun, kind: ApprovalKind) -> Approval:
    card = Approval(
        workspace_id=run.workspace_id,
        run_id=run.id,
        kind=kind,
        title=f"{kind.value} card",
        status=ApprovalStatus.PENDING,
    )
    session.add(card)
    session.commit()
    session.refresh(card)
    return card


def _statuses(session: Session, run: AgentRun) -> dict[ApprovalKind, tuple[ApprovalStatus, str]]:
    session.expire_all()
    cards = session.exec(select(Approval).where(Approval.run_id == run.id)).all()
    return {card.kind: (card.status, card.resolved_by or "") for card in cards}


def _direct_final_status_writes(tree: ast.Module) -> list[int]:
    """Lines assigning ``<x>.status = RunStatus.<final>`` rather than calling the helper."""
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Attribute) and t.attr == "status" for t in node.targets)
        and isinstance(node.value, ast.Attribute)
        and isinstance(node.value.value, ast.Name)
        and node.value.value.id == "RunStatus"
        and node.value.attr in _FINAL_NAMES
    ]


@pytest.mark.parametrize("status", sorted(TERMINAL_RUN_STATUSES, key=lambda s: s.value))
def test_every_writer_of_a_final_run_status_closes_its_waiting_cards(
    db_session: Session, run: AgentRun, status: RunStatus
):
    """`run_state.transition` closes them, and no writer sets a final status around it.

    FAILED's writers are enumerated by `test_run_failure_kind`; this holds the
    other final statuses to the same seam. A workflow gate's card names its run
    too, and must outlive it: only the kinds a live process answers are closed.
    """
    offenders = {
        path.relative_to(_SOURCE_ROOT).as_posix(): lines
        for path in sorted(_SOURCE_ROOT.rglob("*.py"))
        if (lines := _direct_final_status_writes(parse_path(path)))
    }
    assert offenders == {}, f"set a final run status without run_state: {offenders}"

    for kind in (
        ApprovalKind.CLI_PERMISSION,
        ApprovalKind.CLI_QUESTION,
        ApprovalKind.WORKFLOW_GATE,
    ):
        _card(db_session, run, kind)

    run_state.transition(run, status, caller="test", failure_text="Agent timed out after 2400s")
    db_session.add(run)
    db_session.commit()

    assert _statuses(db_session, run) == {
        ApprovalKind.CLI_PERMISSION: (ApprovalStatus.REJECTED, RUN_ENDED),
        ApprovalKind.CLI_QUESTION: (ApprovalStatus.REJECTED, RUN_ENDED),
        ApprovalKind.WORKFLOW_GATE: (ApprovalStatus.PENDING, ""),
    }


def test_a_timed_out_run_closes_its_card_as_it_completes(db_session: Session, run: AgentRun):
    """The 2945 path: the bridge reports a timeout and `complete_run` settles it."""
    _card(db_session, run, ApprovalKind.CLI_PERMISSION)

    OrchestrationService(db_session).complete_run(
        run, status=RunStatus.FAILED, stderr="Agent timed out after 2400s", advance_workflow=False
    )

    assert _statuses(db_session, run) == {
        ApprovalKind.CLI_PERMISSION: (ApprovalStatus.REJECTED, RUN_ENDED)
    }


def test_a_card_still_being_waited_on_stays_open(db_session: Session, run: AgentRun):
    _card(db_session, run, ApprovalKind.CLI_PERMISSION)

    assert FINISHED_RUNS_LEAVE_NO_WAITING_APPROVAL.detect(db_session) == []


def test_the_invariant_closes_a_card_its_run_left_behind(db_session: Session, run: AgentRun):
    """A run settled outside a session (or before the guard) still leaves no card."""
    card = _card(db_session, run, ApprovalKind.CLI_QUESTION)
    gate = _card(db_session, run, ApprovalKind.WORKFLOW_GATE)
    # Behind the guard's back, as a row written before it landed.
    stored = db_session.get(AgentRun, run.id)
    assert stored is not None
    stored.status = RunStatus.FAILED
    db_session.commit()

    violations = FINISHED_RUNS_LEAVE_NO_WAITING_APPROVAL.detect(db_session)
    assert [v.subject_id for v in violations] == [card.id]

    repair = FINISHED_RUNS_LEAVE_NO_WAITING_APPROVAL.repair
    assert repair is not None
    assert repair(db_session, violations) == 1
    assert FINISHED_RUNS_LEAVE_NO_WAITING_APPROVAL.detect(db_session) == []
    db_session.expire_all()
    assert db_session.get(Approval, gate.id).status is ApprovalStatus.PENDING
