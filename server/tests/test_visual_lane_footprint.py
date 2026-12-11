"""The visual lane books a browser-sized grant; the other three lanes book nothing.

AC8(b) and AC8(c) of lg-carry-product-885.

(b) The footprint is declared PER LANE, on `ParallelAgentSpec`, with one branch
in `stage_docker_capacity._footprint_stage` preferring the parallel member whose
`agent_id` matches the run's. `_footprint_stage` reads the STAGE today, so a
`docker_footprint` on `review` charges a browser-sized grant to
`architecture_reviewer`, `static_qa` and `security_reviewer` — three lanes that
start no browser — and serialises every review stage on a busy machine. The
RESERVED footprint is the bound.

(c) The MEASUREMENT is an observed-sample peak and is stored and reported as
one, with its interval and sample count beside it.
`capacity_activity.SAMPLE_INTERVAL_SECONDS` is 60.0, so a browser peaking
between two samples is not measured. A number presented as a bound that is
actually an estimate is the dishonesty AC5 and AC6 exist to prevent, so the
field NAME says observed peak and these tests assert that it does.
"""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from loregarden.models.domain import (
    DockerCeilingSource,
    DockerFootprint,
    DockerLease,
    DockerLeaseStatus,
    ParallelAgentSpec,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    Workspace,
)
from loregarden.services.capacity import docker_leases
from loregarden.services.capacity.capacity_activity import (
    SAMPLE_INTERVAL_SECONDS,
    CpuSync,
    record_cpu_sample,
)
from loregarden.services.capacity.docker_capacity import resolve_weights
from loregarden.services.stages.stage_docker_capacity import _footprint_stage, stage_docker_capacity
from loregarden.services.workflow_state import initial_stages_json
from sqlmodel import Session, select
from tests.factories import make_agent_run

VISUAL_QA = "visual_qa"
QUIET_LANES = ("architecture_reviewer", "static_qa", "security_reviewer")
REVIEW = "review"

#: What the visual lane declares. A browser is a `stack`, not a `light` claim.
LANE_FOOTPRINT = DockerFootprint.STACK


def _review_stage() -> WorkflowStageDef:
    """`product-tdd`'s review stage shape, with the footprint on the LANE."""
    return WorkflowStageDef(
        key=REVIEW,
        name="Code Review",
        order=2,
        stage_type="parallel",
        agent_id="architecture_reviewer",
        parallel_agents=[
            *(ParallelAgentSpec(agent_id=agent_id) for agent_id in QUIET_LANES),
            ParallelAgentSpec(agent_id=VISUAL_QA, docker_footprint=LANE_FOOTPRINT),
        ],
    )


STAGES = [
    WorkflowStageDef(key="implement", name="Implement", order=1, agent_id="backend_implementer"),
    _review_stage(),
    WorkflowStageDef(key="done", name="Done", order=3, terminal=True),
]


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="ceiling", autouse=True)
def ceiling_fixture(session: Session):
    pool = docker_leases.load_pool(session)
    pool.ceiling_cpus = 8.0
    pool.ceiling_memory_mb = 16384
    pool.ceiling_leases = 4
    pool.ceiling_source = DockerCeilingSource.CONFIG_OVERRIDE
    session.add(pool)
    session.commit()
    return pool


@pytest.fixture(name="ticket")
def ticket_fixture(session: Session, tmp_path) -> Ticket:
    workspace = Workspace(slug=f"fp-{uuid4().hex[:6]}", name="Fp", repo_path=str(tmp_path))
    template = WorkflowTemplate(
        slug=f"fp-tpl-{uuid4()}",
        name="Fp",
        stages_json=json.dumps([stage.model_dump(mode="json") for stage in STAGES]),
        transitions_json=json.dumps([{"from": REVIEW, "to": "done", "when": "pass"}]),
    )
    session.add_all([workspace, template])
    session.commit()
    ticket = Ticket(
        external_id=f"fp-{uuid4().hex[:8]}",
        workspace_id=workspace.id,
        title="Card editor layer panel",
        state=TicketState.IN_PROGRESS,
        workflow_stage_key=REVIEW,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            current_stage_key=REVIEW,
            stages_json=initial_stages_json(STAGES),
        )
    )
    session.commit()
    return ticket


def _lane_run(session: Session, ticket: Ticket, agent_id: str):
    return make_agent_run(
        session,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_code=f"r-{agent_id}",
        agent_id=agent_id,
        stage_key=REVIEW,
    )


def _leases(session: Session) -> list[DockerLease]:
    return list(session.exec(select(DockerLease)).all())


# ---- AC8(b): the footprint is per lane -----------------------------------------------


def test_the_footprint_is_declarable_on_a_parallel_lane():
    """AC8(b) names `models/domain/schemas.ParallelAgentSpec`. Without the
    fields there, the only place to declare one is the stage."""
    for field in ("docker_footprint", "docker_cpus", "docker_memory_mb"):
        assert field in ParallelAgentSpec.model_fields, field
    assert ParallelAgentSpec(agent_id=VISUAL_QA).docker_footprint is DockerFootprint.NONE


@pytest.mark.parametrize("agent_id", QUIET_LANES)
def test_a_lane_that_starts_no_browser_never_touches_the_ledger(
    session: Session, ticket: Ticket, agent_id: str
):
    """The negative property, and the reason the footprint is per lane.

    Asserted as "the ledger has no rows" rather than "the reservation is None":
    those are different claims and only the first one is the capacity the
    review stage behind it gets back.
    """
    run = _lane_run(session, ticket, agent_id)

    with stage_docker_capacity(session, run) as reservation:
        assert reservation is None

    assert _leases(session) == []


def test_the_visual_lane_reserves_its_declared_footprint(session: Session, ticket: Ticket):
    run = _lane_run(session, ticket, VISUAL_QA)

    with stage_docker_capacity(session, run) as reservation:
        assert reservation is not None
        assert reservation.granted
        held = session.get(DockerLease, reservation.lease_id)
        assert held.footprint is LANE_FOOTPRINT
        assert held.status is DockerLeaseStatus.HELD
        reserved = (held.cpus, held.memory_mb)

    assert reserved == resolve_weights(LANE_FOOTPRINT, cpus=0.0, memory_mb=0)


@pytest.mark.parametrize("agent_id", QUIET_LANES)
def test_the_lane_lookup_matches_on_the_runs_own_agent(
    session: Session, ticket: Ticket, agent_id: str
):
    """Kills the mutant that reads the heaviest lane whatever the run is, which
    is how `group_docker_def` resolves a group run — the wrong rule here."""
    run = _lane_run(session, ticket, agent_id)

    resolved = _footprint_stage(session, run)

    assert resolved is None or resolved.docker_footprint is DockerFootprint.NONE


def test_the_stage_level_footprint_is_not_how_this_is_declared():
    """AC8(b)'s reason, pinned so a later edit cannot quietly move it.

    A `docker_footprint` on the `review` stage is charged to all four lanes,
    which makes the declared bound four times the real one.
    """
    assert _review_stage().docker_footprint is DockerFootprint.NONE


def test_a_lane_not_in_the_stage_still_runs(session: Session, ticket: Ticket):
    """A lookup failure must never refuse a dispatch: that is a worse outage
    than the over-subscription the opt-in prevents."""
    run = _lane_run(session, ticket, "python_reviewer")

    with stage_docker_capacity(session, run) as reservation:
        assert reservation is None

    assert _leases(session) == []


def test_an_ordinary_single_agent_stage_is_unaffected(session: Session, ticket: Ticket):
    """The branch must be reached only for a parallel stage; `implement` has no
    `parallel_agents` at all."""
    run = make_agent_run(
        session,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_code="r-impl",
        agent_id="backend_implementer",
        stage_key="implement",
    )

    with stage_docker_capacity(session, run) as reservation:
        assert reservation is None

    assert _leases(session) == []


# ---- AC8(c): an observed-sample peak, stored and named as one ------------------------


def _peak_fields() -> set[str]:
    return {name for name in DockerLease.model_fields if "peak" in name}


def test_the_lease_carries_observed_peak_columns_that_say_observed():
    """AC8(c): "the field name and the report wording both say observed peak".

    A column called `peak_memory_mb` is a claim the sampler cannot support. This
    asserts the naming, because the naming is the honesty.
    """
    fields = _peak_fields()

    assert fields, "DockerLease records no peak at all"
    assert all("observed" in name for name in fields), fields
    assert {"observed_peak_memory_mb", "observed_peak_disk_mb"} <= set(DockerLease.model_fields)


def test_the_peak_columns_are_nullable_and_start_unmeasured(session: Session):
    """ "Not measured is not zero." A lease held by something other than
    `capacity run`, or by a build older than this, has no reading at all —
    which must not read as a browser that used no memory."""
    lease = DockerLease(holder_label="unsampled")
    session.add(lease)
    session.commit()

    assert lease.observed_peak_memory_mb is None
    assert lease.observed_peak_disk_mb is None


def test_the_sample_interval_and_count_are_recorded_beside_the_number(
    session: Session,
):
    """AC8(c): the number is stored "alongside its sample interval and sample
    count". Without them the recorded figure cannot be read as a peak over
    anything in particular."""
    for field in ("observed_peak_sample_interval_seconds", "observed_peak_sample_count"):
        assert field in DockerLease.model_fields, field


def test_the_recorded_number_is_the_highest_sample_not_the_last(session: Session):
    """The mutant that matters: storing the latest sample instead of the peak.

    The samples descend, so "last" and "highest" give different answers and a
    single ascending fixture would not tell them apart.
    """
    lease = DockerLease(holder_label="browser")
    session.add(lease)
    session.commit()

    for memory_mb in (900, 2400, 1100):
        record_cpu_sample(session, lease.id, active=True, memory_mb=memory_mb, disk_mb=100)

    session.refresh(lease)
    assert lease.observed_peak_memory_mb == 2400
    assert lease.observed_peak_sample_count == 3
    assert lease.observed_peak_sample_interval_seconds == pytest.approx(SAMPLE_INTERVAL_SECONDS)


def test_a_sample_that_cannot_read_memory_does_not_reset_the_peak(session: Session):
    """`ps` failing is a gap in the record, not a measurement of zero."""
    lease = DockerLease(holder_label="browser")
    session.add(lease)
    session.commit()

    record_cpu_sample(session, lease.id, active=True, memory_mb=2400, disk_mb=100)
    record_cpu_sample(session, lease.id, active=True, memory_mb=None, disk_mb=None)

    session.refresh(lease)
    assert lease.observed_peak_memory_mb == 2400
    assert lease.observed_peak_sample_count == 1, "an unread sample is not a sample"


def test_the_sampler_reads_memory_from_the_same_process_tree_walk(session: Session):
    """AC8(c) says the measurement EXTENDS the existing per-minute `ps`.

    A second sampler would double the `ps` load on a machine the ledger exists
    to protect, and the two would disagree about which processes are the tree.
    """
    lease = DockerLease(holder_label="browser")
    session.add(lease)
    session.commit()

    #: pid -> (cpu seconds, rss MB), as the extended read returns it.
    tree = {4242: (12.0, 1800.0), 4243: (3.0, 600.0)}
    sync = CpuSync(
        lambda: Session(session.get_bind()),
        lease.id,
        lambda _message: None,
        root=1,
        read=lambda _root: tree,
    )

    sync.sample()

    session.refresh(lease)
    assert lease.observed_peak_memory_mb == 2400, "the tree's processes are summed"


def test_the_sample_interval_is_the_one_the_criterion_quotes():
    """AC8(c) is written against 60.0s. A change to the sampler's interval
    changes what "observed peak" is worth, so it is pinned here deliberately —
    the recorded interval must keep matching the sampler's."""
    assert SAMPLE_INTERVAL_SECONDS == 60.0
