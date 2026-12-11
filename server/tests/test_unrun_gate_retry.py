"""A gate that could not run parks its stage and is retried alone (lg-tickets-reach-2977).

lg-reference-sources-1912's implement→verify gate did not run on 2026-11-10: its
child capacity lease needed 1 cpu and the run's parent had 0.5 unlent. Recovery
blocked the ticket for a person to "fix the environment, then requeue", and a
requeue re-runs the stage's agent. It sat 25 days holding its milestone; the ten
blocks like it before it were each cleared by a full agent run of a stage that
had already passed.

Driven through the real `BuiltinOrchestrator`, with real gate commands: a
command that exits 69 (`GATE_EX_UNAVAILABLE`) until a marker file exists stands
in for an environment that is broken and then repaired.
"""

from __future__ import annotations

import ast
import inspect
import shlex
from datetime import timedelta
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.core.workflow_loader import get_template_stages, sync_workflow_templates
from loregarden.models.domain import (
    Artifact,
    BlockKind,
    DockerLease,
    DockerLeaseStatus,
    DoctorStatus,
    GateOutcome,
    OrchestrationDriver,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.builtin_orchestrator import BuiltinOrchestrator
from loregarden.services.doctor_unrun_gates import check_unrun_gates
from loregarden.services.gates import gate_recovery
from loregarden.services.gates.gate_attribution import (
    GATE_UNEXAMINABLE_MARKER,
    gate_could_not_examine,
)
from loregarden.services.gates.gate_recovery import GATE_DID_NOT_RUN_REASON, GateDecision
from loregarden.services.gates.gate_runner import GATE_EX_UNAVAILABLE, GateRunResult
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.orchestration_profile import GatesConfig, OrchestrationProfile
from loregarden.services.orchestration_recovery import latest_orchestration_run
from loregarden.services.stages.stage_retry_budget import (
    count_gate_fix_attempts,
    gate_failure_artifact_title,
    resolve_stage_retry_budget,
)
from loregarden.services.stages.stage_transient_retry import (
    count_transient_retries,
    record_transient_retry,
)
from loregarden.services.unrun_gate_park import (
    RETRY_BACKOFF,
    is_unrun_gate_block,
    unrun_gate_artifact_title,
)
from loregarden.services.unrun_gate_resume import UNRUN_GATES_RETRY, due_unrun_gate_violations
from loregarden.services.workflow_state import parse_stage_map, stages_up_to_done_json
from loregarden.testing.factories import make_orchestration_run, make_workspace
from sqlmodel import Session, select
from tests.history_helpers import decision_payloads
from tests.test_owed_gate import (
    FINISHED,
    NEXT,
    _builtin_run,
    _dispatched,
    _gates,
    _passing_agent,
)

SCHEDULE = "loregarden.services.unrun_gate_resume.schedule_interrupted_resumes"
CLOCK = "loregarden.services.unrun_gate_resume.utcnow"


@pytest.fixture(name="agents", autouse=True)
def agents_fixture():
    """Every agent run passes at once; the stages dispatched are the AgentRun rows."""
    with mock.patch.object(CliAgentExecutor, "execute", _passing_agent):
        yield


@pytest.fixture(name="finished")
def finished_fixture(db_session: Session, tmp_path: Path) -> Ticket:
    """A ticket whose FINISHED stage an agent passed; its gate has not run yet."""
    sync_workflow_templates(db_session)
    template = db_session.exec(
        select(WorkflowTemplate).where(WorkflowTemplate.slug == "blobert-tdd")
    ).one()
    workspace = make_workspace(db_session, slug="unrun-gate", repo_path=str(tmp_path))
    ticket = Ticket(
        external_id="unrun-gate-1",
        workspace_id=workspace.id,
        title="Unrun gate",
        state=TicketState.IN_PROGRESS,
        workflow_stage_key=NEXT,
        workflow_stage_status=StageStatus.PENDING,
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            current_stage_key=NEXT,
            stages_json=stages_up_to_done_json(get_template_stages(template), FINISHED),
        )
    )
    db_session.commit()
    _builtin_run(db_session, ticket, FINISHED, finished_at=utcnow() - timedelta(minutes=30))
    return ticket


@pytest.fixture(name="environment")
def environment_fixture(tmp_path: Path) -> Path:
    """The marker whose absence is the broken environment."""
    return tmp_path / "environment-repaired"


def _gate_command(environment: Path) -> str:
    return f"sh -c {shlex.quote(f'test -f {environment} || exit {GATE_EX_UNAVAILABLE}')}"


def _profile(command: str) -> OrchestrationProfile:
    return OrchestrationProfile(
        slug="unrun-gate",
        gates=GatesConfig(enabled=True, commands=[command], autofix_agent_fallback=False),
    )


def _drive(session: Session, ticket: Ticket, command: str) -> None:
    BuiltinOrchestrator(session).execute(ticket, _profile(command), max_stages=1)
    session.refresh(ticket)


def _statuses(session: Session, ticket: Ticket) -> dict[str, StageStatus]:
    instance, stages = OrchestrationService(session)._resolve_stages(ticket)
    return parse_stage_map(instance, stages)


def _later(minutes: float):
    return mock.patch(CLOCK, return_value=utcnow() + timedelta(minutes=minutes))


def _retry(session: Session, *, minutes: float = 600) -> int:
    with _later(minutes), mock.patch(SCHEDULE) as schedule:
        violations = UNRUN_GATES_RETRY.detect(session)
        repaired = UNRUN_GATES_RETRY.repair(session, violations)
    if repaired:
        schedule.assert_called_once()
    return repaired


def _parked(session: Session, ticket: Ticket, environment: Path) -> Ticket:
    _drive(session, ticket, _gate_command(environment))
    assert ticket.state is TicketState.BLOCKED, "the fixture's premise"
    return ticket


# ---- AC1: parked as an environment fault, retried alone once repaired ------


def test_a_gate_that_could_not_run_parks_as_an_environment_fault(
    db_session: Session, finished: Ticket, environment: Path
):
    _drive(db_session, finished, _gate_command(environment))

    assert finished.state is TicketState.BLOCKED
    assert finished.block_kind is BlockKind.HARNESS
    assert _statuses(db_session, finished)[FINISHED] is StageStatus.BLOCKED
    assert is_unrun_gate_block(finished.blocking_issues, FINISHED)
    assert "re-runs by itself" in finished.blocking_issues
    assert _gates(db_session, finished) == [(FINISHED, "unavailable")]
    assert _dispatched(db_session, finished) == [], "no agent was handed the machine's fault"
    assert count_gate_fix_attempts(db_session, finished.id, FINISHED) == 0, (
        "a gate that never ran spends no agent fix attempt"
    )
    (escalation,) = [
        p for p in decision_payloads(db_session, finished.id) if p["decision"] == "repair_escalated"
    ]
    assert escalation["reason"] == GATE_DID_NOT_RUN_REASON


def test_once_repaired_the_gate_alone_is_re_run_and_the_ticket_goes_on(
    db_session: Session, finished: Ticket, environment: Path
):
    _parked(db_session, finished, environment)
    environment.touch()

    assert _retry(db_session) == 1
    db_session.refresh(finished)
    assert finished.state is TicketState.IN_PROGRESS
    assert finished.block_kind is None and not finished.blocking_issues
    assert count_transient_retries(db_session, finished.id, FINISHED) == 1

    _drive(db_session, finished, _gate_command(environment))

    assert _gates(db_session, finished)[:2] == [(FINISHED, "unavailable"), (FINISHED, "passed")]
    assert _dispatched(db_session, finished) == [NEXT], (
        f"only the gate re-runs: '{FINISHED}' is not dispatched again, and the drive goes on "
        f"to '{NEXT}'"
    )


def test_a_gate_still_unable_to_run_parks_again_naming_the_next_retry(
    db_session: Session, finished: Ticket, environment: Path
):
    _parked(db_session, finished, environment)
    assert _retry(db_session) == 1

    _drive(db_session, finished, _gate_command(environment))

    assert finished.state is TicketState.BLOCKED
    assert "(retry 2 of" in finished.blocking_issues
    assert _dispatched(db_session, finished) == []


def test_the_retry_waits_out_its_backoff(db_session: Session, finished: Ticket, environment):
    _parked(db_session, finished, environment)

    with _later(RETRY_BACKOFF.total_seconds() / 60 - 1):
        assert due_unrun_gate_violations(db_session) == []
    with _later(RETRY_BACKOFF.total_seconds() / 60 + 1):
        assert [v.subject_id for v in due_unrun_gate_violations(db_session)] == [finished.id]


def test_the_retry_waits_while_anything_waits_for_capacity(
    db_session: Session, finished: Ticket, environment: Path
):
    _parked(db_session, finished, environment)
    db_session.add(DockerLease(status=DockerLeaseStatus.WAITING, holder_label="pre-push"))
    db_session.commit()

    assert _retry(db_session) == 0
    db_session.refresh(finished)
    assert finished.state is TicketState.BLOCKED


def test_a_spent_budget_stops_retrying_and_says_a_person_is_needed(
    db_session: Session, finished: Ticket, environment: Path
):
    limit = resolve_stage_retry_budget(db_session, finished).max_transient_retries
    for _ in range(limit):
        record_transient_retry(
            db_session, finished.id, FINISHED, run_id="", reason="earlier", message="earlier"
        )

    _parked(db_session, finished, environment)

    assert f"Its {limit} automatic retries are spent" in finished.blocking_issues
    assert _retry(db_session) == 0
    workspace = db_session.get(Workspace, finished.workspace_id)
    finding = check_unrun_gates(db_session, workspace, Path("."))
    assert finding.status is DoctorStatus.FAIL
    assert finished.external_id in finding.finding


def test_the_doctor_names_a_parked_gate_and_what_it_reported(
    db_session: Session, finished: Ticket, environment: Path
):
    workspace = db_session.get(Workspace, finished.workspace_id)
    assert check_unrun_gates(db_session, workspace, Path(".")).status is DoctorStatus.PASS

    _parked(db_session, finished, environment)

    finding = check_unrun_gates(db_session, workspace, Path("."))
    assert finding.status is DoctorStatus.WARN
    assert finished.external_id in finding.finding and FINISHED in finding.finding


def test_a_block_left_by_the_old_writer_is_retried_too(
    db_session: Session, finished: Ticket, environment: Path
):
    """lg-reference-sources-1912's shape: the old summary, and the gate's output
    filed under the gate-failure title, which used to settle the owed gate."""
    _parked(db_session, finished, environment)
    finished.blocking_issues = (
        f"Gate at '{FINISHED}' could not run, so nothing was checked; not a finding in this "
        "ticket's code. Fix the environment it reported (Timeline tab), then requeue."
    )
    db_session.add(finished)
    OrchestrationCallbackService(db_session).attach_artifact(
        finished,
        kind="error",
        title=gate_failure_artifact_title(FINISHED),
        content={"message": "needs 1 cpu; the parent lease holds 0.5 (exceeds_parent_grant)"},
    )
    environment.touch()

    assert _retry(db_session) == 1
    _drive(db_session, finished, _gate_command(environment))

    assert _gates(db_session, finished)[:2] == [(FINISHED, "unavailable"), (FINISHED, "passed")]
    assert _dispatched(db_session, finished) == [NEXT]


def test_a_stage_run_again_since_its_gate_is_not_retried_here(
    db_session: Session, finished: Ticket, environment: Path
):
    """The control: a later run of the stage owns the stage now."""
    _parked(db_session, finished, environment)
    _builtin_run(db_session, finished, NEXT, finished_at=utcnow())

    assert _retry(db_session) == 0


@pytest.mark.parametrize("driver", ["cancelled", "external"])
def test_a_drive_a_person_stopped_or_another_driver_owns_is_left_alone(
    db_session: Session, finished: Ticket, environment: Path, driver: str
):
    _parked(db_session, finished, environment)
    last = latest_orchestration_run(db_session, finished)
    if driver == "cancelled":
        last.cancel_requested_at = utcnow()
    else:
        last.driver = OrchestrationDriver.EXTERNAL_MCP
    db_session.add(last)
    db_session.commit()

    with _later(600):
        assert due_unrun_gate_violations(db_session) == [], "not reported as due either"
    assert _retry(db_session) == 0


def test_a_ticket_a_person_locked_is_left_alone(
    db_session: Session, finished: Ticket, environment: Path
):
    _parked(db_session, finished, environment)
    finished.state_locked = True
    db_session.add(finished)
    db_session.commit()

    assert _retry(db_session) == 0


def test_the_retry_is_registered_on_the_reconcile_timer():
    assert UNRUN_GATES_RETRY in INVARIANTS


# ---- AC2: a gate that ran and found a defect still blocks as work ----------


def test_a_gate_that_ran_and_failed_blocks_as_work_and_is_not_parked(
    db_session: Session, finished: Ticket
):
    _drive(db_session, finished, "false")

    assert finished.state is TicketState.BLOCKED
    assert finished.block_kind is BlockKind.WORK
    assert not is_unrun_gate_block(finished.blocking_issues, FINISHED)
    assert count_gate_fix_attempts(db_session, finished.id, FINISHED) == 1
    assert _retry(db_session) == 0


# ---- Prevention: every way a gate reaches no verdict parks ------------------


def _seeded_gate_blocks(session: Session, result: GateRunResult) -> Ticket:
    workspace = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    ticket = session.exec(
        select(Ticket).where(
            Ticket.workspace_id == workspace.id, Ticket.work_item_type == WorkItemType.TASK
        )
    ).first()
    instance, stages = OrchestrationService(session)._resolve_stages(ticket)
    from_stage = ticket.workflow_stage_key
    orch_run = make_orchestration_run(session, workspace_id=workspace.id, ticket_id=ticket.id)
    with mock.patch(
        "loregarden.services.gates.gate_recovery.run_transition_gates", return_value=result
    ) as gates:
        decision = BuiltinOrchestrator(session).gates.run_gates_with_autofix(
            ticket,
            OrchestrationProfile(slug="loregarden"),
            next(stage for stage in stages if stage.key == from_stage),
            instance,
            stages,
            orch_run,
            from_stage=from_stage,
            to_stage="next",
        )
    assert gates.called
    assert decision is GateDecision.BLOCKED
    session.refresh(ticket)
    return ticket


#: Every way a gate reaches no verdict: each outcome the enum says reached none,
#: and a gate that ran but examined nothing.
_NO_VERDICTS = [
    pytest.param(
        GateRunResult(ok=False, outcome=outcome, message="gate: did not run"), id=outcome.value
    )
    for outcome in GateOutcome
    if outcome.reached_no_verdict
] + [
    pytest.param(
        GateRunResult(
            ok=False,
            outcome=GateOutcome.FAILED,
            message=f"{GATE_UNEXAMINABLE_MARKER}: fatal: this operation must be run in a work tree",
        ),
        id="examined-nothing",
    )
]


@pytest.mark.parametrize("result", _NO_VERDICTS)
def test_every_gate_that_reached_no_verdict_parks_for_a_retry_never_a_work_block(
    db_session: Session, result: GateRunResult
):
    if result.outcome is GateOutcome.FAILED:
        assert gate_could_not_examine(result.message), "the case's premise"

    ticket = _seeded_gate_blocks(db_session, result)

    stage = ticket.workflow_stage_key
    assert ticket.block_kind is BlockKind.HARNESS
    assert is_unrun_gate_block(ticket.blocking_issues, stage), ticket.blocking_issues
    assert count_gate_fix_attempts(db_session, ticket.id, stage) == 0
    titles = db_session.exec(select(Artifact.title).where(Artifact.ticket_id == ticket.id)).all()
    assert unrun_gate_artifact_title(stage) in titles


def test_only_the_park_and_the_work_block_write_a_gate_block():
    """Enumerates the writers: a new place gate recovery blocks a ticket must be
    one of these two, or this test names it."""
    tree = ast.parse(inspect.getsource(gate_recovery))
    writers = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        for call in ast.walk(node)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "block_ticket"
    }
    assert writers == {"_park_on_unrun_gate", "_block_after_gate_failure"}
    work_block = inspect.getsource(gate_recovery.GateRecovery._block_after_gate_failure)
    assert "BlockKind.HARNESS" not in work_block, "a gate that ran found work"
