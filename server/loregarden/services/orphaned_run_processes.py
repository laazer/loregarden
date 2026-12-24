"""Stop processes an agent left running in its worktree after its run ended.

An agent's shell commands do not run in the agent's own session. Claude Code
starts every Bash command in a session of its own, so the `killpg` that ends a
run never reaches a child the command put in the background, and when that
command's shell exits the child is adopted by launchd and keeps going. Two
``yes > /dev/null`` load generators an agent started to reproduce a flaky test
burned a core each for 26 hours that way (2026-12-13), in a ticket worktree
that still existed, which `orphaned_temp_processes` (deleted temp checkouts
only) never judges.

The evidence the sweep acts on, all of it at once:

- the process is this user's, and launchd adopted it (whatever started it is gone);
- the session it was started in has ended: its leader is gone. A process that
  leads its own session (a server loregarden launched, a daemon) is never one;
- its working directory is inside a worktree loregarden tracks as active;
- no run holds that worktree: its ticket has no unfinished run, or its chat has
  no turn in flight.

Anything started from a terminal or tmux has a live session leader, and a
worktree outside the `worktrees` table (an interactive session's own checkout)
is never judged.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from collections.abc import Callable, Iterable
from pathlib import Path

from loregarden.config import settings
from loregarden.core.process_liveness import SendSignal
from loregarden.models.domain import (
    AgentRun,
    BaxterChatMessage,
    Worktree,
    WorktreeState,
)
from loregarden.models.domain.status_groups import UNFINISHED_RUN_STATUSES
from loregarden.services.orphaned_temp_processes import (
    GRACE_SECONDS,
    ListProcesses,
    OrphanSweep,
    list_processes,
    stop_processes,
)
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: launchd on macOS, init on Linux: the parent of a process whose starter exited.
_ADOPTED_BY = 1

#: A chat turn the server is still running (`BaxterChatMessage.status`, an
#: unmodelled str column: "pending | complete | failed").
_TURN_PENDING = "pending"

ProcessCwds = Callable[[Iterable[int]], dict[int, str]]
SessionOf = Callable[[int], int]


def session_leader_gone(
    pid: int, *, session_of: SessionOf = os.getsid, send_signal: SendSignal = os.kill
) -> bool:
    """Whether the session ``pid`` was started in has lost its leader.

    Only a definite answer counts: a process that leads its own session, one
    that exited before we asked, or a leader we cannot probe all read as "not
    gone", so an unclear case is left running rather than stopped.
    """
    try:
        leader = session_of(pid)
    except OSError:  # silent-ok: it exited, or we may not ask; either way not ours to stop
        return False
    if leader in (pid, 0):
        return False
    try:
        send_signal(leader, 0)
    except ProcessLookupError:
        return True
    except OSError:  # silent-ok: EPERM proves the leader exists; anything else is unclear, so keep
        return False
    return False


def process_cwds(pids: Iterable[int]) -> dict[int, str]:
    """Each pid's working directory. Raises when the platform cannot be asked.

    A pid that exited between the listing and this call is simply absent.
    """
    wanted = sorted(set(pids))
    if not wanted:
        return {}
    if sys.platform.startswith("linux"):
        found: dict[int, str] = {}
        for pid in wanted:
            try:
                found[pid] = os.readlink(f"/proc/{pid}/cwd")
            except FileNotFoundError:  # silent-ok: it exited after the listing
                continue
        return found
    result = subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["lsof", "-a", "-d", "cwd", "-Fpn", "-p", ",".join(map(str, wanted))],  # noqa: S607 - lsof ships with macOS
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    # 1 is also "some of these pids are gone", which is not a failure to look.
    if result.returncode not in (0, 1):
        raise RuntimeError(f"lsof exited {result.returncode}: {result.stderr.strip()}")
    found = {}
    pid = 0
    for line in result.stdout.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("n") and pid:
            found[pid] = line[1:]
    return found


def _ticket_has_unfinished_run(session: Session, ticket_id: str) -> bool:
    return (
        session.exec(
            select(AgentRun.id).where(
                AgentRun.ticket_id == ticket_id,
                col(AgentRun.status).in_(UNFINISHED_RUN_STATUSES),
            )
        ).first()
        is not None
    )


def _chat_turn_in_flight(session: Session, chat_session_id: str) -> bool:
    return (
        session.exec(
            select(BaxterChatMessage.id).where(
                BaxterChatMessage.session_id == chat_session_id,
                BaxterChatMessage.status == _TURN_PENDING,
            )
        ).first()
        is not None
    )


def idle_worktrees(session: Session) -> list[str]:
    """Active worktrees no run holds right now, as resolved paths.

    A row naming neither a ticket nor a chat has no owner this can ask, so it
    is treated as held.
    """
    idle: list[str] = []
    for worktree in session.exec(
        select(Worktree).where(Worktree.state == WorktreeState.ACTIVE)
    ).all():
        if worktree.ticket_id:
            held = _ticket_has_unfinished_run(session, worktree.ticket_id)
        elif worktree.chat_session_id:
            held = _chat_turn_in_flight(session, worktree.chat_session_id)
        else:
            held = True
        if not held:
            idle.append(str(Path(worktree.worktree_path).resolve()))
    return idle


def _inside(cwd: str, roots: list[str]) -> str:
    """The root of ``roots`` that ``cwd`` lies in, or ""."""
    resolved = str(Path(cwd).resolve())
    return next((root for root in roots if resolved == root or resolved.startswith(root + "/")), "")


def reap_orphaned_run_processes(
    session: Session,
    *,
    processes: ListProcesses = list_processes,
    cwds: ProcessCwds = process_cwds,
    session_of: SessionOf = os.getsid,
    send_signal: SendSignal = os.kill,
    grace_seconds: float = GRACE_SECONDS,
) -> OrphanSweep:
    """One pass: stop every adopted, session-less process of ours in a worktree no run holds."""
    sweep = OrphanSweep()
    if not settings.orphaned_temp_process_sweep_enabled or settings.sandbox:
        sweep.disabled_reason = "turned off, or this server is a sandbox"
        return sweep
    if os.name != "posix":
        sweep.disabled_reason = "process listing needs a POSIX ps"
        return sweep
    me, uid = os.getpid(), os.getuid()
    adopted = [
        row
        for row in processes()
        if row.uid == uid
        and row.pid != me
        and row.ppid == _ADOPTED_BY
        and session_leader_gone(row.pid, session_of=session_of, send_signal=send_signal)
    ]
    if not adopted:
        return sweep
    idle = idle_worktrees(session)
    if not idle:
        return sweep
    where = cwds(row.pid for row in adopted)
    targets = [
        (row, worktree)
        for row in adopted
        if row.pid in where and (worktree := _inside(where[row.pid], idle))
    ]
    if not targets:
        return sweep
    stop_processes(targets, send_signal=send_signal, grace_seconds=grace_seconds, sweep=sweep)
    for stopped in sweep.stopped:
        logger.warning(
            "Stopped pid %s, left running in %s after its run ended%s: %s",
            stopped.pid,
            stopped.holder,
            " (needed SIGKILL)" if stopped.killed else "",
            stopped.command[:300],
        )
    for failure in sweep.failed:
        logger.warning(
            "Could not stop pid %s, left running in %s after its run ended: %s",
            failure.pid,
            failure.holder,
            failure.error,
        )
    return sweep
