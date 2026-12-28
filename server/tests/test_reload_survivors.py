"""A landed change does not idle the machine waiting for agents that outlive the reload.

2026-12-23: main moved at 20:25Z with six tickets running. Every lane was held for
the slowest agent, and nothing at all ran from 20:57 to 21:00.
"""

from __future__ import annotations

import subprocess
import sys
from datetime import datetime, timezone
from unittest import mock

import pytest
from loregarden.models.domain import (
    AgentRun,
    AgentTransport,
    ExternalHarness,
    OrchestrationDriver,
    OrchestrationRunStatus,
    ProcessState,
    RunStatus,
    StageStatus,
    TicketState,
)
from loregarden.services import follow_main as follow_main_module
from loregarden.services import process_identity, reload_hold
from loregarden.services.runs import run_reattach
from loregarden.services.runs.run_output_files import paths_for
from loregarden.services.runs.run_service import fail_interrupted_runs
from loregarden.services.self_improve_restart import evaluate_reload_readiness
from loregarden.services.tree_publish_claims import write_claim
from loregarden.testing.factories import make_agent_run, make_orchestration_run, make_ticket
from sqlmodel import Session, select


@pytest.fixture(name="agent")
def agent_fixture():
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    yield proc
    proc.kill()
    proc.wait(timeout=5)


@pytest.fixture(name="driven")
def driven_fixture(db_session: Session, agent):
    """A ticket the server drives, its stage's detached agent working."""
    from loregarden.models.domain import Workspace

    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    ticket = make_ticket(
        db_session,
        workspace_id=workspace.id,
        external_id="lg-survivor-1",
        state=TicketState.IN_PROGRESS,
    )
    ticket.workflow_stage_key = "implement"
    ticket.workflow_stage_status = StageStatus.RUNNING
    orch = make_orchestration_run(
        db_session, workspace_id=workspace.id, ticket_id=ticket.id, run_code="orch_survivor"
    )
    orch.status = OrchestrationRunStatus.RUNNING
    orch.driver = OrchestrationDriver.BUILTIN_AUTOPILOT
    orch.last_seen_at = datetime.now(timezone.utc)
    run = make_agent_run(
        db_session,
        workspace_id=workspace.id,
        ticket_id=ticket.id,
        run_code="run_survivor",
        orchestration_run_id=orch.id,
        stage_key="implement",
        status=RunStatus.RUNNING,
    )
    run.agent_pid = agent.pid
    run.agent_pid_identity = process_identity.identify(agent.pid).stamp
    run.agent_transport = AgentTransport.TMUX
    db_session.add_all([ticket, orch, run])
    db_session.commit()
    return ticket, orch, run


def _survives(session: Session) -> bool:
    state = evaluate_reload_readiness(session)
    assert state["blockers"], "nothing is in flight, so this proves nothing"
    return state["all_survive"]


def test_a_detached_agent_and_the_drive_above_it_outlive_a_restart(db_session, driven):
    assert _survives(db_session)


@pytest.mark.parametrize(
    "change",
    [
        {"agent_transport": None},
        {"agent_pid": None},
        {"agent_pid_identity": "another process"},
        {"status": RunStatus.AWAITING_PERMISSION},
        {"handoff_accepted_at": datetime(2026, 12, 23, tzinfo=timezone.utc)},
        {"stage_key": "home-chat"},
        {"external_harness": ExternalHarness.CLAUDE_CODE},
    ],
    ids=lambda change: next(iter(change)),
)
def test_a_run_no_later_server_could_adopt_is_waited_for(db_session, driven, change):
    _ticket, _orch, run = driven
    run.sqlmodel_update(change)
    db_session.add(run)
    db_session.commit()

    assert not _survives(db_session)


def test_a_stage_between_agents_is_waited_for(db_session, driven):
    """Its gates and commit run in this process, with no agent to outlive it."""
    _ticket, _orch, run = driven
    run.status = RunStatus.SUCCEEDED
    db_session.add(run)
    db_session.commit()

    assert not _survives(db_session)


def test_a_running_stage_with_no_surviving_agent_is_waited_for(db_session, driven):
    ticket, _orch, _run = driven
    other = make_ticket(db_session, workspace_id=ticket.workspace_id, external_id="lg-survivor-2")
    other.workflow_stage_key = "verify"
    other.workflow_stage_status = StageStatus.RUNNING
    db_session.add(other)
    db_session.commit()

    assert not _survives(db_session)


def test_an_orchestration_without_an_agent_of_its_own_is_waited_for(db_session, driven):
    ticket, _orch, _run = driven
    parent = make_ticket(
        db_session, workspace_id=ticket.workspace_id, external_id="lg-survivor-parent"
    )
    orch = make_orchestration_run(
        db_session, workspace_id=ticket.workspace_id, ticket_id=parent.id, run_code="orch_parent"
    )
    orch.status = OrchestrationRunStatus.RUNNING
    orch.driver = OrchestrationDriver.BUILTIN_AUTOPILOT
    orch.last_seen_at = datetime.now(timezone.utc)
    db_session.add(orch)
    db_session.commit()

    assert not _survives(db_session)


def test_a_drive_from_outside_is_waited_for(db_session, driven):
    _ticket, orch, _run = driven
    orch.driver = next(
        d for d in OrchestrationDriver if d is not OrchestrationDriver.BUILTIN_AUTOPILOT
    )
    db_session.add(orch)
    db_session.commit()

    assert not _survives(db_session)


def test_a_tree_publish_is_waited_for(db_session, driven):
    ticket, _orch, _run = driven
    write_claim(db_session, ticket.id, ticket.workspace_id)

    assert not _survives(db_session)


def _waiting_on(session: Session) -> list[tuple[str, str]]:
    lines = evaluate_reload_readiness(session)["waiting_on"]
    return [(line["external_id"], line["doing"]) for line in lines]


def test_a_wait_names_only_what_the_restart_would_cut_short(db_session, driven):
    """The surviving agent is in flight too, and is not what the update waits for."""
    ticket, _orch, _run = driven
    assert _waiting_on(db_session) == []

    other = make_ticket(db_session, workspace_id=ticket.workspace_id, external_id="lg-survivor-2")
    other.workflow_stage_key = "verify"
    other.workflow_stage_status = StageStatus.RUNNING
    db_session.add(other)
    for n in range(2):
        make_agent_run(
            db_session,
            workspace_id=ticket.workspace_id,
            run_code=f"run_chat_{n}",
            stage_key="home-chat",
            status=RunStatus.RUNNING,
        )
    db_session.commit()

    assert _waiting_on(db_session) == [("lg-survivor-2", "at verify"), ("", "2 chat turns")]


def test_a_ticket_waited_for_twice_over_is_named_once(db_session, driven):
    """Its publish, stage, run and drive all count; the publish says most."""
    ticket, _orch, run = driven
    run.agent_transport = None
    db_session.add(run)
    db_session.commit()
    assert _waiting_on(db_session) == [("lg-survivor-1", "at implement")]

    write_claim(db_session, ticket.id, ticket.workspace_id)
    assert _waiting_on(db_session) == [("lg-survivor-1", "publishing")]


def test_follow_main_neither_waits_nor_holds_for_a_surviving_agent(db_session, driven):
    from loregarden.models.domain import Workspace

    reload_hold.reset()
    workspace = db_session.get(Workspace, driven[0].workspace_id)

    assert follow_main_module._waiting(db_session, workspace, "main moved", "abc") is None
    assert not reload_hold.holds_starts()


def test_nothing_starts_between_the_reload_request_and_the_reload():
    reload_hold.reset()
    reload_hold.hold_through_reload()
    try:
        assert reload_hold.holds_starts()
        reload_hold.note_settled()
        assert not reload_hold.holds_starts()
    finally:
        reload_hold.reset()


@pytest.fixture(name="ended")
def ended_fixture(db_session: Session, driven, tmp_path, monkeypatch) -> AgentRun:
    """The agent finished, recording its exit code, while no server was up."""
    from loregarden.config import settings

    monkeypatch.setattr(settings, "run_log_dir", tmp_path)
    run = driven[2]
    paths_for(run.run_code, run.id).rc.write_text("0", encoding="utf-8")
    monkeypatch.setattr(run_reattach, "liveness", lambda *_: ProcessState.GONE)
    return run


def test_a_run_that_finished_during_the_restart_is_settled_not_failed(db_session, ended):
    with mock.patch.object(run_reattach, "_supervise") as supervised:
        run_reattach.reattach_surviving_runs(db_session)
        assert not supervised.called, "boot's sweeps would read the stage half settled"
        assert fail_interrupted_runs(db_session) == []
        settled = run_reattach.settle_runs_finished_while_down(db_session, interval_seconds=0)

    assert [run.id for run in settled] == [ended.id]
    assert supervised.call_args.args[0] == ended.id


def test_a_run_that_died_without_an_exit_code_is_still_failed(db_session, ended):
    paths_for(ended.run_code, ended.id).rc.unlink()

    assert run_reattach.settle_runs_finished_while_down(db_session) == []
    assert [run.id for run in fail_interrupted_runs(db_session)] == [ended.id]


def test_a_run_whose_settlement_was_already_claimed_is_failed_not_stranded(db_session, ended):
    """A second settlement would decline the claim and leave the run RUNNING for good."""
    ended.finished_at = datetime.now(timezone.utc)
    db_session.add(ended)
    db_session.commit()

    assert run_reattach.settle_runs_finished_while_down(db_session) == []
    assert [run.id for run in fail_interrupted_runs(db_session)] == [ended.id]
