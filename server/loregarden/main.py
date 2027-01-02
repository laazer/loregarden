import asyncio
import logging
import os
from collections.abc import Callable
from contextlib import asynccontextmanager
from enum import Enum

import httpx
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session

from loregarden.agents.mcp_context import unverified_api_base_url
from loregarden.api import (
    agents,
    analytics,
    baxter_chat,
    branch_triage,
    bulk_queue_operations,
    calendar_events,
    canaries,
    canary_setting,
    chat_turn_events,
    chat_waits,
    ci,
    claude_login,
    diff_review,
    docker_capacity,
    done_ticket_ship,
    editor,
    events,
    gate_presets,
    github_issues,
    handoffs,
    inbox,
    initiatives,
    instance_templates,
    living_map,
    local_instances,
    machine_disk,
    mcp,
    mcp_servers,
    memory,
    merge_queue,
    orchestration,
    parallel,
    queue_events,
    queue_lanes,
    queue_management,
    reference_areas,
    reference_library,
    reference_repos,
    reference_research,
    review,
    runs,
    stage_fanout,
    studio,
    system,
    terminal,
    ticket_autopilot,
    ticket_claims,
    ticket_conversation,
    ticket_handoff,
    ticket_landing,
    ticket_plans,
    ticket_pull_request,
    tickets,
    ui_action_events,
    usage,
    views,
    waits,
    workflow_monitor,
    workflows,
    workspace_dashboard,
    workspace_fallback,
    workspace_integration,
    workspaces,
)
from loregarden.config import settings
from loregarden.console_logging import configure_console_logging
from loregarden.core.auth import TokenAuthMiddleware
from loregarden.core.driver_presence import mark_driver_host
from loregarden.core.open_file_limit import raise_open_file_limit
from loregarden.core.process_boot import mark_booted
from loregarden.db.retired_tables import drop_retired_tables
from loregarden.db.session import engine, open_db
from loregarden.services import reload_hold
from loregarden.services.autopilot_schedule import start_autopilot_loop
from loregarden.services.baxter_chat_run_service import fail_interrupted_baxter_chat_turns
from loregarden.services.boot_timing import BootTimer
from loregarden.services.branch_triage_run_service import fail_interrupted_branch_triage_turns
from loregarden.services.btw_run_service import fail_interrupted_asides
from loregarden.services.capacity.time_extension import start_time_extension_loop
from loregarden.services.chat_branch_sweep import sweep_all_chat_branches
from loregarden.services.chat_thinking import clear_orphaned_chat_turn_thinking
from loregarden.services.chat_wait_watch import resume_chat_waits
from loregarden.services.ci_poll_scheduler import start_ci_poll_loop, start_merge_queue_fast_loop
from loregarden.services.drain import begin_drain, end_drain, wait_for_quiescence
from loregarden.services.follow_main import remember_running_build
from loregarden.services.github_push_on_edit import start_push_worker
from loregarden.services.github_sync_scheduler import start_github_sync_loop
from loregarden.services.initiative_planner_service import fail_interrupted_planner_turns
from loregarden.services.instance_idle import start_instance_idle_loop
from loregarden.services.instance_memory import start_instance_memory_loop
from loregarden.services.integration_branch_moves import enable_ref_logs_in_workspaces
from loregarden.services.interrupted_releases import finish_interrupted_releases
from loregarden.services.local_instances import register_main
from loregarden.services.orchestration_recovery import resume_interrupted_orchestrations
from loregarden.services.reconcile_timer import start_reconcile_loop
from loregarden.services.reconciliation import reconcile_once
from loregarden.services.reference_survey.feeder import start_survey_loop
from loregarden.services.reference_survey.research_scheduler import start_research_schedule_loop
from loregarden.services.runs.run_reattach import (
    reattach_surviving_runs,
    settle_runs_finished_while_down,
)
from loregarden.services.runs.run_service import (
    fail_interrupted_orchestration_runs,
    fail_interrupted_runs,
    settle_stranded_stages,
)
from loregarden.services.sandbox_endpoint import (
    INSTANCE_ID,
    SandboxMcpUrlError,
    reset_verification,
    verify_this_instance,
)
from loregarden.services.seed import seed_database
from loregarden.services.tree_publish_claims import claims_here
from loregarden.services.tree_publish_scheduler import resume_interrupted_publishes
from loregarden.services.triage_run_service import fail_interrupted_triage_turns
from loregarden.services.worktree_lifecycle import reconcile_worktrees
from loregarden.services.worktree_sweep import start_worktree_sweep_loop

logger = logging.getLogger(__name__)


def _recover_previous_boot(session: Session, timer: BootTimer | None = None) -> None:
    """Settle what the last process left running, and resume what it was doing.

    `timer`, when the boot passes one, records each step for its slow-boot report.
    """
    timer = timer or BootTimer()

    def run(name: str, step: Callable[[Session], object]) -> None:
        with timer.step(name):
            step(session)

    # Before the reapers, and before anything reads a run's status: since
    # 317 detaches the agent, a run at RUNNING here may have a live process
    # behind it. Adopting it keeps its row and starts renewing its lease in
    # this process; the reapers below skip exactly what this adopted (470).
    run("reattach_surviving_runs", reattach_surviving_runs)
    run("fail_interrupted_runs", fail_interrupted_runs)
    run("fail_interrupted_orchestration_runs", fail_interrupted_orchestration_runs)
    run("fail_interrupted_triage_turns", fail_interrupted_triage_turns)
    run("fail_interrupted_branch_triage_turns", fail_interrupted_branch_triage_turns)
    run("fail_interrupted_baxter_chat_turns", fail_interrupted_baxter_chat_turns)
    run("fail_interrupted_planner_turns", fail_interrupted_planner_turns)
    # An aside has no run row of its own, so nothing above would ever reach it.
    run("fail_interrupted_asides", fail_interrupted_asides)
    # After the chat reapers: origin turns that were RUNNING are now settled, so
    # a GONE child can continue without double-inflight. UNKNOWN at boot writes
    # the Boot UNKNOWN system message; ALIVE keeps watching.
    run("resume_chat_waits", resume_chat_waits)
    # The turns those four just settled are exactly the ones whose live
    # thinking rows outlived them; nothing is left watching for that text.
    run("clear_orphaned_chat_turn_thinking", clear_orphaned_chat_turn_thinking)
    # Last: the reaps above settle stages as they complete their runs, so this
    # only sees stages no run will ever account for.
    run("settle_stranded_stages", settle_stranded_stages)
    # The trees those dead runs were working in. After the reaps, so a
    # ticket the crash left mid-stage counts as unfinished and keeps its
    # worktree for the resume below. Startup only: it is the one sweep that
    # deletes, and boot is the only moment nothing is in flight.
    # First, what the last process was part way through releasing: a checkout
    # it parked and never deleted, and the registration it never pruned
    # (lg-workflow-integrity-3254/3255). Before the sweep below settles those
    # rows, whose recorded path now reads absent.
    run("finish_interrupted_releases", finish_interrupted_releases)
    run("reconcile_worktrees", reconcile_worktrees)
    # The chat rail's equivalent, and startup-only for the same reason. It
    # walks the trees `reconcile_worktrees` cannot judge — a chat thread has
    # no ticket whose state could say it is finished — and removes only the
    # branches whose content is already in base, where the ref was keeping
    # nothing reachable. Opt-in per workspace; see `chat_branch_sweep`.
    # Before anything below moves or deletes a branch: git then keeps a
    # reflog for every ref, so a move is recorded twice (the ledger is the other).
    run("enable_ref_logs_in_workspaces", enable_ref_logs_in_workspaces)
    run("sweep_all_chat_branches", sweep_all_chat_branches)
    # Before the reconcile pass, whose unpublished-trees sweep would otherwise
    # skip a tree whose interrupted publish an older card still answers for.
    run("resume_interrupted_publishes", resume_interrupted_publishes)
    # Lanes and parents, from the same pass the timer runs. After the reaps,
    # so the runs they just failed count as finished and the slots they held
    # come back rather than staying claimed by a run this process will never
    # hear from again — and so every child has reached the state it will
    # actually be in before its parents are summarised from it.
    # Only the steps the resume below reads; the timer runs the rest once serving.
    reconcile_once(session, at_startup=True, timer=timer)
    # Resume only after every orphan row and stranded stage has been made
    # durable. Recovery adds a fresh run; the failed rows remain the audit trail.
    run("resume_interrupted_orchestrations", resume_interrupted_orchestrations)
    # After every sweep above, none of which may see a stage half settled.
    run("settle_runs_finished_while_down", settle_runs_finished_while_down)


def _start_sandbox_endpoint_check() -> asyncio.Task[None]:
    """Prove the MCP URL this sandbox hands its agents reaches this process.

    Runs once the server is serving (the task waits for it); until it passes,
    sandbox agent turns refuse to start — see `services.sandbox_endpoint`.
    """
    reset_verification()

    async def check() -> None:
        try:
            base = unverified_api_base_url()
        except SandboxMcpUrlError:
            # The resolver itself refused (no URL and no port): agent turns raise
            # the same error, with the fix in it, when they ask.
            logger.exception("sandbox: no MCP endpoint of its own; agent turns are refused")
            return
        async with httpx.AsyncClient() as client:
            await verify_this_instance(base, client=client)

    return asyncio.create_task(check(), name="sandbox-endpoint-check")


def _start_background_loops() -> list[asyncio.Task]:
    """The clocks this server runs on. None of them in a sandbox.

    A sandbox runs on a snapshot of main's database: reconciling it would act on
    main's runs, syncing it would push its stale tickets to GitHub over real
    edits, the autopilot would queue real agent runs for its tickets, and the CI
    poll would reopen its done tickets for fixes against work that has moved on.
    """
    if settings.sandbox:
        return []
    # Repair on a clock from here, not only at the next boot and not only while
    # someone has the dashboard open.
    started = [
        start_reconcile_loop(),
        start_github_sync_loop(),
        start_push_worker(),
        start_autopilot_loop(),
        start_ci_poll_loop(),
        start_merge_queue_fast_loop(),
        start_time_extension_loop(),
        start_survey_loop(),
        start_research_schedule_loop(),
        # A sandbox shares main's instance registry; two sweeps would race, and
        # the sandbox's snapshot cannot say which runs are live.
        start_instance_idle_loop(),
        # The same registry and the same reason: main watches every launched instance.
        start_instance_memory_loop(),
        # The same reason: a sandbox shares main's repositories, so its sweep
        # would remove the real worktrees on a picture of a database copy.
        start_worktree_sweep_loop(),
    ]
    return [task for task in started if task is not None]


def _prepare_database_and_recover() -> None:
    """Migrate, seed, settle what the last process left, and note the build now running."""
    timer = BootTimer()
    with timer.step("init_db"):
        # Through `open_db`, never `init_db` directly: this call has no handler,
        # and the guard now refuses a migration from a primary checkout parked
        # off main — which is where the live server boots from. An uncaught
        # raise here would take down every agent run on the machine, so a
        # refusal opens the database unmigrated and says so at warning
        # (lg-carry-product-824, R6). The steps below still run against it, and
        # a failure from one of them is a real failure that must surface.
        open_db(logger.warning)
    with timer.step("drop_retired_tables"):
        drop_retired_tables(engine)
    with Session(engine) as session:
        with timer.step("seed_database"):
            seed_database(session)
        if settings.sandbox:
            # Everything the recovery pass acts on — run processes, worktrees,
            # orchestrations — is main's, described by a snapshot of main's
            # database. See `Settings.sandbox`.
            logger.warning(
                "sandbox instance: startup recovery and the reconcile timer are off; "
                "this database is a snapshot and its runs belong to another server"
            )
        else:
            mark_booted()
            # Builtin drivers are threads of this process, so this process's
            # driver registry is evidence about a run that has none. Beside
            # mark_booted and inside the same non-sandbox branch: a sandbox's
            # database is a snapshot whose runs belong to another server, and
            # judging them by a registry that never drove them is the mistake
            # this fact exists to prevent.
            mark_driver_host()
            _recover_previous_boot(session, timer)
    # A sandbox never follows main, but still answers "which build is this?".
    with timer.step("remember_running_build"):
        remember_running_build()
    timer.report(logger)


class BootMode(Enum):
    """How much of the boot sequence the lifespan runs. Read from ``app.state.boot_mode``.

    ``FULL`` is the only mode a server runs in. ``PREPARED_TEST_DATABASE`` is the
    test suite's: the caller hands over a database that is already migrated and
    seeded (`tests/db_templates.py`), and no previous process exists to recover
    from, so migrating, seeding, crash recovery and build discovery are skipped.
    That was about 1.5s and five or more git launches per `client` test. Tests
    whose subject is boot use the ``booted_client`` fixture, which runs ``FULL``.

    The background loops are skipped too. Each sleeps before its first tick, so
    none could do anything a test asked for. They only wrote to the test's
    database after a delay: the merge queue's fast tick rewrote queue rows 15s
    into any `client` test that ran that long, and the push worker polled every
    0.5s.
    """

    FULL = "full"
    PREPARED_TEST_DATABASE = "prepared_test_database"


#: pytest sets this for every test phase; no server process has it.
_PYTEST_PHASE_ENV = "PYTEST_CURRENT_TEST"


def _boot_mode(app: FastAPI) -> BootMode:
    mode: BootMode = app.state.boot_mode
    if mode is not BootMode.FULL and _PYTEST_PHASE_ENV not in os.environ:
        # A server that skipped recovery would leave dead runs RUNNING and their
        # lanes claimed forever. Only a test may ask for it.
        raise RuntimeError(
            f"boot mode {mode.value!r} is for the test suite only; refusing to start"
        )
    return mode


@asynccontextmanager
async def lifespan(app: FastAPI):
    boot_mode = _boot_mode(app)
    configure_console_logging()
    raise_open_file_limit()
    if not settings.api_token:
        logger.warning(
            "LOREGARDEN_API_TOKEN is not set — the API (which writes files and "
            "runs agents) is reachable by any local process. Set a token to "
            "require authentication on shared machines."
        )
    # A fresh app is never draining. Matters because a test process builds and
    # tears down many apps in one interpreter, and the flag below outlives the
    # app that set it.
    end_drain()
    reload_hold.reset()
    if boot_mode is BootMode.FULL:
        _prepare_database_and_recover()
    background_loops = _start_background_loops() if boot_mode is BootMode.FULL else []
    # After boot, so nothing finds this server before it can answer.
    advertised = register_main()
    endpoint_check = _start_sandbox_endpoint_check() if settings.sandbox else None
    try:
        yield
    finally:
        if endpoint_check is not None:
            endpoint_check.cancel()
        if advertised is not None:
            advertised.release()
        # Draining before anything else is torn down: the point is to stop
        # starting work and give what is running a bounded chance to land.
        # Whatever misses the window is settled by the interruption path on the
        # next boot, exactly as it is today — drain improves the good case and
        # must not change the bad one.
        begin_drain()
        if settings.drain_timeout_seconds > 0:
            await asyncio.to_thread(
                wait_for_quiescence, timeout_seconds=settings.drain_timeout_seconds
            )
        if boot_mode is BootMode.FULL:
            _note_publishes_cut_short()
        for task in background_loops:
            task.cancel()
        # The drain is over, so stop advertising it. A real process exits here
        # and nobody reads the flag again; a test process keeps going, and a
        # flag left set refuses work in every test that follows — which is
        # exactly what it did.
        end_drain()


def _note_publishes_cut_short() -> None:
    """Say which tree publishes this stop ends; the next boot publishes them again."""
    try:
        with Session(engine) as session:
            cut = [claim.root_id for claim in claims_here(session)]
    except SQLAlchemyError:
        # The claim rows stay, so the next boot still finds and resumes them.
        logger.exception("Could not read which tree publishes this stop cuts short")
        return
    if cut:
        logger.warning(
            "Stopping with %d tree publish(es) still running (roots %s); the next boot "
            "publishes them again",
            len(cut),
            ", ".join(cut),
        )


app = FastAPI(title="Loregarden Control Plane", version="0.1.0", lifespan=lifespan)
app.state.boot_mode = BootMode.FULL

# Order matters: the last-added middleware is outermost. CORS is added last so it
# wraps auth — it answers preflight and attaches CORS headers even to 401s. Auth
# also exempts OPTIONS directly. When no token is configured auth is a pass-through.
app.add_middleware(TokenAuthMiddleware, token=settings.api_token)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(RequestValidationError)
async def validation_error_response(request: Request, exc: RequestValidationError) -> JSONResponse:
    """FastAPI's 422, minus the case where building it is itself a 500.

    Each reported error echoes the ``input`` that failed, and ``json.loads``
    accepts the ``Infinity``/``NaN`` literals that ``json.dumps`` refuses to
    write back: send one to any field that rejects it — a bounded float, or an
    ``int`` — and the 422 body cannot be rendered, so the request that should
    have been a 4xx becomes a 500.

    The default body is built first and returned untouched whenever it encodes,
    which is every request that does not carry a non-finite number, so no
    existing endpoint's response changes by so much as a byte. Only the payload
    that cannot be written back loses its ``input`` echo — the field path,
    message and type, which are what a client acts on, all survive.
    """
    errors = jsonable_encoder(exc.errors())
    try:
        return JSONResponse(status_code=422, content={"detail": errors})
    except ValueError:
        logger.warning(
            "422 body held a non-encodable value; dropping the `input` echo",
            exc_info=True,
        )
        stripped = [
            {key: value for key, value in error.items() if key != "input"} for error in errors
        ]
        return JSONResponse(status_code=422, content={"detail": stripped})


app.include_router(tickets.router, prefix="/api")
app.include_router(ticket_conversation.router, prefix="/api")
app.include_router(ticket_pull_request.router, prefix="/api")
app.include_router(ticket_landing.router, prefix="/api")
app.include_router(ticket_claims.router, prefix="/api")
app.include_router(ticket_autopilot.router, prefix="/api")
app.include_router(ticket_handoff.router, prefix="/api")
app.include_router(handoffs.router, prefix="/api")
app.include_router(initiatives.router, prefix="/api")
app.include_router(living_map.router, prefix="/api")
app.include_router(diff_review.router, prefix="/api")
app.include_router(workspaces.router, prefix="/api")
app.include_router(workspace_fallback.router, prefix="/api")
app.include_router(workspace_dashboard.router, prefix="/api")
app.include_router(canaries.router, prefix="/api")
app.include_router(canary_setting.router, prefix="/api")
app.include_router(calendar_events.router, prefix="/api")
app.include_router(waits.router, prefix="/api")
app.include_router(editor.router, prefix="/api")
app.include_router(branch_triage.router, prefix="/api")
app.include_router(baxter_chat.router, prefix="/api")
app.include_router(baxter_chat.global_router, prefix="/api")
app.include_router(baxter_chat.lookup_router, prefix="/api")
app.include_router(views.router, prefix="/api")
app.include_router(system.router, prefix="/api")
app.include_router(inbox.router, prefix="/api")
app.include_router(review.router, prefix="/api")
app.include_router(events.router, prefix="/api")
app.include_router(docker_capacity.router, prefix="/api")
app.include_router(machine_disk.router, prefix="/api")
app.include_router(chat_waits.router, prefix="/api")
app.include_router(runs.router, prefix="/api")
app.include_router(agents.router, prefix="/api")
app.include_router(mcp_servers.router, prefix="/api")
app.include_router(local_instances.router, prefix="/api/instances")
app.include_router(instance_templates.router, prefix="/api")
app.include_router(workspace_integration.router, prefix="/api")
app.include_router(gate_presets.router, prefix="/api")
app.include_router(workflows.router, prefix="/api")
app.include_router(orchestration.router, prefix="/api")
app.include_router(workflow_monitor.router, prefix="/api")
app.include_router(stage_fanout.router)
app.include_router(studio.router, prefix="/api")
app.include_router(reference_repos.router, prefix="/api")
app.include_router(memory.router, prefix="/api")
app.include_router(reference_library.router, prefix="/api")
app.include_router(reference_areas.router, prefix="/api")
app.include_router(reference_research.router, prefix="/api")
app.include_router(usage.router, prefix="/api")
app.include_router(claude_login.router, prefix="/api")
app.include_router(ci.router, prefix="/api")
app.include_router(done_ticket_ship.router, prefix="/api")
app.include_router(github_issues.router, prefix="/api")
app.include_router(parallel.router)
app.include_router(queue_lanes.router)
app.include_router(merge_queue.router)
app.include_router(ticket_plans.router)
app.include_router(queue_management.router)
app.include_router(bulk_queue_operations.router)
app.include_router(analytics.router)
app.include_router(terminal.router)
app.include_router(queue_events.router)
app.include_router(chat_turn_events.router)
app.include_router(ui_action_events.router)
app.include_router(mcp.router, prefix="/mcp")


@app.get("/health")
def health() -> dict:
    # `instance_id` lets a sandbox prove the URL it hands its agents is itself.
    return {"status": "ok", "service": "loregarden", "mcp": "/mcp", "instance_id": INSTANCE_ID}
