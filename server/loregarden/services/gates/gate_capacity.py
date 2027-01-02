"""The host capacity a transition's gate commands hold while they run.

Gates run lint and the organization checks at every stage transition, in every
workspace, for every agent at once; a profile may add a test suite. The lease
size is the profile's `gates.capacity_footprint`. They run in the orchestrator after the stage's agent run has
finished and its own lease is released (`_advance_after_stage`), so at that
point this thread holds nothing on the ledger. A gate lease is therefore an
ordinary top-level claim that waits in line; with nothing held, waiting cannot
deadlock.

A gate keeps its place in line for as long as the line moves
(`capacity_line`); an orderly line of test suites is a wait, not a failure
(lg-machine-resource-2112). A gate whose line stalls is not run and not passed:
it reports UNAVAILABLE, which `gate_recovery` blocks as a harness problem for a
person rather than handing to the stage's agent, because no agent can fix a
busy machine.

Amended by lg-machine-resource-1923. A gate handed its run's parent lease
(`parent_lease_id`) claims a **child** of it and never queues: the thread asking
is the thread holding the parent, so a wait here is a holder waiting on itself.
The claim is priced from the parent's unlent remainder, any excess is booked
ahead of the line, or it is refused at once. 858's reasoning still holds for a
gate with no parent — a land verification, a standalone transition — and that
branch is unchanged.

A child refused because its excess does not fit *right now* is asked again
while the pool keeps moving (`retry_while_pool_moves`), still holding no place
in line. Refusing on the first full instant blocked lg-reference-sources-1912
and lg-milestone-that-1431 as harness failures on 2026-11-10, for a 0.5-cpu
excess that fitted minutes later.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field

from loregarden.config import settings
from loregarden.db.session import engine
from loregarden.models.domain import (
    CapacityPool,
    DockerFootprint,
    DockerGrantState,
    DockerHolderKind,
    DockerLease,
    DockerLeaseEndReason,
    Ticket,
    Workspace,
)
from loregarden.services.capacity.capacity_children import reserve_child
from loregarden.services.capacity.capacity_environment import child_environment
from loregarden.services.capacity.capacity_errors import CapacityUnavailable
from loregarden.services.capacity.capacity_heartbeat import InServerHeartbeat
from loregarden.services.capacity.capacity_line import (
    begin_orchestration_lease_hold,
    end_orchestration_lease_hold,
    holding_orchestration_lease,
    renew_orchestration_lease,
    retry_while_pool_moves,
    wait_while_line_moves,
)
from loregarden.services.capacity.docker_capacity import resolve_weights
from loregarden.services.capacity.docker_leases import (
    REJECT_EXCEEDS_PARENT_GRANT,
    DockerReservation,
    release_lease,
    reserve,
)
from loregarden.services.capacity.docker_ledger import OCCUPYING
from loregarden.services.capacity.lane_yield import LaneReclaimFailed, wait_without_a_lane
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


@dataclass
class GateLease:
    """A held gate lease and the environment its commands get, or nothing held."""

    lease_id: str = ""
    env: dict[str, str] = field(default_factory=dict)
    #: The renew that makes this lease reclaimable. The commands run inside the
    #: serving process, so `holder_pid` is the server's own and says nothing
    #: about them (`capacity/capacity_heartbeat.py`, lg-carry-product-3343).
    heartbeat: InServerHeartbeat | None = None
    orchestration_run_id: str | None = None

    def release(self, session: Session) -> None:
        if self.heartbeat is not None:
            self.heartbeat.stop()
        if self.lease_id:
            release_lease(session, self.lease_id, reason=DockerLeaseEndReason.RELEASED)
        end_orchestration_lease_hold(self.orchestration_run_id)
        self.orchestration_run_id = None


class GateCapacityUnavailable(CapacityUnavailable):
    """The gate's lease could not be had within its budget. Carries the reason.

    A `CapacityUnavailable`, so one that escapes to a run boundary is filed as the
    machine's block (HARNESS) and resumed when the line clears, not handed to a
    person as WORK: the criteria check let one escape, and lg-milestone-that-1425
    sat blocked on 'verify' for a person with nothing to decide.
    """


def acquire_gate_capacity(
    session: Session,
    footprint: DockerFootprint,
    *,
    ticket: Ticket,
    workspace: Workspace,
    transition: str,
    ttl_seconds: int,
    wait_seconds: float | None = None,
    parent_lease_id: str | None = None,
    orchestration_run_id: str | None = None,
) -> GateLease:
    """Hold host capacity for one transition's gate commands, or raise saying why not.

    With `parent_lease_id` the claim is a child of the run's parent lease and
    never takes a place in line: it is granted, or re-asked while the pool keeps
    moving, or refused; without one it is the ordinary top-level claim that waits in
    line. A parent that has gone away is **refused**, never quietly promoted to
    the top-level claim this did before 1923: that fallback would reintroduce a
    wait of minutes to hours on a path nothing reports, and the ticket would
    read as fixed.
    """
    if footprint is DockerFootprint.NONE or not settings.docker_capacity_enabled:
        begin_orchestration_lease_hold(orchestration_run_id)
        return GateLease(orchestration_run_id=orchestration_run_id)

    label = f"gates {transition} · {workspace.slug} · {ticket.external_id or ticket.id}"
    stall = settings.gate_capacity_wait_seconds if wait_seconds is None else wait_seconds
    keep_alive = (
        (lambda: renew_orchestration_lease(session, orchestration_run_id))
        if orchestration_run_id
        else None
    )
    if parent_lease_id:
        with holding_orchestration_lease(orchestration_run_id):
            reservation = retry_while_pool_moves(
                session,
                lambda: _reserve_gate_child(
                    session,
                    footprint,
                    ticket=ticket,
                    workspace=workspace,
                    label=label,
                    ttl_seconds=ttl_seconds,
                    parent_lease_id=parent_lease_id,
                    orchestration_run_id=orchestration_run_id,
                ),
                retryable=lambda refused: refused.error_kind == REJECT_EXCEEDS_PARENT_GRANT,
                waiting_for=label,
                stall_seconds=stall,
                on_poll=keep_alive,
            )
        if reservation.granted:
            return _held(reservation, orchestration_run_id)
        raise GateCapacityUnavailable(
            _child_refusal(session, footprint, transition, parent_lease_id, reservation)
        )

    reservation = reserve(
        session,
        holder_label=label,
        footprint=footprint,
        pool=CapacityPool.HOST,
        holder_kind=DockerHolderKind.AD_HOC,
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        # AC6 of lg-carry-product-3560. This wait is already wrapped in
        # `holding_orchestration_lease(orchestration_run_id)` — the thread
        # asking is inside a live orchestration holding an execution lane — and
        # the lease row it writes is what the lane board keys its "waiting for
        # the machine" answer on. Unstamped it read as a DEAD lane: 839 such
        # rows in the 30 days to 2027-01-01, 595 of them waiting >=60s, max
        # 5,416s (90m), every one indistinguishable from a driver that walked
        # away. The stamp is part of the fix, not an assumption about it.
        orchestration_run_id=orchestration_run_id,
        # The orchestrating process: if it dies mid-gate the reaper frees this
        # at once rather than at TTL.
        holder_pid=os.getpid(),
        ttl_seconds=ttl_seconds,
    )
    if reservation.state is DockerGrantState.QUEUED:
        logger.warning(
            "Gates %s for %s are waiting in line for host capacity (giving up only if "
            "nothing ahead finishes or is seen working for %.0fs): %s",
            transition,
            label,
            stall,
            reservation.message,
        )
        # C4 of the census, and the worst-measured arm: reached from
        # `gate_runner`, `land_verification._holding` and `named_tests` with no
        # parent lease, 595 waits of >=60s in 30 days at a mean of 894s. The
        # lane goes back for the duration; a failed re-claim raises
        # `LaneReclaimFailed`, which the handler below turns into the
        # UNAVAILABLE this function already reports.
        try:
            with holding_orchestration_lease(orchestration_run_id):
                reservation = wait_without_a_lane(
                    session,
                    orchestration_run_id,
                    lambda: wait_while_line_moves(
                        session, reservation, stall_seconds=stall, on_poll=keep_alive
                    ),
                )
        except LaneReclaimFailed as refused:
            # The machine gave us the capacity and the pool would not give the
            # lane back. The gate is the same UNAVAILABLE either way — a run
            # must never carry on holding no lane — and `gate_recovery` routes
            # it to a person as a harness problem, which is what it is. The
            # lease itself was handed back inside `wait_without_a_lane`, which
            # is the one place that release lives for all four waits.
            raise GateCapacityUnavailable(
                f"Gate commands for {transition} did not run: {refused}"
            ) from refused

    if reservation.granted:
        return _held(reservation, orchestration_run_id)
    if reservation.lease_id:
        release_lease(session, reservation.lease_id, reason=DockerLeaseEndReason.ABANDONED)
    raise GateCapacityUnavailable(
        f"Gate commands for {transition} did not run: no {footprint.value} host capacity "
        f"({reservation.error_kind or 'the line stopped moving'}) — {reservation.message}"
    )


def _held(reservation: DockerReservation, orchestration_run_id: str | None = None) -> GateLease:
    """A granted gate lease, renewing for as long as this thread is running it.

    The heartbeat opens its own sessions: it runs on a thread of its own, and a
    `Session` belongs to one thread.
    """
    heartbeat = InServerHeartbeat(_heartbeat_session, reservation.lease_id).start()
    begin_orchestration_lease_hold(orchestration_run_id)
    return GateLease(
        lease_id=reservation.lease_id,
        env=child_environment(reservation, {}),
        heartbeat=heartbeat,
        orchestration_run_id=orchestration_run_id,
    )


def _heartbeat_session() -> Session:
    return Session(engine)


def _reserve_gate_child(
    session: Session,
    footprint: DockerFootprint,
    *,
    ticket: Ticket,
    workspace: Workspace,
    label: str,
    ttl_seconds: int,
    parent_lease_id: str,
    orchestration_run_id: str | None,
) -> DockerReservation:
    return reserve_child(
        session,
        parent_lease_id=parent_lease_id,
        holder_label=label,
        footprint=footprint,
        pool=CapacityPool.HOST,
        holder_kind=DockerHolderKind.AD_HOC,
        # Stamped so the run's lease graph is readable from the run alone:
        # one parent and a child per transition, which is what the capacity
        # board draws and what the per-run assertions read.
        orchestration_run_id=orchestration_run_id,
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        holder_pid=os.getpid(),
        ttl_seconds=ttl_seconds,
    )


def _child_refusal(
    session: Session,
    footprint: DockerFootprint,
    transition: str,
    parent_lease_id: str,
    reservation: DockerReservation,
) -> str:
    """The refused child, in the same two numbers the capacity board shows.

    The ask and the parent's unlent remainder. An operator reading
    "needs 1 cpu, this run's parent holds 0.5" on the ticket and a bare
    `exceeds_parent_grant` on the board cannot tell they are one event.
    """
    cpus, _ = resolve_weights(footprint)
    parent = session.get(DockerLease, parent_lease_id)
    if parent is None or parent.status not in OCCUPYING:
        return (
            f"Gate commands for {transition} did not run: this run's parent lease "
            f"{parent_lease_id} is gone ({reservation.error_kind or 'parent_not_held'}), so "
            f"the {cpus:g}-cpu claim has nothing to draw on. A run whose standing claim has "
            "been taken does not rejoin the line mid-transition — the run is re-queued "
            f"instead. {reservation.message}"
        )
    remainder = max(0.0, parent.cpus - parent.child_covered_cpus)
    children = session.exec(
        select(DockerLease).where(
            DockerLease.parent_lease_id == parent_lease_id,
            col(DockerLease.status).in_(OCCUPYING),
        )
    ).all()
    drawing = (
        ", ".join(f"{child.holder_label} ({child.cpus:g} cpus)" for child in children) or "nothing"
    )
    return (
        f"Gate commands for {transition} did not run: needs {cpus:g} cpu; this run's parent "
        f"lease {parent_lease_id} holds {parent.cpus:g} and {remainder:g} cpus is bookable "
        f"ahead of the line ({reservation.error_kind or 'exceeds_parent_grant'}). "
        f"Drawing on it now: {drawing}. {reservation.message}"
    )
