"""The reconcile sweep that stops processes an agent left running in its worktree."""

from __future__ import annotations

import dataclasses
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

import pytest
from loregarden.config import settings
from loregarden.models.domain import (
    AgentRun,
    BaxterChatMessage,
    BaxterChatSession,
    RunStatus,
    Worktree,
    WorktreeState,
)
from loregarden.services.orphaned_run_processes import (
    process_cwds,
    reap_orphaned_run_processes,
    session_leader_gone,
)
from loregarden.services.orphaned_temp_processes import ProcessRow, list_processes
from loregarden.services.reconciliation import PERIODIC_STEPS
from loregarden.testing.factories import make_ticket, make_workspace
from sqlmodel import Session

#: Stays up the way a backgrounded `yes > /dev/null` does, and says when it is.
_SLEEPER = "import pathlib, sys, time\npathlib.Path(sys.argv[1]).touch()\ntime.sleep(300)\n"


@pytest.fixture(autouse=True)
def _sweep_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """conftest turns the process sweeps off for every other test; these are its own."""
    monkeypatch.setattr(settings, "orphaned_temp_process_sweep_enabled", True)
    monkeypatch.setattr(settings, "sandbox", False)


def _alive(pid: int) -> bool:
    """Running, not a zombie waiting for launchd to reap it."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    state = subprocess.run(
        ["ps", "-o", "state=", "-p", str(pid)], capture_output=True, text=True, check=False
    ).stdout.strip()[:1]
    return state != "Z"


def _wait_gone(pid: int, timeout: float = 5) -> bool:
    deadline = time.monotonic() + timeout
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    return not _alive(pid)


@pytest.fixture
def worktree_dir(tmp_path: Path) -> Path:
    path = tmp_path / "ticket-worktree"
    path.mkdir()
    return path


@pytest.fixture
def ticket_worktree(db_session: Session, worktree_dir: Path) -> Worktree:
    """An active ticket worktree whose only run has finished."""
    workspace = make_workspace(db_session, slug="orphans")
    ticket = make_ticket(db_session, workspace_id=workspace.id, external_id="orph-1")
    run = AgentRun(
        run_code="r-1",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        agent_id="backend_implementer",
        status=RunStatus.SUCCEEDED,
    )
    db_session.add(run)
    db_session.commit()
    row = Worktree(
        workspace_id=workspace.id,
        agent_run_id=run.id,
        ticket_id=ticket.id,
        worktree_path=str(worktree_dir),
        branch="orph-1",
        parent_branch="main",
        state=WorktreeState.ACTIVE,
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


@pytest.fixture
def stray(worktree_dir: Path, tmp_path: Path) -> Iterator[int]:
    """A process backgrounded by a shell that has since exited, as an agent's Bash leaves one.

    The shell leads a session of its own (Claude Code starts each command that
    way), puts the sleeper in the background in the worktree, and exits: the
    sleeper's session has no leader, and its parent is gone.
    """
    ready = tmp_path / "stray.ready"
    shell = subprocess.run(
        [
            "/bin/sh",
            "-c",
            f'"{sys.executable}" -c "$0" "$1" >/dev/null 2>&1 & echo $!',
            _SLEEPER,
            str(ready),
        ],
        cwd=worktree_dir,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
        start_new_session=True,
    )
    pid = int(shell.stdout)
    deadline = time.monotonic() + 10
    while not ready.exists():
        assert time.monotonic() < deadline, "the stray never started"
        time.sleep(0.05)
    yield pid
    if _alive(pid):
        os.kill(pid, signal.SIGKILL)


def _adopted(pid: int):
    """The real `ps` rows, with ``pid`` shown as adopted by pid 1.

    On macOS it already is. On a Linux host with a child subreaper (a CI
    container's init, `systemd --user`) the orphan goes to the subreaper
    instead, which is still "whatever started it is gone" — only the number
    differs, so the row says 1 rather than the test depending on the host.
    """

    def rows() -> list[ProcessRow]:
        listed = list_processes()
        mine = [r for r in listed if r.pid == pid]
        assert mine, f"pid {pid} is not in ps"
        if sys.platform == "darwin":
            assert mine[0].ppid == 1, f"expected launchd to adopt {pid}, got ppid {mine[0].ppid}"
        return [dataclasses.replace(r, ppid=1) if r.pid == pid else r for r in listed]

    return rows


def _only(rows_fn, pid: int):
    return lambda: [r for r in rows_fn() if r.pid == pid]


def test_a_stray_left_in_a_worktree_no_run_holds_is_stopped(
    db_session: Session, ticket_worktree: Worktree, stray: int
) -> None:
    assert session_leader_gone(stray), "fixture: the stray's session must have lost its leader"
    sweep = reap_orphaned_run_processes(db_session, processes=_only(_adopted(stray), stray))
    assert [s.pid for s in sweep.stopped] == [stray]
    assert sweep.stopped[0].holder == str(Path(ticket_worktree.worktree_path).resolve())
    assert _wait_gone(stray)


def test_a_stray_is_kept_while_its_ticket_has_an_unfinished_run(
    db_session: Session, ticket_worktree: Worktree, stray: int
) -> None:
    db_session.add(
        AgentRun(
            run_code="r-2",
            ticket_id=ticket_worktree.ticket_id,
            workspace_id=ticket_worktree.workspace_id,
            agent_id="backend_implementer",
            status=RunStatus.RUNNING,
        )
    )
    db_session.commit()
    sweep = reap_orphaned_run_processes(db_session, processes=_only(_adopted(stray), stray))
    assert sweep.stopped == []
    assert _alive(stray)


def test_a_process_outside_every_tracked_worktree_is_kept(
    db_session: Session, ticket_worktree: Worktree, stray: int, worktree_dir: Path
) -> None:
    ticket_worktree.worktree_path = str(worktree_dir.parent / "some-other-checkout")
    db_session.add(ticket_worktree)
    db_session.commit()
    sweep = reap_orphaned_run_processes(db_session, processes=_only(_adopted(stray), stray))
    assert sweep.stopped == []
    assert _alive(stray)


def test_a_chat_worktree_with_a_turn_in_flight_is_held(
    db_session: Session, ticket_worktree: Worktree, stray: int
) -> None:
    chat = BaxterChatSession(workspace_id=ticket_worktree.workspace_id)
    db_session.add(chat)
    db_session.commit()
    db_session.add(BaxterChatMessage(session_id=chat.id, role="assistant", status="pending"))
    ticket_worktree.ticket_id = None
    ticket_worktree.chat_session_id = chat.id
    db_session.add(ticket_worktree)
    db_session.commit()
    sweep = reap_orphaned_run_processes(db_session, processes=_only(_adopted(stray), stray))
    assert sweep.stopped == []
    assert _alive(stray)


def test_a_process_that_leads_its_own_session_is_never_judged() -> None:
    """A server loregarden launched detached leads its session; it is not a stray."""
    assert not session_leader_gone(4242, session_of=lambda pid: pid)


def test_a_session_whose_leader_is_alive_is_kept() -> None:
    """Started from a terminal or tmux: the shell that leads it is still there."""
    assert not session_leader_gone(4242, session_of=lambda _pid: os.getpid())


def test_a_leader_owned_by_another_user_is_alive() -> None:
    """EPERM is the kernel saying the leader exists; its session is not a stray."""

    def refused(_pid: int, _signal: int) -> None:
        raise PermissionError

    assert not session_leader_gone(4242, session_of=lambda _pid: 7, send_signal=refused)


def test_a_process_that_exited_before_the_question_is_not_judged() -> None:
    def gone(_pid: int) -> int:
        raise ProcessLookupError

    assert not session_leader_gone(4242, session_of=gone)


def test_a_live_parent_keeps_its_child_whatever_its_session(
    db_session: Session, ticket_worktree: Worktree
) -> None:
    """A gate the server runs in the worktree has the server for a parent: not adopted."""
    rows = [ProcessRow(pid=4242, ppid=os.getpid(), uid=os.getuid(), command="pytest")]
    signals = mock.Mock()
    sweep = reap_orphaned_run_processes(
        db_session,
        processes=lambda: rows,
        cwds=lambda _pids: {4242: ticket_worktree.worktree_path},
        session_of=lambda _pid: 999_999,
        send_signal=signals,
    )
    assert sweep.stopped == []
    signals.assert_not_called()


def test_another_users_process_is_never_judged(
    db_session: Session, ticket_worktree: Worktree
) -> None:
    rows = [ProcessRow(pid=4242, ppid=1, uid=os.getuid() + 1, command="yes")]
    signals = mock.Mock()
    sweep = reap_orphaned_run_processes(
        db_session,
        processes=lambda: rows,
        cwds=lambda _pids: {4242: ticket_worktree.worktree_path},
        session_of=lambda _pid: 999_999,
        send_signal=signals,
    )
    assert sweep.stopped == []
    signals.assert_not_called()


def test_a_cwd_listing_that_fails_raises_rather_than_reporting_nothing() -> None:
    failed = subprocess.CompletedProcess(args=[], returncode=2, stdout="", stderr="lsof: boom")
    with (
        mock.patch("loregarden.services.orphaned_run_processes.sys.platform", "darwin"),
        mock.patch(
            "loregarden.services.orphaned_run_processes.subprocess.run", return_value=failed
        ),
        pytest.raises(RuntimeError, match="lsof exited 2"),
    ):
        process_cwds([4242])


def test_the_sweep_is_off_in_a_sandbox(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "sandbox", True)
    processes = mock.Mock()
    sweep = reap_orphaned_run_processes(db_session, processes=processes)
    assert sweep.disabled_reason
    processes.assert_not_called()


def test_the_sweep_runs_on_the_reconcile_pass() -> None:
    assert "reap_orphaned_run_processes" in {step.name for step in PERIODIC_STEPS}
