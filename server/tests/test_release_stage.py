"""A release starts the stage a ticket is due, not the one it had already passed.

lg-carry-product-3526's plan passed on 2027-01-01 at 01:27, the ticket was held
on 3561 a minute later, and when 3561 landed the release put `plan` back to
PENDING and ran it again.
"""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import patch

import pytest
from loregarden.models.domain import (
    AgentRun,
    Artifact,
    ArtifactKind,
    OrchestrationDriver,
    OrchestrationRun,
    OrchestrationRunStatus,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.dependency_hold import record_hold
from loregarden.services.dependency_readiness import UnmetPrerequisite, UnmetReason
from loregarden.services.dependency_release import (
    mark_parked_waits,
    releasable_tickets,
    release_tickets,
)
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.release_stage import plan_outdated_by
from loregarden.services.seed import seed_database
from loregarden.services.tickets.ticket_dependencies import TicketDependencyService
from loregarden.services.workflow_service import resolve_ticket_stages, workflow_instance_for
from loregarden.services.workflow_state import (
    next_executable_stage,
    parse_stage_map,
    set_stage_status,
)
from sqlmodel import Session
from tests.factories import make_workspace_ticket

PLANNED = "server/loregarden/services/alpha.py"


@pytest.fixture(name="waiting")
def waiting_fixture(db_session: Session) -> tuple[Ticket, Ticket]:
    """A ticket with a workflow, and the ticket it waits on."""
    seed_database(db_session)
    prerequisite = make_workspace_ticket(db_session, "stage-prereq")
    ticket = make_workspace_ticket(db_session, "stage-dependent")
    OrchestrationService(db_session).ensure_workflow_instance(ticket, commit=True)
    TicketDependencyService(db_session).add_dependency(ticket.id, prerequisite.id)
    return ticket, prerequisite


def _keys(session: Session, ticket: Ticket) -> list[str]:
    _, stages = resolve_ticket_stages(session, ticket)
    return [stage.key for stage in sorted(stages, key=lambda s: s.order)]


def _finish_through(session: Session, ticket: Ticket, last: str) -> None:
    """Every stage up to ``last`` passed, the cursor left on it, as a driver leaves it."""
    instance = workflow_instance_for(session, ticket.id)
    _, stages = resolve_ticket_stages(session, ticket)
    keys = _keys(session, ticket)
    for key in keys[: keys.index(last) + 1]:
        set_stage_status(ticket, instance, stages, key, StageStatus.DONE)
    ticket.workflow_stage_key = last
    ticket.workflow_stage_status = StageStatus.DONE
    session.add_all([ticket, instance])
    session.add(_run(ticket, last, created_at=utcnow() - timedelta(hours=1)))
    session.commit()


def _run(
    ticket: Ticket, stage_key: str, **fields
) -> AgentRun:  # py-org: allow-kwargs - AgentRun columns
    return AgentRun(
        run_code=f"run_{ticket.external_id}_{stage_key}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="planner",
        stage_key=stage_key,
        status=RunStatus.SUCCEEDED,
        **fields,
    )


def _plan_names(session: Session, ticket: Ticket, *paths: str) -> None:
    session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=ArtifactKind.PLAN,
            title="Plan",
            content_json=json.dumps({"modules_touched": list(paths)}),
        )
    )
    session.commit()


def _hold(
    session: Session,
    ticket: Ticket,
    prerequisite: Ticket,
    *,
    driver: OrchestrationDriver = OrchestrationDriver.BUILTIN_AUTOPILOT,
    stop_at: str = "",
) -> None:
    session.add(
        OrchestrationRun(
            run_code="orch_held",
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            status=OrchestrationRunStatus.SUCCEEDED,
            driver=driver,
            stop_at_stage_key=stop_at,
        )
    )
    ticket.state = TicketState.IN_PROGRESS
    session.add(ticket)
    session.commit()
    record_hold(
        session,
        ticket,
        [UnmetPrerequisite(prerequisite, UnmetReason.NOT_DONE)],
        stage_key=ticket.workflow_stage_key,
    )


def _landed(session: Session, prerequisite: Ticket, *paths: str, recorded: bool = True) -> None:
    session.add(
        _run(
            prerequisite,
            "implement",
            changed_paths_json=json.dumps(list(paths)),
            changed_paths_recorded_at=utcnow() if recorded else None,
        )
    )
    prerequisite.state = TicketState.DONE
    session.add(prerequisite)
    session.commit()


def _release(session: Session, ticket: Ticket) -> str:
    """Release ``ticket`` and return the stage the resumed drive would run."""
    with patch("loregarden.services.dependency_release.schedule_interrupted_resumes"):
        assert release_tickets(session, releasable_tickets(session)) == [ticket.external_id]
    session.refresh(ticket)
    instance = workflow_instance_for(session, ticket.id)
    session.refresh(instance)
    _, stages = resolve_ticket_stages(session, ticket)
    due = next_executable_stage(stages, parse_stage_map(instance, stages))
    assert ticket.workflow_stage_key == due
    return due


def _after(session: Session, ticket: Ticket, key: str) -> str:
    keys = _keys(session, ticket)
    return keys[keys.index(key) + 1]


@pytest.mark.parametrize("last", ["plan", "spec", "test-design"])
def test_a_stage_that_passed_before_the_hold_is_not_run_again(db_session, waiting, last):
    ticket, prerequisite = waiting
    _finish_through(db_session, ticket, last)
    _plan_names(db_session, ticket, PLANNED)
    _hold(db_session, ticket, prerequisite)
    _landed(db_session, prerequisite, "client/src/other.tsx")

    assert _release(db_session, ticket) == _after(db_session, ticket, last)


@pytest.mark.parametrize(
    ("planned", "landed", "recorded"),
    [
        pytest.param([PLANNED], [PLANNED], True, id="landed-on-a-planned-file"),
        pytest.param([PLANNED], [], False, id="landing-recorded-no-files"),
        pytest.param([], ["client/src/other.tsx"], True, id="plan-names-no-files"),
    ],
)
def test_a_plan_whose_ground_moved_or_may_have_is_made_again(
    db_session, waiting, planned, landed, recorded
):
    ticket, prerequisite = waiting
    _finish_through(db_session, ticket, "plan")
    _plan_names(db_session, ticket, *planned)
    _hold(db_session, ticket, prerequisite)
    _landed(db_session, prerequisite, *landed, recorded=recorded)

    assert _release(db_session, ticket) == "plan"


def test_files_changed_under_a_prerequisite_count_as_its_own(db_session, waiting):
    """A milestone runs no stages; its children changed the files."""
    ticket, prerequisite = waiting
    _finish_through(db_session, ticket, "plan")
    _plan_names(db_session, ticket, PLANNED)
    _hold(db_session, ticket, prerequisite)
    child = make_workspace_ticket(db_session, "stage-prereq-child")
    child.parent_ticket_id = prerequisite.id
    _landed(db_session, child, PLANNED)
    prerequisite.state = TicketState.DONE
    db_session.add(prerequisite)
    db_session.commit()

    assert _release(db_session, ticket) == "plan"


@pytest.mark.parametrize("state", [TicketState.WONT_DO, TicketState.DONE])
def test_a_prerequisite_that_changed_nothing_leaves_the_plan_standing(db_session, waiting, state):
    ticket, prerequisite = waiting
    _finish_through(db_session, ticket, "plan")
    _plan_names(db_session, ticket, PLANNED)
    _hold(db_session, ticket, prerequisite)
    _landed(db_session, prerequisite)
    prerequisite.state = state
    db_session.add(prerequisite)
    db_session.commit()

    assert _release(db_session, ticket) == _after(db_session, ticket, "plan")


def test_a_stage_that_had_not_finished_runs(db_session, waiting):
    """The stage that reported the wait is PENDING and still owed."""
    ticket, prerequisite = waiting
    _finish_through(db_session, ticket, "plan")
    owed = _after(db_session, ticket, "plan")
    ticket.workflow_stage_key = owed
    ticket.workflow_stage_status = StageStatus.PENDING
    _hold(db_session, ticket, prerequisite)
    _landed(db_session, prerequisite, "client/src/other.tsx")

    assert _release(db_session, ticket) == owed


@pytest.mark.parametrize(
    ("driver", "stop_at"),
    [
        pytest.param(OrchestrationDriver.BUILTIN_AUTOPILOT, "spec", id="drive-stopped-there"),
        pytest.param(OrchestrationDriver.MANUAL_STAGE, "", id="one-stage-run-by-hand"),
    ],
)
def test_a_release_never_runs_a_stage_nobody_asked_for(db_session, waiting, driver, stop_at):
    ticket, prerequisite = waiting
    _finish_through(db_session, ticket, "spec")
    _hold(db_session, ticket, prerequisite, driver=driver, stop_at=stop_at)
    _landed(db_session, prerequisite, "client/src/other.tsx")

    assert _release(db_session, ticket) == "spec"


def test_a_ticket_parked_on_prerequisites_starts_its_next_stage(db_session, waiting):
    ticket, prerequisite = waiting
    _finish_through(db_session, ticket, "spec")
    _hold(db_session, ticket, prerequisite)
    ticket.state = TicketState.PARKED
    db_session.add(ticket)
    db_session.commit()
    mark_parked_waits(db_session)
    _landed(db_session, prerequisite, PLANNED)

    assert _release(db_session, ticket) == _after(db_session, ticket, "spec")


def test_a_wait_that_ended_without_landing_leaves_the_plan_standing(db_session, waiting):
    """lmkr-deploy-product-46: the ticket it waited on blocked, its files never landed."""
    ticket, prerequisite = waiting
    _finish_through(db_session, ticket, "plan")
    _plan_names(db_session, ticket, PLANNED)
    _hold(db_session, ticket, prerequisite)
    _landed(db_session, prerequisite, PLANNED)
    prerequisite.state = TicketState.BLOCKED
    db_session.add(prerequisite)
    db_session.commit()

    assert plan_outdated_by(db_session, ticket, "plan") == ""

    prerequisite.state = TicketState.DONE
    db_session.add(prerequisite)
    db_session.commit()
    assert PLANNED in plan_outdated_by(db_session, ticket, "plan")
