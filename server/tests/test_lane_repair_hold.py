"""A block that may still resolve keeps its lane.

Before repair holds, a ticket that blocked lost its lane at once: the slot was
released, the next entry started, and any repair had to re-enter admission and
queue behind it. These cover the three things that makes safe — the hold itself,
the driver that spends it, and the two caps that end it — and the one thing that
must not change: a block with no repair route still settles immediately.
"""

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from loregarden.agents.registry import REPAIR_AGENT_ID
from loregarden.models.domain import (
    AgentRun,
    AgentSlot,
    Approval,
    ApprovalStatus,
    OrchestrationRun,
    OrchestrationRunStatus,
    QueuedRun,
    QueuePosition,
    RepairRoute,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    Workspace,
)
from loregarden.services import queue_repair
from loregarden.services.builtin_orchestrator import BuiltinOrchestrator
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.orchestration_profile import OrchestrationProfile
from loregarden.services.parallel_queue import ParallelQueueService
from loregarden.services.queue_invariants import ESCALATED_BLOCKS_HOLD_NO_LANE
from loregarden.services.queue_lanes import QueueLaneService
from loregarden.services.queue_repair import (
    REPAIR_ATTEMPT_CAP,
    REPAIR_WALL_CLOCK,
    resolve_repair_route,
)
from loregarden.services.runs.run_interruption import INTERRUPTED_RUN_MESSAGE
from loregarden.services.workflow_state import set_stage_status
from sqlmodel import Session, select
from tests.factories import make_runnable
from tests.history_helpers import decision_kinds
from tests.source_ast import parse_path
from tests.test_block_repair import (  # noqa: F401 - fixtures are used by name
    REVIEWER,
    WORKER,
    _report,
    _script,
    ticket_fixture,
)

PASS_REPORT = (RunStatus.SUCCEEDED, _report("pass"), "")


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="workspace")
def workspace_fixture(session):
    ws = Workspace(slug="proj", name="proj", repo_path=".")
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _ticket(session: Session, workspace_id: str, code: str) -> Ticket:
    ticket = Ticket(external_id=code, workspace_id=workspace_id, title=code)
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    # A leaf with no acceptance criteria is held at every work driver
    # (lg-work-model-2853 AC1), and this suite is about lane dispatch, not
    # about the hold, so its tickets say they are runnable work.
    make_runnable(session, ticket)
    return ticket


def _orch(session: Session, ticket: Ticket, code: str) -> OrchestrationRun:
    run = OrchestrationRun(run_code=code, ticket_id=ticket.id, workspace_id=ticket.workspace_id)
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


class _Dispatcher:
    def __init__(self, session: Session):
        self.session = session
        self.launched: list[str] = []
        self.refuse = False

    def dispatch_orchestration(
        self,
        ticket,
        *,
        auto_approve,
        stop_at_stage_key,
        driver="",
        max_stages=None,
        timeout_seconds=None,
        approve_design_plans=True,
        auto_repair=True,
        idempotency_key="",
    ):
        if self.refuse:
            return None
        self.launched.append(ticket.id)
        return _orch(self.session, ticket, f"orch_{len(self.launched)}")

    def dispatch_stage(self, ticket, entry):
        raise AssertionError("these lanes only run orchestrations")


@pytest.fixture(name="lanes")
def lanes_fixture(session):
    dispatcher = _Dispatcher(session)
    service = QueueLaneService(session, max_concurrent=3, dispatcher=dispatcher)
    service.dispatcher = dispatcher
    return service


def _block(session: Session, ticket: Ticket, *, message: str = INTERRUPTED_RUN_MESSAGE) -> None:
    """Leave the ticket in the state a blocked run leaves behind."""
    ticket.state = TicketState.BLOCKED
    ticket.workflow_stage_key = "implement"
    ticket.workflow_stage_status = StageStatus.BLOCKED
    ticket.blocking_issues = message
    session.add(ticket)
    session.commit()


def _finish_blocked(lanes: QueueLaneService, session: Session, ticket: Ticket) -> QueuedRun:
    """Run a ticket in lane 1 and end its orchestration BLOCKED."""
    lanes.add_to_lane(ticket_id=ticket.id, slot_number=1)
    entry = session.exec(select(QueuedRun).where(QueuedRun.ticket_id == ticket.id)).one()
    orch = session.get(OrchestrationRun, entry.orchestration_run_id)
    orch.status = OrchestrationRunStatus.BLOCKED
    session.add(orch)
    session.commit()
    lanes.on_orchestration_complete(orch.id)
    session.refresh(entry)
    return entry


def _slot(session: Session, number: int) -> AgentSlot:
    return session.exec(select(AgentSlot).where(AgentSlot.slot_number == number)).one()


def test_a_repairable_block_keeps_its_lane(lanes, session, workspace):
    held = _ticket(session, workspace.id, "LG-1")
    behind = _ticket(session, workspace.id, "LG-2")
    lanes.add_to_lane(ticket_id=held.id, slot_number=1)
    lanes.add_to_lane(ticket_id=behind.id, slot_number=1)
    _block(session, held)

    entry = session.exec(select(QueuedRun).where(QueuedRun.ticket_id == held.id)).one()
    orch = session.get(OrchestrationRun, entry.orchestration_run_id)
    orch.status = OrchestrationRunStatus.BLOCKED
    session.add(orch)
    session.commit()
    lanes.on_orchestration_complete(orch.id)

    session.refresh(entry)
    assert entry.status == QueuePosition.REPAIRING
    assert entry.repair_route is RepairRoute.INTERRUPTION
    assert _slot(session, 1).is_available is False
    # The whole point: the ticket behind it did not take the lane.
    assert lanes.dispatcher.launched == [held.id]


def test_a_final_block_still_releases_the_lane_at_once(lanes, session, workspace):
    """The unchanged path. A block with no repair route is over on arrival."""
    blocked = _ticket(session, workspace.id, "LG-1")
    behind = _ticket(session, workspace.id, "LG-2")
    lanes.add_to_lane(ticket_id=blocked.id, slot_number=1)
    lanes.add_to_lane(ticket_id=behind.id, slot_number=1)
    _block(session, blocked, message="The API key this needs does not exist.")

    entry = session.exec(select(QueuedRun).where(QueuedRun.ticket_id == blocked.id)).one()
    orch = session.get(OrchestrationRun, entry.orchestration_run_id)
    orch.status = OrchestrationRunStatus.BLOCKED
    session.add(orch)
    session.commit()
    lanes.on_orchestration_complete(orch.id)

    session.refresh(entry)
    assert entry.status == QueuePosition.STARTED
    assert lanes.dispatcher.launched == [blocked.id, behind.id]


def test_reconcile_spends_the_hold_on_a_re_dispatch(lanes, session, workspace):
    ticket = _ticket(session, workspace.id, "LG-1")
    _block(session, ticket)
    entry = _finish_blocked(lanes, session, ticket)
    assert entry.status == QueuePosition.REPAIRING

    lanes.reconcile_lanes()

    session.refresh(entry)
    assert entry.status == QueuePosition.ACTIVE
    assert entry.repair_attempts == 1
    assert entry.repairing_since is None
    # A second, real dispatch of the same ticket — that is what a repair is.
    assert lanes.dispatcher.launched == [ticket.id, ticket.id]
    assert _slot(session, 1).current_orchestration_run_id == entry.orchestration_run_id


def test_a_refused_repair_spends_an_attempt_and_keeps_holding(lanes, session, workspace):
    ticket = _ticket(session, workspace.id, "LG-1")
    _block(session, ticket)
    entry = _finish_blocked(lanes, session, ticket)

    lanes.dispatcher.refuse = True
    lanes.reconcile_lanes()

    session.refresh(entry)
    assert entry.status == QueuePosition.REPAIRING
    assert entry.repair_attempts == 1
    assert entry.last_failed_at is not None


def test_the_attempt_cap_ends_the_hold_and_drains_the_lane(lanes, session, workspace):
    ticket = _ticket(session, workspace.id, "LG-1")
    behind = _ticket(session, workspace.id, "LG-2")
    _block(session, ticket)
    entry = _finish_blocked(lanes, session, ticket)
    lanes.add_to_lane(ticket_id=behind.id, slot_number=1)
    entry.repair_attempts = REPAIR_ATTEMPT_CAP
    session.add(entry)
    session.commit()

    lanes.reconcile_lanes()

    session.refresh(entry)
    assert entry.status == QueuePosition.STARTED
    assert str(REPAIR_ATTEMPT_CAP) in entry.failure_reason
    assert behind.id in lanes.dispatcher.launched


def test_the_wall_clock_cap_ends_a_hold_nothing_can_start(lanes, session, workspace):
    ticket = _ticket(session, workspace.id, "LG-1")
    _block(session, ticket)
    entry = _finish_blocked(lanes, session, ticket)
    entry.repairing_since = datetime.now(timezone.utc) - REPAIR_WALL_CLOCK - timedelta(seconds=1)
    session.add(entry)
    session.commit()

    lanes.dispatcher.refuse = True
    lanes.reconcile_lanes()

    session.refresh(entry)
    assert entry.status == QueuePosition.STARTED
    assert _slot(session, 1).is_available is True
    # No further attempt was spent — the clock ended it before the dispatch.
    assert entry.repair_attempts == 0


def test_the_slot_sweep_leaves_a_held_lane_alone(lanes, session, workspace):
    """`reconcile_slots` reclaims slots whose occupant is terminal, and a held
    lane names a BLOCKED orchestration — so without the hold-aware predicate the
    first sweep would take the lane back and the hold would protect nothing."""
    ticket = _ticket(session, workspace.id, "LG-1")
    _block(session, ticket)
    _finish_blocked(lanes, session, ticket)

    freed = ParallelQueueService(session, max_concurrent=3).reconcile_slots()

    assert freed == []
    assert _slot(session, 1).is_available is False


def test_the_retry_breakers_own_block_is_not_a_repair_route(session, workspace):
    """It fired to stop this stage being dispatched again. Repairing it would
    hand back exactly the retry the breaker refused."""
    from loregarden.services.stages.stage_retry_budget import record_stage_retry_block

    ticket = _ticket(session, workspace.id, "LG-1")
    _block(session, ticket, message="Stage 'implement' reached its retry budget.")
    record_stage_retry_block(session, ticket.id, "implement")

    assert resolve_repair_route(session, ticket) is None


def test_a_ticket_waiting_on_a_person_is_not_repaired(session, workspace):
    ticket = _ticket(session, workspace.id, "LG-1")
    _block(session, ticket)
    session.add(
        Approval(
            ticket_id=ticket.id,
            workspace_id=workspace.id,
            title="Rotate the deploy key",
            status=ApprovalStatus.PENDING,
        )
    )
    session.commit()

    assert resolve_repair_route(session, ticket) is None


def test_a_locked_state_is_the_operators_decision(session, workspace):
    ticket = _ticket(session, workspace.id, "LG-1")
    _block(session, ticket)
    ticket.state_locked = True
    session.add(ticket)
    session.commit()

    assert resolve_repair_route(session, ticket) is None


def test_a_failed_stage_run_with_budget_left_is_repairable(session, workspace):
    from loregarden.models.domain import AgentRun, RunStatus

    ticket = _ticket(session, workspace.id, "LG-1")
    _block(session, ticket, message="Agent run failed.")
    session.add(
        AgentRun(
            run_code="run-1",
            ticket_id=ticket.id,
            workspace_id=workspace.id,
            agent_id="implementer",
            stage_key="implement",
            status=RunStatus.FAILED,
        )
    )
    session.commit()

    assert resolve_repair_route(session, ticket) is RepairRoute.STAGE_RETRY


def test_a_declared_blocker_is_not_repairable(session, workspace):
    """An agent that finished its turn and said the work cannot proceed has
    answered the question. Re-running it buys the same answer for a whole turn."""
    from loregarden.models.domain import AgentRun, RunStatus

    ticket = _ticket(session, workspace.id, "LG-1")
    _block(session, ticket, message="The upstream API this needs has been retired.")
    session.add(
        AgentRun(
            run_code="run-1",
            ticket_id=ticket.id,
            workspace_id=workspace.id,
            agent_id="implementer",
            stage_key="implement",
            status=RunStatus.SUCCEEDED,
        )
    )
    session.commit()

    assert resolve_repair_route(session, ticket) is None


def test_a_hold_gives_up_its_lane_when_the_ticket_restarts_elsewhere(lanes, session, workspace):
    """Startup runs the repair driver and the interruption resume, and that one
    reserves a lane of its own. Whichever goes second must not put the ticket in
    a second lane — the defect 645 exists to prevent."""
    ticket = _ticket(session, workspace.id, "LG-1")
    _block(session, ticket)
    entry = _finish_blocked(lanes, session, ticket)

    # Something else restarted the ticket in lane 3 while the hold sat in lane 1.
    other = _orch(session, ticket, "resumed")
    slot3 = _slot(session, 3)
    slot3.is_available = False
    slot3.current_orchestration_run_id = other.id
    session.add(slot3)
    session.commit()

    lanes.reconcile_lanes()

    session.refresh(entry)
    assert entry.status == QueuePosition.STARTED
    assert _slot(session, 1).is_available is True
    # No second dispatch: the ticket is already running.
    assert lanes.dispatcher.launched == [ticket.id]


def test_a_held_ticket_a_person_already_unblocked_is_dispatched_as_it_is(lanes, session, workspace):
    """Nothing to un-block, so nothing is touched: the stage a person left is
    not rewound, and a ticket with no workflow is not refused for lacking one."""
    ticket = _ticket(session, workspace.id, "LG-1")
    _block(session, ticket)
    entry = _finish_blocked(lanes, session, ticket)
    ticket.state = TicketState.IN_PROGRESS
    ticket.blocking_issues = ""
    session.add(ticket)
    session.commit()

    lanes.reconcile_lanes()

    session.refresh(entry)
    assert entry.status == QueuePosition.ACTIVE
    assert lanes.dispatcher.launched == [ticket.id, ticket.id]


# ---- a hold's re-dispatch runs the stage, through the real orchestrator ----


class _ClaimingDispatcher:
    """What the real lane dispatcher does before handing off to its thread:
    claim the ticket's orchestration run. The test then executes it, as that
    background thread would, so the claim is adopted the real way."""

    def __init__(self, session: Session):
        self.session = session

    def dispatch_orchestration(self, ticket, *, auto_repair=True, **_kwargs):
        return OrchestrationCallbackService(self.session).claim_orchestration_run(
            ticket, auto_repair=auto_repair
        )

    def dispatch_stage(self, ticket, entry):
        raise AssertionError("these lanes only run orchestrations")


def test_a_held_stage_retry_re_runs_the_stage_it_blocked_on(db_session, ticket, monkeypatch):
    """A failed stage run with budget left holds its lane, and the hold's
    re-dispatch has to run that stage again. It used to start an orchestration
    on the still-BLOCKED ticket, which stops before its first stage, so the hold
    spent every attempt running nothing and then settled the block."""
    dispatched = _script(
        monkeypatch, {WORKER: [(RunStatus.FAILED, "", "Error: something broke"), PASS_REPORT]}
    )
    lanes = QueueLaneService(
        db_session, max_concurrent=3, dispatcher=_ClaimingDispatcher(db_session)
    )
    profile = OrchestrationProfile(slug="hold-test")

    lanes.add_to_lane(ticket_id=ticket.id, slot_number=1, auto_repair=False)
    BuiltinOrchestrator(db_session).execute(ticket, profile, max_stages=10, auto_repair=False)
    entry = db_session.exec(select(QueuedRun).where(QueuedRun.ticket_id == ticket.id)).one()
    assert entry.status == QueuePosition.REPAIRING
    assert entry.repair_route is RepairRoute.STAGE_RETRY

    lanes.reconcile_lanes()
    BuiltinOrchestrator(db_session).execute(ticket, profile, max_stages=10, auto_repair=False)

    db_session.refresh(ticket)
    assert dispatched == [WORKER, WORKER, REVIEWER]
    assert ticket.state is not TicketState.BLOCKED


def test_a_held_block_with_no_workflow_to_re_run_settles_and_says_why(
    db_session, ticket, monkeypatch
):
    _script(monkeypatch, {WORKER: (RunStatus.FAILED, "", "Error: something broke")})
    lanes = QueueLaneService(
        db_session, max_concurrent=3, dispatcher=_ClaimingDispatcher(db_session)
    )
    lanes.add_to_lane(ticket_id=ticket.id, slot_number=1, auto_repair=False)
    BuiltinOrchestrator(db_session).execute(
        ticket, OrchestrationProfile(slug="hold-test"), max_stages=10, auto_repair=False
    )
    entry = db_session.exec(select(QueuedRun).where(QueuedRun.ticket_id == ticket.id)).one()
    assert entry.status == QueuePosition.REPAIRING
    ticket.workflow_disabled = True
    db_session.add(ticket)
    db_session.commit()

    lanes.reconcile_lanes()

    db_session.refresh(entry)
    assert entry.status != QueuePosition.REPAIRING
    assert entry.repair_attempts == 0
    # Settled out loud, naming the ticket, rather than spending attempts on nothing.
    assert ticket.external_id in entry.failure_reason


def test_a_held_stage_retry_reads_in_progress_while_its_lane_waits(db_session, ticket, monkeypatch):
    """Between the failed run and the sweep that re-dispatches it, the ticket used
    to read blocked: the hold left its stage BLOCKED until the sweep re-armed it,
    so every surface showed a retry as a final block for up to a sweep."""
    _script(monkeypatch, {WORKER: (RunStatus.FAILED, "", "Error: something broke")})
    lanes = QueueLaneService(
        db_session, max_concurrent=3, dispatcher=_ClaimingDispatcher(db_session)
    )
    lanes.add_to_lane(ticket_id=ticket.id, slot_number=1, auto_repair=False)

    BuiltinOrchestrator(db_session).execute(
        ticket, OrchestrationProfile(slug="hold-test"), max_stages=10, auto_repair=False
    )

    entry = db_session.exec(select(QueuedRun).where(QueuedRun.ticket_id == ticket.id)).one()
    db_session.refresh(ticket)
    assert entry.status == QueuePosition.REPAIRING
    assert entry.repair_attempts == 0, "no sweep has run: this is the moment the lane is held"
    assert ticket.state is TicketState.IN_PROGRESS
    assert ticket.workflow_stage_status is StageStatus.PENDING


def _callers(tree: ast.Module, name: str) -> list[str]:
    """The innermost def around each call to `name`, `<module>` at top level."""
    found = []
    stack: list[tuple[str, ast.AST]] = [("<module>", tree)]
    while stack:
        owner, node = stack.pop()
        for child in ast.iter_child_nodes(node):
            if type(child) in (ast.FunctionDef, ast.AsyncFunctionDef):
                stack.append((child.name, child))
                continue
            if (
                type(child) is ast.Call
                and getattr(child.func, "id", getattr(child.func, "attr", "")) == name
            ):
                found.append(owner)
            stack.append((owner, child))
    return found


def test_every_lane_hold_re_arms_its_stage():
    """The writers of a hold, enumerated: `begin_repair` (the entry write) is
    called only by `hold_for_repair`, which re-arms the stage first. A new hold
    site that called it directly would bring the blocked-while-held window back.

    A call by that name has the name in its file's text, so only those files are
    parsed: walking every function of every service module took 0.65s of a 5s
    ceiling, and grew with the package."""
    services = Path(queue_repair.__file__).parent
    callers = sorted(
        f"{path.relative_to(services)}::{owner}"
        for path in services.rglob("*.py")
        if "begin_repair" in path.read_text(encoding="utf-8")
        for owner in _callers(parse_path(path), "begin_repair")
    )
    assert callers == ["queue_repair.py::hold_for_repair"], callers


def test_a_hold_left_reading_blocked_is_found_and_re_armed(db_session, ticket, monkeypatch):
    """The invariant's half: a held ticket some writer left blocked is detected
    and re-armed, so it reads in progress again before the lane re-dispatches."""
    _script(monkeypatch, {WORKER: (RunStatus.FAILED, "", "Error: something broke")})
    lanes = QueueLaneService(
        db_session, max_concurrent=3, dispatcher=_ClaimingDispatcher(db_session)
    )
    lanes.add_to_lane(ticket_id=ticket.id, slot_number=1, auto_repair=False)
    BuiltinOrchestrator(db_session).execute(
        ticket, OrchestrationProfile(slug="hold-test"), max_stages=10, auto_repair=False
    )
    db_session.refresh(ticket)
    orch = OrchestrationService(db_session)
    instance, stages = orch._resolve_stages(ticket)
    set_stage_status(ticket, instance, stages, ticket.workflow_stage_key, StageStatus.BLOCKED)
    db_session.add_all([instance, ticket])
    db_session.commit()
    assert ticket.state is TicketState.BLOCKED

    held = queue_repair.held_but_blocked(db_session)
    assert [t.id for _, t in held] == [ticket.id]
    assert queue_repair.rearm_held(db_session, [t for _, t in held]) == 1

    db_session.refresh(ticket)
    assert ticket.state is TicketState.IN_PROGRESS
    assert queue_repair.held_but_blocked(db_session) == []


# ---- a block settle_block escalated keeps no lane (lg-workflow-integrity-3043) ----
#
# Under an orchestrator that could spend the repair turn, `settle_block` already
# decided the block: armed the repair, or escalated it to a person. The hold used
# to re-arm an escalated stage 0.2s later and re-dispatch it, so a block reading
# "blocked for a person" ran again three times per lane occupancy.

USAGE_LIMIT_NO_RESET = (
    '{"type":"turn.failed","error":{"message":"You\'ve hit your usage limit. Upgrade to Pro '
    "(https://chatgpt.com/explore/pro), visit https://chatgpt.com/codex/settings/usage to "
    'purchase more credits or try again at 2:20 PM."}}'
)


def _run_in_lane(db_session: Session, ticket: Ticket) -> QueuedRun:
    lanes = QueueLaneService(
        db_session, max_concurrent=3, dispatcher=_ClaimingDispatcher(db_session)
    )
    lanes.add_to_lane(ticket_id=ticket.id, slot_number=1, auto_repair=True)
    BuiltinOrchestrator(db_session).execute(
        ticket, OrchestrationProfile(slug="hold-test"), max_stages=20, auto_repair=True
    )
    db_session.refresh(ticket)
    return db_session.exec(select(QueuedRun).where(QueuedRun.ticket_id == ticket.id)).one()


def test_a_block_whose_repair_turn_failed_does_not_hold_its_lane(db_session, ticket, monkeypatch):
    dispatched = _script(
        monkeypatch,
        {
            WORKER: (RunStatus.FAILED, "", "the tests are red and I could not see why"),
            REPAIR_AGENT_ID: (RunStatus.FAILED, "", "still red; the fixture is wrong"),
        },
    )

    entry = _run_in_lane(db_session, ticket)

    assert dispatched == [WORKER, REPAIR_AGENT_ID]
    assert "repair_escalated" in decision_kinds(db_session, ticket.id)
    assert entry.status != QueuePosition.REPAIRING
    assert entry.repair_route is None
    assert ticket.state is TicketState.BLOCKED
    assert ticket.workflow_stage_status is StageStatus.BLOCKED


def test_a_usage_limit_with_no_reset_time_does_not_hold_its_lane(db_session, ticket, monkeypatch):
    """blob-mesh-surface-152: re-run every ~2 min against a provider still refusing."""
    dispatched = _script(monkeypatch, {WORKER: (RunStatus.FAILED, USAGE_LIMIT_NO_RESET, "")})

    entry = _run_in_lane(db_session, ticket)

    assert dispatched == [WORKER]
    assert entry.status != QueuePosition.REPAIRING
    assert ticket.state is TicketState.BLOCKED


@pytest.mark.parametrize(("auto_repair", "route"), [(False, RepairRoute.STAGE_RETRY), (True, None)])
def test_a_failed_runs_route_follows_whether_its_orchestration_could_repair(
    session, workspace, auto_repair, route
):
    """Auto-repair off is the one case where nobody decided the block, so a
    re-run is how it gets its turn; under auto-repair the settlement stands."""
    ticket = _ticket(session, workspace.id, "LG-1")
    _block(session, ticket, message="Agent run failed.")
    orch = _orch(session, ticket, "orch-1")
    orch.auto_repair = auto_repair
    session.add(orch)
    session.add(
        AgentRun(
            run_code="run-1",
            ticket_id=ticket.id,
            workspace_id=workspace.id,
            orchestration_run_id=orch.id,
            agent_id="implementer",
            stage_key="implement",
            status=RunStatus.FAILED,
        )
    )
    session.commit()

    assert resolve_repair_route(session, ticket) is route


def test_a_hold_an_older_build_granted_to_an_escalated_block_is_found_and_settled(
    db_session, ticket, monkeypatch
):
    """The invariant's half: a STAGE_RETRY hold on a block whose settlement
    escalated it (what the old route granted) is settled, and the ticket reads
    blocked again, instead of being re-dispatched by the next sweep."""
    _script(
        monkeypatch,
        {
            WORKER: (RunStatus.FAILED, "", "the tests are red and I could not see why"),
            REPAIR_AGENT_ID: (RunStatus.FAILED, "", "still red; the fixture is wrong"),
        },
    )
    entry = _run_in_lane(db_session, ticket)
    entry.status = QueuePosition.REPAIRING
    assert queue_repair.hold_for_repair(db_session, entry, ticket, RepairRoute.STAGE_RETRY) == ""
    db_session.refresh(ticket)
    assert ticket.state is TicketState.IN_PROGRESS, "the old hold re-armed the escalated stage"

    violations = ESCALATED_BLOCKS_HOLD_NO_LANE.detect(db_session)
    assert [v.subject_id for v in violations] == [entry.id]
    assert ESCALATED_BLOCKS_HOLD_NO_LANE.repair(db_session, violations) == 1

    db_session.refresh(entry)
    db_session.refresh(ticket)
    assert entry.status != QueuePosition.REPAIRING
    assert ticket.state is TicketState.BLOCKED
    assert ESCALATED_BLOCKS_HOLD_NO_LANE.detect(db_session) == []
