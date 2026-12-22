"""The reconcile sweep that stops processes left running from a deleted temp checkout."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

import pytest
from loregarden.config import settings
from loregarden.services.orphaned_temp_processes import (
    ProcessRow,
    deleted_holder,
    list_processes,
    reap_orphaned_temp_processes,
)
from loregarden.services.reconciliation import PERIODIC_STEPS
from tests.slow_test_ceiling import load_factor

#: Serves nothing, just stays up the way a leaked test server does. It writes
#: its ready file once its SIGTERM disposition is set, so a test never deletes
#: the holder (or signals it) while the interpreter is still starting up.
_SLEEPER = (
    "import pathlib, signal, sys, time\n"
    "if '--ignore-term' in sys.argv:\n"
    "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
    "pathlib.Path(sys.argv[1]).touch()\n"
    "time.sleep(300)\n"
)


@pytest.fixture(autouse=True)
def _sweep_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """conftest turns the sweep off for every other test; these are its own."""
    monkeypatch.setattr(settings, "orphaned_temp_process_sweep_enabled", True)
    monkeypatch.setattr(settings, "sandbox", False)


def _state(pid: int) -> str:
    """The pid's process state letter, or "" once the pid is gone."""
    shown = subprocess.run(
        ["ps", "-o", "state=", "-p", str(pid)], capture_output=True, text=True, check=False
    )
    return shown.stdout.strip()[:1]


def _alive(pid: int) -> bool:
    """Running, not merely addressable.

    `kill(pid, 0)` also succeeds for a process that has exited and is waiting to
    be reaped: these orphans are reparented to pid 1, so between a SIGKILL and
    that reap the pid is a zombie, and under machine contention that window has
    outlasted a five-second wait. A zombie has exited, which is what the sweep
    promised, so it counts as gone.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return _state(pid) != "Z"


#: What a SIGKILLed sleeper needs to die and be reaped on an idle machine.
WAIT_GONE_SECONDS = 5.0


def _wait_gone(pid: int, timeout: float = WAIT_GONE_SECONDS) -> bool:
    """Wait for the pid to exit, scaled by how loaded the machine is.

    A land-verify runs this suite under xdist beside every other suite, and the
    measured load factor there has reached 16: a flat five seconds is a wall
    clock budget on a machine that is not giving this process a core. Scale it
    the way the suite's own per-test ceiling does, so the assertion still means
    'the sweep did not stop it' rather than 'the machine was busy'.
    """
    budget = timeout * load_factor()
    deadline = time.monotonic() + budget
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    if _alive(pid):
        # Name what it is still doing: a bare False says nothing a fix can use.
        print(f"pid {pid} still alive after {budget:.1f}s, ps state {_state(pid)!r}")
        return False
    return True


@pytest.fixture
def temp_root(tmp_path: Path) -> Path:
    root = tmp_path / "tmp-root"
    root.mkdir()
    return root


#: Launches the stand-in in a session of its own and exits at once, so the
#: stand-in is re-parented exactly as a leaked test server is when pytest dies.
_ORPHANER = (
    "import subprocess, sys\n"
    "child = subprocess.Popen([sys.executable, *sys.argv[1:]], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
    "print(child.pid, flush=True)\n"
)


@pytest.fixture
def leaked(temp_root: Path, request: pytest.FixtureRequest) -> Iterator[tuple[int, Path]]:
    """An orphan running a script from a ``loregarden-*`` holder; its pid and holder."""
    holder = temp_root / "loregarden-integration-merge-ab12cd"
    script = holder / "tree" / "python" / "tests" / "fake_server.py"
    script.parent.mkdir(parents=True)
    script.write_text(_SLEEPER)
    # Outside the holder, so it is still there to read after the test deletes it.
    ready = temp_root / "stand-in.ready"
    args = list(getattr(request, "param", ()))
    launched = subprocess.run(
        [sys.executable, "-c", _ORPHANER, str(script), str(ready), *args],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    pid = int(launched.stdout)
    deadline = time.monotonic() + 10
    # Up before the test judges it: running its script, not just exec'd (`ps`
    # shows the path at exec, before the interpreter has opened the file), and
    # visible to `ps`, which is what the sweep reads.
    while not ready.exists():
        assert time.monotonic() < deadline, "the stand-in never started its script"
        time.sleep(0.05)
    assert any(r.pid == pid and str(script) in r.command for r in list_processes())
    yield pid, holder
    if _alive(pid):
        os.kill(pid, signal.SIGKILL)


def _only(pid: int):
    return lambda: [row for row in list_processes() if row.pid == pid]


def test_a_process_whose_holder_was_deleted_is_stopped(
    leaked: tuple[int, Path], temp_root: Path
) -> None:
    pid, holder = leaked
    shutil.rmtree(holder)

    sweep = reap_orphaned_temp_processes(
        mock.Mock(), processes=_only(pid), roots=frozenset({str(temp_root)})
    )

    assert _wait_gone(pid)
    assert [(s.pid, s.holder, s.killed) for s in sweep.stopped] == [(pid, str(holder), False)]
    assert sweep.failed == []


def test_a_process_whose_holder_still_exists_is_left_running(
    leaked: tuple[int, Path], temp_root: Path
) -> None:
    pid, _holder = leaked

    sweep = reap_orphaned_temp_processes(
        mock.Mock(), processes=_only(pid), roots=frozenset({str(temp_root)})
    )

    assert sweep.stopped == []
    assert _alive(pid)


@pytest.mark.parametrize("leaked", [("--ignore-term",)], indirect=True)
def test_a_process_that_ignores_sigterm_is_killed(
    leaked: tuple[int, Path], temp_root: Path
) -> None:
    """A zero grace still escalates: the window's length is not what is under test.

    The sleeper writes its ready file only after ignoring SIGTERM, so the
    SIGTERM cannot land early and end it before the SIGKILL path is reached.
    """
    pid, holder = leaked
    shutil.rmtree(holder)

    sweep = reap_orphaned_temp_processes(
        mock.Mock(), processes=_only(pid), roots=frozenset({str(temp_root)}), grace_seconds=0
    )

    assert _wait_gone(pid)
    assert [s.killed for s in sweep.stopped] == [True]


def test_only_this_users_processes_are_judged(temp_root: Path) -> None:
    gone = f"{temp_root}/loregarden-run-xyz/tree/server.py"
    rows = [ProcessRow(pid=4242, uid=os.getuid() + 1, command=f"python {gone}")]
    send = mock.Mock()

    sweep = reap_orphaned_temp_processes(
        mock.Mock(), processes=lambda: rows, send_signal=send, roots=frozenset({str(temp_root)})
    )

    send.assert_not_called()
    assert sweep.stopped == []


def test_a_signal_the_kernel_refuses_is_reported(temp_root: Path) -> None:
    gone = f"{temp_root}/loregarden-run-xyz/tree/server.py"
    rows = [ProcessRow(pid=4242, uid=os.getuid(), command=f"python {gone}")]
    send = mock.Mock(side_effect=PermissionError(1, "Operation not permitted"))

    sweep = reap_orphaned_temp_processes(
        mock.Mock(), processes=lambda: rows, send_signal=send, roots=frozenset({str(temp_root)})
    )

    send.assert_called_once_with(4242, signal.SIGTERM)
    assert [(f.pid, f.holder) for f in sweep.failed] == [(4242, f"{temp_root}/loregarden-run-xyz")]
    assert sweep.stopped == []


@pytest.mark.parametrize(
    ("template", "judged"),
    [
        # The leak that motivated the sweep: a script inside a merge tree.
        ("/py {root}/loregarden-integration-merge-4bnvujo4/tree/python/tests/fake.py --ok", True),
        # The tree's own interpreter, from its virtualenv.
        ("{root}/loregarden-land-verify-k2/tree/server/.venv/bin/python -m pytest -x", True),
        # The shared tmux server names a deleted run directory deep in the
        # arguments it was first launched with; it runs from nowhere there.
        (
            "tmux -L loregarden -f /dev/null set-option -g exit-empty off ; new-session -d"
            " /usr/bin/env -i /bin/sh -c rm -f {root}/loregarden-run-5ebai244/x.env",
            False,
        ),
        # Not a loregarden holder.
        ("/py {root}/pytest-of-me/pytest-1/test_x0/server.py", False),
        # A loregarden-named directory, gone, under a directory that exists
        # but is not a temp root: a checkout, not a holder.
        ("/py {other}/loregarden-notes/server.py", False),
        # The bare prefix, with no holder name after it.
        ("/py {root}/loregarden-", False),
        # No path at all.
        ("vite --port 5173", False),
    ],
)
def test_which_command_lines_name_a_deleted_holder(
    temp_root: Path, tmp_path: Path, template: str, judged: bool
) -> None:
    other = tmp_path / "workspace"
    other.mkdir()
    command = template.format(root=temp_root, other=other)

    holder = deleted_holder(command, frozenset({str(temp_root)}))

    assert bool(holder) is judged


def test_a_holder_is_found_past_a_loregarden_directory_that_is_not_a_root(tmp_path: Path) -> None:
    """The pre-push hook runs pytest under `$TMPDIR/loregarden-pytest-*`."""
    root = tmp_path / "loregarden-pytest-abc" / "pytest" / "tmp-root"
    root.mkdir(parents=True)

    holder = deleted_holder(f"/py {root}/loregarden-run-xyz/t.py", frozenset({str(root)}))

    assert holder == f"{root}/loregarden-run-xyz"


def test_a_holder_is_found_past_a_live_holder_that_is_under_a_root(tmp_path: Path) -> None:
    """On macOS the hook's `$TMPDIR/loregarden-pytest-*` run root is itself under a root.

    So the outer `loregarden-*` directory matches, exists, and is not the
    holder: the scan has to keep going to the deleted one underneath it.
    """
    outer = tmp_path / "T"
    root = outer / "loregarden-pytest-abc" / "pytest" / "tmp-root"
    root.mkdir(parents=True)

    holder = deleted_holder(
        f"/py {root}/loregarden-run-xyz/t.py", frozenset({str(outer), str(root)})
    )

    assert holder == f"{root}/loregarden-run-xyz"


def test_a_holder_under_a_missing_temp_root_is_not_judged(tmp_path: Path) -> None:
    """An unmounted scratch volume makes every holder under it look deleted."""
    root = tmp_path / "unmounted"

    holder = deleted_holder(f"/py {root}/loregarden-run-xyz/t.py", frozenset({str(root)}))

    assert holder == ""


def test_macos_per_user_temp_is_a_root_without_being_configured() -> None:
    darwin_temp = "/private/var/folders/bc/pdnl9kxd25v7s84crpw41gch0000gn/T"
    command = f"/py {darwin_temp}/loregarden-integration-merge-4bnvujo4/tree/fake.py"

    with (
        mock.patch("loregarden.services.orphaned_temp_processes.Path.is_dir", return_value=True),
        mock.patch("loregarden.services.orphaned_temp_processes.Path.exists", return_value=False),
    ):
        holder = deleted_holder(command, frozenset())

    assert holder == f"{darwin_temp}/loregarden-integration-merge-4bnvujo4"


def test_a_ps_that_cannot_answer_raises_rather_than_reporting_nothing() -> None:
    failed = subprocess.CompletedProcess(args=["ps"], returncode=1, stdout="", stderr="ps: boom")

    with mock.patch(
        "loregarden.services.orphaned_temp_processes.subprocess.run", return_value=failed
    ):
        with pytest.raises(RuntimeError, match="ps exited 1"):
            list_processes()


@pytest.mark.parametrize(("enabled", "sandbox"), [(False, False), (True, True)])
def test_a_sweep_turned_off_or_in_a_sandbox_lists_nothing(
    monkeypatch: pytest.MonkeyPatch, enabled: bool, sandbox: bool
) -> None:
    monkeypatch.setattr(settings, "orphaned_temp_process_sweep_enabled", enabled)
    monkeypatch.setattr(settings, "sandbox", sandbox)
    processes = mock.Mock()

    sweep = reap_orphaned_temp_processes(mock.Mock(), processes=processes)

    processes.assert_not_called()
    assert sweep.disabled_reason


def test_the_sweep_runs_on_the_reconcile_timer() -> None:
    assert "reap_orphaned_temp_processes" in {step.name for step in PERIODIC_STEPS}


class _SteppedClock:
    """`time.monotonic` and `time.sleep`, where sleeping is what advances it."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def test_the_wait_for_a_pid_to_die_is_scaled_by_the_machine_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A loaded land-verify gets the same budget per core, not the same wall clock."""
    # Patch the module object this test is running inside: under xdist the module
    # can be imported as ``test_orphaned_temp_processes`` rather than
    # ``tests.test_orphaned_temp_processes``, and the dotted-name form then patches
    # a second copy while _wait_gone keeps reading the real load factor.
    monkeypatch.setattr(sys.modules[__name__], "load_factor", lambda: 4.0)
    # A clock that moves only when the helper sleeps: the budget is read off it,
    # and the test spends no wall time waiting a budget out.
    clock = _SteppedClock()
    monkeypatch.setattr(sys.modules[__name__], "time", clock)

    assert not _wait_gone(os.getpid(), timeout=0.1)

    assert clock.now >= 0.4
