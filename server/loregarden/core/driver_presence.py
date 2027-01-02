"""Which builtin orchestrations a thread of *this* process is currently driving.

A builtin orchestration is driven by a thread inside
`BuiltinOrchestrator.execute`. Whether such a thread exists is the fact every
reader of "does this run still have a driver" actually wants, and until
lg-carry-product-3536 each of them asked a proxy instead:

* `process_boot.booted_at()` answers "did the *process* that drove this die",
  so a driver thread that stopped inside a living server was invisible, and in
  every process that never marks a boot (the CLI, every test) it is None and
  the reader concludes nothing is orphaned — which reads like a clean database.
* the 30-minute `ORCHESTRATION_LEASE` answers "has anything written to the
  control plane lately", which a stopped driver's last stage-boundary renewal
  keeps answering for half an hour after the thread is gone.

Registration is entered by `execute` in its own try/finally, not at the
hand-off that dispatched it: `detached_orchestration._detached` looks like this
registry and is a registry of *hand-offs*, holding only the roots given to a
detached worker. Nested children are created inside the parent's own thread
(`_orchestrate_incomplete_children`) and never pass through it, so asking it
would read every live child as driverless.

Counted, not a set. `execute` is re-entered for the same run id — by
`orchestration_resume`, and by a child that shares it — and with a set the
inner `finally` would declare the outer driver gone.

This answers for one process, which is why the registry is only half of what a
reader needs. Silence here means "no driver of MINE is inside that run", and in
a process that hosts no drivers at all that is every run — indistinguishable
from "the driver is gone". `process_boot`'s docstring named the same property
as the other half of what its boot check was carrying: "a process that never
marks it (the CLI, a test) reports None, and readers then treat nothing as
orphaned."

So the registry ships with a process-ROLE fact beside it, `mark_driver_host()`,
set by the server's own lifespan. Without it `builtin_driver_absent` answers
False and nothing is ever judged driverless. That guard is load-bearing rather
than belt-and-braces: `reconcile_slots` is reached from
`QueueAdmissionService.reserve_orchestration`, which every `loregarden_start_orchestration`
call runs — including from `./scripts/loregarden-cli.sh mcp call`, which
executes the tool in its own short-lived process against the live database, and
from the stdio MCP server under `LOREGARDEN_MCP_INPROCESS=1`. Neither hosts a
driver, and without the role check each would free the lane of any builtin run
quiet for two minutes, while its driver was inside `execute` in the server.
A healthy run is quiet for exactly that long and longer between stages:
`_latest_activity` stops reading `last_seen_at` once a child has finished, so a
landing, a 30-minute land verification or a gate evaluation all look silent
from outside, and the two credits that cover them in the server — this registry
and `capacity_line._lease_holds` — are both process-local.

A role, not a clock: nothing here compares boot times, so a test process that
never marked a boot can still mark itself a host and exercise the predicate.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

#: Orchestration run id → how many frames of this process are inside
#: `BuiltinOrchestrator.execute` for it.
_driving: dict[str, int] = {}
_driving_lock = threading.Lock()


def enter_driving(run_id: str | None) -> None:
    """Record that a thread of this process is now driving `run_id`."""
    if not run_id:
        return
    with _driving_lock:
        _driving[run_id] = _driving.get(run_id, 0) + 1


def leave_driving(run_id: str | None) -> None:
    """Give back one registration. Must be paired from a `finally`."""
    if not run_id:
        return
    with _driving_lock:
        remaining = _driving.get(run_id, 0) - 1
        if remaining <= 0:
            _driving.pop(run_id, None)
        else:
            _driving[run_id] = remaining


def driver_is_registered(run_id: str) -> bool:
    """Whether any thread of this process is inside `execute` for this run."""
    with _driving_lock:
        return _driving.get(run_id, 0) > 0


@contextmanager
def driving(run_id: str | None) -> Iterator[None]:
    """Hold a registration for the duration of the block."""
    enter_driving(run_id)
    try:
        yield
    finally:
        leave_driving(run_id)


#: Whether builtin drivers run as threads of THIS process, so that an empty
#: registry is evidence of absence rather than of not being the one who knows.
#: A plain bool needs no lock: it is written once at startup and only read after.
_driver_host = False


def mark_driver_host() -> None:
    """This process hosts builtin drivers, so its registry answers for them.

    Called by the server's lifespan. Deliberately one-way and deliberately not
    inferred: a process that forgets to say so reaps nothing, which is the safe
    direction, while one that wrongly claims it frees lanes out from under live
    work in another process.
    """
    global _driver_host  # noqa: PLW0603 - one process-wide fact, written once at startup
    _driver_host = True


def is_driver_host() -> bool:
    """Whether this process's driver registry is evidence about a missing driver."""
    return _driver_host


@contextmanager
def driver_host(hosting: bool = True) -> Iterator[None]:
    """Set this process's driver-host status for the block, then put it back.

    For a caller that hosts drivers for part of its life, and for the tests:
    the scoped form is what lets one suite assert both answers about the same
    row, which is the only way to show that the role is what decided.
    """
    global _driver_host  # noqa: PLW0603 - the same one fact, restored on exit
    previous = _driver_host
    _driver_host = hosting
    try:
        yield
    finally:
        _driver_host = previous
