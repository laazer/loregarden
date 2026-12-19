"""Invariant: an occupying lease held by in-server work can be freed by a rule.

A land verification and a transition's gates run inside the uvicorn process and
stamp `holder_pid` with the server's own pid, so `reclaim_dead_holders` — the
reaper's one free, decisive rule — can never fire for them. On 2026-12-14 that
left lease `1d878a0a` (`gates land-verify bbde8889017f · loregarden ·
lg-carry-product-817`, 3 cpus / 8192 MB) `held` with no pytest process anywhere
on the host and no land-verify worktree, and the next cut of the same publish
queued at place 2 behind it. A person cleared it by hand
(lg-carry-product-3343).

Such a lease now promises a renew it performs while the work's thread is alive
(`capacity/capacity_heartbeat.py`), which is the signal this pass reads:

- an in-server lease that **promised** a renew and stopped performing it is
  repaired — released, the same verdict `holder_gone` now reaches, asked again
  here so a stale hold is cleared between reaper sweeps rather than at the TTL;
- an in-server AD_HOC lease that promised **nothing** is reported and not
  touched. A null bound is "not judged by the renew", never "stale": releasing
  one would over-book the host under live work, which is the failure the ledger
  exists to prevent. It is still a violation, because it is an occupying lease
  no rule can free — a path that takes capacity in-server without a heartbeat,
  or a lease written by a build older than the column.

Only AD_HOC, because the other in-server kinds are already freeable by the thing
they belong to: an ORCHESTRATION parent by `RUN_PARENTS_END_WITH_THEIR_RUN`
(0.5 cpu whose run has ended) and an AGENT_RUN lease by its run's completion.
Reporting those here would file every live run's standing claim as a violation.

EXPECTED, not DEFECT: a worker thread killed mid-verify, or an MCP request
cancelled at a client timeout, is an ordinary event, and nothing at the writer
can keep the thread alive. What the writer guarantees is that the lease is
*judgeable* — it promises the renew before it starts the work — and that guard
is proven by
`tests/test_in_server_capacity_heartbeat.py::test_a_gate_lease_promises_a_renew_before_its_commands_run`.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import (
    DockerHolderKind,
    DockerLease,
    DockerLeaseEndReason,
    InvariantReentry,
)
from loregarden.services.capacity.docker_leases import release_lease
from loregarden.services.capacity.docker_ledger import (
    OCCUPYING,
    heartbeat_stale,
    in_server_hold,
)
from loregarden.services.invariants import Invariant, Violation
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


def unfreeable_in_server_holds(session: Session) -> list[Violation]:
    """Occupying leases held by the serving process that no rule can free."""
    occupying = list(
        session.exec(
            select(DockerLease).where(
                col(DockerLease.status).in_(OCCUPYING),
                col(DockerLease.holder_pid).is_not(None),
            )
        ).all()
    )
    violations: list[Violation] = []
    for lease in occupying:
        if not in_server_hold(lease):
            continue
        if lease.heartbeat_bound_seconds is None:
            if lease.holder_kind is not DockerHolderKind.AD_HOC:
                continue  # its run's own rule frees it; see the module docstring
            violations.append(
                Violation(
                    subject_id=lease.id,
                    ticket_id=lease.ticket_id,
                    entered_at=lease.granted_at or lease.requested_at,
                    detail=(
                        f"lease {lease.id} ({lease.holder_label or 'unlabelled'}) holds "
                        f"{lease.cpus} cpus / {lease.memory_mb} MB for work inside the serving "
                        f"process (pid {lease.holder_pid}) and promised no renew, so neither "
                        "the reaper's holder rule nor this pass can free it: only its TTL will."
                    ),
                )
            )
        elif heartbeat_stale(lease):
            violations.append(
                Violation(
                    subject_id=lease.id,
                    ticket_id=lease.ticket_id,
                    entered_at=lease.last_renewed_at or lease.granted_at or lease.requested_at,
                    detail=(
                        f"lease {lease.id} ({lease.holder_label or 'unlabelled'}) holds "
                        f"{lease.cpus} cpus / {lease.memory_mb} MB and has not been renewed "
                        f"inside its {lease.heartbeat_bound_seconds}s bound; the work it covers "
                        "ran inside this server and is gone."
                    ),
                )
            )
    return violations


def reclaim_stale_in_server_holds(session: Session, violations: Sequence[Violation]) -> int:
    """Release each stale hold, re-checking that it is still one.

    A hold that promised no renew is left alone: it is reported so a person can
    see it, never released on a reading nothing falsified.
    """
    reclaimed = 0
    for violation in violations:
        lease = session.get(DockerLease, violation.subject_id)
        if lease is None or lease.status not in OCCUPYING:
            continue  # released between detect and repair
        if lease.heartbeat_bound_seconds is None or not heartbeat_stale(lease):
            continue  # not judged by a renew, or renewed since
        logger.warning(
            "capacity: reclaiming in-server lease %s (%s) unrenewed past its %ss bound",
            lease.id,
            lease.holder_label or "unlabelled",
            lease.heartbeat_bound_seconds,
        )
        release_lease(session, lease.id, reason=DockerLeaseEndReason.HEARTBEAT_STALE, drain=False)
        reclaimed += 1
    return reclaimed


IN_SERVER_HOLDS_RENEW_OR_END = Invariant(
    name="in_server_holds_renew_or_end",
    ticket="lg-carry-product-3343",
    statement="every occupying lease held inside the server renews, or a rule frees it",
    detect=unfreeable_in_server_holds,
    repair=reclaim_stale_in_server_holds,
    reentry=InvariantReentry.EXPECTED,
    expected_because=(
        "a uvicorn worker killed mid-verify, or an MCP request cancelled at a client timeout, "
        "ends the work without reaching its release; the writer promises the renew before the "
        "work starts but cannot keep the thread alive"
    ),
    since=date(2026, 12, 15),
)
