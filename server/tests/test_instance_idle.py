"""The idle instance sweep, as loregarden runs it.

lore-eden stops the instance and keeps its record (tested there against real
processes). What is loregarden's is deciding what is still in use, namely the
launching run and its orchestration, recording that run when an agent
launches, and the sweep turning itself off instead of retrying a stop that
failed.
"""

from __future__ import annotations

import fcntl
import json
import logging
import sys
import tempfile
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from lore_eden.instances import (
    CommandTemplate,
    FileInstanceRegistry,
    InstanceKind,
    InstanceManager,
    InstanceRecord,
    InstanceRole,
    InstanceState,
    LaunchRequest,
    TemplateCatalog,
    register_self,
)
from loregarden.config import settings
from loregarden.mcp import local_instance_tools
from loregarden.mcp.caller import ORCHESTRATED_HEADER, RUN_ID_HEADER
from loregarden.models.domain import OrchestrationRunStatus, RunStatus
from loregarden.services import instance_idle
from loregarden.services.instance_idle import SweepState, keep_in_use, sweep_idle_instances
from loregarden.testing.factories import (
    make_agent_run,
    make_orchestration_run,
    make_workspace_ticket,
)
from sqlmodel import Session

IDLE = timedelta(minutes=30)


@pytest.fixture(name="manager")
def manager_fixture(tmp_path: Path) -> Iterator[InstanceManager]:
    """One template, ``static``, serving a directory with the stdlib.

    Off the ports real instances take, and one launching test at a time on this
    machine, as in `test_local_instance_tools.py`.
    """
    catalog = TemplateCatalog()
    catalog.register(
        CommandTemplate(
            project="loregarden",
            name="static",
            kind=InstanceKind.SERVER,
            command=[sys.executable, "-m", "http.server", "{port}", "--bind", "{host}"],
            cwd=str(tmp_path),
            health_path="/",
            port_range=(8300, 8999),
            ready_timeout_seconds=15,
        )
    )
    built = InstanceManager(FileInstanceRegistry(tmp_path / "registry"), catalog)
    with open(Path(tempfile.gettempdir()) / "loregarden-test-instance-ports.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield built
        for view in built.list().instances:
            if view.managed:
                built.stop(view.id)


def _launch(manager: InstanceManager, owner: str | None = None) -> InstanceRecord:
    view = manager.wait_ready(manager.launch(LaunchRequest(template="static", owner=owner)).id)
    assert view.state == InstanceState.READY, view.last_error
    record = manager.registry.get(view.id)
    assert record is not None
    return record


def _record(**overrides) -> InstanceRecord:
    fields = {
        "id": "loregarden-x",
        "project": "loregarden",
        "name": "x",
        "kind": InstanceKind.SERVER,
        "role": InstanceRole.BRANCH,
        "template": "static",
        "pid": 1,
        "host": "127.0.0.1",
        "port": 1,
        "url": "http://127.0.0.1:1",
        "started_at": datetime.now(timezone.utc),
    }
    return InstanceRecord(**{**fields, **overrides})


def _run(session: Session, status: RunStatus, orchestration: OrchestrationRunStatus | None = None):
    ticket = make_workspace_ticket(session, f"lg-idle-{uuid4().hex[:8]}")
    orchestration_run_id = None
    if orchestration is not None:
        orch = make_orchestration_run(
            session, workspace_id=ticket.workspace_id, ticket_id=ticket.id
        )
        orch.status = orchestration
        session.add(orch)
        session.commit()
        orchestration_run_id = orch.id
    return make_agent_run(
        session,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        orchestration_run_id=orchestration_run_id,
        status=status,
    )


# -- what counts as in use -----------------------------------------------------


@pytest.mark.parametrize(
    ("status", "orchestration", "kept"),
    [
        (RunStatus.RUNNING, None, True),
        (RunStatus.QUEUED, None, True),
        (RunStatus.AWAITING_PERMISSION, None, True),
        (RunStatus.SUCCEEDED, None, False),
        (RunStatus.FAILED, None, False),
        # The stage that launched it finished, but its orchestration is still
        # going: a later stage (visual_qa after verify) may be using it.
        (RunStatus.SUCCEEDED, OrchestrationRunStatus.RUNNING, True),
        (RunStatus.SUCCEEDED, OrchestrationRunStatus.QUEUED, True),
        (RunStatus.SUCCEEDED, OrchestrationRunStatus.SUCCEEDED, False),
        (RunStatus.SUCCEEDED, OrchestrationRunStatus.BLOCKED, False),
    ],
)
def test_an_instance_whose_launching_run_is_live_is_kept(
    db_session: Session,
    manager: InstanceManager,
    status: RunStatus,
    orchestration: OrchestrationRunStatus | None,
    kept: bool,
) -> None:
    run = _run(db_session, status, orchestration)
    assert keep_in_use(db_session, manager)(_record(owner=run.id)) is kept


def test_no_owner_or_an_unknown_one_gets_no_veto(
    db_session: Session, manager: InstanceManager
) -> None:
    keep = keep_in_use(db_session, manager)
    assert keep(_record(owner=None)) is False
    assert keep(_record(owner="a-run-another-host-recorded")) is False


def test_an_instance_from_a_template_this_server_lacks_is_not_ours_to_stop(
    db_session: Session, manager: InstanceManager
) -> None:
    keep = keep_in_use(db_session, manager)
    assert keep(_record(template="someone-else/server")) is True
    assert keep(_record(template=None)) is True


# -- the sweep -----------------------------------------------------------------


def test_the_sweep_stops_an_idle_instance_and_spares_main_and_live_runs(
    db_session: Session, manager: InstanceManager, caplog: pytest.LogCaptureFixture
) -> None:
    """Both exclusions at once: the main server, and an instance a live run owns."""
    live = _run(db_session, RunStatus.RUNNING)
    owned = _launch(manager, owner=live.id)
    idle = _launch(manager)
    main = register_self(
        manager.registry,
        project="loregarden",
        name="main",
        kind=InstanceKind.SERVER,
        host="127.0.0.1",
        port=8000,
    )
    assert main is not None
    now = max(owned.started_at, idle.started_at) + IDLE
    try:
        with caplog.at_level(logging.WARNING, logger=instance_idle.__name__):
            sweep = sweep_idle_instances(manager, idle=IDLE, now=now, state=SweepState())
    finally:
        main.release()

    assert sweep is not None
    assert [stop.id for stop in sweep.stopped] == [idle.id]
    assert manager.get(owned.id).state == InstanceState.READY
    stopped = manager.get(idle.id)
    assert stopped.state == InstanceState.EXITED and stopped.idle_stopped_at == now
    assert any(idle.id in message for message in caplog.messages)


def test_a_stop_that_fails_turns_the_sweep_off_with_the_reason(
    manager: InstanceManager, caplog: pytest.LogCaptureFixture
) -> None:
    record = _launch(manager)
    state = SweepState()
    now = record.started_at + IDLE

    with (
        patch.object(
            InstanceManager, "_terminate", side_effect=PermissionError(1, "not permitted")
        ),
        caplog.at_level(logging.WARNING, logger=instance_idle.__name__),
    ):
        first = sweep_idle_instances(manager, idle=IDLE, now=now, state=state)
        second = sweep_idle_instances(manager, idle=IDLE, now=now, state=state)

    assert first is not None and [failure.id for failure in first.failed] == [record.id]
    assert record.id in state.disabled_reason and "not permitted" in state.disabled_reason
    assert second is None  # off, not retrying the same stop every tick
    assert manager.get(record.id).state == InstanceState.READY  # left running, untouched
    assert any("turned itself off" in message for message in caplog.messages)


def test_a_host_that_cannot_signal_a_group_turns_the_sweep_off(manager: InstanceManager) -> None:
    state = SweepState()
    with patch("lore_eden.instances.manager.os", spec=["environ", "getpid"]):
        sweep = sweep_idle_instances(manager, idle=IDLE, state=state)
    assert sweep is not None and sweep.stopped == []
    assert "cannot signal a process group" in state.disabled_reason


@pytest.mark.parametrize(("minutes", "seconds"), [(0, 60.0), (-1, 60.0), (30, 0), (30, -5)])
def test_either_setting_at_zero_or_below_turns_the_sweep_off(
    monkeypatch: pytest.MonkeyPatch, minutes: float, seconds: float
) -> None:
    monkeypatch.setattr(settings, "instance_idle_stop_minutes", minutes)
    monkeypatch.setattr(settings, "instance_idle_sweep_seconds", seconds)
    assert instance_idle.start_instance_idle_loop() is None


# -- launching records the run -------------------------------------------------


def _launch_over_mcp(client: TestClient, headers: dict[str, str]) -> dict:
    response = client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "loregarden_launch_instance",
                "arguments": {"template": "static", "wait_seconds": 15},
            },
        },
    )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert not result.get("isError"), result["content"][0]["text"]
    return json.loads(result["content"][0]["text"])


def test_an_agents_launch_records_its_run_as_the_owner(
    client: TestClient, db_session: Session, manager: InstanceManager
) -> None:
    run = _run(db_session, RunStatus.RUNNING)
    with patch.object(local_instance_tools, "get_instance_manager", return_value=manager):
        launched = _launch_over_mcp(client, {ORCHESTRATED_HEADER: "1", RUN_ID_HEADER: run.id})
    record = manager.registry.get(launched["instance"]["id"])
    assert record is not None and record.owner == run.id


def test_a_launch_with_no_run_has_no_owner(client: TestClient, manager: InstanceManager) -> None:
    with patch.object(local_instance_tools, "get_instance_manager", return_value=manager):
        launched = _launch_over_mcp(client, {})
    record = manager.registry.get(launched["instance"]["id"])
    assert record is not None and record.owner is None
