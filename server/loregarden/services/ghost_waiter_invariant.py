"""Invariant: every waiting capacity lease is a place in line something will use.

The capacity line is strictly head-of-line: a claim at the front holds back
everything behind it until it is granted or released. That is deliberate, and it
makes one state expensive — a waiter whose work no longer exists.

On 2026-12-14 three WAITING leases, 4 cpus / 8192 MB each, sat ahead of two tree
publishes and the push carrying the fix those publishes needed. Each named a
live `holder_pid` and polled on schedule, so neither of `_drop_abandoned_waiters`'
two tests could see them; walking their ancestry showed every chain terminating
at an orphaned pre-push hook whose `git push` had been killed hours before. Three
ghost claims, twelve cpus of demand with no consumer (lg-carry-product-3338).

The reaper now drops them on its own sweep, from the `launcher_pid` the
reservation records. This pass is the same question asked of the live board
between sweeps, so a ghost that appears while the reconcile timer is slow is
still counted and still cleared — and so that a lease whose launcher died is
never silently left in line.

EXPECTED, not DEFECT: a push killed while queued is an ordinary event — a tool
timeout, a Ctrl-C, a hook the host stopped — and it orphans a hook that keeps
polling. Nothing at the writer can prevent the launcher from dying later. What
the writer guarantees is that the launcher is *named*, so the state is visible
at all; that guard is proven by
`tests/test_ghost_capacity_waiters.py::test_a_reservation_records_the_command_it_is_for`.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import (
    DockerLease,
    DockerLeaseEndReason,
    DockerLeaseStatus,
    InvariantReentry,
)
from loregarden.services.capacity.docker_leases import launcher_dead, release_lease
from loregarden.services.invariants import Invariant, Violation
from sqlmodel import Session, select

logger = logging.getLogger(__name__)


def ghost_waiters(session: Session) -> list[Violation]:
    """Waiting leases whose launching command is gone.

    A lease with no recorded `launcher_pid` is not judged: None is "could not be
    read", never "gone", and reading it the other way would drop every waiter
    written by a build older than the column.
    """
    waiting = list(
        session.exec(
            select(DockerLease).where(DockerLease.status == DockerLeaseStatus.WAITING)
        ).all()
    )
    return [
        Violation(
            subject_id=lease.id,
            ticket_id=lease.ticket_id,
            entered_at=lease.requested_at,
            detail=(
                f"waiting lease {lease.id} ({lease.holder_label or 'unlabelled'}) holds a place "
                f"in line for {lease.cpus} cpus / {lease.memory_mb} MB, and the command it is "
                f"for (pid {lease.launcher_pid}) is gone; nothing will ever consume the grant."
            ),
        )
        for lease in waiting
        if launcher_dead(lease)
    ]


def drop_ghost_waiters(session: Session, violations: Sequence[Violation]) -> int:
    """Take each ghost out of the line, re-checking that it is still one."""
    dropped = 0
    for violation in violations:
        lease = session.get(DockerLease, violation.subject_id)
        if lease is None or lease.status is not DockerLeaseStatus.WAITING:
            continue  # granted or released between detect and repair
        if not launcher_dead(lease):
            continue  # a recycled pid, or the world moved; leave it in line
        logger.warning(
            "capacity: dropping ghost waiter %s (%s) whose launching command (pid %s) is gone",
            lease.id,
            lease.holder_label or "unlabelled",
            lease.launcher_pid,
        )
        release_lease(session, lease.id, reason=DockerLeaseEndReason.LAUNCHER_GONE, drain=False)
        dropped += 1
    return dropped


WAITING_LEASES_NAME_A_LIVE_LAUNCHER = Invariant(
    name="waiting_leases_name_a_live_launcher",
    ticket="lg-carry-product-3338",
    statement="every waiting capacity lease is a place in line a live command will use",
    detect=ghost_waiters,
    repair=drop_ghost_waiters,
    reentry=InvariantReentry.EXPECTED,
    expected_because=(
        "a push killed while queued — a tool timeout, a Ctrl-C, a host stop — orphans the "
        "pre-push hook that asked, and the hook keeps polling for a grant nothing will consume; "
        "the writer can name the launcher but cannot keep it alive"
    ),
    since=date(2026, 12, 15),
)
