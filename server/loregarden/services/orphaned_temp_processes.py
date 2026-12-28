"""Stop processes still running from a loregarden temp directory that is gone.

Every short-lived checkout loregarden cuts for an agent (an integration merge's
tree, a land verification, a gate snapshot) lives in a temp directory named
``loregarden-<what>-<random>``, removed when the work ends. An agent in such a
tree runs that repository's tests, and a test that launches a server in a
session of its own leaves it running if the test process is killed before its
teardown: an agent's command timeout or a wall-clock limit does exactly that.
Nothing ever stopped them: six of lore-eden's fake instance servers were found
serving a week after their integration merge tree was deleted.

The evidence is decisive, so the sweep acts on it rather than reporting it: a
process of this user whose program, or the script it runs, lies inside a
``loregarden-*`` directory under a temp root that no longer exists, has
outlived the work that started it. A directory that still exists
is never judged, because its owner may still be working in it.
"""

from __future__ import annotations

import logging
import os
import re
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from loregarden.config import settings
from loregarden.core.process_liveness import SendSignal, pid_alive
from sqlmodel import Session

logger = logging.getLogger(__name__)

#: The name every loregarden temp directory starts with (`tempfile.mkdtemp(prefix=…)`).
HOLDER_PREFIX = "loregarden-"

#: macOS's per-user temp directory, which `TMPDIR` names for a login shell but a
#: process started with another `TMPDIR` (a test scratch volume) cannot ask for.
_DARWIN_USER_TEMP = re.compile(r"^(/private)?/var/folders/[^/]+/[^/]+/T$")

#: How long a SIGTERM gets before the sweep sends SIGKILL.
GRACE_SECONDS = 3.0
_POLL_SECONDS = 0.1


@dataclass(frozen=True)
class ProcessRow:
    """One line of `ps`: enough to judge a process and to name it in a report."""

    pid: int
    uid: int
    command: str
    #: 1 once whatever started it has exited and launchd adopted it; 0 when unknown.
    ppid: int = 0


@dataclass(frozen=True)
class StoppedProcess:
    pid: int
    holder: str
    command: str
    #: True when SIGTERM was not enough.
    killed: bool


@dataclass(frozen=True)
class UnstoppedProcess:
    pid: int
    holder: str
    error: str


@dataclass
class OrphanSweep:
    stopped: list[StoppedProcess] = field(default_factory=list)
    failed: list[UnstoppedProcess] = field(default_factory=list)
    #: Why the sweep did not look at all; "" when it did.
    disabled_reason: str = ""


ListProcesses = Callable[[], list[ProcessRow]]


def list_processes() -> list[ProcessRow]:
    """Every process on the host, from `ps`. Raises when `ps` cannot answer.

    Raising is deliberate: an empty listing would read as "nothing leaked" on
    the one tick nobody could look.
    """
    result = subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["ps", "axww", "-o", "pid=,ppid=,uid=,command="],  # noqa: S607 - ps is on every POSIX PATH
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ps exited {result.returncode}: {result.stderr.strip()}")
    rows: list[ProcessRow] = []
    for line in result.stdout.splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4 and all(part.isdigit() for part in parts[:3]):
            rows.append(
                ProcessRow(
                    pid=int(parts[0]), ppid=int(parts[1]), uid=int(parts[2]), command=parts[3]
                )
            )
    return rows


def temp_roots() -> frozenset[str]:
    """The temp directories loregarden and the agents it starts create holders in."""
    candidates = {tempfile.gettempdir(), "/tmp", os.environ.get("TMPDIR", "")}  # noqa: S108 - a root to look in, not a file to write
    roots: set[str] = set()
    for candidate in filter(None, candidates):
        path = Path(candidate)
        if path.is_dir():
            roots.update({str(path).rstrip("/"), str(path.resolve())})
    return frozenset(roots)


def _is_temp_root(parent: str, roots: frozenset[str]) -> bool:
    return parent in roots or bool(_DARWIN_USER_TEMP.match(parent))


def _running_paths(command: str) -> list[str]:
    """What the process runs: the program, and the script an interpreter was given.

    Only these, never any other argument. A command line is a launch-time
    record, and a long-lived server can name a temp path it never ran from:
    the shared `tmux -L loregarden` server, which hosts every agent's pane,
    carries a long-deleted ``loregarden-run-*`` path deep in the arguments it
    was first started with. Judging every argument would stop it.
    """
    tokens = command.split()
    script = next((t for t in tokens[1:] if not t.startswith("-")), "")
    return [t for t in (tokens[:1] + [script]) if t.startswith("/")]


def deleted_holder(command: str, roots: frozenset[str]) -> str:
    """The deleted ``loregarden-*`` temp directory ``command`` runs from, or ""."""
    for path in _running_paths(command):
        # Every occurrence, not the first, and a live one does not end the scan:
        # a path can pass through another `loregarden-*` directory on its way to
        # the holder, and that outer one is often still there. The pre-push
        # hook's run root is `$TMPDIR/loregarden-pytest-*`, so on macOS, where
        # `$TMPDIR` is itself a temp root, every holder a test makes beneath it
        # sits under a live `loregarden-*` directory. Stopping at the first one
        # would leave exactly the leak this sweep exists for unjudged.
        for marker in re.finditer(re.escape(f"/{HOLDER_PREFIX}"), path):
            head = path[: marker.start()]
            if not _is_temp_root(head, roots):
                continue
            name = HOLDER_PREFIX + path[marker.end() :].split("/", 1)[0]
            holder = f"{head}/{name}"
            if name != HOLDER_PREFIX and Path(head).is_dir() and not Path(holder).exists():
                return holder
    return ""


def stop_processes(
    targets: Iterable[tuple[ProcessRow, str]],
    *,
    send_signal: SendSignal,
    grace_seconds: float,
    sweep: OrphanSweep,
) -> None:
    """SIGTERM each target, SIGKILL whatever outlives the grace window; record both on ``sweep``.

    ``holder`` is the evidence each target is judged on, named in the report:
    a deleted temp checkout here, a worktree no run holds in
    `orphaned_run_processes`.
    """
    signalled: list[tuple[ProcessRow, str]] = []
    for row, holder in targets:
        try:
            send_signal(row.pid, signal.SIGTERM)
        except (
            ProcessLookupError
        ):  # silent-ok: it exited between ps and the signal, which is the outcome
            continue
        except OSError as exc:
            sweep.failed.append(UnstoppedProcess(pid=row.pid, holder=holder, error=str(exc)))
            continue
        signalled.append((row, holder))
    deadline = time.monotonic() + grace_seconds
    while time.monotonic() < deadline and any(pid_alive(r.pid, send_signal) for r, _ in signalled):
        time.sleep(_POLL_SECONDS)
    for row, holder in signalled:
        killed = False
        if pid_alive(row.pid, send_signal):
            try:
                send_signal(row.pid, signal.SIGKILL)
                killed = True
            except (
                ProcessLookupError
            ):  # silent-ok: it finished exiting after the grace window closed
                pass
            except OSError as exc:
                sweep.failed.append(UnstoppedProcess(pid=row.pid, holder=holder, error=str(exc)))
                continue
        sweep.stopped.append(
            StoppedProcess(pid=row.pid, holder=holder, command=row.command, killed=killed)
        )


def reap_orphaned_temp_processes(
    _session: Session,
    *,
    processes: ListProcesses = list_processes,
    send_signal: SendSignal = os.kill,
    roots: frozenset[str] | None = None,
    grace_seconds: float = GRACE_SECONDS,
) -> OrphanSweep:
    """One pass: stop every process of ours left running from a deleted holder."""
    sweep = OrphanSweep()
    if not settings.orphaned_temp_process_sweep_enabled or settings.sandbox:
        sweep.disabled_reason = "turned off, or this server is a sandbox"
        return sweep
    if os.name != "posix":
        sweep.disabled_reason = "process listing needs a POSIX ps"
        return sweep
    look_in = temp_roots() if roots is None else roots
    me, uid = os.getpid(), os.getuid()
    targets = [
        (row, holder)
        for row in processes()
        if row.uid == uid and row.pid != me and (holder := deleted_holder(row.command, look_in))
    ]
    if not targets:
        return sweep
    stop_processes(targets, send_signal=send_signal, grace_seconds=grace_seconds, sweep=sweep)
    for stopped in sweep.stopped:
        logger.warning(
            "Stopped pid %s, left running from deleted %s%s: %s",
            stopped.pid,
            stopped.holder,
            " (needed SIGKILL)" if stopped.killed else "",
            stopped.command[:300],
        )
    for failure in sweep.failed:
        logger.warning(
            "Could not stop pid %s, left running from deleted %s: %s",
            failure.pid,
            failure.holder,
            failure.error,
        )
    return sweep
