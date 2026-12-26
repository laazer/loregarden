"""lg-carry-product-3353: one pre-push suite per (repository, pushed ref).

Two pushes of one branch each booked a heavy lease and ran the same ~300-file
selection. `push_once.py` holds one lock per ref for the whole suite; the second
holder re-reads the remote and exits 0 only when the first already pushed its
tip. These exercise the script as the hook runs it — a real git repository, a
real remote, two concurrent processes — because the race is the behaviour.
"""

from __future__ import annotations

import errno
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from tests.repo_paths import OWN_CHECKOUT_ROOT

_SCRIPT = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "push_once.py"


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return done.stdout.strip()


@pytest.fixture(name="clone")
def clone_fixture(tmp_path: Path) -> Path:
    """A checkout with an `origin` whose branch is at the same tip."""
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(remote)], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "clone", str(remote), str(work)], check=True)
    _git(work, "config", "user.email", "t@example.com")
    _git(work, "config", "user.name", "t")
    (work / "a.txt").write_text("one\n")
    _git(work, "add", "a.txt")
    _git(work, "commit", "-m", "one")
    _git(work, "push", "-u", "origin", "main")
    return work


def _run(cwd: Path, *args: str, env: dict | None = None, timeout: float = 120.0):
    environment = {**os.environ, **(env or {})}
    return subprocess.run(
        [sys.executable, str(_SCRIPT), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        env=environment,
        timeout=timeout,
    )


def _gate(tmp_path: Path) -> Path:
    """A fifo the first push's suite reads from: it holds the lock until the test
    writes, so the second is known to start while it is held, not guessed to."""
    gate = tmp_path / "gate"
    os.mkfifo(gate)
    return gate


def _open_gate(gate: Path) -> None:
    # Non-blocking, so a first push that never reached its `read` fails the test
    # here rather than hanging it.
    deadline = time.monotonic() + 30
    while True:
        try:
            fd = os.open(gate, os.O_WRONLY | os.O_NONBLOCK)
            break
        except OSError as error:
            if error.errno != errno.ENXIO or time.monotonic() >= deadline:
                raise
            time.sleep(0.02)
    os.write(fd, b"go\n")
    os.close(fd)


def _second_while_first_holds(
    clone: Path, gate: Path, suite: str, *, env: dict
) -> subprocess.CompletedProcess:
    """Start the second push, and let the first finish only once it is waiting.

    Read up to the wait announcement, or to EOF when the second never waits:
    that is the failure the callers assert on, and it must not hang here.
    """
    second = subprocess.Popen(
        [sys.executable, str(_SCRIPT), "server-tests", "--", "sh", "-c", suite],
        cwd=clone,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, **env},
    )
    seen = []
    for line in second.stdout:
        seen.append(line)
        if "waiting for it" in line:
            break
    _open_gate(gate)
    out, err = second.communicate(timeout=120)
    return subprocess.CompletedProcess(second.args, second.returncode, "".join(seen) + out, err)


def test_a_tip_the_remote_already_has_runs_nothing_and_says_so(clone: Path):
    done = _run(clone, "server-tests", "--", "sh", "-c", "echo RAN_THE_SUITE")

    assert done.returncode == 0
    assert "RAN_THE_SUITE" not in done.stdout
    assert "skipped" in done.stdout
    assert "origin/main already contains this tip" in done.stdout


def test_a_tip_the_remote_does_not_have_still_runs_its_own_suite(clone: Path):
    (clone / "b.txt").write_text("two\n")
    _git(clone, "add", "b.txt")
    _git(clone, "commit", "-m", "two")

    done = _run(clone, "server-tests", "--", "sh", "-c", "echo RAN_THE_SUITE")

    assert done.returncode == 0
    assert "RAN_THE_SUITE" in done.stdout


def test_the_second_push_of_one_ref_waits_and_then_skips(clone: Path, tmp_path: Path):
    """The guard, end to end: the second waits on the first, then runs nothing.

    The first holds the lock while its 'suite' pushes the new commit. The second
    starts while that runs (its suite is held on a fifo until then), so it must wait — and when it gets the lock the
    remote carries the tip, so it exits 0 without a second suite.
    """
    (clone / "b.txt").write_text("two\n")
    _git(clone, "add", "b.txt")
    _git(clone, "commit", "-m", "two")
    marker = tmp_path / "suite-runs"
    gate = _gate(tmp_path)

    first = subprocess.Popen(
        [
            sys.executable,
            str(_SCRIPT),
            "server-tests",
            "--",
            "sh",
            "-c",
            f'echo ran >>"{marker}"; read _ <"{gate}"; git push origin main',
        ],
        cwd=clone,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    # Let the first take the lock before the second asks for it.
    deadline = time.monotonic() + 10
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert marker.exists(), "the first push never started its suite"

    second = _second_while_first_holds(
        clone,
        gate,
        f'echo ran >>"{marker}"; echo RAN_THE_SUITE',
        env={
            "LOREGARDEN_PUSH_LOCK_WAIT_SECONDS": "60",
            "LOREGARDEN_PUSH_LOCK_POLL_SECONDS": "0.05",
        },
    )
    first_out = first.communicate(timeout=120)[0]

    assert first.returncode == 0, first_out
    assert second.returncode == 0
    assert "waiting for it" in second.stdout
    assert "RAN_THE_SUITE" not in second.stdout
    assert marker.read_text().count("ran") == 1, "the suite ran twice"


def test_a_lock_that_never_comes_free_runs_the_suite_rather_than_dropping_it(
    clone: Path, tmp_path: Path
):
    """Waiting out the holder is not a reason to leave a commit untested."""
    (clone / "b.txt").write_text("two\n")
    _git(clone, "add", "b.txt")
    _git(clone, "commit", "-m", "two")
    holding = tmp_path / "holding"
    holder = subprocess.Popen(
        [
            sys.executable,
            str(_SCRIPT),
            "server-tests",
            "--",
            "sh",
            "-c",
            f"touch {holding}; sleep 30",
        ],
        cwd=clone,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 10
        while not holding.exists():
            assert time.monotonic() < deadline, "the holder never took the lock"
            time.sleep(0.02)
        done = _run(
            clone,
            "server-tests",
            "--",
            "sh",
            "-c",
            "echo RAN_THE_SUITE",
            # A zero budget: one refused try reaches the deadline, which is the
            # path under test. A real 1s budget only spent the second.
            env={"LOREGARDEN_PUSH_LOCK_WAIT_SECONDS": "0"},
        )
    finally:
        holder.kill()
        holder.wait(timeout=30)

    assert done.returncode == 0
    assert "RAN_THE_SUITE" in done.stdout
    assert "never finished" in done.stderr


def test_usage_without_a_command_is_refused(clone: Path):
    assert _run(clone, "server-tests").returncode == 2
    assert _run(clone, "server-tests", "--").returncode == 2


def test_two_pushers_with_different_tmpdirs_still_share_one_lock(clone: Path, tmp_path: Path):
    """The lock lives in the repository, not in whichever TMPDIR each push inherited.

    This machine points an interactive shell's TMPDIR at a scratch volume while
    the control plane's own pushes inherit launchd's. Keyed under `$TMPDIR` the
    two pushes of one branch took two different lock files, and both ran a heavy
    suite — the race the guard exists for, straight through it.
    """
    (clone / "b.txt").write_text("two\n")
    _git(clone, "add", "b.txt")
    _git(clone, "commit", "-m", "two")
    marker = tmp_path / "suite-runs"
    gate = _gate(tmp_path)
    first_tmp = tmp_path / "tmp-one"
    second_tmp = tmp_path / "tmp-two"
    first_tmp.mkdir()
    second_tmp.mkdir()

    first = subprocess.Popen(
        [
            sys.executable,
            str(_SCRIPT),
            "server-tests",
            "--",
            "sh",
            "-c",
            f'echo ran >>"{marker}"; read _ <"{gate}"; git push origin main',
        ],
        cwd=clone,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env={**os.environ, "TMPDIR": str(first_tmp)},
    )
    deadline = time.monotonic() + 10
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.1)
    assert marker.exists(), "the first push never started its suite"

    second = _second_while_first_holds(
        clone,
        gate,
        f'echo ran >>"{marker}"; echo RAN_THE_SUITE',
        env={
            "TMPDIR": str(second_tmp),
            "LOREGARDEN_PUSH_LOCK_WAIT_SECONDS": "60",
            "LOREGARDEN_PUSH_LOCK_POLL_SECONDS": "0.05",
        },
    )
    first_out = first.communicate(timeout=120)[0]

    assert first.returncode == 0, first_out
    assert second.returncode == 0
    assert "waiting for it" in second.stdout
    assert marker.read_text().count("ran") == 1, "the suite ran twice"


def test_the_lock_is_in_the_git_common_directory_and_a_worktree_shares_it(clone: Path):
    """Every worktree of one repository locks the same file, whatever its TMPDIR."""
    sys.path.insert(0, str(_SCRIPT.parent))
    try:
        import push_once
    finally:
        sys.path.pop(0)

    here = Path.cwd()
    os.chdir(clone)
    try:
        repo, branch = push_once.ref_key()
        from_checkout = push_once.lock_path(repo, branch)
        assert from_checkout.parent.parent == (clone / ".git").resolve()

        linked = clone.parent / "linked"
        _git(clone, "worktree", "add", "-b", "side", str(linked), "main")
        os.chdir(linked)
        linked_repo, linked_branch = push_once.ref_key()
        linked_lock = push_once.lock_path(linked_repo, linked_branch)
        assert linked_lock.parent == from_checkout.parent
        assert linked_repo == repo
    finally:
        os.chdir(here)


# --- the suite ends with its push (lg-machine-resource-3542) ---------------------


def _until(condition, what: str) -> None:
    deadline = time.monotonic() + 60
    while not condition():
        assert time.monotonic() < deadline, what
        time.sleep(0.05)


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


@pytest.fixture(name="hooked")
def hooked_fixture(clone: Path) -> Iterator[Path]:
    """``clone`` with an unpushed commit and a pre-push hook that runs a suite in a
    process group of its own, as lefthook does, writing its pid to `suite.pid`."""
    (clone / "b.txt").write_text("two\n")
    _git(clone, "add", "b.txt")
    _git(clone, "commit", "-m", "two")
    hook = clone / ".git" / "hooks" / "pre-push"
    suite = f"echo $$ >> '{clone}/suite.pid'; sleep 300 & wait"
    run = [sys.executable, str(_SCRIPT), "server-tests", "--", "sh", "-c", suite]
    hook.write_text(
        f"#!{sys.executable}\n"
        "import subprocess, sys\n"
        f"sys.exit(subprocess.run({run!r}, start_new_session=True).returncode)\n"
    )
    hook.chmod(0o755)
    yield clone
    for pid in _suite_pids(clone):
        if not _gone(pid):  # the fix failed; leave no suite behind on the machine
            os.kill(pid, signal.SIGKILL)


def _push(clone: Path) -> subprocess.Popen:
    return subprocess.Popen(
        ["git", "push", "origin", "main"],
        cwd=clone,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={**os.environ, "LOREGARDEN_PUSH_WATCH_SECONDS": "0.05"},
    )


def _suite_pids(clone: Path) -> list[int]:
    path = clone / "suite.pid"
    return [int(line) for line in path.read_text().split()] if path.exists() else []


def test_a_killed_push_takes_its_suite_with_it_and_frees_the_next_one(hooked: Path):
    first = _push(hooked)
    _until(lambda: _suite_pids(hooked), "the first push never started its suite")

    first.send_signal(signal.SIGKILL)
    first.wait(timeout=30)
    _until(lambda: _gone(_suite_pids(hooked)[0]), "the suite outlived the push it ran for")

    second = _push(hooked)
    try:
        _until(lambda: len(_suite_pids(hooked)) == 2, "the next push still waited on the lock")
    finally:
        second.kill()
        second.wait(timeout=30)
    _until(lambda: _gone(_suite_pids(hooked)[1]), "the second suite outlived its push")


def test_a_suite_run_by_hand_has_no_push_to_die_with(clone: Path):
    (clone / "b.txt").write_text("two\n")
    _git(clone, "add", "b.txt")
    _git(clone, "commit", "-m", "two")

    done = _run(clone, "server-tests", "--", "sh", "-c", "echo RAN_THE_SUITE; exit 3")

    assert (done.returncode, "RAN_THE_SUITE" in done.stdout) == (3, True)
