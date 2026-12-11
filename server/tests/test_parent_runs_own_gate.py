"""A parent whose children are all resolved runs its own gate instead of blocking on a person.

lg-milestone-that-1428 and -1429 ran their own stages through review, then had
tickets filed under them. Once those resolved, the rollup blocked each for a
person ("Run it (loregarden_start_orchestration)"), and a drive started on one
finalised it as an aggregator, re-blocking it on the spot (lg-tickets-reach-2980).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from unittest import mock

import pytest
from loregarden.models.domain import (
    BlockKind,
    OrchestrationDriver,
    OrchestrationRun,
    OrchestrationRunStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkItemType,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services import parent_gate_dispatch
from loregarden.services.builtin_orchestrator import BuiltinOrchestrator
from loregarden.services.external_harness import _aggregator_view
from loregarden.services.invariants import run_invariant
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.parent_gate_budget import dispatch_budget, dispatches_charged
from loregarden.services.parent_gate_dispatch import (
    PARENTS_RUN_THEIR_OWED_GATE,
    owed_gate_violations,
)
from loregarden.services.reconciliation import PERIODIC_STEPS
from loregarden.services.requeue import requeue_stage
from loregarden.services.runs.run_concurrency import find_active_orchestration_run
from loregarden.services.tickets.ticket_rollup import (
    OWN_WORK_NOTE,
    reconcile_ancestors,
    reconcile_parent,
)
from loregarden.services.workflow_service import resolve_ticket_stages
from loregarden.services.workflow_state import parse_stage_map, set_stage_status
from sqlmodel import Session
from tests.test_auto_mode_subtree import _make_ticket, _make_workspace, _profile
from tests.test_parent_own_work import (  # noqa: F401 - fixtures are used by name
    CLOSING_PATHS,
    _reviewed_with_gate_pending,
    family_fixture,
    repo_fixture,
    session_fixture,
)


def _stage_map(session: Session, ticket: Ticket) -> dict[str, StageStatus]:
    instance = OrchestrationService(session).get_workflow_instance(ticket.id)
    _, stages = resolve_ticket_stages(session, ticket)
    return parse_stage_map(instance, stages)


def _harness_view(session: Session, source: Ticket, child: Ticket) -> None:
    assert _aggregator_view(session, source, source.workflow_stage_key) is None, (
        "the external harness must serve the parent's owed gate, not finalise it"
    )


#: Every path that settles a parent once its children resolve: the rollup's
#: three entries, the aggregator finalise, and the external harness's view of it.
SETTLING_PATHS: dict[str, Callable[[Session, Ticket, Ticket], None]] = {
    **CLOSING_PATHS,
    "external harness": _harness_view,
}


@pytest.mark.parametrize("settle", SETTLING_PATHS.values(), ids=SETTLING_PATHS.keys())
def test_no_settling_path_blocks_a_parent_owed_its_gate_on_a_person(session, family, settle):
    """Its own branch unlanded and its gate unrun: both are the gate's and landing's to answer."""
    source, child, _ = family
    gates = _reviewed_with_gate_pending(session, source)

    settle(session, source, child)

    session.refresh(source)
    assert source.state is not TicketState.BLOCKED
    assert source.block_kind is not BlockKind.HUMAN_ACTION
    assert not source.blocking_issues.startswith(OWN_WORK_NOTE)
    assert _stage_map(session, source)[gates[0]] is StageStatus.PENDING
    assert source.state is not TicketState.DONE


def test_a_gate_its_own_run_failed_keeps_the_runs_block(session, family):
    source, child, _ = family
    _reviewed_with_gate_pending(session, source)
    source.state = TicketState.BLOCKED
    source.block_kind = BlockKind.WORK
    source.blocking_issues = "Gate failed: pytest exited 1."
    session.add(source)
    session.commit()

    reconcile_ancestors(session, child)

    session.refresh(source)
    assert (source.state, source.block_kind) == (TicketState.BLOCKED, BlockKind.WORK)
    assert source.blocking_issues == "Gate failed: pytest exited 1."
    assert owed_gate_violations(session) == []


# --- the invariant: detection and dispatch ------------------------------------


def _last_drive(session: Session, ticket: Ticket, **fields) -> OrchestrationRun:
    values = {
        "driver": OrchestrationDriver.BUILTIN_AUTOPILOT,
        "status": OrchestrationRunStatus.BLOCKED,
        "finished_at": utcnow(),
        **fields,
    }
    run = OrchestrationRun(
        run_code=f"o-{ticket.external_id}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        profile_slug="loregarden",
        started_at=utcnow(),
        auto_approve=True,
        **values,
    )
    session.add(run)
    session.commit()
    return run


def test_the_last_child_resolving_dispatches_the_parents_gate(session, family):
    """AC1 and AC3: the child resolves under its own run, and the reconcile pass starts
    the parent's drive on its gate."""
    source, child, _ = family
    gates = _reviewed_with_gate_pending(session, source)
    _last_drive(session, source)
    # Held for a person by the old rollup, as 1428 and 1429 are on the live database.
    source.state = TicketState.BLOCKED
    source.block_kind = BlockKind.HUMAN_ACTION
    source.blocking_issues = f"{OWN_WORK_NOTE}Its children are resolved, but … has not run."
    session.add(source)
    session.commit()

    reconcile_ancestors(session, child)
    [violation] = owed_gate_violations(session)
    assert violation.subject_id == source.id and gates[0] in violation.detail

    with mock.patch.object(parent_gate_dispatch, "schedule_interrupted_resumes") as schedule:
        check = run_invariant(session, PARENTS_RUN_THEIR_OWED_GATE)

    assert (check.found, check.repaired) == (1, 1)
    [requests] = schedule.call_args.args
    [request] = requests
    assert request.ticket_id == source.id
    assert request.auto_approve is True
    session.refresh(source)
    assert (source.workflow_stage_key, source.workflow_stage_status) == (
        gates[0],
        StageStatus.PENDING,
    )
    assert source.state is TicketState.IN_PROGRESS
    assert (source.block_kind, source.blocking_issues) == (None, "")
    assert find_active_orchestration_run(session, source.id) is not None
    assert owed_gate_violations(session) == [], "a claimed drive is not dispatched twice"


def test_the_invariant_runs_after_the_parents_settle():
    names = [step.name for step in PERIODIC_STEPS]
    assert names.index(PARENTS_RUN_THEIR_OWED_GATE.name) > names.index("reconcile_all_parents")


class _DriveThatEndsWithoutTheGate:
    """Stands in for the drive the repair schedules: it ends its claimed run cleanly,
    having run nothing, as a stage-budget pause or a self-clearing hold does."""

    def __init__(self, session: Session, ticket: Ticket) -> None:
        self.session, self.ticket, self.started = session, ticket, 0

    def __call__(self, requests) -> None:
        for request in requests:
            assert request.ticket_id == self.ticket.id
            run = find_active_orchestration_run(self.session, self.ticket.id)
            assert run is not None, "the repair claims the drive before scheduling it"
            run.status = OrchestrationRunStatus.SUCCEEDED
            run.finished_at = utcnow()
            self.session.add(run)
            self.session.commit()
            self.started += 1


def _reconcile_pass(session: Session, source: Ticket) -> None:
    """The two steps of the real pass that touch it, in their scheduled order."""
    reconcile_parent(session, source)
    session.commit()
    run_invariant(session, PARENTS_RUN_THEIR_OWED_GATE)


def test_drives_that_end_without_the_gate_stop_at_the_budget_and_hold_it_for_a_person(
    session, family, caplog
):
    source, _, _ = family
    gates = _reviewed_with_gate_pending(session, source)
    _last_drive(session, source)
    budget = dispatch_budget(session, source)
    assert budget > 0
    drive = _DriveThatEndsWithoutTheGate(session, source)

    with (
        mock.patch.object(parent_gate_dispatch, "schedule_interrupted_resumes", drive),
        caplog.at_level(logging.WARNING),
    ):
        charged = []
        for _ in range(budget + 3):
            _reconcile_pass(session, source)
            charged.append(dispatches_charged(session, source))

    # One dispatch per pass up to the budget, then none: started now, or parked in a
    # lane when the pool is full, each is a drive and each is charged.
    assert charged == [*range(1, budget + 1), budget, budget, budget]
    assert 0 < drive.started <= budget
    session.refresh(source)
    assert (source.state, source.block_kind) == (TicketState.BLOCKED, BlockKind.HUMAN_ACTION)
    assert "no longer started automatically" in source.blocking_issues
    assert gates[0] in source.blocking_issues
    assert _stage_map(session, source)[gates[0]] is StageStatus.BLOCKED
    assert any(
        record.levelno == logging.WARNING and "no longer started automatically" in record.message
        for record in caplog.records
    )
    assert owed_gate_violations(session) == []

    # A person's requeue starts a fresh budget.
    requeue_stage(
        session,
        OrchestrationService(session),
        source,
        stage_key=gates[0],
        reason="looked at why it stopped",
        actor="human",
        state=TicketState.IN_PROGRESS,
    )
    with mock.patch.object(parent_gate_dispatch, "schedule_interrupted_resumes", drive):
        _reconcile_pass(session, source)
    assert dispatches_charged(session, source) == 1
    session.refresh(source)
    assert source.state is TicketState.IN_PROGRESS


def _open_child(session: Session, source: Ticket, child: Ticket) -> None:
    child.state = TicketState.IN_PROGRESS
    session.add(child)
    session.commit()


def _driven_now(session: Session, source: Ticket, child: Ticket) -> None:
    _last_drive(session, source, status=OrchestrationRunStatus.RUNNING, finished_at=None)


def _stopped_by_a_person(session: Session, source: Ticket, child: Ticket) -> None:
    _last_drive(session, source, status=OrchestrationRunStatus.CANCELLED)


def _external_harness_drove_it(session: Session, source: Ticket, child: Ticket) -> None:
    _last_drive(session, source, driver=OrchestrationDriver.EXTERNAL_MCP)


def _gate_already_started(session: Session, source: Ticket, child: Ticket) -> None:
    instance = OrchestrationService(session).get_workflow_instance(source.id)
    _, stages = resolve_ticket_stages(session, source)
    set_stage_status(source, instance, stages, "gate", StageStatus.AWAITING)
    # The ticket's own pointer may name another stage: 1428's reads `spec`/`done`.
    source.workflow_stage_key, source.workflow_stage_status = "spec", StageStatus.DONE
    session.add_all([instance, source])
    session.commit()


def _landed(session: Session, source: Ticket, child: Ticket) -> None:
    source.landed_sha = "0" * 40
    session.add(source)
    session.commit()


def _locked(session: Session, source: Ticket, child: Ticket) -> None:
    source.state_locked = True
    session.add(source)
    session.commit()


NOT_OWED: dict[str, Callable[[Session, Ticket, Ticket], None]] = {
    "a child is open": _open_child,
    "a drive is in flight": _driven_now,
    "a person stopped its last drive": _stopped_by_a_person,
    "an external harness drives it": _external_harness_drove_it,
    "its gate is already started": _gate_already_started,
    "its landing is on record": _landed,
    "a person set its state": _locked,
}


@pytest.mark.parametrize("arrange", NOT_OWED.values(), ids=NOT_OWED.keys())
def test_a_parent_not_owed_a_dispatch_is_not_detected(session, family, arrange):
    source, child, _ = family
    _reviewed_with_gate_pending(session, source)
    arrange(session, source, child)
    assert owed_gate_violations(session) == []


def test_a_parent_that_only_planned_is_not_detected(session, family):
    source, _, _ = family
    assert owed_gate_violations(session) == []


# --- the drive itself -----------------------------------------------------------

_OWN_GATE_STAGES = [
    {"key": "spec", "name": "Spec", "agent_id": "spec", "stage_type": "agent", "order": 1},
    {"key": "verify", "name": "Verify", "agent_id": "verifier", "stage_type": "verify", "order": 2},
    {"key": "gate", "name": "Gate", "agent_id": "", "stage_type": "gate", "order": 3},
    {"key": "done", "name": "Done", "agent_id": "", "stage_type": "agent", "order": 4,
     "terminal": True},
]  # fmt: skip
_OWN_GATE_TRANSITIONS = [
    {"from": "spec", "to": "verify", "when": "pass"},
    {"from": "verify", "to": "gate", "when": "pass"},
    {"from": "gate", "to": "done", "when": "pass"},
]


def test_a_drive_on_a_parent_owed_its_gate_runs_the_gate_instead_of_finalising(
    db_session: Session, tmp_path
):
    """The drive the advice named, and the invariant starts, must run the gate:
    lg-milestone-that-1429's run on 2026-11-18 re-blocked it instead."""
    ws = _make_workspace(
        db_session,
        tmp_path,
        "own-gate-drive",
        stages=_OWN_GATE_STAGES,
        transitions=_OWN_GATE_TRANSITIONS,
    )
    parent = _make_ticket(
        db_session, ws, external_id="og-parent", title="Parent", work_item_type=WorkItemType.FEATURE
    )
    child = _make_ticket(
        db_session, ws, external_id="og-child", title="Child", parent_ticket_id=parent.id
    )
    child.state = TicketState.DONE
    db_session.add(child)
    db_session.commit()
    # Its own run reached review before the child was filed under it.
    instance, stages = OrchestrationService(db_session)._resolve_stages(parent)
    for key in ("spec", "verify"):
        set_stage_status(parent, instance, stages, key, StageStatus.DONE)
    db_session.add_all([instance, parent])
    db_session.commit()

    BuiltinOrchestrator(db_session).execute(parent, _profile(), auto_approve=True)

    db_session.refresh(parent)
    stage_map = _stage_map(db_session, parent)
    assert stage_map["gate"] is StageStatus.DONE, json.dumps(
        {key: str(value) for key, value in stage_map.items()}
    )
    assert parent.block_kind is not BlockKind.HUMAN_ACTION
