import importlib.util
import itertools
import os
import shutil
import subprocess
import time
import warnings
from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import loregarden
import pytest
import yaml
from fastapi.testclient import TestClient
from lore_eden.testing import pytest_profile
from loregarden import main as main_module
from loregarden.config import settings
from loregarden.core import driver_presence, process_boot
from loregarden.db import write_lock_hold
from loregarden.db.session import get_session, init_db
from loregarden.main import BootMode, app
from loregarden.models.domain import Workspace
from loregarden.services import (
    claude_rate_limit_events,
    claude_session_usage,
    codex_discovery,
    discovery_cache,
    lmstudio_discovery,
    local_instances,
    opencode_discovery,
    orchestration_profile,
    readiness_gate,
    reference_cache,
    transcript_token_index,
    usage_service,
    usage_snapshot_cache,
)
from loregarden.services.capacity import docker_capacity
from loregarden.services.capacity.capacity_progress import PROGRESS_ENV
from loregarden.services.cli_settings import ADAPTER_BINARIES
from loregarden.services.git import git_subprocess
from loregarden.services.git.git_subprocess import GH_BINARY_ENV, GH_USER_ENV, GIT_LOCATION_ENV_VARS
from loregarden.services.memory_service import AgentMemoryService
from loregarden.services.memory_store import MemoryGraphStore, ObsidianMemoryStore
from loregarden.services.runs.run_output_files import tmux_argv
from loregarden.services.seed import seed_database
from sqlmodel import Session, create_engine, select
from tests.db_templates import (
    SeededTemplate,
    build_schema_template,
    copy_database,
    open_wal,
    without_fsync,
)
from tests.memory_guard import forbidden_memory_roots, reject_if_forbidden
from tests.package_tree_drift import register as register_package_tree_drift
from tests.prod_shape_templates import ProdShapeTemplate, build_prod_shape_template
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.repo_templates import from_template, set_template_root, settle_template
from tests.shared_builds import register as register_shared_builds
from tests.slow_test_ceiling import register as register_slow_test_ceiling
from tests.slow_test_ratchet import INHERITED as INHERITED_SLOW_TESTS
from tests.source_ast import _package_trees  # noqa: F401 - registers the `package_trees` fixture
from tests.stall_report import register as register_stall_report
from tests.tmux_reaper import TEST_SOCKET_PREFIX, reap_orphaned_test_servers

# Every git a test runs, in-process or in a subprocess, sees CI's config, not the
# developer's: no global identity, default branch or excludes. `run_git` keeps
# these two variables (it scrubs repo bindings, GIT_CONFIG_KEY_/VALUE_ and
# GIT_CONFIG_PARAMETERS, none of which these are).
os.environ["GIT_CONFIG_GLOBAL"] = str(Path(__file__).with_name("hermetic.gitconfig"))
os.environ["GIT_CONFIG_NOSYSTEM"] = "1"

# A test that reaches a `git commit` while its thread holds the database write
# lock fails, where a server only logs it: that is how a worktree commit's hooks
# held every writer off for 849 s (`write_lock_hold.refuse_slow_work_under_write_lock`).
write_lock_hold.REFUSE_SLOW_WORK = True

_RECEIPTS = importlib.util.spec_from_file_location(
    "pass_receipt", OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "pass_receipt.py"
)
pass_receipt = importlib.util.module_from_spec(_RECEIPTS)
_RECEIPTS.loader.exec_module(pass_receipt)

# The optional-host-tool register: one fixture per tool (tmux, bash, ssh-keygen)
# and the session hook that reports what could not run. Defined next door so
# this file stays the wiring rather than the mechanism.
from tests.unavailable_register import (  # noqa: E402,F401
    needs_bash_fixture,
    needs_ssh_keygen_fixture,
    needs_tmux_fixture,
    pytest_sessionfinish,
    register_expect_mode,
)


def pytest_configure(config):
    """Profile this run when `LORE_EDEN_PROFILE` names an output file; otherwise do nothing.

    `task test:profile` sets it. The plugin records per-test setup/call/teardown
    seconds and prints the slowest; under xdist only the controller writes.
    """
    # Before anything runs: a value expect mode cannot read is refused here
    # rather than at the end of a session that already decided it was off.
    register_expect_mode(config)
    pytest_profile.register(config, suite="server")
    register_slow_test_ceiling(config, INHERITED_SLOW_TESTS)
    # Names a cluster of timeout failures as one stalled runner rather than as N
    # independent slow tests (lg-carry-product-3289); silent on a run with none.
    register_stall_report(config)
    register_package_tree_drift(config)
    register_shared_builds(config)
    # The queue board's file for this run. `pytest_push_progress` takes it out of
    # the environment; a run without that plugin (`capacity run -- pytest -n 3`)
    # left it, and a test running a suite script wrote "1 file, 68/68 (100%)" over
    # a full run that went on for another 28 minutes.
    os.environ.pop(PROGRESS_ENV, None)
    recorder = pass_receipt.recorder_for(
        config, repo=OWN_CHECKOUT_ROOT, package=Path(loregarden.__file__).resolve()
    )
    if recorder is not None:
        config.pluginmanager.register(recorder, "pass_receipt")


# Every module that binds the DB engine at import time via
# `from loregarden.db.session import engine`. The isolated_db fixture redirects
# all of them to the per-test engine; missing one lets that code path hit the
# real (unschema'd) database in a fresh checkout — "no such table" errors.
_ENGINE_BINDINGS = (
    "loregarden.db.session.engine",
    "loregarden.main.engine",
    "loregarden.services.runs.run_service.engine",
    "loregarden.services.runs.run_log_stream.engine",
    "loregarden.services.chat_thinking.engine",
    "loregarden.api.chat_turn_events.engine",
    "loregarden.services.builtin_orchestrator.engine",
    "loregarden.services.stages.stage_fanout_service.engine",
    "loregarden.services.drain.engine",
    "loregarden.services.integration_branch_health.engine",
    "loregarden.services.landing_repairs.engine",
    "loregarden.services.tree_publish_scheduler.engine",
    "loregarden.services.waiting_tree_check.engine",
    "loregarden.services.process_identity.engine",
    "loregarden.services.runs.run_cancellation.engine",
    "loregarden.services.runs.run_lease.engine",
    "loregarden.agents.executors.permission_bridge.engine",
    "loregarden.agents.executors.approval_resolution.engine",
    "loregarden.services.triage_run_service.engine",
    "loregarden.services.branch_triage_run_service.engine",
    "loregarden.services.baxter_chat_run_service.engine",
    "loregarden.services.initiative_planner_service.engine",
    "loregarden.services.autopilot_schedule.engine",
    # Its loop ticks inside any TestClient that lives past the interval; unbound,
    # it reconciled whatever database the checkout defaults to.
    "loregarden.services.reconcile_timer.engine",
    "loregarden.services.btw_run_service.engine",
    "loregarden.services.github_sync_scheduler.engine",
    "loregarden.services.github_push_on_edit.engine",
    # The CI poll loop and the webhook's poll-now open their own sessions.
    "loregarden.services.ci_poll_scheduler.engine",
    "loregarden.api.ci.engine",
    # A gate lease's heartbeat renews from a thread of its own, which cannot
    # share the caller's Session.
    "loregarden.services.gates.gate_capacity.engine",
)


@pytest.fixture(autouse=True, scope="session")
def _no_shutdown_drain_in_tests():
    """Tests do not wait 20s to shut down an app they built.

    The lifespan drains on the way out, and a test suite builds and tears down
    many apps while leaving RUNNING rows behind on purpose — so each teardown
    sat through the full production window waiting for runs that no process was
    ever going to finish. One test took 56 seconds; the suite took 22 minutes.

    Zero is the documented off switch, and it exercises the same code path: the
    drain still begins, still refuses new work, and still hands what is left to
    the interruption path. Only the wait is skipped. A test that wants the wait
    passes its own timeout to `wait_for_quiescence`.
    """
    from loregarden.config import settings

    previous = settings.drain_timeout_seconds
    settings.drain_timeout_seconds = 0
    yield
    settings.drain_timeout_seconds = previous


@pytest.fixture(autouse=True)
def _lane_yielder_is_installed():
    """Every test starts with the real lane yielder installed, as a server does.

    `capacity/lane_yield.py` holds one module-global yielder, installed by
    importing `queue_lane_yield` — once per process, the way `queue_dispatch`
    installs the lane dispatcher. A test that clears it (to exercise the
    no-yielder warning, or to install a recorder) therefore clears it for every
    test that runs after it on the same worker, and those tests silently
    exercise the unfixed path: a run keeps its lane through the wait and the
    assertions about a freed lane fail for a reason that is not theirs. The same
    shape as `_forget_docker_probe` above, and the same remedy.
    """
    from loregarden.services import queue_lane_yield
    from loregarden.services.capacity.lane_yield import set_lane_yielder

    set_lane_yielder(queue_lane_yield.QueueLaneYielder())
    yield
    set_lane_yielder(queue_lane_yield.QueueLaneYielder())


@pytest.fixture(autouse=True)
def _lane_reclaim_does_not_wait():
    """A re-claim of an execution lane asks once, rather than polling for a minute.

    `capacity/lane_yield.py` gives a lane back for the duration of a capacity
    wait and polls for up to `settings.lane_reclaim_wait_seconds` to get one
    again, because in production a lane frees with every stage. A test that
    saturates the pool on purpose — proving a run with no lane is refused rather
    than carried on — would otherwise sit through the whole budget, which is the
    same shape as `drain_timeout_seconds` above.

    Zero is "ask once", not "do not ask": the loop always makes its first
    attempt, so every test here still exercises the real re-claim. A test of the
    POLL sets its own budget and injects its own clock.
    """
    from loregarden.config import settings

    previous = settings.lane_reclaim_wait_seconds
    settings.lane_reclaim_wait_seconds = 0
    yield
    settings.lane_reclaim_wait_seconds = previous


@pytest.fixture(autouse=True, scope="session")
def _private_tmux_server():
    """Every tmux test runs on a socket of this worker's own, never `loregarden`'s.

    The production socket is where this machine's real agents run, and its
    server never exits on empty — so a test sharing it would leave sessions
    beside live agents, and a test that killed its server would kill them. One
    socket per process keeps `pytest -n` workers off each other's server too,
    and lets teardown `kill-server` without reaching anything that is not ours.
    """
    previous = settings.agent_tmux_socket
    settings.agent_tmux_socket = f"{TEST_SOCKET_PREFIX}{os.getpid()}"
    has_tmux = shutil.which("tmux") is not None
    if has_tmux:
        # A run killed before its teardown never reached the `kill-server`
        # below, and `exit-empty off` keeps its server alive forever.
        reap_orphaned_test_servers()
    yield
    if has_tmux:
        # No `check`: a worker that never spawned a tmux agent has no server to kill.
        subprocess.run(tmux_argv("kill-server"), capture_output=True, check=False)
        # Again on the way out: a nested suite this run killed (a land-verification
        # tree's) died before its own teardown, during this session.
        reap_orphaned_test_servers()
    settings.agent_tmux_socket = previous


@pytest.fixture(name="zombie_pid")
def zombie_pid_fixture():
    """The pid of a process that has exited and that nothing has reaped yet.

    What a tmux pane is when its server misses the reap: `kill(pid, 0)` still
    succeeds and `ps` still prints its start time. Made by never waiting on a
    child that exits at once. `os.waitid(WNOWAIT)` would wait without reaping
    but does not exist on macOS, so this asks `ps` until it reads `Z`. The
    child holds the pid until teardown waits on it.

    A session leader, like the agent wrapper: a timeout `killpg`s the watched
    pid's group, and in pytest's own group that would be the test runner.
    """
    child = subprocess.Popen(["/bin/sh", "-c", "exit 0"], start_new_session=True)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        stat = subprocess.run(
            ["ps", "-p", str(child.pid), "-o", "stat="], capture_output=True, text=True, check=False
        ).stdout.strip()
        if stat.startswith("Z"):
            break
        time.sleep(0.02)
    else:
        child.wait()
        raise AssertionError(f"pid {child.pid} never became a zombie")
    yield child.pid
    child.wait()


@pytest.fixture(autouse=True, scope="session")
def _no_github_push_worker_in_tests():
    """No background push-on-edit worker in apps the suite builds.

    Every app lifespan would otherwise start one, and it would drain edits from
    whichever test happened to be running on a thread nobody awaits. The push
    tests drive `process_due_pushes` themselves.
    """
    from loregarden.config import settings

    previous = settings.github_push_poll_seconds
    settings.github_push_poll_seconds = 0
    yield
    settings.github_push_poll_seconds = previous


@pytest.fixture(autouse=True)
def no_write_lock_outlives_its_test():
    """Fail the test that leaves a write transaction open, not the next one on its thread.

    A session a fixture never closes keeps the transaction an autoflushed write
    opened. `REFUSE_SLOW_WORK` then refused the next test on that xdist worker's
    first `git commit`, naming a test in another file (merge queue, 2026-12-10).
    The hold is rolled back here either way, so one leak fails one test.
    """
    yield
    leaked = write_lock_hold.release_abandoned_holds()
    if leaked:
        pytest.fail(
            "this test left a database write transaction open (taken at "
            + "; ".join(began.frames for began in leaked)
            + "): close or roll back its session",
            pytrace=False,
        )


@pytest.fixture(autouse=True)
def no_boot_mark_outlives_its_test(monkeypatch):
    """Each test starts in a process that never booted, as `process_boot` says a test does.

    The app's lifespan marks the process booted, once, for the process's life.
    A test that ran it (`booted_client`, a migration test that starts the app)
    left the mark set for every later test on its xdist worker, and the
    detectors that read it (`final_runs_record_their_completion`,
    `orphaned_orchestrations`) then saw every ended run in the prod-shape
    database as orphaned: one invariant test went from 0 s to 151 s, depending
    only on which file its worker had run first (merge queue, 2026-12-20).

    `driver_presence._driver_host` is reset for the same reason and is the
    sharper version of it: the lifespan marks it beside the boot, so a test
    that runs the lifespan would leave every later test on that worker in a
    process claiming to host builtin drivers, and `builtin_driver_absent`
    would then read an empty registry as proof that a RUNNING run's driver
    is gone. A suite that wants the server's role asks for it explicitly
    (`driver_presence.driver_host()`), as the three driverless suites do.
    """
    monkeypatch.setattr(process_boot, "_booted_at", None)
    monkeypatch.setattr(driver_presence, "_driver_host", False)


@pytest.fixture(autouse=True)
def scrub_ambient_git_env(monkeypatch):
    """Keep this suite's own git calls resolving through `cwd`.

    Most tests build a throwaway repo in `tmp_path` and shell out to git
    directly. An ambient GIT_DIR — which git exports into any hook this suite
    runs under, e.g. pre-push from a worktree — overrides `cwd` and points those
    calls at the loregarden repo instead. Scrubbing it here makes the suite
    hermetic regardless of how it was invoked.

    This does not mask the service-layer scrub: test_git_subprocess.py sets
    GIT_DIR explicitly inside its own tests to prove `run_git` handles it.
    """
    for name in GIT_LOCATION_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


#: `run_log_dir` as `loregarden.config` resolved it at import, before
#: `isolate_run_log_dir` replaces it in every test.
_RESOLVED_RUN_LOG_DIR = settings.run_log_dir


@pytest.fixture
def resolved_run_log_dir():
    """The real `run_log_dir`, for a test of how the setting resolves."""
    return _RESOLVED_RUN_LOG_DIR


@pytest.fixture(autouse=True)
def isolate_run_log_dir(tmp_path, monkeypatch):
    """Keep every detached run's files in this test's own directory.

    Only a few test files isolated it themselves, so the rest wrote fake-agent
    transcripts into the operator's real `data/run-logs`: 35,376 of them by
    2026-12-07 (lg-workflow-integrity-3070). A test that wants its own path
    still patches it over this one; one that checks the real value asks for
    `resolved_run_log_dir`.
    """
    monkeypatch.setattr(settings, "run_log_dir", tmp_path / "run-logs")


@pytest.fixture(autouse=True)
def force_local_cli_adapter(monkeypatch):
    """Keep tests deterministic — do not invoke external CLIs during pytest."""
    monkeypatch.setenv("LOREGARDEN_CLI_ADAPTER", "local")
    monkeypatch.setenv("LOREGARDEN_SYNC_RUNS", "1")
    monkeypatch.setenv("LOREGARDEN_SYNC_ORCHESTRATION", "1")
    # A read operation that writes fails the test instead of logging a warning
    # (`services.operations.STRICT_READS_ENV`).
    monkeypatch.setenv("LOREGARDEN_STRICT_READ_OPERATIONS", "1")
    # The integration-branch sweep hands any conflict it finds to a merge turn,
    # which spawns the agent's own CLI whatever the adapter above says. A test
    # that wants a resolving turn patches `integration_merge_agent._run_agent`.
    monkeypatch.setenv(
        "LOREGARDEN_INTEGRATION_MERGE_STUB_RESPONSE", "Stubbed merge turn: resolved nothing."
    )
    # A chat reply whose card fails to parse gets a correction turn, which runs
    # the surface agent's own CLI. An empty answer corrects nothing; a test that
    # wants a correction sets its own.
    monkeypatch.setenv("LOREGARDEN_CARD_CORRECTION_STUB_RESPONSE", "")


@pytest.fixture(autouse=True)
def no_installed_model_clis(monkeypatch, tmp_path):
    """Model discovery sees no `opencode` or `codex`, whatever this machine has installed.

    `GET /api/workspaces/runtime-options` lists models by running both CLIs. With
    them installed, three tests ran the real `opencode models` — 97s of the suite,
    16s for one assertion on a static list — and saw a different catalog than CI,
    where neither is installed. Each binary's override is pointed at a path that
    does not exist, which the resolvers treat as absent, and `CODEX_HOME` at an
    empty directory so codex's cache fallback reads nothing.

    A test of discovery itself still patches `resolve_*_binary` or
    `subprocess.run`, which takes precedence. All three caches are cleared
    either side so a catalog one test faked cannot reach the next — lmstudio's
    was missing here, and `lmstudio_discovery.reset_model_cache()` existed with
    nothing autouse calling it.

    The probe now runs on a background daemon thread, so the clear is not enough
    on its own: a thread still in flight when the test ends reads a
    `monkeypatch`ed binary that no longer exists, and leaks its subprocess into
    whatever runs next. `join_probes` waits for them before the reset.
    """
    missing = tmp_path / "no-installed-cli"
    for adapter in ("opencode", "codex"):
        monkeypatch.setenv(ADAPTER_BINARIES[adapter][1], str(missing))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    discovery_cache.join_probes()
    opencode_discovery.reset_model_cache()
    codex_discovery.reset_model_cache()
    lmstudio_discovery.reset_model_cache()
    yield
    discovery_cache.join_probes()
    opencode_discovery.reset_model_cache()
    codex_discovery.reset_model_cache()
    lmstudio_discovery.reset_model_cache()


@pytest.fixture(name="gh_stub", scope="session")
def gh_stub_fixture(tmp_path_factory):
    """A `gh` that fails at once, the way `gh` fails in a repo with no GitHub remote."""
    stub = tmp_path_factory.mktemp("gh-stub") / "gh-disabled-under-pytest"
    stub.write_text(
        "#!/bin/sh\necho 'gh: not available under pytest (tests/conftest.py)' >&2\nexit 1\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return stub


@pytest.fixture(autouse=True)
def no_installed_gh(monkeypatch, gh_stub):
    """No test reaches the `gh` installed on this machine, or GitHub through it.

    Branch triage asks `gh` for every branch's PR. The triage repos have no
    GitHub remote, so each call could only fail, but the real binary took ~4.6s
    to say so: 14 calls, 65s of `test_branch_triage.py`, signed in as whatever
    account this machine has. Every `gh` call goes through `run_gh`, which
    honours `LOREGARDEN_GH_BIN`. A test of a `gh` flow still patches `run_gh`
    or `subprocess.run`, which takes precedence.
    """
    monkeypatch.setenv(GH_BINARY_ENV, str(gh_stub))


@pytest.fixture(autouse=True)
def no_configured_gh_user(monkeypatch):
    """No test inherits this machine's `LOREGARDEN_GH_USER`, or a token cached by another.

    A developer who sets it for the backend sets it for pytest too; every `run_gh`
    would then ask the stub for a token, fail, and return exit 4 in place of the
    behaviour the test meant to exercise.
    """
    monkeypatch.delenv(GH_USER_ENV, raising=False)
    monkeypatch.setattr(git_subprocess, "_gh_tokens", {})


@pytest.fixture(autouse=True)
def operator_in_utc(monkeypatch):
    """Every test's operator is in UTC unless it says otherwise.

    A bare wake date arrives at the operator's midnight, and an unset zone is
    the host's (`services.operator_clock`), so without this a test of "the
    date has not come yet" would pass in one developer's zone and fail in
    another's. A test of a zone sets `settings.operator_timezone` itself.
    """
    monkeypatch.setattr(settings, "operator_timezone", "UTC")


class _RefusingHttpx:
    """`httpx` with a Client that cannot reach the network.

    Delegates everything else, so `httpx.HTTPStatusError` and friends still refer
    to the real classes the code catches.
    """

    def __init__(self, real, client):
        self._real = real
        self.Client = client

    def __getattr__(self, name):
        return getattr(self._real, name)


#: How long a background usage refresh gets, with the network refused, to finish.
_USAGE_REFRESH_EXIT_SECONDS = 10


@pytest.fixture(autouse=True)
def no_live_usage_providers(monkeypatch, tmp_path, isolated_db):
    """No test reaches a usage provider, this machine's credentials, transcripts or usage cache.

    `get_usage_snapshot` fetches three providers through its own `httpx.Client`,
    walks `~/.claude/projects`, and reads and writes `data/usage-cache.json`.
    Blocking the TRANSPORT rather than the fetchers is what lets a test that
    exercises a fetcher for real pass its own client (`_FakeHttpClient`) and be
    untouched; a fourth provider is covered without anyone listing it.

    This lived in `test_usage_api.py` alone, so any other test reaching
    `GET /api/usage` (`test_reads_write_nothing` calls every GET route) used the
    real network and the real cache, and `read_usage_snapshot` serving a stored
    reading started a background `usage-refresh` thread that outlived the test.
    The thread is joined before the patches come off, and a refresh that will not
    finish fails the test that started it. Both process-global caches are cleared
    either side, so one test's snapshot or transcript offsets cannot reach the next.
    """
    real = usage_service.httpx

    def refuse(request):
        raise real.ConnectError(
            "tests refuse real network to usage providers; pass your own client to exercise a fetch"
        )

    class _RefusingClient(real.Client):
        def __init__(self, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = real.MockTransport(refuse)
            super().__init__(**kwargs)

    monkeypatch.setattr(usage_service, "httpx", _RefusingHttpx(real, _RefusingClient))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "empty-claude-home"))
    monkeypatch.setattr(
        usage_service, "_usage_cache_path", lambda: tmp_path / "empty-data" / "usage-cache.json"
    )
    # No credential either, so each fetcher stops at "not logged in" before the
    # network, as on CI. Locally the keychain token reached the real Claude API.
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.delenv(claude_session_usage.SESSION_KEY_ENV, raising=False)
    monkeypatch.setattr(usage_service, "_read_claude_keychain_credentials", lambda: None)
    monkeypatch.setattr(usage_service, "_claude_keychain_item_exists", lambda: False)
    monkeypatch.setattr(
        usage_service, "claude_oauth_token_file_path", lambda: tmp_path / "empty-data" / "token"
    )
    monkeypatch.setattr(
        claude_session_usage, "session_key_file_path", lambda: tmp_path / "empty-data" / "key"
    )
    # Every run that records usage writes its rate_limit_event readings here,
    # and the usage fallback reads them back; neither may touch the live file.
    monkeypatch.setattr(
        claude_rate_limit_events,
        "observed_path",
        lambda: tmp_path / "empty-data" / claude_rate_limit_events.OBSERVED_FILENAME,
    )
    monkeypatch.setattr(usage_service, "_read_cursor_access_token", lambda: None)
    transcript_token_index.reset_index()
    usage_snapshot_cache.reset_cache()
    yield
    finished = usage_snapshot_cache.join_refresh(_USAGE_REFRESH_EXIT_SECONDS)
    transcript_token_index.reset_index()
    usage_snapshot_cache.reset_cache()
    assert finished, "a background usage refresh outlived its test"


#: The host pool at a size no test reaches; see `_host_pool_never_binds`.
_HOST_POOL_NEVER_BINDS = {
    "host_capacity_cpus": 1024.0,
    "host_capacity_memory_mb": 1024 * 1024,
    "host_capacity_max_leases": 1024,
}


def _machine_independent_settings(scratch: Path) -> dict[str, object]:
    """The settings that keep the suite from measuring the machine running it.

    `no_installed_docker` and `_host_pool_never_binds` apply them to each test;
    `seeded_template` applies them while it boots, because its recovery pass runs
    the startup sweep, which measures any pool whose ceiling is unknown and writes
    the answer into the template every `client` test starts from. Without them a
    CI runner's 2-cpu host ceiling became every test's host ceiling.
    """
    return {"docker_binary": str(scratch / "no-installed-docker"), **_HOST_POOL_NEVER_BINDS}


@pytest.fixture(autouse=True)
def no_installed_docker(monkeypatch, tmp_path):
    """No test reaches this machine's docker daemon.

    Doctor runs probe docker as a side effect, and the real daemon cost 45s
    across 29 calls, answering with whatever this host's daemon had running.
    Every docker call goes through `run_docker` with `settings.docker_binary`; a
    path that does not exist raises `FileNotFoundError`, which the probe layer
    reports as docker not installed. Docker tests patch above `run_docker` and
    are unaffected.
    """
    for name, value in _machine_independent_settings(tmp_path).items():
        monkeypatch.setattr(settings, name, value)


@pytest.fixture(autouse=True)
def _no_nightly_canary(monkeypatch):
    """The nightly canary (`nightly_canary.start_due_canaries`) is off; its own
    tests turn it back on.

    It runs inside every reconciliation pass and starts only inside its nightly
    window, so a test that calls `reconcile_once` would create canary tickets
    in its workspaces, or not, depending on the hour the suite ran.
    """
    monkeypatch.setattr(settings, "nightly_canary_enabled", False)


@pytest.fixture(autouse=True)
def _no_orphaned_temp_process_sweep(monkeypatch):
    """The orphaned temp process sweep is off; its own tests turn it back on.

    It signals real processes on the host, so a test that calls
    `reconcile_once` would stop whatever leaked on the machine running it.
    """
    monkeypatch.setattr(settings, "orphaned_temp_process_sweep_enabled", False)


@pytest.fixture(autouse=True)
def _no_workspace_preflight(request, monkeypatch):
    """The workspace readiness hold (`readiness_gate._hold_for_workspace`) is off
    unless a test asks for it with `@pytest.mark.workspace_preflight`.

    Orchestrator tests mock the agent dispatch and point their workspaces at
    paths chosen NOT to be a repository (`/nonexistent/...`, a bare
    `tmp_path`), so nothing they drive touches git. The hold would rightly
    refuse every one of them before its first stage, and the test would assert
    against a block it is not about. The hold's own tests opt in.
    """
    if request.node.get_closest_marker("workspace_preflight") is None:
        monkeypatch.setattr(readiness_gate, "ticket_gaps", lambda *_args, **_kwargs: [])


@pytest.fixture(autouse=True)
def _forget_docker_probe():
    """The `docker info` cache is one module-global value with no key. A probe
    another test cached — `NCPU: 0` from the doctor tests — leaked into the
    reaper test on the same xdist worker, and that test's fixed clock made it
    look fresh forever (`now - at` negative), so a 4-cpu waiter never fit and
    was never promoted. Every test starts with no cached probe."""
    docker_capacity.clear_probe_cache()
    yield
    docker_capacity.clear_probe_cache()


@pytest.fixture(autouse=True)
def _host_pool_never_binds(monkeypatch):
    """Every docker claim is charged to the host pool too, and the host ceiling is
    measured from the machine running the suite — 10 cpus here, 2 on a CI runner,
    where the derived ceiling is near zero. A docker test must not pass or fail on
    that, so the host is overridden to a size no test reaches; a test about the
    host pool sets its own ceiling on the row."""
    for name, value in _HOST_POOL_NEVER_BINDS.items():
        monkeypatch.setattr(settings, name, value)


@pytest.fixture(autouse=True)
def _land_verify_host_is_calm(monkeypatch):
    """A failing verify command is UNAVAILABLE when the host is at its limit, and
    the suite itself loads the host: a test expecting FAILED would pass or fail on
    the machine's load. A test about that classification patches its own reading."""
    from loregarden.services import land_verification
    from loregarden.services.capacity.host_pressure import HostReading

    calm = HostReading(memory_available_pct=60.0, load_per_cpu=0.5, cpu_busy_fraction=0.3)
    monkeypatch.setattr(land_verification, "sample_host", lambda: calm)


#: Whether `isolated_db` handed this test the seeded template, for `client` to read.
_SEEDED_FROM_TEMPLATE = pytest.StashKey[bool]()


@pytest.fixture(name="schema_template", scope="session")
def schema_template_fixture(tmp_path_factory):
    """An empty, fully tabled database, built once per process; see `tests/db_templates.py`."""
    return build_schema_template(tmp_path_factory.mktemp("schema-template") / "schema.db")


@pytest.fixture(name="isolated_db", autouse=True)
def isolated_db_fixture(tmp_path_factory, monkeypatch, request, schema_template):
    """Give every test an isolated, schema'd SQLite engine and point all
    module-global engine bindings at it.

    This makes DB-backed code work whether it is reached through the API or
    called directly (a service that spawns a run recorder on the global engine
    now shares the test engine). It does NOT seed — request the ``client``
    fixture, or call ``seed_database(session)``, when a test needs the built-in
    workspace/ticket/agent data.

    A test that requests ``client`` starts from the seeded template instead,
    copied here rather than in ``client``: the test's own fixtures write into
    this database before ``client`` is set up, and a later restore would erase
    them. See `tests/db_templates.py`.
    """
    # Outside ``tmp_path`` entirely, in a directory of its own.
    # Of its own, because ``settings.database_url`` is set to it below, and every *path*
    # answer derived from that treats the file's parent as the control plane's data
    # directory — which disk_usage refuses to touch. A test that built a fake repository
    # under a shared parent would have its whole tree protected.
    # Outside ``tmp_path``, because tests that enumerate ``tmp_path`` answer for what is
    # in it: ``test_path_browser`` listed the directory it browses and saw this fixture's
    # ``db/`` among the siblings it asserts on.
    database = tmp_path_factory.mktemp("pytest-db") / "pytest.db"
    fixtures = set(request.fixturenames)
    seeded = bool({"client", "booted_client"} & fixtures)
    if PROD_SHAPE_SESSION in fixtures:
        source = request.getfixturevalue("prod_shape_template").database
    elif seeded:
        source = request.getfixturevalue("seeded_template").database
    else:
        source = schema_template
    copy_database(source, database)
    request.node.stash[_SEEDED_FROM_TEMPLATE] = seeded
    engine = create_engine(
        f"sqlite:///{database}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    # A real pool, not StaticPool: StaticPool hands every thread the *same* DBAPI
    # connection, so concurrent sessions share one transaction. One session's
    # commit ends another's mid-flight transaction — the second then dies with
    # "cannot commit - no transaction is active", or reads a row a peer already
    # rolled back (ObjectDeletedError). WAL lets those per-thread connections
    # write concurrently instead of serialising on the whole file.
    without_fsync(engine)
    open_wal(engine, database)
    _bind_engine(monkeypatch, engine)
    # And say so in the setting every *path* answer is derived from. The engine
    # bindings above are what queries run on, but `settings.database_url` is what
    # `resolved_database_path()` reads, and a test that leaves it naming
    # `data/loregarden.db` tells the primary-checkout write guard that this test's
    # target IS the live control-plane database. In a worktree that is harmless
    # (the guard's other half is false); in CI, where the checkout is the primary,
    # it refuses the write — the same test green on every machine and red on the
    # only one that gates a landing.
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{database}")
    # Chat attachments are files beside the database; keep them beside this one.
    monkeypatch.setattr(settings, "chat_attachments_dir", database.parent / "chat-attachments")
    monkeypatch.setattr(settings, "review_captures_dir", database.parent / "review-captures")
    yield engine
    # Removed here, not left to pytest: `tmp_path_factory` prunes only *between*
    # runs (its last three numbered roots), never inside one. Every test in this
    # suite is handed a ~3 MB copy of the schema template, so a full 5877-test run
    # accumulated about 17 GB on a 14 GB scratch volume and died of ENOSPC inside
    # whichever test happened to be writing (lg-carry-product-3354, four times).
    # The run temp reaper cannot reach this: the space is held by the *live* run.
    #
    # The *contents* go, and the numbered directory itself stays. `mktemp`
    # numbers a new root by scanning for the highest existing `pytest-db<N>`, so
    # removing the directory makes the next test reuse the same number, the same
    # database path, and therefore the same `sqlite:///…` URL. Anything keyed by
    # that URL then reads the previous test's answer out of a live cache:
    # `cached_duration_stats` keeps a per-URL entry for 300s, and four
    # `test_queue_estimates` tests read one test's medians (540s) in another, or
    # read `None` where their own history was. An empty directory costs an inode
    # and keeps the numbering monotonic.
    engine.dispose()
    failures: list[str] = []
    for child in database.parent.iterdir():
        if child.is_dir() and not child.is_symlink():
            # `onerror`, not `onexc`: this suite runs on 3.11, where `onexc` does not exist.
            shutil.rmtree(
                child,
                onerror=lambda _func, path, exc_info: failures.append(f"{path}: {exc_info[1]}"),
            )
        else:
            try:
                child.unlink()
            except OSError as exc:
                failures.append(f"{child}: {exc}")
    if failures:
        # Loud, not ignored: a teardown that silently keeps the tree is how the
        # volume filled in the first place, and a suite that leaks 3 MB a test
        # dies thousands of tests later inside something unrelated.
        warnings.warn(
            f"isolated_db could not remove {database.parent}: {'; '.join(failures)}",
            stacklevel=1,
        )


def _bind_engine(monkeypatch, engine) -> None:
    for target in _ENGINE_BINDINGS:
        monkeypatch.setattr(target, engine)


@pytest.fixture(name="seeded_template", scope="session")
def seeded_template_fixture(tmp_path_factory, schema_template) -> SeededTemplate:
    """The database `client` starts from, built once per process: the state a first boot leaves.

    In the order the fixture and the app's lifespan always applied them — seed,
    repoint the workspace, then ``init_db`` — because two migrations read
    ``Workspace.repo_path``. Then the boot's recovery pass, once: `client` boots
    ``PREPARED_TEST_DATABASE`` and skips it, and the seed alone is not what a
    server serves (it writes the bootstrap milestone and features DONE over
    leaf tasks still IN_PROGRESS, which the parent reconcile reopens). Built on
    its own engine, with every module-global engine binding pointed at it for
    the duration, so nothing reaches a test's database or the real one.
    """
    root = tmp_path_factory.mktemp("seeded-template")
    template = SeededTemplate(database=root / "seeded.db", repo=root / "seeded-repo")
    _init_seeded_workspace_repo(template.repo)
    copy_database(schema_template, template.database)
    engine = create_engine(f"sqlite:///{template.database}")
    try:
        with ExitStack() as stack:
            for target in _ENGINE_BINDINGS:
                stack.enter_context(patch(target, engine))
            for name, value in _machine_independent_settings(root).items():
                stack.enter_context(patch.object(settings, name, value))
            with Session(engine) as session:
                seed_database(session)
                _repoint_seeded_workspace(session, template.repo)
            init_db()
            with Session(engine) as session:
                main_module._recover_previous_boot(session)
                session.commit()
    finally:
        engine.dispose()
    return template


#: The fixture that starts a test from `prod_shape_template`; `isolated_db` copies it.
PROD_SHAPE_SESSION = "prod_shape_session"


@pytest.fixture(name="prod_shape_template", scope="session")
def prod_shape_template_fixture(tmp_path_factory, seeded_template) -> ProdShapeTemplate:
    """`build_prod_shape` once per process, over a copy of the seeded template.

    It took ~2.9s per test, and `test_invariants` alone builds it for each of 59
    invariants. Deterministic (fixed ids, seeded RNG, a fixed epoch), so a copy
    is the same database a per-test build would have been. Session scope, so it
    may be minutes old when read: a test that measures the scenario's timestamps
    against its own clock wants a module template from
    `tests/prod_shape_templates.py` instead.

    Once per process is once per xdist worker that runs a test asking for it,
    so the files that do are one scheduling unit (`tests/shared_builds.py`):
    one worker, one build, per shard.
    """
    root = tmp_path_factory.mktemp("prod-shape-template")
    return build_prod_shape_template(root, seeded_template.database)


@pytest.fixture(name=PROD_SHAPE_SESSION)
def prod_shape_session_fixture(
    isolated_db, prod_shape_template: ProdShapeTemplate, isolate_seeded_repo
):
    """A session on the seeded database with production's proportions on top.

    `isolated_db` already copied the scenario's database; this points the
    seeded workspace at this test's own repository (what `client` would do,
    without booting the app) and copies the memory graphs to where this test's
    memory store reads them.
    """
    with Session(isolated_db) as session:
        isolate_seeded_repo(session)
    memory = AgentMemoryService.from_settings()
    for slug, source in prod_shape_template.graphs.items():
        destination = memory.graph_path(slug)
        assert destination is not None, "the test's memory store names no graph base"
        destination.parent.mkdir(parents=True, exist_ok=True)
        copy_database(source, destination)
    with Session(isolated_db) as session:
        yield session


def _isolate_seeded_workspace_repo(
    session: Session, tmp_path, seeded_template: SeededTemplate
) -> None:
    """Repoint the seeded "loregarden" workspace at a throwaway git repo.

    Orchestration/CLI-executor code paths run real `git checkout -B` against
    a workspace's resolved repo root. Left pointed at repo_path="." (which
    resolves against the real settings.repo_root), tests that orchestrate the
    seeded workspace's tickets would check out branches in the actual project
    working directory. Profile/doc loading falls back to settings.repo_root
    directly and is unaffected by this repo_path change.

    The repo is a copy of one built once per process — the five git calls cost
    more than most tests that use them.
    """
    repo = seeded_template.copy_repo(tmp_path / "loregarden-seeded-repo")
    _repoint_seeded_workspace(session, repo)


def _repoint_seeded_workspace(session: Session, repo) -> None:
    ws = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
    if ws:
        ws.repo_path = str(repo)
        session.add(ws)
        session.commit()


def _init_seeded_workspace_repo(repo) -> None:
    """Build the workspace repo `client` tests copy.

    Called from a session fixture, which runs before `scrub_ambient_git_env`
    applies to anything — so it scrubs the same variables itself, or a
    `GIT_DIR` inherited from a hook would aim every call at the outer checkout.
    """
    env = {k: v for k, v in os.environ.items() if k not in GIT_LOCATION_ENV_VARS}

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True)

    repo.mkdir()
    git("init", "-b", "main")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    (repo / "README.md").write_text("# test\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "init")
    settle_template(repo, env)


@pytest.fixture(name="seeded_orchestration_profiles", scope="session")
def seeded_orchestration_profiles_fixture(tmp_path_factory):
    """The real orchestration profiles, with `loregarden.yaml`'s gates made trivial.

    The seeded workspace's slug is `loregarden`, so it resolves loregarden's own
    profile, whose gates `cd server` and `cd client` — directories its one-commit
    repo does not have. Every stage transition of every test that orchestrates it
    failed its first gate, ran all three fixers, failed again and took the
    recovery path: about 130 failed gate runs per suite, in tests that assert
    nothing about gates and so were exercising the wrong path. Tests about gates
    build their own profile, or point `settings.repo_root` elsewhere.

    Everything but the gate commands is the real profile.
    """
    root = tmp_path_factory.mktemp("seeded-orchestration")
    real = orchestration_profile.orchestration_dir()
    for path in real.glob("*.yaml"):
        shutil.copy2(path, root / path.name)
    profile = yaml.safe_load((real / "loregarden.yaml").read_text(encoding="utf-8"))
    profile["gates"]["commands"] = ["true"]
    profile["gates"]["autofix_commands"] = []
    (root / "loregarden.yaml").write_text(yaml.safe_dump(profile, sort_keys=False))
    return root


def _use_seeded_orchestration_profiles(monkeypatch, tmp_path, profiles) -> None:
    """Resolve profiles from a per-test copy of ``profiles`` while `repo_root` is the real one.

    A test that points `settings.repo_root` at its own tree, or patches
    `orchestration_dir` itself, still gets exactly what it asked for. The copy is
    per test so a profile write cannot leak into the next test.
    """
    copy = tmp_path / "orchestration-profiles"
    shutil.copytree(profiles, copy)
    real_root = settings.repo_root
    real_dir = orchestration_profile.orchestration_dir

    def orchestration_dir():
        return copy if settings.repo_root == real_root else real_dir()

    monkeypatch.setattr(orchestration_profile, "orchestration_dir", orchestration_dir)


@pytest.fixture(name="client")
def client_fixture(
    isolated_db, tmp_path, seeded_template, seeded_orchestration_profiles, monkeypatch, request
):
    """The app on this test's seeded database, booted without recovery or build discovery.

    `BootMode.PREPARED_TEST_DATABASE`: the database is already migrated and
    seeded, and no previous process left anything to recover, so the lifespan
    skips `init_db`, `seed_database`, `_recover_previous_boot` and
    `remember_running_build`. A test whose subject is boot asks for
    ``booted_client`` instead.
    """
    yield from _enter_client(
        BootMode.PREPARED_TEST_DATABASE,
        isolated_db,
        tmp_path,
        seeded_template,
        seeded_orchestration_profiles,
        monkeypatch,
        seeded=request.node.stash.get(_SEEDED_FROM_TEMPLATE, False),
    )


@pytest.fixture(name="booted_client")
def booted_client_fixture(
    isolated_db, tmp_path, seeded_template, seeded_orchestration_profiles, monkeypatch, request
):
    """``client``, but through the full production boot: migrate, seed, recover, build discovery.

    For tests whose subject is what boot does — reaping, reattaching, resuming,
    startup sweeps, follow-main's running build. Everything else uses ``client``.
    """
    yield from _enter_client(
        BootMode.FULL,
        isolated_db,
        tmp_path,
        seeded_template,
        seeded_orchestration_profiles,
        monkeypatch,
        seeded=request.node.stash.get(_SEEDED_FROM_TEMPLATE, False),
    )


def _enter_client(
    boot_mode,
    isolated_db,
    tmp_path,
    seeded_template,
    seeded_orchestration_profiles,
    monkeypatch,
    *,
    seeded: bool,
):
    _use_seeded_orchestration_profiles(monkeypatch, tmp_path, seeded_orchestration_profiles)

    def override_session():
        with Session(isolated_db) as session:
            yield session

    app.dependency_overrides[get_session] = override_session
    with Session(isolated_db) as session:
        # Requested dynamically, after `isolated_db` chose the bare schema:
        # seed here, as this fixture always did, rather than hand over an
        # empty database that looks like a seeded one.
        if not seeded:
            seed_database(session)
        _isolate_seeded_workspace_repo(session, tmp_path, seeded_template)
    app.state.boot_mode = boot_mode
    try:
        with TestClient(app) as client:
            yield client
    finally:
        # The app is module-global: a test that builds its own TestClient after
        # this one must get the production default back.
        app.state.boot_mode = BootMode.FULL
        app.dependency_overrides.clear()


@pytest.fixture(name="enter_client")
def enter_client_fixture(seeded_template, seeded_orchestration_profiles):
    """What ``client`` and ``isolated_db`` do for one test, as a callable a test can repeat.

    ``enter_client(root, monkeypatch)`` copies the seeded template under
    ``root``, binds every module-global engine to it, and returns the
    generator ``client`` yields from: ``next()`` sets it up, ``close()`` tears
    it down. For a test that measures setting ``client`` up many times.
    """

    def enter(root, monkeypatch):
        copy_database(seeded_template.database, root / "pytest.db")
        engine = create_engine(
            f"sqlite:///{root / 'pytest.db'}",
            connect_args={"check_same_thread": False, "timeout": 30},
        )
        monkeypatch.setattr(settings, "chat_attachments_dir", root / "chat-attachments")
        _bind_engine(monkeypatch, engine)
        return _enter_client(
            BootMode.PREPARED_TEST_DATABASE,
            engine,
            root,
            seeded_template,
            seeded_orchestration_profiles,
            monkeypatch,
            seeded=True,
        )

    return enter


@pytest.fixture(name="isolate_seeded_repo")
def isolate_seeded_repo_fixture(tmp_path, seeded_template):
    """Hand a test the repoint that the `client` fixture applies for free.

    A test that seeds the database itself — `isolated_db` plus
    `seed_database(session)`, without going through `client` — leaves the seeded
    workspace on `repo_path=""`, which resolves to the real `settings.repo_root`.
    Any code path that then reaches git operates on the actual project checkout:
    `lg-workflow-integrity-668`'s filesystem probe caught exactly one test doing
    this, writing a preflight probe file into the live `.git` directory.

    Returns a callable rather than doing the work itself, because the isolation
    has to land *after* the test's own `seed_database` call, and a fixture body
    runs before the test.
    """

    def apply(session: Session) -> None:
        _isolate_seeded_workspace_repo(session, tmp_path, seeded_template)

    return apply


@pytest.fixture(name="db_session")
def db_session_fixture(client, isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(autouse=True, scope="session")
def _repo_templates(tmp_path_factory):
    """Give `tests/repo_templates.py` a per-process place to keep its templates."""
    set_template_root(tmp_path_factory.mktemp("repo-templates"))


@pytest.fixture(name="git_repo")
def git_repo_fixture(tmp_path):
    """A throwaway git repo with one commit, for tests that assert on staging."""
    return from_template(tmp_path / "repo", "git_repo", _build_git_repo)


def _build_git_repo(root) -> None:
    root.mkdir()

    def git(*args):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "Test")
    (root / "seed.txt").write_text("seed\n")
    git("add", "-A")
    git("commit", "-q", "-m", "seed")


@pytest.fixture(name="per_test_dir", scope="session")
def per_test_dir_fixture(tmp_path_factory) -> Callable[[str], Path]:
    """A fresh directory for one test, outside its `tmp_path`, without `mktemp`'s cost.

    `tmp_path_factory.mktemp` numbers a directory by listing every entry already
    in the base temp directory, and nothing removes these until the session
    ends. The two autouse fixtures below made two a test, so a worker's last
    tests each listed thousands of entries three times over (their own
    `tmp_path` too): 5 ms a listing at 6,000 entries on this machine, growing
    with every test. Here the numbering is a counter, and the listing is gone.
    """
    root = tmp_path_factory.mktemp("per-test")
    numbers = itertools.count()

    def make(name: str) -> Path:
        path = root / f"{name}{next(numbers)}"
        path.mkdir()
        return path

    return make


@pytest.fixture(autouse=True)
def isolated_instance_registry(per_test_dir, monkeypatch):
    """Keep the suite out of the developer's real `~/.lore-eden/instances`.

    Every app lifespan may advertise itself there (`register_main`), and the
    instances endpoints read and launch from it. A shell that exported
    LOREGARDEN_DEV_PORT would otherwise have the suite registering test apps as
    the developer's main server, which every branch client then proxies to.
    """
    monkeypatch.setenv("LORE_EDEN_INSTANCES_DIR", str(per_test_dir("instances")))
    monkeypatch.setattr(settings, "dev_port", None)
    local_instances.get_registry.cache_clear()
    local_instances.get_instance_manager.cache_clear()
    local_instances.get_template_source.cache_clear()
    yield
    local_instances.get_registry.cache_clear()
    local_instances.get_instance_manager.cache_clear()
    local_instances.get_template_source.cache_clear()


@pytest.fixture(autouse=True)
def isolated_memory_store(per_test_dir, monkeypatch):
    """Keep the suite out of the real Obsidian vault.

    isolated_db redirects the ticket database but not the memory store, so the
    memory tools and inherited-wisdom read and write the developer's actual
    iCloud vault while tests run. That makes those tests depend on iCloud being
    materialised and on per-binary macOS privacy grants rather than on the code
    — they fail with "unable to open database file" when it is not.

    Allocated outside the test's own tmp_path: tests that list tmp_path would
    otherwise see this directory, and one that asserts on its contents did.
    """
    root = per_test_dir("memory_store")
    vault = root / "vault"
    vault.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings, "obsidian_vault_dir", str(vault), raising=False)
    monkeypatch.setattr(
        settings, "memory_sqlite_url", f"sqlite:///{root / 'memory.db'}", raising=False
    )
    monkeypatch.setattr(settings, "icloud_root", "", raising=False)


@pytest.fixture(autouse=True, scope="session")
def _real_vault_is_off_limits():
    """Every memory store built during the suite, checked at construction.

    `isolated_memory_store` redirects the settings a store resolves its path
    from; this refuses the path itself, wherever it came from. See
    `tests/memory_guard.py` for why the rule is "not the real vault" rather than
    "must be under tmp".

    Session-scoped and patching `__init__` rather than wrapping each call site:
    the leak came from a path nobody was looking at, so the check has to sit
    where every path arrives.
    """
    roots = forbidden_memory_roots()
    if not roots:
        # No vault on this machine — CI, a fresh checkout — so nothing to guard.
        yield
        return

    real_obsidian = ObsidianMemoryStore.__init__
    real_graph = MemoryGraphStore.__init__

    def guarded_obsidian(self, vault_dir):
        reject_if_forbidden("An Obsidian memory store", vault_dir, roots)
        real_obsidian(self, vault_dir)

    def guarded_graph(self, db_path):
        reject_if_forbidden("A memory graph store", db_path, roots)
        real_graph(self, db_path)

    with (
        patch.object(ObsidianMemoryStore, "__init__", guarded_obsidian),
        patch.object(MemoryGraphStore, "__init__", guarded_graph),
    ):
        yield


class _RefusingHttpx:
    """The `httpx` module as `reference_cache` sees it during tests.

    Everything falls through to the real module except `Client`, which is bound
    to a transport that refuses. Proxying rather than listing the attributes is
    deliberate: the service reaches for `httpx.Response`, `httpx.HTTPError`,
    `httpx.TimeoutException` and `httpx.BaseTransport`, and a hand-written
    namespace would have to be kept in step with every one of them — the next
    attribute it reached for would fail as an `AttributeError` inside a module
    whose whole promise is that it never raises.
    """

    def __init__(self, real, client):
        self._real = real
        self.Client = client

    def __getattr__(self, name):
        return getattr(self._real, name)


@pytest.fixture(autouse=True)
def reference_network_refused(monkeypatch):
    """No test reaches the real network through the reference cache.

    Both `fetch_reference` and `search_reference` fetch on a caller's behalf, so
    a test that forgets its transport would quietly make a real request — slow,
    flaky, and dependent on someone else's uptime. Worse, it would *pass*: the
    cache converts a transport failure into a payload, so the only visible
    symptom is a test that occasionally takes ten seconds.

    The refusal happens at **send** time, not construction. `httpx.Client(...)`
    is built outside the cache's `except httpx.TimeoutException/HTTPError`
    handlers, so a constructor that raised would escape them and land on the
    module's outermost boundary as an `INTERNAL_ERROR` — a real refusal
    reported as a bug in the cache. Refusing inside the request puts it where
    the narrow handlers already are, and it comes back as the transport error
    it actually is.

    A test that passes its own `transport=` is untouched, which is how the
    focused suites still exercise real behaviour. `TestClient`'s httpx is
    untouched too: only the name `reference_cache` resolves is replaced.
    """

    # DNS first. `_url_block_reason` resolves the host as an SSRF guard
    # BEFORE any request is built, so patching only httpx left every test in
    # test_search_reference_tool.py making a real lookup for devdocs.io — slow,
    # and dependent on someone else's uptime, which is the exact failure this
    # fixture's docstring says it prevents. It surfaced as 20 failures under a
    # pre-push run whose DNS was unavailable, all reading "devdocs.io did not
    # resolve" rather than the refusal below.
    #
    # A deterministic global address rather than a failure: the guard's own
    # logic (scheme, IP literal, is_global, non-global rejection) still runs, so
    # this hides the network without hiding the check. A test that wants a
    # resolution failure patches getaddrinfo itself, as test_fetch_reference_tool
    # already does.
    def _fake_getaddrinfo(host, port, *args, **kwargs):
        return [(2, 1, 6, "", ("93.184.216.34", port))]

    #
    # On the cache's own seam, not on `socket`: `reference_cache.socket` is the
    # stdlib module, so patching `getaddrinfo` there faked DNS for every test in
    # the suite — even `127.0.0.1` resolved to the address above.
    monkeypatch.setattr(reference_cache, "_getaddrinfo", _fake_getaddrinfo)

    real = reference_cache.httpx

    def refuse(request):
        raise real.ConnectError(
            "the test suite refuses real network through reference_cache; "
            "pass transport= to exercise a fetch"
        )

    class _RefusingClient(real.Client):
        def __init__(self, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = real.MockTransport(refuse)
            super().__init__(**kwargs)

    monkeypatch.setattr(reference_cache, "httpx", _RefusingHttpx(real, _RefusingClient))
