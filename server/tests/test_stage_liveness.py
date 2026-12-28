"""A stage reading RUNNING has a live run, a live drive or an open fan-out behind it.

blob-core-absorption-147 read `spec/running` with nothing behind it until the
sweep blocked it, and nothing on the timer ever recorded that it had happened.
`running_stages_have_a_live_run` detects the state with the same reading the
sweep settles it by (`stage_liveness.stranded_running_tickets`) and re-runs the
stage; these prove every writer of RUNNING leaves something live behind, and
that the repair re-runs rather than waits for a person.
"""

from __future__ import annotations

import ast
import functools
from collections.abc import Callable
from pathlib import Path
from unittest import mock

import pytest
from loregarden.mcp.tools import execute_tool, normalize_tool_arguments
from loregarden.models.domain import (
    AgentRun,
    OrchestrationDriver,
    OrchestrationRunStatus,
    RunStatus,
    StageFanoutGroup,
    StageStatus,
    Ticket,
    UpdateTicketRequest,
)
from loregarden.services import orchestration_run_start as orchestration_module
from loregarden.services.invariant_registry import RUNNING_STAGES_HAVE_A_LIVE_RUN
from loregarden.services.invariants import run_invariant
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.runs.run_service import fail_interrupted_orchestration_runs
from loregarden.services.seed import seed_database
from loregarden.services.stages.stage_liveness import stranded_running_tickets
from loregarden.services.stages.stage_retry_budget import resolve_stage_retry_budget
from loregarden.services.stages.stage_transient_retry import (
    count_transient_retries,
    record_transient_retry,
)
from sqlmodel import Session, select
from tests.source_ast import parse_source

STAGE = "testing"
SCHEDULE = "loregarden.services.parked_stage_resume.schedule_interrupted_resumes"


def _ticket(session: Session) -> Ticket:
    ticket = session.exec(
        select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
    ).first()
    assert ticket is not None
    return ticket


@pytest.fixture
def session(isolated_db):
    with Session(isolated_db) as session:
        seed_database(session)
        yield session


@pytest.fixture
def stranded(session):
    """STAGE read RUNNING, its run ended and its drive died before it was settled."""
    ticket = _ticket(session)
    orch_run = OrchestrationCallbackService(session).start_orchestration_run(
        ticket, driver=OrchestrationDriver.BUILTIN_AUTOPILOT, profile_slug="default"
    )
    run = OrchestrationService(session).start_run(
        ticket, stage_key=STAGE, orchestration_run_id=orch_run.id
    )
    run.status = RunStatus.SUCCEEDED
    session.add(run)
    session.commit()
    orch_run.status = OrchestrationRunStatus.FAILED
    session.add(orch_run)
    session.commit()
    session.refresh(ticket)
    assert ticket.workflow_stage_status is StageStatus.RUNNING, "the fixture's premise"
    return ticket


# ---- the invariant ------------------------------------------------------------


def test_the_invariant_finds_a_stage_with_nothing_behind_it(session, stranded):
    found = RUNNING_STAGES_HAVE_A_LIVE_RUN.detect(session)
    assert [v.subject_id for v in found] == [stranded.id]


def test_the_repair_re_runs_the_stage_and_charges_its_budget(session, stranded):
    with mock.patch(SCHEDULE) as schedule:
        check = run_invariant(session, RUNNING_STAGES_HAVE_A_LIVE_RUN)
    session.refresh(stranded)

    assert check.repaired == 1
    schedule.assert_called_once()
    assert stranded.workflow_stage_status is StageStatus.PENDING
    assert stranded.blocking_issues == ""
    assert count_transient_retries(session, stranded.id, STAGE) == 1
    assert RUNNING_STAGES_HAVE_A_LIVE_RUN.detect(session) == []


def test_a_stage_that_strands_every_time_stops_at_its_budget(session, stranded):
    """The requeue used to clear the very marker the re-run was charged to."""
    budget = resolve_stage_retry_budget(session, stranded).max_transient_retries
    for _ in range(budget):
        record_transient_retry(
            session, stranded.id, STAGE, run_id="", reason="stranded_stage", message="x"
        )
    with mock.patch(SCHEDULE) as schedule:
        run_invariant(session, RUNNING_STAGES_HAVE_A_LIVE_RUN)
    session.refresh(stranded)

    assert all(not call.args[0] for call in schedule.call_args_list), "nothing re-runs"
    assert stranded.workflow_stage_status is StageStatus.BLOCKED
    assert count_transient_retries(session, stranded.id, STAGE) == budget


def test_a_re_run_keeps_the_count_it_was_charged(session, stranded):
    """Two strandings in a row are two retries, not one each time."""
    with mock.patch(SCHEDULE):
        run_invariant(session, RUNNING_STAGES_HAVE_A_LIVE_RUN)
    session.refresh(stranded)
    orch_run = OrchestrationCallbackService(session).start_orchestration_run(
        stranded, driver=OrchestrationDriver.BUILTIN_AUTOPILOT, profile_slug="default"
    )
    run = OrchestrationService(session).start_run(
        stranded, stage_key=STAGE, orchestration_run_id=orch_run.id
    )
    run.status = RunStatus.SUCCEEDED
    orch_run.status = OrchestrationRunStatus.FAILED
    session.add_all([run, orch_run])
    session.commit()

    with mock.patch(SCHEDULE):
        run_invariant(session, RUNNING_STAGES_HAVE_A_LIVE_RUN)

    assert count_transient_retries(session, stranded.id, STAGE) == 2


def test_a_stage_with_a_live_run_is_not_stranded(session):
    ticket = _ticket(session)
    OrchestrationService(session).start_run(ticket, stage_key=STAGE)
    session.refresh(ticket)
    assert ticket.workflow_stage_status is StageStatus.RUNNING
    assert stranded_running_tickets(session) == []


def test_an_open_fanout_backs_its_running_stage(session, stranded):
    """`launch_fanout` marks the stage RUNNING with no single run owning it."""
    session.add(
        StageFanoutGroup(
            workspace_id=stranded.workspace_id,
            ticket_id=stranded.id,
            stage_key=STAGE,
            attempt_count=2,
        )
    )
    session.commit()
    assert stranded_running_tickets(session) == []


# ---- the writers ----------------------------------------------------------------


def test_start_run_commits_the_stage_with_its_run(session, isolated_db):
    """The stage used to commit RUNNING before its run existed."""
    ticket = _ticket(session)
    with (
        mock.patch.object(orchestration_module, "_run_code", side_effect=RuntimeError("boom")),
        pytest.raises(RuntimeError),
    ):
        OrchestrationService(session).start_run(ticket, stage_key=STAGE)
    session.rollback()

    with Session(isolated_db) as fresh:
        reread = fresh.get(Ticket, ticket.id)
        assert reread is not None
        assert reread.workflow_stage_status is not StageStatus.RUNNING
        assert fresh.exec(select(AgentRun).where(AgentRun.ticket_id == ticket.id)).all() == []
        assert stranded_running_tickets(fresh) == []


def test_an_mcp_stage_start_runs_under_its_live_drive(session):
    ticket = _ticket(session)
    callbacks = OrchestrationCallbackService(session)
    orch_run = callbacks.start_orchestration_run(
        ticket, driver=OrchestrationDriver.EXTERNAL_MCP, profile_slug="default"
    )
    callbacks.start_stage(orch_run, ticket, stage_key=STAGE)
    session.refresh(ticket)
    assert ticket.workflow_stage_status is StageStatus.RUNNING
    assert stranded_running_tickets(session) == []
    # And once that drive is gone, the stage is stranded, which is what the
    # invariant is for.
    fail_interrupted_orchestration_runs(session, ticket_id=ticket.id)
    assert [t.id for t in stranded_running_tickets(session)] == [ticket.id]


def _stage_updates(session: Session, ticket: Ticket) -> None:
    OrchestrationService(session).update_ticket_manual(
        ticket, UpdateTicketRequest(title="renamed", stage_updates={STAGE: StageStatus.RUNNING})
    )


def _one_stage(session: Session, ticket: Ticket) -> None:
    OrchestrationService(session).update_ticket_manual(
        ticket,
        UpdateTicketRequest(title="renamed", stage_key=STAGE, stage_status=StageStatus.RUNNING),
    )


def _cursor_pair(session: Session, ticket: Ticket) -> None:
    OrchestrationService(session).update_ticket_manual(
        ticket,
        UpdateTicketRequest(
            title="renamed", workflow_stage_key=STAGE, workflow_stage_status=StageStatus.RUNNING
        ),
    )


def _mcp_set_ticket_workflow(session: Session, ticket: Ticket) -> None:
    name = "loregarden_set_ticket_workflow"
    args = {"ticket_id": ticket.id, "stage_key": STAGE, "stage_status": "running"}
    execute_tool(session, name, normalize_tool_arguments(name, args))


#: Writers that set a status they were handed; the source scan below cannot see
#: them, since no `StageStatus.RUNNING` appears at the call.
MANUAL_WRITERS: dict[str, Callable[[Session, Ticket], None]] = {
    "stage_updates": _stage_updates,
    "stage_key + stage_status": _one_stage,
    "workflow_stage_key + workflow_stage_status": _cursor_pair,
    "loregarden_set_ticket_workflow": _mcp_set_ticket_workflow,
}


@pytest.mark.parametrize("writer", MANUAL_WRITERS.values(), ids=MANUAL_WRITERS.keys())
def test_no_manual_writer_sets_running_with_nothing_behind_it(session, writer):
    ticket = _ticket(session)
    before = ticket.workflow_stage_status
    with pytest.raises(ValueError, match="cannot be set to running"):
        writer(session, ticket)
    session.rollback()
    session.refresh(ticket)
    assert ticket.workflow_stage_status == before
    assert stranded_running_tickets(session) == []


@pytest.mark.parametrize("writer", MANUAL_WRITERS.values(), ids=MANUAL_WRITERS.keys())
def test_a_manual_writer_may_set_running_under_a_live_run(session, writer):
    ticket = _ticket(session)
    run = OrchestrationService(session).start_run(ticket, stage_key=STAGE)
    assert run.status is RunStatus.RUNNING
    writer(session, ticket)
    assert stranded_running_tickets(session) == []


# ---- every writer of the status --------------------------------------------------

_SOURCE_ROOT = Path(__file__).resolve().parents[1] / "loregarden"

#: Every function that writes `StageStatus.RUNNING` itself, and what is live
#: behind the stage once it does. `MANUAL_WRITERS` above covers the writers
#: handed the status.
RUNNING_WRITERS: dict[str, str] = {
    "services/orchestration_run_start.py:start_run": (
        "same commit: the AgentRun is committed with the stage "
        "(test_start_run_commits_the_stage_with_its_run)"
    ),
    "services/orchestration_callbacks.py:start_stage": (
        "the orchestration run it is handed, whose lease it touches first "
        "(test_an_mcp_stage_start_runs_under_its_live_drive)"
    ),
    "services/stages/stage_fanout_service.py:launch_fanout": (
        "the PENDING fan-out group created before the stage is marked "
        "(test_an_open_fanout_backs_its_running_stage)"
    ),
    "services/tickets/ticket_manual_edit.py:update_ticket_manual": (
        "refuses RUNNING before any write unless something live is behind the ticket "
        "(test_no_manual_writer_sets_running_with_nothing_behind_it)"
    ),
    "agents/executors/permission_bridge.py:_resume_after_approval": (
        "the run it resumes, AWAITING_PERMISSION (live) until it is set RUNNING after"
    ),
}


def _is_running(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "RUNNING"
        and isinstance(node.value, ast.Name)
        and node.value.id == "StageStatus"
    )


def _assigns_running(value: ast.AST) -> bool:
    if isinstance(value, ast.IfExp):
        return _assigns_running(value.body) or _assigns_running(value.orelse)
    return _is_running(value)


def _writes_running(function: ast.AST) -> bool:
    """A call handed the status, or a name, attribute or item assigned it."""
    for node in ast.walk(function):
        if isinstance(node, ast.Call) and any(
            _is_running(arg) for arg in [*node.args, *(k.value for k in node.keywords)]
        ):
            return True
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            if _assigns_running(node.value):
                return True
    return False


@functools.cache
def _discovered_running_writers() -> frozenset[str]:
    found: set[str] = set()
    for path in sorted(_SOURCE_ROOT.rglob("*.py")):
        text = path.read_text()
        if "StageStatus.RUNNING" not in text:
            continue
        relative = path.relative_to(_SOURCE_ROOT).as_posix()
        for node in ast.walk(parse_source(text, relative)):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                inner = any(
                    child is not node and isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
                    for child in ast.walk(node)
                )
                if _writes_running(node) and not inner:
                    found.add(f"{relative}:{node.name}")
    return frozenset(found)


@pytest.mark.usefixtures("package_trees")
def test_every_writer_of_running_leaves_something_live_behind():
    discovered = _discovered_running_writers()

    unenumerated = sorted(discovered - set(RUNNING_WRITERS))
    assert not unenumerated, (
        "These set a stage running and are not in RUNNING_WRITERS. Commit the run (or "
        "hold a live orchestration or fan-out) with the stage or before it, and record "
        f"how here; a running stage with nothing behind it moves for no one: {unenumerated}"
    )
    gone = sorted(set(RUNNING_WRITERS) - discovered)
    assert not gone, f"RUNNING_WRITERS names functions that no longer write it: {gone}"
