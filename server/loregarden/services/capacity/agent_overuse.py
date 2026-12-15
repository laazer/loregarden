"""What held agent runs use past their bookings, so the ledger counts it as held.

An agent run books a quarter of a cpu (`run_capacity.RUNTIME_WEIGHTS`) on the
premise that its heavy work queues for its own lease. Its serial test runs,
linters and gate scripts never do, and `unleased_suite_guard` lets them through
by design. Measured 2026-12-14 over two minutes on the development machine,
loregarden's tmux-hosted agents ran 0.69 cores outside any lease while the
ledger counted 0.25 each. Busy cores already saw that use as outside load
(`host_capacity.external_cpus`), which holds a heavy claim back only for its
patience. It is the ledger's own holders, though, so here it is booked as theirs:
`overuse_cpus` on the host pool, which every top-level host claim counts as held
(`docker_ledger.overuse_gate_cpus`).

**One `ps` per pass for every agent.** Each run's tree is walked from its
`agent_pid`, which counts only while `agent_pid_identity` still matches, so a
reused pid is never measured as the agent. A run's use is the CPU seconds its
tree gained since the previous pass, over the wall time between them.

**It undercounts, never overcounts.** `ps` reports a live process's own CPU,
so a child that started and exited between two passes leaves nothing, and a
process first seen this pass is counted for at most the window. Nothing it
reads can make a run look busier than it was.

**What a run's children booked is not overuse.** A `capacity run` nested under
the agent's lease runs inside the agent's tree, and its excess is already held
on the pool. Subtracting it keeps that work from being counted twice.

**Not measured is not idle, nor busy.** A pass that cannot read `ps` leaves
every figure as it was and says why. A run first seen this pass has no window
yet and contributes nothing until the next.
"""

from __future__ import annotations

import logging
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from loregarden.models.domain import (
    AgentRun,
    CapacityPool,
    DockerCapacityPool,
    DockerHolderKind,
    DockerLease,
    DockerLeaseStatus,
    ProcessState,
)
from loregarden.models.domain.docker_tables import POOL_ROW_IDS
from loregarden.services.capacity.capacity_activity import parse_process_table, tree_usage
from loregarden.services.capacity.docker_ledger import load_pool
from loregarden.services.process_identity import liveness
from sqlmodel import Session, select, update

logger = logging.getLogger(__name__)

_PS_TIMEOUT_SECONDS = 15

#: pid -> (parent pid, cpu seconds, resident MB), as `parse_process_table` reads it.
ProcessTable = dict[int, tuple[int, float, float]]

#: Per lease, the last pass's (monotonic time, cpu seconds per pid in its tree).
#: In memory: a restart loses one window and measures again from the next pass.
_LAST: dict[str, tuple[float, dict[int, float]]] = {}


@dataclass
class OveruseResult:
    """One pass: the runs measured, the pool's overuse, and why it could not read."""

    measured: dict[str, float] = field(default_factory=dict)
    overuse_cpus: float = 0.0
    error: str = ""


def read_process_table() -> ProcessTable:
    """Every process's parent, CPU seconds and resident MB. Raises when `ps` cannot say."""
    result = subprocess.run(
        ["ps", "-A", "-o", "pid=,ppid=,time=,rss="],
        capture_output=True,
        text=True,
        timeout=_PS_TIMEOUT_SECONDS,
        check=True,
    )
    return parse_process_table(result.stdout)


def window_cpus(
    previous: tuple[float, dict[int, float]] | None, now: float, tree: dict[int, float]
) -> float | None:
    """Cores the tree used between `previous` and `now`, or None with no window yet.

    A pid seen in both passes counts what it gained; a pid new this pass counts
    its whole CPU, capped at the window, since it started inside it.
    """
    if previous is None:
        return None
    then, before = previous
    elapsed = now - then
    if elapsed <= 0:
        return None
    gained = 0.0
    for pid, cpu in tree.items():
        gained += max(0.0, cpu - before[pid]) if pid in before else min(cpu, elapsed)
    return round(gained / elapsed, 2)


def sample_agent_overuse(
    session: Session,
    *,
    read_table: Callable[[], ProcessTable] = read_process_table,
    clock: Callable[[], float] = time.monotonic,
    alive: Callable[[int | None, str | None], ProcessState] = liveness,
) -> OveruseResult:
    """Measure every held agent run's tree and record the pool's overuse."""
    leases = session.exec(
        select(DockerLease, AgentRun)
        .join(AgentRun, AgentRun.id == DockerLease.agent_run_id)
        .where(
            DockerLease.holder_kind == DockerHolderKind.AGENT_RUN,
            DockerLease.pool == CapacityPool.HOST,
            DockerLease.status == DockerLeaseStatus.HELD,
        )
    ).all()
    held_ids = {lease.id for lease, _run in leases}
    for stale in set(_LAST) - held_ids:
        del _LAST[stale]
    if not leases:
        _record_overuse(session, 0.0)
        return OveruseResult()
    try:
        table = read_table()
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        logger.warning("Agent overuse not measured this pass; figures left as they were: %s", exc)
        return OveruseResult(
            overuse_cpus=load_pool(session, CapacityPool.HOST).overuse_cpus, error=str(exc)
        )
    now = clock()
    result = OveruseResult()
    for lease, run in leases:
        observed = _measure(lease, run, table, now, alive)
        if observed is None:
            continue
        lease.observed_cpus = observed
        session.add(lease)
        result.measured[lease.id] = observed
        result.overuse_cpus += max(0.0, observed - _booked_under(session, lease))
    result.overuse_cpus = round(result.overuse_cpus, 2)
    _record_overuse(session, result.overuse_cpus)
    return result


def _measure(
    lease: DockerLease,
    run: AgentRun,
    table: ProcessTable,
    now: float,
    alive: Callable[[int | None, str | None], ProcessState],
) -> float | None:
    """This run's cores over the last window, or None when it cannot be told."""
    root = run.agent_pid
    if (
        root is None
        or root not in table
        or alive(root, run.agent_pid_identity) is not ProcessState.ALIVE
    ):
        _LAST.pop(lease.id, None)
        return None
    tree = {pid: cpu for pid, (cpu, _resident) in tree_usage(table, root).items()}
    tree[root] = table[root][1]
    observed = window_cpus(_LAST.get(lease.id), now, tree)
    _LAST[lease.id] = (now, tree)
    return observed


def _booked_under(session: Session, lease: DockerLease) -> float:
    """What `lease` and its live children hold on the pools: its own grant plus
    each child's excess (a child's covered part is drawn from the grant itself)."""
    children = session.exec(
        select(DockerLease).where(
            DockerLease.parent_lease_id == lease.id,
            DockerLease.status == DockerLeaseStatus.HELD,
        )
    ).all()
    return lease.cpus + sum(child.cpus - child.covered_cpus for child in children)


def _record_overuse(session: Session, overuse: float) -> None:
    """Write the pool's overuse in one UPDATE that bumps its revision, and only
    when it changed: a claim that read the row before this write then fails its
    compare-and-set (`claim_pool_capacity`) and re-reads, rather than booking
    against a figure that moved under it."""
    session.exec(
        update(DockerCapacityPool)
        .where(DockerCapacityPool.id == POOL_ROW_IDS[CapacityPool.HOST])
        .where(DockerCapacityPool.overuse_cpus != overuse)
        .values(overuse_cpus=overuse, revision=DockerCapacityPool.revision + 1)
    )
    session.commit()
