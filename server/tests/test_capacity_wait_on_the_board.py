"""The board tells a capacity-waiting lane from a dead driver — AC5 and AC6.

On 2026-12-28 slot 5 of 6 read `status: running`, `run_id: ""`, `last_seen_at:
null` and an unmoved cursor for 64 minutes — the dead-lane shape of
lg-carry-product-3507 — and was settled with `complete_orchestration
status=succeeded`. The run was alive and 9th in line for its parent host lease.
The ambiguity cost a live run, and the cost was on `/api/parallel/status`, not in
the log, which said so all along.

The discriminator is keyed on the record EVERY writer of this state is required
to make: the `docker_leases` row. Three traps it was measured against, read-only
over the live database on 2027-01-01:

1. `docker_leases.status` stores the enum's lowercase VALUE. Over 27,968 rows the
   column returns only `held` and `released`; a predicate written
   `status = 'WAITING'` returns zero silently, which reads exactly like a quiet
   line. `test_a_waiting_lease_is_found_by_its_stored_lowercase_status` is what
   kills that spelling.
2. `pool` is not always `host`. The stage-docker arm (C3) waits in `docker`, so a
   read filtered on `pool == HOST` drops it entirely.
3. `position` is reset to 0 on release (`docker_leases.py:1029`), so place in
   line comes from `_waiters`/`estimate_waits` and never from a stored position.

And AC6's own measurement: of 4,372 `gates …` host leases in the 30 days to
2027-01-01, 839 carry no `orchestration_run_id` and no `parent_lease_id` — the
top-level branch — and 595 of those waited >=60s, max 5,416s (90m). Every one
held a lane and was invisible to the discriminator the plan specified. The stamp
is part of the fix, not an assumption about it.

Real shapes in these tests come from that database, trimmed: the orchestration
label `run orch_c8d3e1 · loregarden · lg-carry-product-3560`, the agent-run label
`agent run test_designer · stage test-design`, the gate label `gates
land-verify 4fafc6bea208 · loregarden · lg-run-durability-314` (the 5,416s
waiter), and one real NEAR MISS that must not match: `pre-push
web-frontend-tests · feat/frostfire-fusion · pid 15046`, an ad_hoc host waiter
with no orchestration run. It is the Machine board's row; the lane board answers
for lanes.
"""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from loregarden.models.domain import (
    AgentSlot,
    CapacityPool,
    DockerFootprint,
    DockerHolderKind,
    DockerLease,
    DockerLeaseStatus,
    OrchestrationRun,
    OrchestrationRunStatus,
    TicketState,
)
from loregarden.services.capacity import docker_leases
from loregarden.services.lane_count import store_lane_count
from loregarden.services.parallel_queue import ParallelQueueService
from loregarden.services.queue_status import build_queue_status
from sqlalchemy import event
from sqlmodel import Session, select
from tests.capacity_ceiling import pin_docker_ceiling
from tests.factories import make_ticket, make_workspace
from tests.source_ast import repo_relative_posix

LANES = 6

#: Labels as the live database stores them, trimmed of nothing but the noise.
ORCH_LABEL = "run orch_c8d3e1 · loregarden · lg-carry-product-3560"
AGENT_RUN_LABEL = "agent run test_designer · stage test-design"
GATE_LABEL = "gates land-verify 4fafc6bea208 · loregarden · lg-run-durability-314"
#: The near miss: a real host waiter that holds no execution lane.
PRE_PUSH_LABEL = "pre-push web-frontend-tests · feat/frostfire-fusion · pid 15046"

#: D6's object. Every key is required, so a partial payload fails rather than
#: rendering a row with holes in it.
CAPACITY_WAIT_KEYS = frozenset(
    {
        "pool",
        "place_in_line",
        "ahead",
        "waiting_seconds",
        "estimated_wait_seconds",
        "estimated_wait_low_seconds",
        "estimated_wait_high_seconds",
        "estimate_basis",
        "cpus",
        "memory_mb",
        "lease_id",
        "poll_stalled",
    }
)


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="ceiling", autouse=True)
def ceiling_fixture(session):
    return pin_docker_ceiling(session)


@pytest.fixture(name="workspace")
def workspace_fixture(session):
    return make_workspace(session, slug="capacity-board")


@pytest.fixture(name="lanes", autouse=True)
def lanes_fixture(session):
    store_lane_count(session, LANES)
    ParallelQueueService(session, max_concurrent=LANES).initialize_slots()
    return LANES


def _orchestration(
    session: Session,
    workspace,
    *,
    slot: int | None = None,
    yielded_slot: int | None = None,
    last_seen: datetime | None = None,
) -> OrchestrationRun:
    ticket = make_ticket(session, workspace_id=workspace.id, state=TicketState.IN_PROGRESS)
    orch_run = OrchestrationRun(
        run_code=f"orch_{uuid4().hex[:6]}",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        status=OrchestrationRunStatus.RUNNING,
        last_seen_at=datetime.now(timezone.utc) if last_seen is None else last_seen,
        yielded_slot_number=yielded_slot,
    )
    session.add(orch_run)
    session.commit()
    if slot is not None:
        row = session.exec(select(AgentSlot).where(AgentSlot.slot_number == slot)).one()
        row.is_available = False
        row.current_orchestration_run_id = orch_run.id
        row.assigned_at = datetime.now(timezone.utc)
        session.add(row)
        session.commit()
    return orch_run


def _waiting_lease(
    session: Session,
    *,
    label: str,
    orchestration_run_id: str | None,
    pool: CapacityPool = CapacityPool.HOST,
    cpus: float = 0.5,
    memory_mb: int = 512,
    position: int = 0,
    waiting_for_seconds: int = 300,
    last_polled_ago: int = 30,
) -> DockerLease:
    """A row in the state the board reads, written as `reserve()` leaves it.

    Planted rather than reserved: `reserve` grants when the pool has room, and
    the state under test is a waiter, not a holder. `status` is set from the enum
    member so the test cannot disagree with the stored spelling.
    """
    now = datetime.now(timezone.utc)
    lease = DockerLease(
        status=DockerLeaseStatus.WAITING,
        holder_kind=DockerHolderKind.ORCHESTRATION,
        holder_label=label,
        orchestration_run_id=orchestration_run_id,
        footprint=DockerFootprint.CUSTOM,
        cpus=cpus,
        memory_mb=memory_mb,
        pool=pool,
        position=position,
        requested_at=now - timedelta(seconds=waiting_for_seconds),
        last_polled_at=now - timedelta(seconds=last_polled_ago),
    )
    session.add(lease)
    session.commit()
    return lease


def _cards(session: Session) -> dict[int, dict]:
    status = build_queue_status(session)
    return {card["slot_number"]: card for card in status["active_runs"]}


# ---------------------------------------------------------------------------
# AC5 — the two additive fields, and the branch a reader makes on them
# ---------------------------------------------------------------------------


def test_a_waiting_lease_is_found_by_its_stored_lowercase_status(session, workspace) -> None:
    """Trap 1, and the test that kills `status = 'WAITING'`.

    The uppercase spelling returns zero rows silently over a database where
    27,968 of them answer `held` or `released`, which is indistinguishable from a
    quiet line — and a quiet line is the normal state, measured at 0 waiting rows
    and 0 busy lanes at the moment the census was taken.
    """
    orch_run = _orchestration(session, workspace, slot=5)
    _waiting_lease(session, label=ORCH_LABEL, orchestration_run_id=orch_run.id)

    card = _cards(session)[5]

    assert card["capacity_wait"] is not None, (
        "the lane reads as a dead driver; check the predicate's casing — the "
        "stored value is lowercase 'waiting'"
    )
    assert set(card["capacity_wait"]) == CAPACITY_WAIT_KEYS


def test_a_lane_not_in_a_line_carries_the_field_as_null(session, workspace) -> None:
    """Required and nullable, not optional. An absent key and a null are not the
    same thing to the reader's branch: `capacity_wait !== null` is the test, and
    `undefined !== null` is true."""
    _orchestration(session, workspace, slot=1)

    card = _cards(session)[1]

    assert "capacity_wait" in card
    assert card["capacity_wait"] is None


def test_one_snapshot_tells_the_two_shapes_apart(session, workspace) -> None:
    """The sighting's actual question, asked of one payload.

    Lane 5 is a live run waiting for the machine; lane 2 is a driver that walked
    away. Before this field they were the same card, which is how a run that was
    9th in line was settled `succeeded`.
    """
    waiting_run = _orchestration(session, workspace, slot=5)
    _waiting_lease(session, label=ORCH_LABEL, orchestration_run_id=waiting_run.id)
    # Stale to a reader, but inside ORCHESTRATION_LEASE: past it the lane is
    # reclaimable and draws no card at all, and the ambiguity this ticket is
    # about is precisely the window BEFORE that, where a live waiter and a gone
    # driver render identically.
    _orchestration(
        session,
        workspace,
        slot=2,
        last_seen=datetime.now(timezone.utc) - timedelta(minutes=25),
    )

    cards = _cards(session)

    assert cards[5]["capacity_wait"] is not None
    assert cards[2]["capacity_wait"] is None


def test_lane_less_waiters_are_listed_at_the_top_level(session, workspace) -> None:
    """Once the yield lands, a capacity-waiting run holds NO lane, so it cannot be
    expressed as a lane card at all. D4's band reads this list; without it a live
    run would be on no surface whatever, which is strictly worse than the defect.
    """
    orch_run = _orchestration(session, workspace, yielded_slot=5)
    _waiting_lease(session, label=ORCH_LABEL, orchestration_run_id=orch_run.id)

    status = build_queue_status(session)

    assert [row["orchestration_run_id"] for row in status["waiting_for_capacity"]] == [orch_run.id]
    row = status["waiting_for_capacity"][0]
    assert CAPACITY_WAIT_KEYS <= set(row)
    # D8: the operator's next question after "why is it not in a lane".
    assert row["returns_to_slot"] == 5
    assert row["ticket_id"] == orch_run.ticket_id


def test_a_waiter_that_never_held_a_lane_says_so_rather_than_naming_one(session, workspace) -> None:
    """D8's null branch: `no lane held`, not slot 0 and not a guess."""
    orch_run = _orchestration(session, workspace)
    _waiting_lease(session, label=AGENT_RUN_LABEL, orchestration_run_id=orch_run.id)

    status = build_queue_status(session)

    assert status["waiting_for_capacity"][0]["returns_to_slot"] is None


def test_the_band_is_empty_rather_than_absent_when_nothing_waits(session) -> None:
    """0 was measured as the usual state. The key is always there, so the client's
    length guard is a guard and not an `undefined.length`."""
    status = build_queue_status(session)

    assert status["waiting_for_capacity"] == []


def test_a_lane_holding_waiter_is_on_its_card_and_not_in_the_lane_less_band(
    session, workspace
) -> None:
    """The two fields answer two different questions, and neither is the other's
    fallback.

    `waiting_for_capacity` is a list of waiters that hold NO lane — the post-fix
    steady state and D4's band. A run still holding its lane through a wait (the
    no-yielder process, or the re-claim window) belongs on its card. A read that
    listed every waiter in both would draw one run twice, once as a lane and once
    as a lane-less row, which is the board contradicting itself about the same
    lease.
    """
    orch_run = _orchestration(session, workspace, slot=3)
    _waiting_lease(session, label=ORCH_LABEL, orchestration_run_id=orch_run.id)

    status = build_queue_status(session)

    cards = {card["slot_number"]: card for card in status["active_runs"]}
    assert cards[3]["capacity_wait"] is not None
    assert status["waiting_for_capacity"] == []


def test_a_released_lease_is_not_a_wait(session, workspace) -> None:
    """27,964 of 27,968 rows are `released`. A predicate that read "has a row"
    rather than "has a WAITING row" would call every lane on the board a capacity
    waiter — and `position` is reset to 0 on release, so a released row looks
    like the head of the line.
    """
    orch_run = _orchestration(session, workspace, slot=1)
    lease = _waiting_lease(session, label=ORCH_LABEL, orchestration_run_id=orch_run.id)
    lease.status = DockerLeaseStatus.RELEASED
    lease.position = 0
    lease.released_at = datetime.now(timezone.utc)
    session.add(lease)
    session.commit()

    assert _cards(session)[1]["capacity_wait"] is None


def test_no_existing_key_changes_meaning(session, workspace) -> None:
    """Additive, strictly. `status` in particular is read by the reclamation
    predicate AC8 pins, so a run waiting for the machine keeps the status it had
    — it is a run with a lease claim, not a new kind of run."""
    orch_run = _orchestration(session, workspace, slot=3)
    _waiting_lease(session, label=ORCH_LABEL, orchestration_run_id=orch_run.id)

    card = _cards(session)[3]

    assert card["status"] == OrchestrationRunStatus.RUNNING.value
    assert card["orchestration_run_id"] == orch_run.id


def test_the_waits_are_read_once_for_every_slot_not_once_per_slot(session, workspace) -> None:
    """Layered exactly as `_repair_holds` already is.

    A per-slot read is a query per lane per snapshot on a board that polls every
    five seconds, against SQLite's single file lock. The guard is a ceiling on
    `docker_leases` SELECTs across the whole snapshot, which no correct batch
    read approaches and which one query per lane exceeds at six lanes.
    """
    for number in range(1, LANES + 1):
        orch_run = _orchestration(session, workspace, slot=number)
        _waiting_lease(session, label=ORCH_LABEL, orchestration_run_id=orch_run.id)
    reads: list[str] = []

    def count(_conn, _cursor, statement, _params, _context, _many) -> None:
        if "docker_leases" in statement.lower() and statement.lstrip().lower().startswith("select"):
            reads.append(statement)

    event.listen(session.get_bind(), "before_cursor_execute", count)
    try:
        build_queue_status(session)
    finally:
        event.remove(session.get_bind(), "before_cursor_execute", count)

    assert len(reads) <= 4, (
        f"{len(reads)} reads of docker_leases for {LANES} lanes; batch them beside "
        f"_repair_holds:\n" + "\n".join(reads)
    )


def test_a_run_holding_several_leases_is_one_row_and_not_three(session, workspace) -> None:
    """Found on a snapshot of the live database, not in a fixture.

    A real run carries its granted parent host lease — sometimes two of them —
    beside the claim it is queued on, and a row per LEASE drew that one run three
    times in the band: the same run as a waiter and twice as "starting", which is
    the board contradicting itself about one run. One row per run, and the
    WAITING lease wins outright, because a run that is in line is in line
    whatever else it has been granted.
    """
    orch_run = _orchestration(session, workspace, yielded_slot=4)
    for seconds in (6341, 1570):
        granted = _waiting_lease(
            session,
            label=ORCH_LABEL,
            orchestration_run_id=orch_run.id,
            waiting_for_seconds=seconds,
        )
        granted.status = DockerLeaseStatus.HELD
        granted.granted_at = datetime.now(timezone.utc)
        session.add(granted)
    session.commit()
    _waiting_lease(session, label=ORCH_LABEL, orchestration_run_id=orch_run.id)

    rows = build_queue_status(session)["waiting_for_capacity"]

    assert len(rows) == 1, rows
    assert rows[0]["reclaiming"] is False, "a run in line is in line, granted leases aside"
    assert rows[0]["place_in_line"] == 1


def test_a_granted_run_between_lanes_is_in_the_band_and_ahead_of_nothing(
    session, workspace
) -> None:
    """D13, and the arithmetic real data caught.

    A row whose lease is granted but whose re-claim has not completed stays in
    the band — removing it on the grant opens a window in which a live run is on
    no surface at all. It is in no line, so `ahead` is 0 and not -1, which is
    what `place - 1` produced for it.
    """
    orch_run = _orchestration(session, workspace, yielded_slot=3)
    granted = _waiting_lease(session, label=ORCH_LABEL, orchestration_run_id=orch_run.id)
    granted.status = DockerLeaseStatus.HELD
    granted.granted_at = datetime.now(timezone.utc)
    session.add(granted)
    session.commit()

    rows = build_queue_status(session)["waiting_for_capacity"]

    assert len(rows) == 1
    assert rows[0]["reclaiming"] is True
    assert rows[0]["ahead"] == 0
    assert rows[0]["returns_to_slot"] == 3
    # A granted lease is not polled, so "not polling" would be a false alarm.
    assert rows[0]["poll_stalled"] is False


# ---------------------------------------------------------------------------
# AC6 — every writer stamps the record, over any pool, place from the line
# ---------------------------------------------------------------------------


def test_the_stage_docker_arm_is_not_dropped_by_a_pool_filter(session, workspace) -> None:
    """Trap 2. C3 waits in pool `docker`, not `host`. The plan's read filtered on
    `pool == HOST`, which drops this arm silently — and D6's object carries
    `pool` precisely so the reader can say which line it is in."""
    orch_run = _orchestration(session, workspace, slot=4)
    _waiting_lease(
        session,
        label="stage implement (backend_implementer)",
        orchestration_run_id=orch_run.id,
        pool=CapacityPool.DOCKER,
    )

    wait = _cards(session)[4]["capacity_wait"]

    assert wait is not None, "a pool == HOST filter drops the stage-docker arm"
    assert wait["pool"] == CapacityPool.DOCKER.value


def test_place_in_line_comes_from_the_line_and_not_from_a_stored_position(
    session, workspace
) -> None:
    """Trap 3. `position` is reset to 0 on release, so a row's stored position is
    not its place: here a waiter carries 7 while only two waiters exist, and the
    board must say 2 — the same number `_waiters`/`estimate_waits` gave the
    operator in `data/dev-server/server.log`. Two vocabularies for one line means
    the two tabs of the same page can disagree about the same lease.
    """
    ahead = _orchestration(session, workspace)
    _waiting_lease(session, label=GATE_LABEL, orchestration_run_id=ahead.id, position=3, cpus=2.0)
    mine = _orchestration(session, workspace, slot=6)
    _waiting_lease(session, label=ORCH_LABEL, orchestration_run_id=mine.id, position=7, cpus=0.5)

    wait = _cards(session)[6]["capacity_wait"]

    assert wait["place_in_line"] == 2, wait
    assert wait["ahead"] == 1, wait


def test_a_pre_push_waiter_is_not_a_lane(session) -> None:
    """The real near miss. 1,393 pre-push host waits of >=60s in 30 days are a
    person's or a hook's command: they hold no execution lane, so they belong to
    the Machine board, and surfacing them here would make the band lie about what
    it answers for.
    """
    _waiting_lease(session, label=PRE_PUSH_LABEL, orchestration_run_id=None, cpus=1.0)

    status = build_queue_status(session)

    assert status["waiting_for_capacity"] == []


def test_a_gate_wait_reads_as_a_capacity_wait_and_not_as_a_dead_lane(session, workspace) -> None:
    """C4, the worst-measured arm: 595 waits of >=60s in 30 days, max 90 minutes,
    every one of them stamped with nothing. The shape is a real one — the label
    is the 5,416s waiter from the live database — and it must reach the board,
    which is only true once `acquire_gate_capacity`'s top-level `reserve()`
    carries the id its wait is already wrapped in
    `holding_orchestration_lease(orchestration_run_id)` for.
    """
    orch_run = _orchestration(session, workspace, slot=2)
    _waiting_lease(
        session,
        label=GATE_LABEL,
        orchestration_run_id=orch_run.id,
        cpus=2.0,
        memory_mb=4096,
        waiting_for_seconds=5416,
    )

    wait = _cards(session)[2]["capacity_wait"]

    assert wait is not None
    assert wait["waiting_seconds"] >= 5416


def test_a_waiter_that_stopped_polling_says_so(session, workspace) -> None:
    """D6's `poll_stalled`, borrowed from DockerQueueBoard's vocabulary rather
    than invented: age alone cannot tell a stuck waiter from a patient one at the
    back of a long line (copy: `not polling — may be dropped`)."""
    orch_run = _orchestration(session, workspace, slot=1)
    _waiting_lease(
        session,
        label=ORCH_LABEL,
        orchestration_run_id=orch_run.id,
        waiting_for_seconds=1860,
        last_polled_ago=3600,
    )

    assert _cards(session)[1]["capacity_wait"]["poll_stalled"] is True


# ---------------------------------------------------------------------------
# AC6's census — the stamp, over the writers, not over one seeded row
# ---------------------------------------------------------------------------

_SOURCE = Path(docker_leases.__file__).resolve().parent.parent

#: Every `reserve(` / `reserve_child(` call that opens a wait a lane-holding run
#: can be inside, by `path:function`. Each one must pass `orchestration_run_id`,
#: or the row it writes reads as a dead lane for the whole wait.
STAMPING_WRITERS = (
    "loregarden/services/orchestration_capacity.py:acquire_or_find_parent",
    "loregarden/services/runs/run_capacity.py:_acquire",
    "loregarden/services/stages/stage_docker_capacity.py:docker_capacity_for_stage",
    "loregarden/services/gates/gate_capacity.py:acquire_gate_capacity",
)

_RESERVERS = frozenset({"reserve", "reserve_child"})
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef)


def _stamps(tree: ast.Module, function: str) -> list[bool]:
    """Whether each reserve call in `function` passes `orchestration_run_id`."""
    stamped: list[bool] = []
    for node in ast.walk(tree):
        if not isinstance(node, _SCOPES) or node.name != function:
            continue
        for inner in ast.walk(node):
            if not isinstance(inner, ast.Call):
                continue
            name = (
                inner.func.attr
                if isinstance(inner.func, ast.Attribute)
                else (inner.func.id if isinstance(inner.func, ast.Name) else "")
            )
            if name not in _RESERVERS:
                continue
            keywords = {kw.arg for kw in inner.keywords}
            stamped.append(
                "orchestration_run_id" in keywords
                # `**common` carries it in run_capacity; the dict is built one
                # function away and names the key literally.
                or None in keywords
            )
    return stamped


def test_every_lane_holding_writer_stamps_the_run_on_its_lease(package_trees) -> None:
    """AC6, proven over the census rather than over one seeded row.

    `gate_capacity`'s top-level `reserve()` omits the id today: 839 such rows in
    30 days, 595 of them waiting >=60s, max 5,416s, every one rendering as the
    dead-lane shape. A site whose row lacks the stamp must fail here rather than
    read as a dead lane on the board.
    """
    by_path = {
        repo_relative_posix(path).removeprefix("server/"): tree
        for path, tree in package_trees.items()
    }
    unstamped: list[str] = []

    for writer in STAMPING_WRITERS:
        path, function = writer.rsplit(":", 1)
        tree = by_path.get(path)
        assert tree is not None, f"{path} is gone; update STAMPING_WRITERS"
        stamps = _stamps(tree, function)
        assert stamps, f"{writer} reserves nothing; update STAMPING_WRITERS"
        if not all(stamps):
            unstamped.append(writer)

    assert unstamped == [], (
        "these writers open a capacity wait while a lane is held and do not stamp "
        f"orchestration_run_id on the lease the board reads: {unstamped}"
    )
