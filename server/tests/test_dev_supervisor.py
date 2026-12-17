"""The dev server reloads only into a build that imports, and says what happened.

A `uvicorn --reload` reload into a build that did not import (#932's lore-eden
bump, before the venv synced) killed the serving worker and left a dead port,
with the traceback on a terminal nobody could read. These run the real
supervisor, with a real uvicorn worker, over a small app the test rewrites.
"""

from __future__ import annotations

import errno
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from loregarden import dev_supervisor
from loregarden.dev_supervisor import (
    LOG_FILE,
    LOG_ROTATE_BYTES,
    ReloadState,
    Status,
    Supervisor,
    build_parser,
    read_status,
)
from tests.repo_paths import REPO_ROOT

REPO = REPO_ROOT
RELOAD_SCRIPT = REPO / "scripts" / "reload-backend.sh"
TIMEOUT = 60.0

_APP = """
import asyncio
import os
print("fakeapp {version} imported", flush=True)
{breakage}

async def app(scope, receive, send):
    if scope["type"] == "lifespan":
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                while {gate!r} and not os.path.exists({gate!r}):
                    await asyncio.sleep(0.02)
                await send({{"type": "lifespan.startup.complete"}})
            elif message["type"] == "lifespan.shutdown":
                await send({{"type": "lifespan.shutdown.complete"}})
                return
    if scope["type"] != "http":
        return
    body = b"{version}"
    await send({{"type": "http.response.start", "status": 200, "headers": []}})
    await send({{"type": "http.response.body", "body": body}})
"""


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@dataclass
class Server:
    root: Path
    port: int
    sentinel: Path
    state_dir: Path
    process: subprocess.Popen

    def write_app(self, version: str, *, broken: bool = False, gate: Path | None = None) -> None:
        """`gate`: a file whose absence holds the app's startup, so a test decides
        when it finishes instead of guessing how long it takes."""
        breakage = 'raise RuntimeError("fakeapp cannot import")' if broken else ""
        (self.root / "fakeapp.py").write_text(
            _APP.format(version=version, breakage=breakage, gate=str(gate or "")),
            encoding="utf-8",
        )

    def get(self) -> str:
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/version", timeout=5) as response:
            return response.read().decode()

    def touch(self) -> int:
        # A distinct mtime even on a coarse filesystem clock.
        stamp = time.time_ns() + 1_000_000
        os.utime(self.sentinel, ns=(stamp, stamp))
        return self.sentinel.stat().st_mtime_ns

    def settled(self, *, after: int, state: ReloadState | None = None) -> Status:
        deadline = time.monotonic() + TIMEOUT
        while time.monotonic() < deadline:
            status = read_status(self.state_dir)
            if (
                status is not None
                and status.trigger >= after
                and status.state is not ReloadState.STARTING
                and (state is None or status.state is state)
            ):
                return status
            assert self.process.poll() is None, "the supervisor exited"
            time.sleep(0.2)
        raise AssertionError(
            f"no {state or 'settled'} status for trigger {after}: {read_status(self.state_dir)}"
        )

    def environ(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in {"GIT_DIR", "GIT_WORK_TREE"}}
        env["PYTHONPATH"] = str(self.root)
        # write_app swaps v1 for v2 (same size) within one second. A .pyc is
        # validated by source size and whole-second mtime, so with bytecode on
        # the next import loads v1 again. Pin it off rather than inherit it.
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return env


def _serve(tmp_path: Path, *, ready_timeout: float) -> Iterator[Server]:
    sentinel = tmp_path / ".self-improve-restart"
    sentinel.touch()
    made = Server(tmp_path, _free_port(), sentinel, tmp_path / "state", process=None)  # type: ignore[arg-type]
    made.write_app("v1")
    made.process = subprocess.Popen(
        [
            sys.executable, "-m", "loregarden.dev_supervisor",
            "--app", "fakeapp:app",
            "--port", str(made.port),
            "--sentinel", str(sentinel),
            "--state-dir", str(made.state_dir),
            "--ready-timeout", str(ready_timeout),
            "--graceful-seconds", "1",
        ],
        cwd=tmp_path,
        env=made.environ(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )  # fmt: skip
    try:
        made.settled(after=0, state=ReloadState.OK)
        yield made
    finally:
        made.process.send_signal(signal.SIGTERM)
        try:
            made.process.wait(timeout=20)
        except subprocess.TimeoutExpired:
            made.process.kill()
            made.process.wait()


@pytest.fixture
def server(tmp_path: Path) -> Iterator[Server]:
    yield from _serve(tmp_path, ready_timeout=30)


@pytest.fixture
def impatient_server(tmp_path: Path) -> Iterator[Server]:
    """A ready deadline every startup misses: zero. Its first build is then
    recorded serving by the late-worker path, which the fixture waits for."""
    yield from _serve(tmp_path, ready_timeout=0)


def test_a_build_that_does_not_import_is_refused_and_the_old_one_keeps_serving(server: Server):
    assert server.get() == "v1"
    server.write_app("v2", broken=True)

    status = server.settled(after=server.touch())

    assert status.state is ReloadState.REFUSED
    assert any("fakeapp cannot import" in line for line in status.log_tail)
    assert server.get() == "v1"


def test_a_build_that_imports_is_reloaded(server: Server):
    server.write_app("v2")

    status = server.settled(after=server.touch())

    assert status.state is ReloadState.OK
    assert server.get() == "v2"


def test_a_worker_that_dies_is_recorded_and_restarted(server: Server):
    status = read_status(server.state_dir)
    assert status is not None and status.worker_pid is not None
    trigger = status.trigger

    os.kill(status.worker_pid, signal.SIGKILL)

    deadline = time.monotonic() + TIMEOUT
    while time.monotonic() < deadline:
        now = read_status(server.state_dir)
        assert now is not None
        if now.state is ReloadState.OK and now.worker_pid not in {None, status.worker_pid}:
            break
        time.sleep(0.1)
    assert now.trigger == trigger
    assert now.state is ReloadState.OK, now
    assert server.get() == "v1"


def test_worker_output_reaches_the_log_file(server: Server):
    log = (server.state_dir / LOG_FILE).read_text(encoding="utf-8")

    assert "fakeapp v1 imported" in log


def _reload(server: Server) -> subprocess.CompletedProcess:
    env = server.environ()
    env.update(
        LOREGARDEN_RELOAD_SENTINEL=str(server.sentinel),
        LOREGARDEN_DEV_STATE_DIR=str(server.state_dir),
        LOREGARDEN_RELOAD_TIMEOUT="60",
    )
    return subprocess.run(
        ["bash", str(RELOAD_SCRIPT)], env=env, capture_output=True, text=True, check=False
    )


def test_reload_script_exits_non_zero_with_the_traceback_when_refused(server: Server):
    server.write_app("v2", broken=True)

    result = _reload(server)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "fakeapp cannot import" in result.stderr
    assert server.get() == "v1"


def test_reload_script_exits_zero_once_the_new_build_serves(server: Server):
    server.write_app("v2")

    result = _reload(server)

    assert result.returncode == 0, result.stdout + result.stderr
    assert server.get() == "v2"


def test_a_worker_that_starts_after_the_deadline_is_recorded_serving_once_it_answers(
    impatient_server: Server,
):
    """Startup under load took 182s against a 180s deadline; the worker then served
    for hours under a status saying nothing might be serving."""
    gate = impatient_server.root / "v2-may-start"
    impatient_server.write_app("v2", gate=gate)
    trigger = impatient_server.touch()
    failed = impatient_server.settled(after=trigger, state=ReloadState.FAILED)
    assert "did not answer /health" in failed.detail
    assert failed.worker_pid is not None  # left running, not killed
    gate.touch()  # the slow startup finishes only now, after the deadline was missed
    served = impatient_server.settled(after=trigger, state=ReloadState.OK)
    assert served.trigger == trigger
    assert "past the 0s ready deadline" in served.detail
    assert impatient_server.get() == "v2"


def _second_start(
    root: Path, port: int, state_dir: Path, sentinel: Path
) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in {"GIT_DIR", "GIT_WORK_TREE"}}
    env["PYTHONPATH"] = str(root)
    return subprocess.run(
        [
            sys.executable, "-m", "loregarden.dev_supervisor",
            "--app", "fakeapp:app",
            "--port", str(port),
            "--sentinel", str(sentinel),
            "--state-dir", str(state_dir),
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        check=False,
    )  # fmt: skip


def _after_two_ticks(server: Server) -> bytes:
    """What the supervisor logged over at least one whole tick from now.

    Each tick begins by reopening a log that was moved away, so moving it and
    waiting for the path to come back marks a tick's start. The second mark is
    the first tick's end: its sentinel check, and any reload that started, are
    done by then. Its own clock is out of reach in another process; this is not.
    """
    log = server.state_dir / LOG_FILE
    aside = []
    for tick in range(2):
        aside.append(log.with_name(f"tick-{tick}.log"))
        log.rename(aside[-1])
        deadline = time.monotonic() + TIMEOUT
        while not log.exists():
            assert time.monotonic() < deadline, "the supervisor never reopened its log"
            assert server.process.poll() is None, "the supervisor exited"
            time.sleep(0.05)
    return b"".join(path.read_bytes() for path in [*aside, log])


def test_a_second_start_leaves_the_serving_supervisor_alone_and_exits_zero(server: Server):
    log = server.state_dir / LOG_FILE
    # Past the rotation size without writing 20 MB: st_size counts a sparse file's length.
    os.truncate(log, LOG_ROTATE_BYTES + 1)
    log_inode = log.stat().st_ino
    sentinel_mtime = server.sentinel.stat().st_mtime_ns
    before = read_status(server.state_dir)

    result = _second_start(server.root, server.port, server.state_dir, server.sentinel)

    assert result.returncode == 0, result.stderr
    assert f"already served by dev supervisor {server.process.pid}" in result.stdout
    assert "Traceback" not in result.stderr
    assert log.stat().st_ino == log_inode
    assert not log.with_suffix(".log.1").exists()
    assert server.sentinel.stat().st_mtime_ns == sentinel_mtime
    logged = _after_two_ticks(server)
    assert b"reload requested" not in logged
    assert read_status(server.state_dir) == before
    assert server.get() == "v1"


def test_a_start_whose_port_another_process_holds_exits_non_zero_and_writes_nothing(
    tmp_path: Path,
):
    state_dir = tmp_path / "state"
    sentinel = tmp_path / ".self-improve-restart"
    with socket.socket() as holder:
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        port = holder.getsockname()[1]

        result = _second_start(tmp_path, port, state_dir, sentinel)

    assert result.returncode == 1
    assert f"lsof -nP -iTCP:{port}" in result.stderr
    assert "Traceback" not in result.stderr
    assert not (state_dir / LOG_FILE).exists()
    assert not sentinel.exists()


# -- the output pump ----------------------------------------------------------
#
# When the disk filled, a failed write to server.log killed the thread draining
# the worker's output; the worker blocked on its next log line once the 64 KB
# pipe filled, every request hung, and status.json still said ok. These run the
# supervisor in-process over a worker that prints more than a pipe holds.

#: Well past a 64 KB pipe buffer, so an undrained worker blocks before it exits.
_LOUD_WORKER = [sys.executable, "-c", "for _ in range(300): print('x' * 1000)"]
WORKER_EXIT_SECONDS = 20


class _FailingStream:
    """A destination whose writes raise `err`; with `only_worker_lines`, the
    supervisor's own `[dev-supervisor ...]` lines still succeed, so the first
    write to fail is one the pump makes."""

    def __init__(self, err: int, *, only_worker_lines: bool = False) -> None:
        self.err = err
        self.only_worker_lines = only_worker_lines

    def write(self, text: str) -> int:
        if self.only_worker_lines and text.startswith("[dev-supervisor"):
            return len(text)
        raise OSError(self.err, os.strerror(self.err))

    def flush(self) -> None:
        pass

    def close(self) -> None:
        pass


@pytest.fixture
def supervisor(tmp_path: Path) -> Iterator[Supervisor]:
    args = build_parser().parse_args(
        [
            "--port", "0",
            "--sentinel", str(tmp_path / ".self-improve-restart"),
            "--state-dir", str(tmp_path / "state"),
        ]
    )  # fmt: skip
    made = Supervisor(args)
    try:
        yield made
    finally:
        if made.worker is not None and made.worker.poll() is None:
            made.worker.kill()
            made.worker.wait()
        made.log.close()
        made.sock.close()


def _exits(worker: subprocess.Popen) -> int:
    try:
        return worker.wait(timeout=WORKER_EXIT_SECONDS)
    except subprocess.TimeoutExpired:
        raise AssertionError(
            f"the worker did not exit in {WORKER_EXIT_SECONDS}s: nothing drained its output"
        ) from None


def test_a_log_write_that_fails_with_enospc_does_not_stop_the_pump_draining_the_worker(
    supervisor: Supervisor, capfd: pytest.CaptureFixture[str]
):
    supervisor.record(ReloadState.OK, 1, "serving (reloaded)", tail=[])
    supervisor.log.stream = _FailingStream(errno.ENOSPC, only_worker_lines=True)  # type: ignore[assignment]
    supervisor.stdout.stream = _FailingStream(errno.EIO, only_worker_lines=True)  # type: ignore[assignment]

    worker = supervisor.spawn(_LOUD_WORKER)

    assert _exits(worker) == 0
    assert supervisor.pump is not None
    supervisor.pump.join(timeout=WORKER_EXIT_SECONDS)
    assert not supervisor.pump.is_alive()
    assert supervisor.pump_error is None
    assert supervisor.log.dropped >= 300
    # Surfaced once per episode, not once per dropped line.
    err = capfd.readouterr().err
    assert err.count(f"WARNING: writing {supervisor.log_path} failed") == 1, err
    assert err.count("WARNING: writing the supervisor's stdout failed") == 1, err
    assert os.strerror(errno.ENOSPC) in err

    supervisor.surface_output_faults()

    status = read_status(supervisor.state_dir)
    assert status is not None and status.state is ReloadState.OK
    assert status.detail.startswith("serving (reloaded); ")
    assert f"writing {supervisor.log_path} failed" in status.detail
    assert os.strerror(errno.ENOSPC) in status.detail


def test_a_log_that_recovers_is_written_again_and_the_fault_leaves_the_status(
    supervisor: Supervisor, monkeypatch: pytest.MonkeyPatch
):
    supervisor.record(ReloadState.OK, 1, "serving", tail=[])
    supervisor.log.stream = _FailingStream(errno.ENOSPC)  # type: ignore[assignment]
    supervisor.say("dropped")
    supervisor.surface_output_faults()
    status = read_status(supervisor.state_dir)
    assert status is not None and "dropping its lines" in status.detail

    monkeypatch.setattr(dev_supervisor, "SINK_RETRY_SECONDS", 0.0)
    supervisor.log._retry_at = 0.0
    supervisor.say("after the disk freed up")
    supervisor.surface_output_faults()

    assert "after the disk freed up" in supervisor.log_path.read_text(encoding="utf-8")
    assert supervisor.log.fault is None
    status = read_status(supervisor.state_dir)
    assert status is not None and status.detail == "serving"


def test_output_that_is_not_utf8_does_not_stop_the_pump(supervisor: Supervisor):
    worker = supervisor.spawn(
        [
            sys.executable, "-c",
            "import sys; sys.stdout.buffer.write(b'\\xff\\xfe not utf-8\\n'); sys.stdout.flush()\n"
            "for _ in range(300): print('x' * 1000)",
        ]
    )  # fmt: skip

    assert _exits(worker) == 0
    assert supervisor.pump is not None
    supervisor.pump.join(timeout=WORKER_EXIT_SECONDS)
    assert supervisor.pump_error is None


def test_a_status_that_cannot_be_written_is_warned_not_raised(
    supervisor: Supervisor, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
):
    def full_disk(_state_dir: Path, _status: Status) -> None:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(dev_supervisor, "_write_status", full_disk)

    supervisor.record(ReloadState.FAILED, 1, "the worker died", tail=[])

    err = capfd.readouterr().err
    assert "could not write" in err and "failed - the worker died" in err


def test_a_dead_pump_is_detected_and_its_undrained_worker_killed(
    supervisor: Supervisor, monkeypatch: pytest.MonkeyPatch
):
    emit = supervisor._emit

    def emit_breaking_on_worker_output(line: str) -> None:
        if not line.startswith("[dev-supervisor"):
            raise RuntimeError("pump bug")
        emit(line)

    monkeypatch.setattr(supervisor, "_emit", emit_breaking_on_worker_output)
    worker = supervisor.spawn(
        [sys.executable, "-c", "print('up', flush=True); import time; time.sleep(60)"]
    )
    assert supervisor.pump is not None
    supervisor.pump.join(timeout=WORKER_EXIT_SECONDS)
    assert not supervisor.pump.is_alive()
    assert worker.poll() is None

    reason = supervisor.check_pump()

    assert reason is not None and "RuntimeError: pump bug" in reason
    assert worker.poll() is not None
    supervisor._fail(1, reason)
    status = read_status(supervisor.state_dir)
    assert status is not None and status.state is ReloadState.FAILED
    assert "output pump died" in status.detail


def test_a_live_pump_is_left_alone(supervisor: Supervisor):
    worker = supervisor.spawn([sys.executable, "-c", "import time; time.sleep(60)"])

    assert supervisor.check_pump() is None
    assert worker.poll() is None


def test_a_log_renamed_while_open_is_reopened_at_its_path(supervisor: Supervisor):
    supervisor.say("before the rename")
    os.replace(supervisor.log_path, supervisor.log_path.with_suffix(".log.1"))

    supervisor.log.reopen_if_moved(supervisor.log_path)
    supervisor.say("after the rename")

    assert "after the rename" in supervisor.log_path.read_text(encoding="utf-8")


def test_a_destination_that_stays_broken_across_retries_is_warned_about_once(
    supervisor: Supervisor, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
):
    monkeypatch.setattr(dev_supervisor, "SINK_RETRY_SECONDS", 0.0)
    supervisor.log.stream = _FailingStream(errno.ENOSPC)  # type: ignore[assignment]
    supervisor.log._opener = lambda: _FailingStream(errno.ENOSPC)  # type: ignore[assignment,return-value]

    for n in range(50):
        supervisor.say(f"line {n}")

    assert supervisor.log.dropped == 50
    assert capfd.readouterr().err.count(f"WARNING: writing {supervisor.log_path} failed") == 1
