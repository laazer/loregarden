"""Resolving the docker footprint a stage declared, and holding it for the run.

A thin seam between two subsystems that should not import each other:
`docker_leases` knows capacity and nothing about workflow templates, and the
orchestrator knows stages and nothing about pools. This module knows both, and
is the only place that does.

Its other job is to fail *safely* in the direction that costs least. A stage
whose template cannot be resolved — an instance that vanished, a version pinned
to a snapshot that is gone — takes no lease and runs. Refusing to run a stage
because its footprint could not be looked up would turn a lookup problem into an
outage, and the overwhelmingly common answer is `NONE` anyway. The lookup
failure is logged rather than swallowed, because a stage that silently stopped
booking capacity is exactly the drift this ledger exists to prevent.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext

from loregarden.config import settings
from loregarden.core.workflow_loader import get_template_stages_at_version
from loregarden.models.domain import (
    AgentRun,
    DockerFootprint,
    DockerGrantState,
    DockerHolderKind,
    DockerLeaseEndReason,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
)
from loregarden.services.agent_group_runs import run_covered_keys
from loregarden.services.capacity.capacity_errors import CapacityUnavailable
from loregarden.services.capacity.docker_capacity import resolve_weights
from loregarden.services.capacity.docker_leases import DockerReservation, release_lease, reserve
from loregarden.services.capacity.lane_yield import LaneReclaimFailed
from loregarden.services.runs.run_wait_log import wait_in_line
from sqlmodel import Session, select

logger = logging.getLogger(__name__)


class DockerCapacityUnavailable(CapacityUnavailable):
    """A stage that declared a docker footprint could not get one.

    Raised rather than returned, and rather than letting the stage run
    anyway: a ledger a caller may ignore when it is inconvenient is a report,
    not a limit. The run fails with a message naming what it wanted, which
    the existing stage-retry path handles as a dispatch failure.
    """


@contextmanager
def docker_capacity_for_stage(
    session: Session,
    run: AgentRun,
    stage: WorkflowStageDef,
    *,
    wait_seconds: float | None = None,
) -> Iterator[DockerReservation | None]:
    """Hold docker capacity for as long as this stage's agent is executing.

    Yields `None` — immediately, and after one enum comparison — for a stage
    that declared no footprint. That is nearly every stage, and it is why the
    opt-in is per stage rather than per workspace: a lease held by a planning
    stage is capacity taken from the test stage waiting behind it.

    Scoped to the same block `run_lease.lease_renewal` wraps, deliberately. That
    contextmanager exists because the supervising thread is the one thing that
    means "this run is alive" across all three execution paths; a docker lease
    with the same lifetime inherits that liveness instead of carrying a second
    heartbeat that can drift out of step with the first. The reaper knows: a
    lease bound to a live run is extended without asking docker at all.

    **The stage waits while the line moves, and fails rather than proceeding when
    it stalls.** `docker_stage_wait_seconds` bounds the time nothing ahead finishes,
    not the whole wait (`capacity_line`). The
    orchestrator is a background thread, so it may block where an MCP handler
    may not — but running the stage anyway when capacity was refused would make
    the ledger advisory, and a ledger nobody has to obey is a report, not a
    limit.
    """
    footprint = stage.docker_footprint
    if footprint is DockerFootprint.NONE or not settings.docker_capacity_enabled:
        yield None
        return

    budget = settings.docker_stage_wait_seconds if wait_seconds is None else wait_seconds
    reservation = reserve(
        session,
        holder_label=f"stage {stage.key} ({run.agent_id})",
        footprint=footprint,
        cpus=stage.docker_cpus,
        memory_mb=stage.docker_memory_mb,
        holder_kind=DockerHolderKind.AGENT_RUN,
        agent_run_id=run.id,
        orchestration_run_id=run.orchestration_run_id,
        ticket_id=run.ticket_id,
        workspace_id=run.workspace_id,
    )

    if reservation.state is DockerGrantState.QUEUED:
        try:
            reservation = wait_in_line(session, run, reservation, stall_seconds=budget)
        except LaneReclaimFailed as refused:
            # C3 of lg-carry-product-3560. The wait gave the orchestration's
            # execution lane back and no lane was free again inside the re-claim
            # budget; the docker lease it was granted is handed back inside
            # `wait_without_a_lane`, and the stage reports the refusal it
            # already reports rather than letting a RuntimeError reach the run
            # boundary. Running the stage lane-less is the one outcome worse
            # than refusing it.
            raise DockerCapacityUnavailable(
                f"Stage {stage.key} was granted {footprint.value} docker capacity and could "
                f"not get an execution lane back: {refused}"
            ) from refused

    if not reservation.granted:
        # Give the place in line back rather than leaving a waiter nobody will
        # ever poll for — it would sit at the head of the queue until the
        # reaper's abandonment sweep, blocking everything behind it.
        if reservation.lease_id:
            release_lease(session, reservation.lease_id, reason=DockerLeaseEndReason.ABANDONED)
        raise DockerCapacityUnavailable(
            f"Stage {stage.key} needs {footprint.value} docker capacity and did not get it: "
            f"the line stopped moving — {reservation.message}"
        )

    try:
        yield reservation
    finally:
        reservation.release(reason=DockerLeaseEndReason.RUN_COMPLETED)


def stage_def_for_run(session: Session, run: AgentRun) -> WorkflowStageDef | None:
    """The stage definition this run is executing, or None if it cannot be resolved.

    None is not an error path the caller must handle specially — see the module
    docstring — but it is logged, because "this stage declares no footprint" and
    "nobody could work out what this stage declares" are different facts.
    """
    return _stage_def(session, run, (run.stage_key or "").strip())


def _stage_def(session: Session, run: AgentRun, stage_key: str) -> WorkflowStageDef | None:
    """`stage_key`'s definition in the template `run`'s ticket runs under, or None (logged)."""
    if not stage_key or not run.ticket_id:
        return None

    instance = session.exec(
        select(WorkflowInstance).where(WorkflowInstance.ticket_id == run.ticket_id)
    ).first()
    if instance is None:
        logger.warning(
            "Run %s (ticket %s) has no workflow instance; assuming no docker footprint",
            run.id,
            run.ticket_id,
        )
        return None

    template = session.get(WorkflowTemplate, instance.template_id)
    if template is None:
        logger.warning(
            "Workflow instance for ticket %s names template %s, which is missing; "
            "assuming no docker footprint",
            run.ticket_id,
            instance.template_id,
        )
        return None

    stages = get_template_stages_at_version(session, template, instance.template_version)
    for stage in stages:
        if stage.key == stage_key:
            return stage
    logger.warning(
        "Stage %r is not in template %s; assuming no docker footprint",
        stage_key,
        template.slug,
    )
    return None


def group_docker_def(session: Session, run: AgentRun) -> WorkflowStageDef | None:
    """The heaviest docker footprint among a group run's covered steps, or None.

    One run works every covered step, so it holds the largest claim any of them
    declared, compared as (memory, cpus); a tie goes to the earliest step.
    """
    members = [_stage_def(session, run, key) for key in run_covered_keys(run)]
    heaviest: WorkflowStageDef | None = None
    heaviest_weights = (0, 0.0)
    for member in members:
        if member is None or member.docker_footprint is DockerFootprint.NONE:
            continue
        cpus, memory_mb = resolve_weights(
            member.docker_footprint, cpus=member.docker_cpus, memory_mb=member.docker_memory_mb
        )
        if heaviest is None or (memory_mb, cpus) > heaviest_weights:
            heaviest, heaviest_weights = member, (memory_mb, cpus)
    return heaviest


def _footprint_stage(session: Session, run: AgentRun) -> WorkflowStageDef | None:
    """The footprint `run` holds: its lane's, its stage's, or its group's heaviest."""
    if run_covered_keys(run):
        return group_docker_def(session, run)
    stage = stage_def_for_run(session, run)
    return stage if stage is None else _lane_footprint(stage, run)


def _lane_footprint(stage: WorkflowStageDef, run: AgentRun) -> WorkflowStageDef:
    """`stage` priced for THIS LANE, where the run is one member of a parallel stage.

    A parallel stage's members do different work. `review` runs an architecture
    reviewer, a static analyser, a security reviewer and a visual lane that
    drives a browser; only the last one starts anything. A footprint on the
    stage is charged to all four, which makes the declared bound four times the
    real one and serialises every review stage behind it on a busy machine. So
    the matching member's declaration REPLACES the stage's rather than adding to
    it: a lane that declares nothing books nothing, whatever its stage says.

    A run whose agent is no member of the stage falls back to the stage's own
    footprint. That is the group-run and misconfiguration case, and the fallback
    direction is deliberate: a lookup that refused the dispatch would turn a
    naming mismatch into an outage.
    """
    if not stage.parallel_agents:
        return stage
    lane = next(
        (member for member in stage.parallel_agents if member.agent_id == (run.agent_id or "")),
        None,
    )
    if lane is None:
        return stage
    return stage.model_copy(
        update={
            "docker_footprint": lane.docker_footprint,
            "docker_cpus": lane.docker_cpus,
            "docker_memory_mb": lane.docker_memory_mb,
        }
    )


@contextmanager
def stage_docker_capacity(session: Session, run: AgentRun) -> Iterator[DockerReservation | None]:
    """Hold whatever docker capacity this run's stage declared, for its duration.

    Wraps the same block `run_lease.lease_renewal` does, so the lease inherits
    the one signal that means "this run is still alive" on every execution path.
    Yields `None` for the overwhelmingly common stage that declared nothing.
    """
    stage = _footprint_stage(session, run)
    if stage is None or stage.docker_footprint is DockerFootprint.NONE:
        with nullcontext():
            yield None
        return
    with docker_capacity_for_stage(session, run, stage) as reservation:
        yield reservation
