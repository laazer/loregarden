"""Starting an orchestration is a request; running it is not.

`lg-milestone-that-776`. `POST /mcp` already hands every tool to a worker
thread (`api/mcp.py:50`), but the builtin branch of the start itself —
`work_admission._start()` calling `BuiltinOrchestrator(session).execute(...)` —
ran the *whole pipeline* before returning. One threadpool token per running
orchestration, a client timeout that detaches the caller from a run it cannot
see, and a reload that kills the run mid-turn with no boundary at which "the
request finished" would let it survive.

So the start claims a run, admits it to a lane, hands the pipeline to a
supervised detached worker, and returns the claim.

**The trap every test in this file is written against.**
`LOREGARDEN_SYNC_ORCHESTRATION=1` is autouse for the whole suite
(`conftest.py:272`), so `schedule_orchestration` runs the entire pipeline
*inline inside the start call* in any test that does not patch it. A test
asserting "execute was called" therefore still passes with the detach entirely
absent, and a forgotten patch runs a real pipeline on a second session. Every
test here patches `detached_orchestration`'s own scheduler and asserts on the
SCHEDULER CALL, never on whether the work happened.
"""

from __future__ import annotations

import ast
import asyncio
import json
import threading
from contextlib import contextmanager
from pathlib import Path
from unittest import mock
from uuid import uuid4

import httpx
import pytest
from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.api import queue_lanes as queue_lanes_api
from loregarden.main import app
from loregarden.models.domain import (
    AgentRun,
    AgentSlot,
    OrchestrationDriver,
    OrchestrationRun,
    OrchestrationRunStatus,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
)
from loregarden.services import detached_orchestration, drain, scheduling
from loregarden.services import queue_lanes as queue_lanes_service
from loregarden.services.builtin_orchestrator import BuiltinOrchestrator
from loregarden.services.lane_count import lane_count
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.queue_dispatch import LaneDispatch
from loregarden.services.queue_status import build_queue_status
from loregarden.services.runs.run_concurrency import find_active_orchestration_run
from loregarden.services.runs.run_service import execute_orchestration_background
from loregarden.services.start_keys import run_for_key
from loregarden.services.work_admission import OrchestrationStart, start_orchestration_admitted
from loregarden.services.workflow_state import initial_stages_json
from sqlmodel import Session, col, select
from tests.factories import make_workspace_ticket
from tests.source_ast import parse_path
from tests.worktree_helpers import make_repo

PACKAGE = Path(__file__).resolve().parents[1] / "loregarden"
BUILTIN = OrchestrationDriver.BUILTIN_AUTOPILOT

#: `run_service` defines `schedule_orchestration`; `scheduling` declares the
#: seam that reaches it. Neither is a start site.
SCHEDULER_HOMES = {"services/runs/run_service.py", "services/scheduling.py"}

#: The one module allowed to turn a claim into a detached worker.
THE_ONE_HOME = "services/detached_orchestration.py"


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session) -> Ticket:
    """A ticket in the seeded loregarden workspace, whose profile is builtin.

    Assumption (1) of the spec: a start naming no driver resolves to
    `builtin_autopilot` through the workspace's `unattended_driver`.
    """
    return make_workspace_ticket(db_session, "detached-1")


@pytest.fixture(name="recorded_scheduler")
def recorded_scheduler_fixture():
    """`detached_orchestration`'s scheduler, replaced by a recorder.

    Not the autouse `LOREGARDEN_SYNC_ORCHESTRATION` switch: under it the whole
    pipeline runs inline inside the start, and a broken detach passes.
    """
    calls: list[tuple[tuple, dict]] = []

    def record(ticket_id: str, /, **kwargs):
        calls.append(((ticket_id,), kwargs))

    with mock.patch.object(detached_orchestration, "schedule_orchestration", record):
        yield calls


@contextmanager
def draining():
    """The process refuses new work inside the block, and stops refusing after.

    A context manager and not a fixture ON PURPOSE: the app's lifespan calls
    `end_drain()` on startup (`main.py:317`, so a process that stays up after a
    refused reload does not stay refusing), and the `client` fixture enters that
    lifespan. A fixture would therefore be silently cleared before the test body
    for any test that also asks for `client` — the drain would be off, the start
    would be admitted, and a test named "refused by the drain" would assert
    about an ordinary start. The drain has to begin after the client is up.
    """
    drain.begin_drain()
    try:
        yield
    finally:
        drain.end_drain()


def _runs(session: Session, ticket_id: str) -> list[OrchestrationRun]:
    return list(
        session.exec(
            select(OrchestrationRun).where(col(OrchestrationRun.ticket_id) == ticket_id)
        ).all()
    )


def _queued(session: Session, ticket_id: str) -> list[OrchestrationRun]:
    return [r for r in _runs(session, ticket_id) if r.status is OrchestrationRunStatus.QUEUED]


def _held_slots(session: Session) -> list[AgentSlot]:
    return list(session.exec(select(AgentSlot).where(col(AgentSlot.is_available).is_(False))).all())


# --------------------------------------------------------------------------
# Criterion 2 — one module owns the claim-then-schedule sequence
# --------------------------------------------------------------------------


def _calls_named(tree: ast.Module, name: str) -> bool:
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if called == name:
            return True
    return False


@pytest.mark.usefixtures("package_trees")
def test_only_one_module_turns_a_claim_into_a_scheduled_orchestration():
    """A fourth copy of claim-then-schedule fails here rather than passing review.

    The shape that defines a *start* is the pair: claim the run, then hand the
    pipeline off. A resume (`orchestration_resume`) schedules without claiming,
    so it is excluded by the rule itself rather than by an allowlist — which is
    what makes this census survive a new resume path being added.

    SPEC GAP, deliberately failed here: the criteria name THREE sites
    (`work_admission`, `api/tickets.py`, `queue_dispatch`). There are FOUR —
    `services/chat_feature_loop.py` claims and then schedules too (its own
    `except ValueError` → `abandon_claim` + `release`). It is the fourth copy
    this census exists to catch, so it is migrated onto `start_detached` in the
    same change; see the handoff.
    """
    offenders = {
        path.relative_to(PACKAGE).as_posix()
        for path in sorted(PACKAGE.rglob("*.py"))
        if _calls_named(tree := parse_path(path), "schedule_orchestration")
        and _calls_named(tree, "claim_orchestration_run")
    }
    assert offenders == {THE_ONE_HOME}, (
        "every claim-then-schedule site must go through "
        f"{THE_ONE_HOME}; these still have their own copy: "
        f"{sorted(offenders - {THE_ONE_HOME})}"
    )


@pytest.mark.usefixtures("package_trees")
def test_the_one_home_does_not_import_run_service():
    """It reaches the background thread through `services/scheduling.py`.

    Importing `run_service` would pull the builtin driver — and most of the
    orchestrator — under a module that `work_admission` and the queue both
    import, which is the cycle `scheduling` exists to keep open.
    """
    tree = parse_path(PACKAGE / THE_ONE_HOME)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
        elif isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
    assert "loregarden.services.runs.run_service" not in imported
    assert "loregarden.services.scheduling" in imported, (
        "the scheduler must be reached through the declared seam, not re-implemented"
    )


def test_the_builtin_branch_of_an_admitted_start_no_longer_calls_execute(
    db_session: Session, ticket: Ticket, recorded_scheduler
):
    """The mutation this kills: leaving `BuiltinOrchestrator.execute` in place
    *and* scheduling, so the scheduler call is recorded while the pipeline
    still ran inside the request."""
    with mock.patch.object(BuiltinOrchestrator, "execute") as execute:
        start_orchestration_admitted(
            db_session,
            OrchestrationCallbackService(db_session),
            OrchestrationStart(ticket_id=ticket.id, driver=BUILTIN),
        )
    execute.assert_not_called()
    assert len(recorded_scheduler) == 1


# --------------------------------------------------------------------------
# Criterion 3 — both start surfaces return the run row and execute nothing
# --------------------------------------------------------------------------


def test_an_admitted_builtin_start_returns_a_queued_claim(
    db_session: Session, ticket: Ticket, recorded_scheduler
):
    """Criterion 3(a). The claim comes back, not a finished run."""
    with mock.patch.object(BuiltinOrchestrator, "execute") as execute:
        reservation, run = start_orchestration_admitted(
            db_session,
            OrchestrationCallbackService(db_session),
            OrchestrationStart(ticket_id=ticket.id, driver=BUILTIN),
        )

    assert reservation.admitted is True
    assert run.status is OrchestrationRunStatus.QUEUED
    assert run.started_at is None, "a claim nothing has adopted must not carry a start stamp"
    assert run.driver is BUILTIN
    execute.assert_not_called()
    assert [call[0] for call in recorded_scheduler] == [(ticket.id,)], (
        "exactly one hand-off, naming this ticket"
    )


def test_the_rest_start_route_answers_with_the_claim(client, db_session: Session):
    """Criterion 3(b). No driver named, so the workspace default (builtin) resolves.

    The scheduler is patched here too: under the autouse sync switch this route
    would run the whole pipeline inside the request and still answer 200, which
    is precisely the bug passing as a fix.
    """
    ticket = make_workspace_ticket(db_session, "detached-rest-1")
    with mock.patch.object(detached_orchestration, "schedule_orchestration") as scheduled:
        response = client.post(f"/api/orchestration/tickets/{ticket.id}/start", json={})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["driver"] == BUILTIN.value
    assert body["status"] == OrchestrationRunStatus.QUEUED.value
    assert body["started_at"] is None
    assert scheduled.call_count == 1


# --------------------------------------------------------------------------
# Criterion 4 — a client that times out neither cancels nor loses its run
# --------------------------------------------------------------------------


def test_a_queued_claim_is_findable_by_key_and_by_ticket(
    db_session: Session, ticket: Ticket, recorded_scheduler
):
    """Criterion 4, the lookups a detached caller has left to reconnect with."""
    _, run = start_orchestration_admitted(
        db_session,
        OrchestrationCallbackService(db_session),
        OrchestrationStart(ticket_id=ticket.id, driver=BUILTIN, idempotency_key="k"),
    )
    assert run.status is OrchestrationRunStatus.QUEUED

    assert run_for_key(db_session, ticket.id, "k") is not None
    assert run_for_key(db_session, ticket.id, "k").id == run.id
    active = find_active_orchestration_run(db_session, ticket.id)
    assert active is not None and active.id == run.id, (
        "a QUEUED claim is already spoken for; treating only RUNNING as active "
        "lets a second start into the window before the worker adopts it"
    )


# --------------------------------------------------------------------------
# Criterion 5 — N orchestrations do not consume N request-handler threads
# --------------------------------------------------------------------------


def test_three_builtin_starts_return_before_any_pipeline_finishes(db_session: Session, monkeypatch):
    """Criterion 5. The switch is OFF for this test, so the thread is real.

    `orchestrate_ticket` blocks on an event the test releases, so if any start
    were still on the stack while its pipeline ran, the first call would never
    return and this test would hang rather than fail — which is the point: a
    pass here cannot be produced by an inline pipeline.
    """
    monkeypatch.delenv("LOREGARDEN_SYNC_ORCHESTRATION", raising=False)
    release = threading.Event()
    entered = threading.Semaphore(0)
    threads: list[str] = []
    lock = threading.Lock()

    def blocking_pipeline(self, ticket, **_kwargs):
        with lock:
            threads.append(threading.current_thread().name)
        entered.release()
        assert release.wait(timeout=30), "the pipeline was never released"
        return None

    tickets = [make_workspace_ticket(db_session, f"detached-par-{n}") for n in (1, 2, 3)]
    calling_thread = threading.current_thread().name

    with mock.patch(
        "loregarden.services.runs.run_service.RunService.orchestrate_ticket", blocking_pipeline
    ):
        claims = []
        for each in tickets:
            _, run = start_orchestration_admitted(
                db_session,
                OrchestrationCallbackService(db_session),
                OrchestrationStart(ticket_id=each.id, driver=BUILTIN),
            )
            claims.append(run)
        # Every start answered while its pipeline is still blocked below.
        assert all(run.status is OrchestrationRunStatus.QUEUED for run in claims)
        for _ in range(3):
            assert entered.acquire(timeout=30), "a pipeline never reached its thread"
        release.set()

    assert len(threads) == 3
    assert all(name.startswith("loregarden-orch-") for name in threads), threads
    assert calling_thread not in threads, "a pipeline ran on the thread that started it"


# --------------------------------------------------------------------------
# Criterion 6 — a refused hand-off leaves no QUEUED claim holding a lane
# --------------------------------------------------------------------------


def test_an_admitted_start_refused_by_the_drain_abandons_its_claim(
    db_session: Session, ticket: Ticket
):
    """Criterion 6, site 1.

    `run_service.schedule_orchestration` RETURNS None while draining — it does
    not raise — so a `start_detached` that simply called it would return a
    QUEUED claim holding a lane nothing will ever adopt, and every caller's
    `except ValueError` would be dead code. It must ask `drain.is_draining()`
    itself.
    """
    with draining(), pytest.raises(ValueError, match=drain.DRAIN_REFUSED_REASON):
        start_orchestration_admitted(
            db_session,
            OrchestrationCallbackService(db_session),
            OrchestrationStart(ticket_id=ticket.id, driver=BUILTIN),
        )
    assert _queued(db_session, ticket.id) == []
    assert _held_slots(db_session) == []


def test_the_orchestrate_route_refused_by_the_drain_leaves_no_claim(client, db_session: Session):
    """Criterion 6, site 2 — `POST /api/tickets/{id}/orchestrate`."""
    ticket = make_workspace_ticket(db_session, "detached-drain-rest")
    with draining():
        response = client.post(f"/api/tickets/{ticket.id}/orchestrate", json={})
    assert response.status_code == 400, response.text
    assert drain.DRAIN_REFUSED_REASON in response.text
    assert _queued(db_session, ticket.id) == []
    assert _held_slots(db_session) == []


def test_a_lane_dispatch_refused_by_the_drain_leaves_no_claim(db_session: Session):
    """Criterion 6, site 3 — `LaneDispatch.dispatch_orchestration`."""
    ticket = make_workspace_ticket(db_session, "detached-drain-lane")
    with draining():
        run = LaneDispatch(db_session).dispatch_orchestration(
            ticket, auto_approve=True, stop_at_stage_key=None, driver=BUILTIN.value
        )
    assert run is None, "a refused dispatch must not report a run that will never start"
    assert _queued(db_session, ticket.id) == []
    assert _held_slots(db_session) == []


# --------------------------------------------------------------------------
# Criterion 8 — shared machinery exists before the first request
# --------------------------------------------------------------------------


def test_the_detached_registry_exists_at_import_not_on_first_admission():
    """Criterion 8(a). Read with no admission anywhere: an empty snapshot, not
    a `None` registry built lazily by whoever admits first."""
    snapshot = detached_orchestration.detached_snapshot()
    assert snapshot["detached_run_ids"] == []
    assert snapshot["engine_count"] <= 1


def test_boot_fits_the_lanes_and_installs_both_wiring_points(booted_client, isolated_db):
    """Criterion 8(b). On `booted_client` (BootMode.FULL) — the suite's default
    `PREPARED_TEST_DATABASE` skips recovery and the slot fit, so the same test
    on `client` would assert nothing.

    Both wiring points are already import-time eager at `f726ba239`
    (`queue_lanes._dispatcher_factory` when `queue_admission` imports
    `queue_dispatch`; `scheduling._scheduler` when `run_service` is imported),
    and the `agent_slots` rows are fitted at boot. This PINS that eagerness. A
    change that relocates already-eager code while claiming to have fixed
    laziness fails the criterion, not this test — which is why the test asserts
    the state before any request rather than asserting where the code lives.
    """
    with booted_client:
        with Session(isolated_db) as session:
            slots = list(session.exec(select(AgentSlot)).all())
            assert len(slots) == lane_count(session), (
                "boot must fit the pool; a lane built on first admission means "
                "the first request pays for it"
            )
        assert queue_lanes_service._dispatcher_factory is not None
        assert scheduling._scheduler is not None
        assert detached_orchestration.detached_snapshot()["detached_run_ids"] == []


# --------------------------------------------------------------------------
# Criterion 10 — an instrument counts what the detached path constructs
# --------------------------------------------------------------------------


def test_the_detached_count_does_not_go_up_with_n(client, db_session: Session):
    """Criterion 10. One registry row per admission, and ONE engine — not one
    engine per run, which is the construction this instrument exists to watch.

    Worktrees are deliberately not counted: they are per ticket, already
    reconciled at boot (`reconcile_worktrees`), so counting them would assert a
    different invariant.
    """
    before = client.get("/api/parallel/lanes/detached")
    assert before.status_code == 200, before.text
    assert before.json()["detached_run_ids"] == []
    assert before.json()["engine_count"] == 1

    with mock.patch.object(detached_orchestration, "schedule_orchestration"):
        for n in (1, 2, 3):
            ticket = make_workspace_ticket(db_session, f"detached-count-{n}")
            start_orchestration_admitted(
                db_session,
                OrchestrationCallbackService(db_session),
                OrchestrationStart(ticket_id=ticket.id, driver=BUILTIN),
            )

    after = client.get("/api/parallel/lanes/detached").json()
    assert len(after["detached_run_ids"]) == 3, after
    assert after["engine_count"] == 1, "one engine per run is the leak this counts"
    assert after["detached_worker_count"] == len(after["detached_run_ids"])
    assert after["pool_checked_out"] >= 0


def test_the_detached_read_performs_no_repair_and_no_write(client):
    """The mutation this kills: an instrument that reconciles lanes or settles
    leases on read, so the count reflects the repair rather than the path. The
    suite's strict-read switch (`LOREGARDEN_STRICT_READ_OPERATIONS`) fails a
    read that writes; this pins the route as a read for the gate that enforces
    it."""
    assert "/api/parallel/lanes/detached" in {route.path for route in queue_lanes_api.router.routes}
    first = client.get("/api/parallel/lanes/detached").json()
    second = client.get("/api/parallel/lanes/detached").json()
    assert first == second, "a read that changes what the next read sees is repairing"


def test_a_registered_run_is_forgotten_when_it_goes_terminal(db_session: Session, ticket: Ticket):
    """Criterion 10's other half. Registering and never deregistering grows the
    registry for the life of the process and still passes a count-of-three
    assertion, so the removal gets its own test."""
    with mock.patch.object(detached_orchestration, "schedule_orchestration"):
        _, run = start_orchestration_admitted(
            db_session,
            OrchestrationCallbackService(db_session),
            OrchestrationStart(ticket_id=ticket.id, driver=BUILTIN),
        )
    assert run.id in detached_orchestration.detached_snapshot()["detached_run_ids"]

    detached_orchestration.forget_detached(run.id)
    assert run.id not in detached_orchestration.detached_snapshot()["detached_run_ids"]
    # Idempotent: the worker deregisters, and so does a reaper that finds the
    # run already terminal. The second call must not raise.
    detached_orchestration.forget_detached(run.id)


def test_registering_the_same_run_twice_is_one_row(db_session: Session, ticket: Ticket):
    """A replay returns the same run; it must not count twice."""
    with mock.patch.object(detached_orchestration, "schedule_orchestration"):
        for _ in range(2):
            start_orchestration_admitted(
                db_session,
                OrchestrationCallbackService(db_session),
                OrchestrationStart(ticket_id=ticket.id, driver=BUILTIN, idempotency_key="same"),
            )
    assert len(detached_orchestration.detached_snapshot()["detached_run_ids"]) == 1


# --------------------------------------------------------------------------
# Criterion 12 — the detached start must not fake a running lane
# --------------------------------------------------------------------------


def test_the_board_shows_a_waiting_claim_as_waiting(
    db_session: Session, ticket: Ticket, recorded_scheduler
):
    """Criterion 12. Stamping the claim RUNNING (or back-dating `started_at`) at
    admission so the lane reads "0s elapsed" with an indeterminate progress bar
    is the exact lie `parallel_queue.get_active_runs` and `RunningSlotBody` are
    commented against: a lane that is waiting drawn as a lane that is working,
    and a worker that never adopts the claim made indistinguishable from a
    healthy run.
    """
    _, run = start_orchestration_admitted(
        db_session,
        OrchestrationCallbackService(db_session),
        OrchestrationStart(ticket_id=ticket.id, driver=BUILTIN),
    )
    snapshot = build_queue_status(db_session)

    assert [r["orchestration_run_id"] for r in snapshot["active_runs"]] == [run.id]
    busy = snapshot["total_slots"] - snapshot["available_slots"]
    assert busy == len(snapshot["active_runs"]) == 1, (
        f"a lane is busy with nothing in it: {snapshot['active_runs']}"
    )
    db_session.refresh(run)
    assert run.status is OrchestrationRunStatus.QUEUED
    assert run.started_at is None


# --------------------------------------------------------------------------
# Criterion 9 — abort tests assert about subsequent work
# --------------------------------------------------------------------------


async def test_a_cancelled_start_does_not_stop_the_next_one(client, db_session: Session):
    """Criterion 9. The aborted call's own outcome is asserted NOWHERE.

    Why: pinning its status code or its exception pins a race — whether the
    cancellation lands before or after the handler commits is timing. Pinning
    the NEXT start's success pins the invariant, which is what the ticket is
    about.

    What this runtime actually does: Starlette/anyio cancels the coroutine
    awaiting `run_in_threadpool`, and does NOT interrupt the worker thread. The
    synchronous handler therefore runs to completion and its result is
    discarded — so the claim it wrote survives the client going away, which is
    exactly the property under test. The reference's JS promise-cancellation
    mechanism does not transfer here, and nothing in this file claims it does.
    """
    ticket = make_workspace_ticket(db_session, "detached-abort-1")
    # The `client` fixture has already overridden `get_session` onto this
    # test's database and entered the app's lifespan; this reaches the same app
    # from the test's own event loop, which is what lets the request be
    # cancelled mid-flight.
    transport = httpx.ASGITransport(app=app)

    with mock.patch.object(detached_orchestration, "schedule_orchestration"):
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as async_client:
            first = asyncio.create_task(
                async_client.post(
                    f"/api/orchestration/tickets/{ticket.id}/start",
                    json={"idempotency_key": "abort-k"},
                )
            )
            await asyncio.sleep(0)
            first.cancel()
            # Nothing is asserted about `first`: see the docstring.
            await asyncio.gather(first, return_exceptions=True)

        # The real assertion. Either the cancelled call's handler landed its
        # claim — in which case the same key replays it — or it never wrote,
        # and this start creates the one run the ticket has. Both are the
        # invariant: the ticket has exactly one live orchestration, and the
        # caller can reach it.
        second = client.post(
            f"/api/orchestration/tickets/{ticket.id}/start",
            json={"idempotency_key": "abort-k"},
        )

    assert second.status_code == 200, second.text
    run_id = second.json()["id"]
    assert len(_runs(db_session, ticket.id)) == 1, _runs(db_session, ticket.id)
    assert run_for_key(db_session, ticket.id, "abort-k").id == run_id
    active = find_active_orchestration_run(db_session, ticket.id)
    assert active is not None and active.id == run_id


# --------------------------------------------------------------------------
# Criterion 7 — the unchanged piece still drives a whole pipeline
# --------------------------------------------------------------------------

PASS_REPORT = (
    '<<<LOREGARDEN_STAGE_REPORT>>>\n{"status": "pass", "confidence": 0.9}\n<<<END_STAGE_REPORT>>>\n'
)


def test_the_builtin_orchestrator_still_drives_a_pipeline_on_its_own_thread(isolated_db, tmp_path):
    """Criterion 7(b). `BuiltinOrchestrator.execute` is UNEDITED by this change.

    The detach is about who calls it, not what it does, so the one unchanged
    piece of the pipeline gets its own proof: a whole pipeline driven through
    `run_service.execute_orchestration_background` — the detached executor the
    start now hands off to — with its stages asserted to have run.

    Criterion 7(a), the other half, is
    `test_driverless_orchestrations.py::test_an_admitted_start_naming_the_external_driver_keeps_it`,
    unchanged: an `external_mcp` start still returns its RUNNING run
    synchronously. No blocking autopilot caller is added here or anywhere: the
    terminal `/autopilot` path starts with `driver: external_mcp`
    (`agent_context/skills/autopilot/SKILL.md:53`) and drives stages itself, so
    the caller the original AC5 names does not exist.
    """
    repo = make_repo(tmp_path)
    with Session(isolated_db) as setup:
        workspace = Workspace(slug="detached-proj", name="detached-proj", repo_path=str(repo))
        setup.add(workspace)
        setup.commit()
        setup.refresh(workspace)
        stages = [
            WorkflowStageDef(
                key="implement",
                name="Implement",
                stage_type="agent",
                order=1,
                agent_id="backend_implementer",
            ),
            WorkflowStageDef(key="done", name="Done", order=2, terminal=True, stage_type="agent"),
        ]
        template = WorkflowTemplate(
            slug=f"detached-pipeline-{uuid4()}",
            name="Detached pipeline template",
            stages_json=json.dumps([s.model_dump(mode="json") for s in stages]),
            transitions_json=json.dumps([{"from": "implement", "to": "done", "when": "pass"}]),
        )
        setup.add(template)
        setup.commit()
        setup.refresh(template)
        pipeline_ticket = Ticket(
            external_id="detached-pipeline-1",
            workspace_id=workspace.id,
            title="Detached pipeline",
            branch="loregarden/detached-pipeline-1",
            state=TicketState.IN_PROGRESS,
            work_item_type=WorkItemType.TASK,
            workflow_stage_key="implement",
            workflow_stage_status=StageStatus.PENDING,
        )
        setup.add(pipeline_ticket)
        setup.commit()
        setup.refresh(pipeline_ticket)
        setup.add(
            WorkflowInstance(
                ticket_id=pipeline_ticket.id,
                template_id=template.id,
                current_stage_key="implement",
                stages_json=initial_stages_json(stages),
            )
        )
        setup.commit()
        ticket_id = pipeline_ticket.id

    stages_run: list[str] = []

    def fake_execute(self, run, ticket, *, advance_workflow=True, skip_git_branch=False):
        stages_run.append(run.stage_key)
        return self.orchestration.complete_run(
            run,
            status=RunStatus.SUCCEEDED,
            stdout=PASS_REPORT,
            advance_workflow=advance_workflow,
        )

    with mock.patch.object(CliAgentExecutor, "execute", fake_execute):
        execute_orchestration_background(ticket_id, max_stages=2)

    assert stages_run == ["implement"], stages_run
    with Session(isolated_db) as session:
        assert session.get(Ticket, ticket_id).workflow_stage_key == "done"
        assert [r.stage_key for r in session.exec(select(AgentRun)).all()] == ["implement"]
