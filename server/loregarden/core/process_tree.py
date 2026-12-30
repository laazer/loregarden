"""Stop a process and everything it started, including what left its process group.

`subprocess.run(timeout=...)` kills only the direct child, and `killpg` only the
child's process group. Neither reaches a pre-push hook's work: lefthook starts
`capacity-run.sh` in a process group of its own, so killing a timed-out `git
push` left the hook waiting in the capacity line for a push nobody would make,
and running its suite for nobody once admitted (49 `launcher_gone` leases and
145 timed-out backup pushes, 2026-12-15..17). The tree is found by parent pid
instead, which no process group or session change escapes.

Kept free of server imports so the git layer can use it: the process listers in
`services` reach the git layer themselves.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess

logger = logging.getLogger(__name__)

#: How many times the tree is re-read after stopping what was found. A process
#: forked between the read and its parent's stop is caught by the next read.
_SWEEPS = 3


def read_parents() -> dict[int, int]:
    """Every process's parent, from `ps`. Raises RuntimeError when `ps` cannot answer."""
    listed = subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["ps", "-A", "-o", "pid=,ppid="],  # noqa: S607 - ps is on every POSIX PATH
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if listed.returncode != 0:
        raise RuntimeError(f"ps exited {listed.returncode}: {listed.stderr.strip()}")
    parents: dict[int, int] = {}
    for line in listed.stdout.splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[0].isdigit() and fields[1].isdigit():
            parents[int(fields[0])] = int(fields[1])
    return parents


def descendants(root: int, parents: dict[int, int]) -> set[int]:
    """Every pid below ``root`` in ``parents`` (pid -> ppid), not ``root`` itself."""
    children: dict[int, list[int]] = {}
    for pid, ppid in parents.items():
        children.setdefault(ppid, []).append(pid)
    found: set[int] = set()
    pending = list(children.get(root, ()))
    while pending:
        pid = pending.pop()
        if pid in found or pid == root:
            continue
        found.add(pid)
        pending.extend(children.get(pid, ()))
    return found


def _signal(pid: int, signum: int) -> None:
    try:
        os.kill(pid, signum)
    except ProcessLookupError:  # silent-ok: it exited on its own; nothing is left to stop
        pass


def kill_tree(root: int) -> None:
    """SIGKILL ``root`` and every process below it.

    The tree is frozen first (SIGSTOP), top-down and re-read, so nothing in it can
    fork a child that the kill would miss and leave adopted by init. When `ps`
    cannot answer, ``root``'s own process group is still killed and the miss is
    logged: what escaped is then named rather than assumed gone.
    """
    stopped: set[int] = set()
    try:
        for _ in range(_SWEEPS):
            found = ({root} | descendants(root, read_parents())) - stopped
            if not found:
                break
            for pid in found:
                _signal(pid, signal.SIGSTOP)
            stopped |= found
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        logger.warning(
            "could not list the processes under pid %s (%s); killing its process group only, "
            "and anything that left it keeps running",
            root,
            exc,
        )
    for pid in stopped:
        _signal(pid, signal.SIGKILL)
    try:
        os.killpg(root, signal.SIGKILL)
    except ProcessLookupError:  # silent-ok: the group is already gone with its members
        pass
