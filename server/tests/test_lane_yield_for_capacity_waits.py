"""A run waiting for a capacity lease holds no execution lane.

AC1, AC3 and AC7 of lg-carry-product-3560. An execution lane and a capacity
lease are two separate scarce resources, and a run holds the first while
queueing for the second: observed 2026-12-28, slot 5 of 6 held by `orch_e1014c`
for 64 minutes while the run was 9th in line for a 0.5-cpu parent host lease,
with `orch_5b2359` 10th behind it holding another. Two of six lanes parked,
`start_initiative_work` answering "All 6 execution slots are busy", and ready
critical-path tickets queued behind runs that were themselves queued.

The waits are driven through the same scripted line as
`test_capacity_waits_follow_the_line.py`: a fake clock whose sleeps end the
leases scheduled to finish by then, so a wait is exercised in full without a
second of real time. The assertions that matter run *inside* a sleep — mid-wait
is the only moment at which "the lane is given back for the duration" is a
different claim from "the lane is given back eventually".

The re-claim half (AC3) is the assumption the plan called risk 1 and checked
first: if a lane cannot be taken BACK after the grant, the fix converts "holds a
lane while waiting for host capacity" into "holds host capacity while waiting
for a lane", which is worse. These tests are what says it can.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from functools import partial
from uuid import uuid4

import pytest
from loregarden.models.domain import (
    AgentSlot,
    CapacityPool,
    CliAdapter,
    DockerFootprint,
    DockerLeaseEndReason,
    OrchestrationRun,
    OrchestrationRunStatus,
    Ticket,
    TicketState,
)

# Imported for its side effect: importing it installs the lane yielder into the
# registry, the same way `queue_dispatch` installs the lane dispatcher. A test
# that forgot it would exercise the no-yielder path and pass for the wrong reason.
from loregarden.services import orchestration_capacity, queue_lane_yield  # noqa: F401
from loregarden.services.capacity import capacity_line, docker_leases
from loregarden.services.capacity.capacity_line import CapacityWaitStopped
from loregarden.services.capacity.lane_yield import (
    LaneReclaimFailed,
    lane_yielded,
    set_lane_yielder,
)
from loregarden.services.lane_count import store_lane_count
from loregarden.services.parallel_queue import ParallelQueueService, claim_free_slot
from loregarden.services.queue_admission import QueueAdmissionService
from loregarden.services.runs.run_concurrency import (
    ORCHESTRATION_LEASE,
    orchestration_lease_expired,
)
from sqlmodel import Session, select
from tests.factories import make_ticket, make_workspace
from tests.test_capacity_host_pool import _reserve, _set_ceiling

LANES = 6

#: Well past `ORCHESTRATION_LEASE`: AC3 asks that the lease stay unexpired across
#: the whole yield and re-claim region with the clock advanced past it.
PAST_THE_LEASE = ORCHESTRATION_LEASE + timedelta(minutes=10)


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="claude", autouse=True)
def claude_fixture(monkeypatch):
    """The suite forces the in-process LOCAL adapter, which takes no host lease."""
    monkeypatch.setenv("LOREGARDEN_CLI_ADAPTER", CliAdapter.CLAUDE.value)


@pytest.fixture(name="workspace")
def workspace_fixture(session):
    return make_workspace(session, slug="lane-yield")


@pytest.fixture(name="lanes", autouse=True)
def lanes_fixture(session):
    """Six lanes, the machine's real count, because AC1's sentence names N."""
    store_lane_count(session, LANES)
    ParallelQueueService(session, max_concurrent=LANES).initialize_slots()
    return LANES


class ScriptedLine:
    """A fake clock whose sleeps end the leases scheduled to finish by then.

    The same shape as `test_capacity_waits_follow_the_line.ScriptedLine`, plus
    `on_sleep`: a hook that runs once per poll, which is how a test asserts on
    the world *while the wait is still blocked* rather than after it returns.
    """

    def __init__(self, session: Session) -> None:
        self.session = session
        self.now = 0.0
        self.finishes: list[tuple[float, str]] = []
        self.on_sleep: list = []
        self.polls = 0

    def finish_at(self, when: float, lease_id: str) -> None:
        self.finishes.append((when, lease_id))

    def clock(self) -> float:
        return self.now

    def sleep(self, _seconds: float) -> None:
        self.polls += 1
        for hook in self.on_sleep:
            hook()
        self.now += 1.0
        due = [lease for when, lease in self.finishes if when <= self.now]
        self.finishes = [(when, lease) for when, lease in self.finishes if when > self.now]
        for lease_id in due:
            docker_leases.release_lease(
                self.session, lease_id, reason=DockerLeaseEndReason.RUN_COMPLETED
            )

    def install(self, monkeypatch, module) -> None:
        monkeypatch.setattr(
            module,
            "wait_while_line_moves",
            partial(capacity_line.wait_while_line_moves, clock=self.clock, sleep=self.sleep),
        )


@pytest.fixture(name="line")
def line_fixture(session) -> ScriptedLine:
    return ScriptedLine(session)


def _full_host_pool(session: Session, line: ScriptedLine, *, frees_at: float | None = 20.0) -> str:
    """A 4-cpu host pool filled by one holder, so the next claim queues.

    `frees_at=None` is a line that never moves: the wait gives up on the stall
    budget instead of being granted, which is one of the four exits AC1 requires
    the lane back on.
    """
    _set_ceiling(session, CapacityPool.HOST, cpus=4, memory_mb=8192, leases=6)
    holder = _reserve(session, CapacityPool.HOST, label="pre-push server-tests", cpus=4)
    assert holder.granted
    if frees_at is not None:
        line.finish_at(frees_at, holder.lease_id)
    return holder.lease_id


def _orchestration(session: Session, workspace, *, slot: int | None = None) -> OrchestrationRun:
    """A RUNNING orchestration, optionally already holding lane `slot`."""
    ticket = make_ticket(session, workspace_id=workspace.id, state=TicketState.IN_PROGRESS)
    orch_run = OrchestrationRun(
        run_code=f"orch_{uuid4().hex[:6]}",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        status=OrchestrationRunStatus.RUNNING,
        last_seen_at=datetime.now(timezone.utc),
    )
    session.add(orch_run)
    session.commit()
    if slot is not None:
        _bind(session, slot, orch_run)
    return orch_run


def _bind(session: Session, slot_number: int, orch_run: OrchestrationRun) -> AgentSlot:
    slot = session.exec(select(AgentSlot).where(AgentSlot.slot_number == slot_number)).one()
    slot.is_available = False
    slot.current_orchestration_run_id = orch_run.id
    slot.current_run_id = None
    slot.assigned_at = datetime.now(timezone.utc)
    session.add(slot)
    session.commit()
    return slot


def _free_lane_numbers(session: Session) -> list[int]:
    session.expire_all()
    return sorted(
        slot.slot_number for slot in session.exec(select(AgentSlot)).all() if slot.is_available
    )


def _yielded_slot(session: Session, orch_run: OrchestrationRun) -> int | None:
    session.expire_all()
    return session.get(OrchestrationRun, orch_run.id).yielded_slot_number


# ---------------------------------------------------------------------------
# The context manager's contract: one finally, every exit (AC1)
# ---------------------------------------------------------------------------


class RecordingYielder:
    """A lane yielder that only records, so the context manager's own control
    flow is tested apart from the database."""

    def __init__(self, *, lane: int | None = 5, reclaimable: bool = True) -> None:
        self.lane = lane
        self.reclaimable = reclaimable
        self.calls: list[str] = []

    def yield_lane(self, session: Session, orchestration_run_id: str) -> int | None:
        self.calls.append("yield")
        return self.lane

    def reclaim_lane(
        self, session: Session, orchestration_run_id: str, *, preferred: int | None
    ) -> int | None:
        self.calls.append(f"reclaim:{preferred}")
        return self.lane if self.reclaimable else None


@pytest.fixture(name="recording")
def recording_fixture() -> Iterator[RecordingYielder]:
    yielder = RecordingYielder()
    set_lane_yielder(yielder)
    try:
        yield yielder
    finally:
        set_lane_yielder(None)


@contextmanager
def _installed(yielder) -> Iterator[None]:
    set_lane_yielder(yielder)
    try:
        yield
    finally:
        set_lane_yielder(None)


def test_the_lane_comes_back_when_the_wait_is_granted(session, recording) -> None:
    with lane_yielded(session, "orch-1"):
        pass

    assert recording.calls == ["yield", "reclaim:5"]


def test_the_lane_comes_back_when_the_body_raises(session, recording) -> None:
    """The weakness this kills: a yield/restore PAIR at the call site, which
    restores on the happy path and loses the lane on every other.

    A lane lost for the life of the process is worse than the defect it replaces,
    and it presents as a different bug entirely (plan risk 5).
    """
    with pytest.raises(RuntimeError):
        with lane_yielded(session, "orch-1"):
            raise RuntimeError("the session died mid-wait")

    assert recording.calls == ["yield", "reclaim:5"]


def test_the_lane_comes_back_when_the_operator_stops_the_run_in_line(session, recording) -> None:
    """`CapacityWaitStopped` is raised from inside the wait, not returned, so a
    restore written after the call never runs (lg-code-knowledge-1765's shape)."""
    with pytest.raises(CapacityWaitStopped):
        with lane_yielded(session, "orch-1"):
            raise CapacityWaitStopped("stopped while it waited in line")

    assert recording.calls == ["yield", "reclaim:5"]


def test_a_run_that_held_no_lane_asks_for_none_back(session) -> None:
    """A CLI or detached process holds no AgentSlot. Reclaiming "any free lane"
    for it would hand a lane to something that was never in the pool."""
    yielder = RecordingYielder(lane=None)
    with _installed(yielder):
        with lane_yielded(session, "orch-1"):
            pass

    assert yielder.calls == ["yield", "reclaim:None"]


def test_with_no_yielder_installed_the_wait_still_runs_and_says_so(session, caplog) -> None:
    """Today's behaviour, LOUDLY. Silence is refused: a process with no yielder
    installed is exactly where the defect survives, and the warning names the
    install site so the regression is diagnosable rather than invisible.

    One warning, not one per poll.
    """
    set_lane_yielder(None)
    with caplog.at_level("WARNING"):
        with lane_yielded(session, "orch-1"):
            pass
        with lane_yielded(session, "orch-1"):
            pass

    warnings = [r for r in caplog.records if "queue_dispatch" in r.getMessage()]
    assert len(warnings) == 1, [r.getMessage() for r in caplog.records]


def test_no_orchestration_run_is_not_a_lane_holder(session, recording) -> None:
    """An ad-hoc waiter (a person's command, the merge queue's) has no run id and
    holds no lane; asking the queue about it would be a read for nothing."""
    with lane_yielded(session, None):
        pass

    assert recording.calls == []


# ---------------------------------------------------------------------------
# AC1 — a new ticket is admitted while every lane's run waits for capacity
# ---------------------------------------------------------------------------


def test_six_lanes_of_capacity_waiters_still_admit_a_seventh_ticket(
    session, workspace, line, monkeypatch
) -> None:
    """AC1's sentence, as the measurement that produced the ticket.

    With every lane held by capacity-waiting runs, `reserve_orchestration` for a
    new ticket must be ADMITTED rather than answering "All N execution slots are
    busy" — the sentence `queue_admission` is the only producer of.
    """
    line.install(monkeypatch, orchestration_capacity)
    _full_host_pool(session, line, frees_at=None)
    waiting = [_orchestration(session, workspace, slot=n) for n in range(1, LANES + 1)]
    assert _free_lane_numbers(session) == []

    fresh = make_ticket(session, workspace_id=workspace.id, state=TicketState.IN_PROGRESS)

    with ExitStack() as parked:
        for orch_run in waiting:
            parked.enter_context(lane_yielded(session, orch_run.id))
        reservation = QueueAdmissionService(session).reserve_orchestration(fresh)

        assert reservation.admitted, reservation.message
        assert "execution slots are busy" not in reservation.message

        # Undone before the stack unwinds, exactly as AC7's test undoes its own
        # probe. Six runs cannot all re-claim while a seventh holds one of the
        # six lanes, and the refusal that would follow is AC3 working, not this
        # criterion failing: the claim under test is that the seventh was
        # ADMITTED, which is asserted above.
        if reservation.slot_number:
            freed = session.exec(
                select(AgentSlot).where(AgentSlot.slot_number == reservation.slot_number)
            ).one()
            freed.is_available = True
            freed.current_orchestration_run_id = None
            session.add(freed)
            session.commit()


def test_the_lane_is_free_for_the_whole_duration_of_the_wait(
    session, workspace, line, monkeypatch
) -> None:
    """Mid-wait, not after it. The sighting's cost was 64 minutes of a parked
    lane, so "freed on entry" and "freed when the wait ends" are the difference
    between the fix and no fix.
    """
    line.install(monkeypatch, orchestration_capacity)
    _full_host_pool(session, line, frees_at=20.0)
    orch_run = _orchestration(session, workspace, slot=3)
    seen_free: list[list[int]] = []
    line.on_sleep.append(lambda: seen_free.append(_free_lane_numbers(session)))

    with lane_yielded(session, orch_run.id):
        capacity_line.wait_while_line_moves(
            session,
            _reserve(session, CapacityPool.HOST, label="run orch · waiting", cpus=4),
            stall_seconds=60,
            clock=line.clock,
            sleep=line.sleep,
        )

    assert seen_free, "the wait never polled, so nothing was observed mid-wait"
    assert all(3 in free for free in seen_free), seen_free


def test_a_yielded_lane_records_which_one_it_was(session, workspace) -> None:
    """AC3's preferred lane and D8's `will return to slot 5` both read this."""
    orch_run = _orchestration(session, workspace, slot=5)

    with lane_yielded(session, orch_run.id):
        assert _yielded_slot(session, orch_run) == 5
        assert 5 in _free_lane_numbers(session)

    assert _yielded_slot(session, orch_run) is None
    assert 5 not in _free_lane_numbers(session)


# ---------------------------------------------------------------------------
# AC3 — the re-claim is safe
# ---------------------------------------------------------------------------


def test_the_real_yielder_restores_the_lane_in_the_database_on_an_exception(
    session, workspace
) -> None:
    """Mock honesty: the exception tests above assert on a RECORDER.

    A yielder that records `reclaim` and writes nothing satisfies every one of
    them, and the lane stays free for the life of the process — the failure mode
    plan risk 5 calls worse than the defect. This one asks the database.
    """
    orch_run = _orchestration(session, workspace, slot=3)

    with pytest.raises(RuntimeError):
        with lane_yielded(session, orch_run.id):
            assert 3 in _free_lane_numbers(session)
            raise RuntimeError("the session died mid-wait")

    session.expire_all()
    slot = session.exec(select(AgentSlot).where(AgentSlot.slot_number == 3)).one()
    assert not slot.is_available
    assert slot.current_orchestration_run_id == orch_run.id
    assert _yielded_slot(session, orch_run) is None


def test_the_re_claim_prefers_the_lane_it_yielded(session, workspace) -> None:
    orch_run = _orchestration(session, workspace, slot=4)

    with lane_yielded(session, orch_run.id):
        pass

    session.expire_all()
    slot = session.exec(select(AgentSlot).where(AgentSlot.slot_number == 4)).one()
    assert slot.current_orchestration_run_id == orch_run.id
    assert not slot.is_available


def test_the_re_claim_takes_any_lane_when_its_own_filled_behind_it(session, workspace) -> None:
    """A lane given back is genuinely available, which is the point of AC1 — so
    something else may take it. The run must still come back into the pool."""
    orch_run = _orchestration(session, workspace, slot=2)

    with lane_yielded(session, orch_run.id):
        taker = _orchestration(session, workspace)
        _bind(session, 2, taker)

    session.expire_all()
    mine = session.exec(
        select(AgentSlot).where(AgentSlot.current_orchestration_run_id == orch_run.id)
    ).one()
    assert mine.slot_number != 2
    assert _yielded_slot(session, orch_run) is None


def test_a_run_that_cannot_get_a_lane_back_is_refused_rather_than_continuing(
    session, workspace
) -> None:
    """The one outcome worse than the defect: a run continuing with no lane,
    which breaks the pool's own limit. The call reports the existing refusal
    instead (`gate_runner` turns it into UNAVAILABLE, which `gate_recovery`
    already routes to a person).
    """
    orch_run = _orchestration(session, workspace, slot=1)
    others = [_orchestration(session, workspace) for _ in range(LANES - 1)]
    for number, other in zip(range(2, LANES + 1), others, strict=True):
        _bind(session, number, other)

    with pytest.raises(LaneReclaimFailed):
        with lane_yielded(session, orch_run.id):
            # Its own lane taken while it waited, and every other lane busy.
            _bind(session, 1, _orchestration(session, workspace))

    session.expire_all()
    assert (
        session.exec(
            select(AgentSlot).where(AgentSlot.current_orchestration_run_id == orch_run.id)
        ).first()
        is None
    ), "the run was left holding no lane and no refusal was reported"


def test_the_orchestration_lease_does_not_expire_across_the_yield_and_re_claim(
    session, workspace, line, monkeypatch
) -> None:
    """AC3's clock half, and plan risk 3.

    The sweep judges a driver by `orchestration_lease_expired`. `_renew_lease`
    runs once per pass of the outer loop, BEFORE the stage, so it renews nothing
    during a wait inside one pass; what keeps the lease alive is the wait itself
    (`on_poll=renew_orchestration_lease`). The re-claim poll happens after the
    wait returns, so the lease hold must enclose it too — otherwise the sweep
    reaps the driver mid-reclaim, which is the run this ticket exists to protect.
    """
    line.install(monkeypatch, orchestration_capacity)
    _full_host_pool(session, line, frees_at=20.0)
    orch_run = _orchestration(session, workspace, slot=6)
    orch_run.last_seen_at = datetime.now(timezone.utc) - PAST_THE_LEASE
    session.add(orch_run)
    session.commit()
    readings: list[bool] = []

    with lane_yielded(session, orch_run.id):
        line.on_sleep.append(
            lambda: readings.append(
                orchestration_lease_expired(session, session.get(OrchestrationRun, orch_run.id))
            )
        )
        capacity_line.wait_while_line_moves(
            session,
            _reserve(session, CapacityPool.HOST, label="run orch · waiting", cpus=4),
            stall_seconds=60,
            on_poll=lambda: capacity_line.renew_orchestration_lease(session, orch_run.id),
            clock=line.clock,
            sleep=line.sleep,
        )
        readings.append(
            orchestration_lease_expired(session, session.get(OrchestrationRun, orch_run.id))
        )

    session.expire_all()
    readings.append(
        orchestration_lease_expired(session, session.get(OrchestrationRun, orch_run.id))
    )

    assert readings, "the wait never polled"
    assert not any(readings), readings


def test_the_re_claim_polls_rather_than_asking_once(session, workspace) -> None:
    """The half test-design named and left to the implementer.

    A one-shot re-claim passes every other test in this file — including the
    refusal above — while refusing a run whose lane frees a second later, and a
    refusal here ends the whole transition as UNAVAILABLE. So the re-claim polls
    for up to `settings.lane_reclaim_wait_seconds`, through the clock/sleep seam
    on `lane_yielded`; the suite pins that budget to 0 (one attempt), and this
    test sets its own.

    The lane frees on the third poll, which is a lane a one-shot re-claim loses.
    """
    orch_run = _orchestration(session, workspace, slot=1)
    squatter = _orchestration(session, workspace)
    for number in range(2, LANES + 1):
        _bind(session, number, _orchestration(session, workspace))
    now = [0.0]
    polls: list[float] = []

    def sleep(seconds: float) -> None:
        polls.append(seconds)
        now[0] += seconds
        if len(polls) == 3:
            # Whatever took lane 1 while the run waited has finished with it.
            freed = session.exec(select(AgentSlot).where(AgentSlot.slot_number == 1)).one()
            freed.is_available = True
            freed.current_orchestration_run_id = None
            session.add(freed)
            session.commit()

    with lane_yielded(
        session,
        orch_run.id,
        reclaim_seconds=60,
        clock=lambda: now[0],
        sleep=sleep,
    ):
        _bind(session, 1, squatter)

    assert len(polls) == 3, polls
    session.expire_all()
    mine = session.exec(
        select(AgentSlot).where(AgentSlot.current_orchestration_run_id == orch_run.id)
    ).one()
    assert mine.slot_number == 1


def test_the_poll_gives_up_at_its_budget_rather_than_forever(session, workspace) -> None:
    """The other side of the poll: a budget that is a budget.

    Without this the re-claim would hold the thread — and the orchestration
    lease hold around it — for as long as the pool stayed full, which is the
    parked lane this ticket is about, moved one function along.
    """
    orch_run = _orchestration(session, workspace, slot=1)
    for number in range(2, LANES + 1):
        _bind(session, number, _orchestration(session, workspace))
    now = [0.0]

    with pytest.raises(LaneReclaimFailed):
        with lane_yielded(
            session,
            orch_run.id,
            reclaim_seconds=10,
            clock=lambda: now[0],
            sleep=lambda seconds: now.__setitem__(0, now[0] + seconds),
        ):
            _bind(session, 1, _orchestration(session, workspace))

    assert now[0] >= 10


# ---------------------------------------------------------------------------
# AC7 — the regression test, through a driver run in a lane
# ---------------------------------------------------------------------------


def test_a_lane_holding_run_in_the_capacity_line_frees_its_lane_for_the_wait(
    session, workspace, line, monkeypatch
) -> None:
    """AC7, exactly as written: a run holding a lane, a saturated pool so reserve
    returns QUEUED, and a stubbed clock/sleep in `wait_while_line_moves`.

    For the duration of the wait, `claim_free_slot` returns a slot and
    `reserve_orchestration` for a DIFFERENT ticket is admitted. Both are asserted
    from inside the wait and undone again, so the wait continues against the same
    saturated pool it started in.
    """
    line.install(monkeypatch, orchestration_capacity)
    _full_host_pool(session, line, frees_at=20.0)
    orch_run = _orchestration(session, workspace, slot=1)
    for number in range(2, LANES + 1):
        _bind(session, number, _orchestration(session, workspace))
    assert _free_lane_numbers(session) == []

    other = make_ticket(session, workspace_id=workspace.id, state=TicketState.IN_PROGRESS)
    admissions: list[bool] = []
    claims: list[int | None] = []

    def observe() -> None:
        claimed = claim_free_slot(session)
        claims.append(claimed.slot_number if claimed else None)
        if claimed:
            claimed.is_available = True
            session.add(claimed)
            session.commit()
        reservation = QueueAdmissionService(session).reserve_orchestration(other)
        admissions.append(reservation.admitted)
        if reservation.admitted and reservation.slot_number:
            freed = session.exec(
                select(AgentSlot).where(AgentSlot.slot_number == reservation.slot_number)
            ).one()
            freed.is_available = True
            freed.current_orchestration_run_id = None
            session.add(freed)
            session.commit()

    line.on_sleep.append(observe)

    with lane_yielded(session, orch_run.id):
        granted = capacity_line.wait_while_line_moves(
            session,
            _reserve(session, CapacityPool.HOST, label="run orch · parent lease", cpus=4),
            stall_seconds=60,
            clock=line.clock,
            sleep=line.sleep,
        )

    assert granted.granted, granted.message
    assert claims and all(number == 1 for number in claims), claims
    assert admissions and all(admissions), admissions


def test_the_parent_lease_wait_itself_gives_the_lane_back(
    session, workspace, line, monkeypatch
) -> None:
    """C1 end to end: the sighted site, driven through `acquire_or_find_parent`
    rather than through `lane_yielded` by hand, so a fix written beside the wait
    instead of around it fails here.
    """
    line.install(monkeypatch, orchestration_capacity)
    _full_host_pool(session, line, frees_at=20.0)
    orch_run = _orchestration(session, workspace, slot=2)
    ticket = session.get(Ticket, orch_run.ticket_id)
    free_mid_wait: list[list[int]] = []
    line.on_sleep.append(lambda: free_mid_wait.append(_free_lane_numbers(session)))

    reservation = orchestration_capacity.acquire_or_find_parent(
        session,
        orch_run=orch_run,
        ticket=ticket,
        workspace=workspace,
        footprint=DockerFootprint.LIGHT,
        wait_seconds=60,
    )

    assert reservation.granted, reservation.message
    assert free_mid_wait, "the parent-lease wait never polled"
    assert all(2 in free for free in free_mid_wait), free_mid_wait
    session.expire_all()
    slot = session.exec(select(AgentSlot).where(AgentSlot.slot_number == 2)).one()
    assert slot.current_orchestration_run_id == orch_run.id


def test_a_failed_re_claim_hands_back_the_lease_it_was_just_granted(
    session, workspace, line, monkeypatch
) -> None:
    """AC3's refusal path must not leak host capacity.

    `LaneReclaimFailed` is raised from `lane_yielded`'s `finally`, *after*
    `wait_while_line_moves` has returned a GRANTED reservation — so it unwinds
    straight past `acquire_or_find_parent`'s only cleanup, which is guarded by
    `if not reservation.granted`. `gate_capacity` catches it and releases; this
    site does not, and neither do C2/C3 (`runs/run_capacity._acquire`,
    `stages/stage_docker_capacity`), whose cleanup is guarded the same way.

    The leak is not a waiter nobody polls: it is a HELD lease, with
    `holder_pid` set to the live server, so neither the abandonment sweep nor
    the dead-holder reaper takes it. It occupies its cpus and memory until TTL,
    shrinking the very host pool whose contention this ticket is about — and
    `capacity_waiters_hold_no_lane` repairs lanes, not leases, so nothing
    detects it.
    """
    from loregarden.models.domain import DockerLease
    from loregarden.services.capacity.docker_ledger import OCCUPYING
    from sqlmodel import col

    line.install(monkeypatch, orchestration_capacity)
    _full_host_pool(session, line, frees_at=20.0)
    orch_run = _orchestration(session, workspace, slot=2)
    ticket = session.get(Ticket, orch_run.ticket_id)

    def fill_every_lane() -> None:
        """The pool fills behind the waiter, so no lane can be had back."""
        session.expire_all()
        free = [
            slot.slot_number for slot in session.exec(select(AgentSlot)).all() if slot.is_available
        ]
        for number in free:
            _bind(session, number, _orchestration(session, workspace))

    line.on_sleep.append(fill_every_lane)

    with pytest.raises(LaneReclaimFailed):
        orchestration_capacity.acquire_or_find_parent(
            session,
            orch_run=orch_run,
            ticket=ticket,
            workspace=workspace,
            footprint=DockerFootprint.LIGHT,
            wait_seconds=60,
        )

    session.expire_all()
    leaked = session.exec(
        select(DockerLease)
        .where(DockerLease.orchestration_run_id == orch_run.id)
        .where(col(DockerLease.status).in_(OCCUPYING))
    ).all()
    assert [lease.id for lease in leaked] == [], (
        "the run was refused for want of a lane and left holding the host capacity it was "
        "granted; nothing releases it before its TTL"
    )


def test_the_gate_reports_the_lane_it_could_not_get_back_not_an_unread_ledger(
    session, workspace, monkeypatch, tmp_path
) -> None:
    """AC3 at C1, on the surface a person actually reads.

    `acquire_or_find_parent` is the one of the four waits whose existing refusal
    is a *returned* non-granted reservation, so a failed re-claim leaves it as
    an exception — and `_parent_lease_for_gates`' broad arm reported every
    exception as "the capacity ledger could not be read, so whether this run
    holds host capacity is unknown". That is the wrong reason: the ledger was
    read, the capacity was granted, and the pool would not give a lane back. A
    person following it looks for a ledger fault that is not there, which is the
    same diagnosis cost the sighting itself charged.

    UNAVAILABLE either way — `gate_recovery` routes it to a person, and no agent
    can free a lane — so only the message is at stake, and the message is the
    whole answer.
    """
    from loregarden.models.domain import GateOutcome
    from loregarden.services.gates.gate_runner import run_transition_gates
    from loregarden.services.orchestration_profile import GatesConfig, OrchestrationProfile

    # The gate checks the repo before it asks about capacity, so the workspace
    # needs a real path or the refusal under test is never reached.
    workspace.repo_path = str(tmp_path)
    session.add(workspace)
    session.commit()
    orch_run = _orchestration(session, workspace, slot=1)
    ticket = session.get(Ticket, orch_run.ticket_id)
    refused = LaneReclaimFailed(
        f"Run {orch_run.id} gave lane 1 back to wait for capacity and no lane was free "
        "again within 60s"
    )

    def raise_reclaim_failed(*_args, **_kwargs):
        raise refused

    monkeypatch.setattr(
        "loregarden.services.orchestration_capacity.acquire_or_find_parent",
        raise_reclaim_failed,
    )

    result = run_transition_gates(
        session,
        OrchestrationProfile(
            slug="lane-yield-gate",
            gates=GatesConfig(
                enabled=True,
                commands=["true"],
                capacity_footprint=DockerFootprint.SERVICE,
                parent_capacity_footprint=DockerFootprint.LIGHT,
            ),
        ),
        workspace,
        ticket,
        from_stage="triage",
        to_stage="plan",
        orch_run=orch_run,
    )

    assert result.outcome is GateOutcome.UNAVAILABLE
    assert not result.ok
    assert "execution lane" in result.message, result.message
    assert "ledger could not be read" not in result.message, result.message
