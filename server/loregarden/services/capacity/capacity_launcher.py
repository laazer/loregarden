"""Which command a capacity reservation is actually for, as a pid.

A lease records the pid of the process that asked (`holder_pid`) — the
`loregarden capacity run` python inside `capacity-run.sh`. That pid answers
"is the asker still there", and on 2026-12-14 three WAITING leases answered yes
while being worth nothing: each sat inside a pre-push hook whose `git push` had
been killed hours earlier, so the holder polled faithfully for a reservation no
command would ever consume. Twelve cpus of demand with no consumer, at the head
of a strict head-of-line queue (lg-carry-product-3338).

The discriminator, measured on the live board that day, was whether a `git push`
was still in the waiter's ancestry. That cannot be asked later — an orphaned
hook's chain terminates at the hook itself, with the push long gone — so it is
resolved once, when the reservation is made, and recorded on the lease:

- the nearest ancestor that *is* the launching command (a `git push`, or the
  `lefthook`/hook process a push runs), because that is the process whose death
  makes the reservation worthless; otherwise
- the topmost ancestor below init, which for an interactive shell is the shell
  and for a detached child is its `sh -c` wrapper.

Resolving to a long-lived ancestor is the safe direction: a launcher that
outlives the work only means this check says nothing, and `holder_gone` and the
poll TTL still apply. Reading it as gone when it is not would free capacity a
live suite is using, which is the over-booking the ledger exists to prevent.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess

from loregarden.core.process_liveness import pid_alive
from loregarden.services.orphaned_temp_processes import ProcessRow, list_processes

logger = logging.getLogger(__name__)

#: The command that launches a reservation on behalf of something else. Exactly
#: one, and it is the one measured: a `git push`, whose death is what left the
#: three ghosts behind. Deliberately not the hook scripts between the two — a
#: pattern matching `.lefthook/scripts/capacity-run.sh` would name the wrapper
#: the lease's own holder runs inside, which dies with the holder and therefore
#: says nothing. `git` is anchored to a path boundary so that the hook path
#: `…/.git/hooks/pre-push` is not read as the push itself.
_LAUNCHERS = (re.compile(r"(^|/)git\b.*\bpush\b"),)

#: Walking a process chain cannot take more steps than this. A `ps` table with a
#: cycle in it (a pid reused as its own ancestor between two reads) would
#: otherwise loop forever inside a reservation.
_MAX_DEPTH = 64


def _is_launcher(command: str) -> bool:
    return any(pattern.search(command) for pattern in _LAUNCHERS)


def ancestry(pid: int, rows: list[ProcessRow]) -> list[ProcessRow]:
    """`pid`'s chain from itself up to the last process below init.

    Stops at a ppid of 1 or 0 (init, or unknown), at a pid `ps` did not list,
    and at `_MAX_DEPTH`. Returns [] when `pid` itself is not in the table.
    """
    by_pid = {row.pid: row for row in rows}
    chain: list[ProcessRow] = []
    seen: set[int] = set()
    current = pid
    while current > 1 and current not in seen and len(chain) < _MAX_DEPTH:
        row = by_pid.get(current)
        if row is None:
            break
        chain.append(row)
        seen.add(current)
        current = row.ppid
    return chain


def resolve_launcher_pid(
    pid: int | None = None, rows: list[ProcessRow] | None = None
) -> int | None:
    """The pid whose death makes a reservation for `pid` worthless, or None.

    None when `ps` could not be read or `pid` is not in its output: a reservation
    must never fail because the launcher could not be named, and a lease with no
    launcher is simply judged by `holder_gone` and the poll TTL as before.
    """
    pid = os.getpid() if pid is None else pid
    if rows is None:
        try:
            rows = list_processes()
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            logger.warning("capacity: cannot read the process table to name a launcher: %s", exc)
            return None
    chain = ancestry(pid, rows)
    if not chain:
        return None
    for row in chain[1:]:
        if _is_launcher(row.command):
            return row.pid
    if chain[-1].ppid > 1:
        # The walk stopped before init, so this is not the topmost ancestor —
        # it is wherever `ps` stopped answering, and naming a mid-chain process
        # as the launcher is what would let the reaper drop a live waiter whose
        # intermediate shell happened to exit. Name nothing instead.
        logger.warning(
            "capacity: could not walk pid %s to init (stopped at %s, whose parent %s is not "
            "listed); this lease records no launcher",
            pid,
            chain[-1].pid,
            chain[-1].ppid,
        )
        return None
    topmost = chain[-1]
    return topmost.pid if topmost.pid != pid else None


def launcher_gone(launcher_pid: int | None) -> bool:
    """Whether a recorded launcher has exited. False when none was recorded."""
    return launcher_pid is not None and launcher_pid > 1 and not pid_alive(launcher_pid)
