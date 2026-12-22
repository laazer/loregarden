"""The snapshot lock: one holder, decided by the kernel, for the whole snapshot.

Split out of `test_sandbox_snapshot.py` (which is at its 2500-line cap): the
lock protocol is one cohesive requirement with its own seam, and the module it
came from is about what the snapshot copies. The two modules share `_db`/`_env`
through `test_sandbox_snapshot` rather than through a second copy of either.

lg-carry-product-2952 built this module against a publish/read/judge/reclaim
protocol: `snapshot.lock`'s EXISTENCE was the lock, `os.kill(pid, 0)` decided
whether its holder was alive, and a stale one was cleared by renaming it aside,
comparing `(st_dev, st_ino)`, and renaming it back on a mismatch.
lg-carry-product-3071 replaces all of that with `fcntl.flock(fd, LOCK_EX |
LOCK_NB)` held on one descriptor for the duration of `take_snapshot`, because
the rename-back is a silent overwrite: between the two renames `snapshot.lock`
has no name on disk, a third run's publish lands in the gap, and the restore
clobbers it, leaving two runs each believing they hold the lock.

So the seam changed with the protocol. It used to be the module-level reader
`sandbox_snapshot._lock_file` patched between the read and the reclaim; the
interleavings here are now driven by patching `fcntl.flock`, which fires
between a run's `os.open` and the moment it actually holds the lock. `_lock_file`
STAYS module-level (R4a) and is still the release's single-descriptor read, so
the AC7 read-failure test below still drives it by refusing `O_RDONLY`.

What the retired tests became, so no later reader looks for them:

* `test_two_runs_reading_one_stale_lock_cannot_both_claim_it` — rewritten as
  `test_a_second_claim_on_a_held_lock_is_refused_naming_the_holder`. Two runs
  can no longer "read one stale lock" at all: an abandoned file holds no lock
  and is simply taken over, so the contended case is a run that HOLDS a flock.
* `test_the_reclaim_cannot_move_a_lock_that_became_live_after_the_read` and
  `test_a_live_lock_on_the_stale_locks_reused_inode_is_not_reclaimed` — DELETED.
  Both pin the ABA defence of a reclaim keyed to a record, and there is no
  reclaim and no record-keyed decision left to defend. The role the
  `(st_dev, st_ino)` comparison now plays is proven instead by
  `test_a_lock_whose_inode_was_replaced_between_the_open_and_the_flock_is_not_held`,
  which is a DIFFERENT hazard with the same instrument (R2).
* `test_an_identity_mismatch_every_round_raises_and_still_leaves_no_aside_file`
  — rewritten as `test_the_claim_makes_no_more_than_two_attempts_and_then_refuses`.
  The exhaustion path and its refusal survive; the aside file it counted does not.
"""

import ast
import errno
import fcntl
import json
import multiprocessing
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest
from loregarden.cli.main import main as cli_main
from loregarden.models.domain.enums import SnapshotPhase
from loregarden.services import sandbox_snapshot
from loregarden.services.sandbox_snapshot import SandboxSnapshotError
from tests.test_sandbox_snapshot import (
    _db,
    _env,
    _fake_main_db,
    _raising_main_db,
    _sanctioned,
)

STALE_STARTED_AT = "2026-12-03T11:22:33"

#: The three-step reader lg-carry-product-2952 deleted outright (its C4).
_DELETED_LOCK_READER = "_lock_record"

#: The three helpers lg-carry-product-3071 deletes with the protocol they
#: belong to (R4a). `_alive` because liveness is the kernel's answer now,
#: `_reclaim_stale` because an abandoned file carries no lock to reclaim, and
#: `_publish_lock` because the record is written through the held descriptor.
_RETIRED_HELPERS = ("_alive", "_reclaim_stale", "_publish_lock")

#: The seam the RELEASE still needs: the record and that file's identity from
#: ONE descriptor (R4a). Named once, so a rename is one edit here and the
#: failure message says what is missing rather than `AttributeError`.
LOCK_READER_NAME = "_lock_file"

#: R9's takeover line, named in exactly one place. This replaces 2952's
#: `RECLAIM_MARKER = "reclaimed a snapshot lock"`: the constant is renamed with
#: the behaviour, because a constant called RECLAIM holding "took over" is the
#: stale-copy problem this module's own learning is about.
TAKEOVER_MARKER = "took over a snapshot lock"

#: The claim is take_snapshot's first statement, so a phase prefix is all the
#: takeover line can carry (R9 fixes it as `_say(SnapshotPhase.DATABASE, …)`).
TAKEOVER_PREFIX = f"sandbox: {SnapshotPhase.DATABASE.value}: {TAKEOVER_MARKER}"

#: R8: this code never probes a pid, so no line it emits may claim one is gone.
FORBIDDEN_LIVENESS_WORDS = ("no longer running", "is gone", "dead", "stale")


# ---------------------------------------------------------------------------
# The one thing these tests need from the implementation's shape
# ---------------------------------------------------------------------------


def _require_the_held_lock_contract(held: object, lock: Path) -> int:
    """`_claim_lock` returns the lock's path together with the OPEN descriptor.

    The descriptor is the fix. A claim that returns only a `Path` has closed
    (or never held) the lock by the time it returns, which is the defect in a
    new disguise — so say that, rather than leaking an `AttributeError` from
    `held.fd`.
    """
    for field in ("path", "fd"):
        assert hasattr(held, field), (
            f"R1 seam missing: `_claim_lock` must return the held lock as an object with "
            f"`.path` and `.fd` (the plan's frozen `_HeldLock`), so the descriptor holding "
            f"`fcntl.flock` stays open for the whole snapshot. Got {held!r}, missing `.{field}`"
        )
    assert Path(held.path) == lock, f"the claim names {held.path}, not {lock}"
    identity = os.fstat(held.fd)
    on_disk = lock.stat()
    assert (identity.st_dev, identity.st_ino) == (on_disk.st_dev, on_disk.st_ino), (
        "the descriptor returned is not the file at the lock's path (R2's orphan inode)"
    )
    return held.fd


def _held(into: Path):
    """`_claim_lock(into)`, with the contract above asserted on what it returns."""
    held = sandbox_snapshot._claim_lock(into)
    _require_the_held_lock_contract(held, into / sandbox_snapshot.LOCK_FILE_NAME)
    return held


# ---------------------------------------------------------------------------
# Lock-shaped fixtures
# ---------------------------------------------------------------------------


def _names_pid(message: str, pid: int) -> bool:
    """Whether ``message`` names ``pid`` as a whole number.

    A substring test is wrong for pids: on CI the run's own pid was 2354 and a
    reaped child's was five digits starting with it, so `"pid 2354" in message`
    held for a message naming only the child, and the refusal test failed
    intermittently on a correct refusal.
    """
    return re.search(rf"\bpid {pid}(?!\d)", message) is not None


def _dead_pid() -> int:
    """A pid nothing can answer `os.kill(pid, 0)` for.

    Still used by the RELEASE tests, which compare records and never probe
    liveness: parametrizing a foreign holder over a live and a reaped pid is
    what proves the release did not grow a liveness probe of its own.
    """
    reaped = subprocess.Popen([sys.executable, "-c", ""])  # noqa: S603
    assert reaped.wait() == 0
    return reaped.pid


def _abandoned_lock(into: Path, payload: str) -> Path:
    """A `snapshot.lock` file that exists and on which no advisory lock is held.

    This is what a `SIGKILL`ed or crashed run leaves, and under the advisory
    protocol it is the ORDINARY case: the kernel released the flock when that
    process died, so the file is a note about who was here and nothing more.
    No inode keeper is needed any more — 2952's `_stale_lock` kept one because
    `(st_dev, st_ino)` decided whether a reclaim was allowed, and nothing
    decides anything from an inode NUMBER now.
    """
    into.mkdir(parents=True, exist_ok=True)
    lock = into / sandbox_snapshot.LOCK_FILE_NAME
    lock.write_text(payload)
    return lock


def _record(pid: int, started_at: str = STALE_STARTED_AT) -> str:
    return json.dumps({"pid": pid, "started_at": started_at})


@contextmanager
def _a_real_holder(lock: Path, payload: str | None):
    """Another run holding the lock the way the service does: flock on its own fd.

    `fcntl.flock` is keyed to the OPEN FILE DESCRIPTION, not the process, so a
    second descriptor on the same path conflicts even inside one process
    (checked on darwin: `BlockingIOError`, EAGAIN). That is what lets a
    contended case be driven deterministically here instead of raced.

    `payload=None` leaves the file at zero bytes: a holder that has taken the
    lock and not yet written its record, which R8 refuses as "an unnamed
    holder". The lock is the lock, never the record.
    """
    lock.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(lock, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if payload is not None:
            os.write(handle, payload.encode())
        yield handle
    finally:
        os.close(handle)


def _lock_names(into: Path) -> list[str]:
    """Every name in `--into` matching `snapshot.lock*` — R1's litter check."""
    return sorted(p.name for p in into.glob(f"{sandbox_snapshot.LOCK_FILE_NAME}*"))


@contextmanager
def _as_pid(pid: int):
    """Claim as if from another process, so two racers in ONE process write
    distinguishable records and a refusal can name the other one rather than
    "whoever we are"."""
    with patch("os.getpid", return_value=pid):
        yield


@contextmanager
def _in_the_open_flock_gap(act, *, every_round: bool = False):
    """Run `act(fd)` between a run's `os.open` and the moment it holds the lock.

    The protocol's only interleavable gap, and the one R2 is about: the
    descriptor exists, nothing is locked yet, and whatever happens here decides
    whether that descriptor is still the file at the path when the lock is
    finally held. A pass-through spy, not a mock — the real `fcntl.flock` runs
    afterwards, so the test observes the service's own verdict.
    """
    real_flock = fcntl.flock
    calls: list[int] = []

    def flock(handle, operation, *args, **kwargs):
        calls.append(operation)
        if operation & fcntl.LOCK_EX and (every_round or len(calls) == 1):
            act(handle)
        return real_flock(handle, operation, *args, **kwargs)

    with patch.object(fcntl, "flock", flock):
        yield calls

    assert calls, "the gap never opened — `fcntl.flock` was not called at all"


# ---------------------------------------------------------------------------
# Descriptor bookkeeping (R3c)
# ---------------------------------------------------------------------------


def _open_fds() -> set[int]:
    """This process's open descriptors, for the leak checks R3c asks for."""
    for path in ("/proc/self/fd", "/dev/fd"):
        if Path(path).is_dir():
            return {int(name) for name in os.listdir(path) if name.isdigit()}
    pytest.skip("no /proc/self/fd or /dev/fd on this platform")


@contextmanager
def _no_descriptor_leaks(what: str):
    """Assert the block closed every descriptor it opened.

    The portable half of the check, and the one that catches the ugly case: a
    leaked descriptor that still HOLDS the flock wedges the directory for the
    rest of this process's life, and nothing in the lock file says so.
    """
    before = _open_fds()
    yield
    leaked = _open_fds() - before - {None}
    assert not leaked, (
        f"R3c: {what} left descriptor(s) {sorted(leaked)} open. A descriptor that still holds "
        f"`fcntl.flock` refuses every later run in this process with no file saying why"
    )


def _flockable(lock: Path) -> bool:
    """Can a fresh descriptor take the lock right now?

    The behavioural companion to `_open_fds`: it answers "is anything in this
    process still holding it", which is the consequence a leaked descriptor has
    rather than its shape.
    """
    handle = os.open(lock, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    finally:
        os.close(handle)
    return True


# ---------------------------------------------------------------------------
# Source-level helpers for the census and the operator-line invariants
# ---------------------------------------------------------------------------

SERVICE_PATH = Path(sandbox_snapshot.__file__)
SERVICE_SOURCE = SERVICE_PATH.read_text()
SERVICE_TREE = ast.parse(SERVICE_SOURCE)


def _service_function(name: str) -> ast.FunctionDef:
    for node in ast.walk(SERVICE_TREE):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} is not a function of {SERVICE_PATH.name}")


def _emitted_text(node: ast.AST) -> list[str]:
    """Every string literal that reaches a line a person reads.

    `_say(…)`, a bare `print(…)` and `SandboxSnapshotError(…)` are the three
    ways this module speaks; f-string parts are collected too, because the
    forbidden words R8 names would most naturally arrive inside one. Docstrings
    and comments are deliberately NOT collected: R8 is about lines this module
    emits, and the module's own prose still has to be able to explain the
    protocol it replaced.
    """
    said: list[str] = []
    for call in [n for n in ast.walk(node) if isinstance(n, ast.Call)]:
        target = call.func
        name = getattr(target, "id", None) or getattr(target, "attr", None)
        if name not in {"_say", "print", "SandboxSnapshotError"}:
            continue
        for part in ast.walk(call):
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                said.append(part.value)
    return said


# ---------------------------------------------------------------------------
# R1 — one holder, by the kernel, for the whole snapshot
# ---------------------------------------------------------------------------


def test_the_claim_returns_a_held_descriptor_and_the_release_takes_it_back(tmp_path, capsys):
    """R1: the claim's product is a held descriptor, and the lock's record is
    the claiming run's, with no sibling name beside it.

    Mutants this kills: (1) a claim that flocks and then closes the descriptor
    before returning (the lock is gone the moment the copy starts, which is the
    whole defect wearing a new primitive); (2) a claim that writes its record
    without truncating, so an abandoned longer record's tail survives and
    `snapshot.lock` names two runs at once.
    """
    into = tmp_path / "sb"
    into.mkdir()
    lock = into / sandbox_snapshot.LOCK_FILE_NAME

    with _no_descriptor_leaks("a claim followed by its release"):
        held = _held(into)
        assert not _flockable(lock), "R1: the descriptor returned must still HOLD the lock"
        record = json.loads(lock.read_text())
        assert record["pid"] == os.getpid(), "the record in the lock is the claiming run's"
        assert record["started_at"], "the record carries when this run started"
        assert _lock_names(into) == [sandbox_snapshot.LOCK_FILE_NAME], "no sibling name"
        sandbox_snapshot._release_lock(held)

    assert not lock.exists(), "the release unlinks the lock it held"
    assert _lock_names(into) == [], "R1: nothing matching snapshot.lock* survives"
    captured = capsys.readouterr()
    assert captured.out == "", "R6: stdout is a bash contract"
    assert captured.err == "", "R9/R10: an uncontended lock is invisible"


def test_an_abandoned_lock_file_is_taken_over_whatever_its_pid_says(tmp_path, capsys):
    """R1 + R5(a): liveness is the kernel's answer, never `os.kill(pid, 0)`.

    The pid in this lock file is THIS PROCESS, which is as alive as a pid can
    be — and nothing holds an advisory lock on the file, so the directory is
    free and the run proceeds. That is the whole of the dropped behaviour: an
    abandoned lock file is taken over whatever its pid says.

    Mutant this kills: `_alive` surviving anywhere in the claim's decision. An
    implementation that still probes the pid refuses here, and a crashed run
    whose pid got recycled wedges the sandbox forever — which is what the pid
    probe was introduced to prevent and what it cannot actually decide.
    """
    into = tmp_path / "sb"
    lock = _abandoned_lock(into, _record(os.getpid()))

    with _no_descriptor_leaks("a takeover"):
        held = _held(into)
        assert json.loads(lock.read_text())["pid"] == os.getpid()
        sandbox_snapshot._release_lock(held)

    captured = capsys.readouterr()
    took_over = [line for line in captured.err.splitlines() if TAKEOVER_MARKER in line]
    assert len(took_over) == 1, f"R9: one takeover line, got {captured.err!r}"
    assert captured.out == ""


@pytest.mark.parametrize("record_names", ["a-live-pid", "a-reaped-pid"])
def test_a_second_claim_on_a_held_lock_is_refused_naming_the_holder(tmp_path, capsys, record_names):
    """R1 + R6 + R8: a run that holds the lock is refused immediately, by name.

    This is what `test_two_runs_reading_one_stale_lock_cannot_both_claim_it`
    became. Two runs can no longer "read one stale lock" and both act on it:
    the file's existence decides nothing, so the only contended case is a
    holder, and the kernel answers in one syscall.

    `record_names` is the half that makes this more than a rename of the old
    test. With a LIVE pid in the record it passes against the retired protocol
    too, because `_alive` happens to agree; with a REAPED one the record says
    "nobody" and the flock says "taken", and only an implementation that asks
    the kernel refuses. The record is a note about who was here, never the
    lock.

    Mutants this kills: (1) a decision still reading the record or probing the
    pid — the reaped case is reclaimed and two runs copy; (2) `LOCK_EX` without
    `LOCK_NB`, which blocks instead of refusing and shows up here as a hang;
    (3) a refusal that names the run being refused rather than the holder.
    """
    into = tmp_path / "sb"
    into.mkdir()
    lock = into / sandbox_snapshot.LOCK_FILE_NAME
    holder = os.getppid() if record_names == "a-live-pid" else _dead_pid()
    assert holder != os.getpid(), "the two runs must be distinguishable in the refusal"

    with _a_real_holder(lock, _record(holder, "2026-12-05T09:08:07")):
        with _no_descriptor_leaks("a refusal"):
            with patch("time.sleep", side_effect=AssertionError("R6: refusal, not waiting")):
                with pytest.raises(SandboxSnapshotError) as refused:
                    sandbox_snapshot._claim_lock(into)

    message = str(refused.value)
    assert _names_pid(message, holder), f"the refusal must name the holder: {message}"
    assert not _names_pid(message, os.getpid()), "never the run being refused"
    assert "another run is already writing" in message
    assert message.rstrip().endswith(str(lock))
    assert json.loads(lock.read_text())["pid"] == holder, "the holder's lock is untouched"
    captured = capsys.readouterr()
    assert captured.out == ""
    assert TAKEOVER_MARKER not in captured.err, "nothing was taken over"


def test_three_claims_interleaved_inside_one_flock_call_leave_exactly_one_holder(tmp_path, capsys):
    """R1, for THREE runs, deterministically — the defect this ticket carries.

    The interleaving lg-carry-product-3071 was filed for, expressed against the
    new protocol. A opens the abandoned lock and, in the gap before A holds
    anything, B claims and C claims. Under the old protocol the equivalent gap
    was between `_reclaim_stale`'s rename-aside and its rename-back, where
    `snapshot.lock` had no name at all and C's publish succeeded: B and C then
    both copied into one `--into`.

    This counts HOLDERS, not writes, which is what makes it survive the wrong
    fixes the deleted repro also ruled out: narrowing the gap leaves a claim
    inside it, and restoring without clobbering leaves C named by a lock B is
    copying under. Only a primitive the kernel holds for the whole of A's
    attempt makes two of the three fail.
    """
    into = tmp_path / "sb"
    lock = _abandoned_lock(into, _record(_dead_pid()))
    outcomes: list[tuple[str, object]] = []

    def claim_as(who: str, pid: int) -> None:
        try:
            with _as_pid(pid):
                outcomes.append((who, sandbox_snapshot._claim_lock(into)))
        except SandboxSnapshotError as exc:
            outcomes.append((who, exc))

    b_pid, c_pid = os.getppid(), os.getppid() + 100_000

    def let_b_and_c_run(_handle: int) -> None:
        assert not _flockable(lock) or True  # nothing holds it yet; A is mid-claim
        claim_as("B", b_pid)
        claim_as("C", c_pid)

    with _in_the_open_flock_gap(let_b_and_c_run):
        claim_as("A", os.getpid())

    held = [(who, got) for who, got in outcomes if not isinstance(got, SandboxSnapshotError)]
    refused = [(who, got) for who, got in outcomes if isinstance(got, SandboxSnapshotError)]
    try:
        assert [who for who, _ in outcomes] == ["B", "C", "A"], outcomes
        assert len(held) == 1, (
            f"TWO LIVE HOLDERS: {[who for who, _ in held]} all returned from _claim_lock, and "
            f"snapshot.lock holds {lock.read_text()!r}. Both would copy into {into}"
        )
        assert held[0][0] == "B", "the run that actually took the lock is the one that holds it"
        assert json.loads(lock.read_text())["pid"] == b_pid, (
            "snapshot.lock names the run that holds the lock, not a record written over it"
        )
        for who, exc in refused:
            assert _names_pid(str(exc), b_pid), f"{who} must name the holder: {exc}"
        assert _lock_names(into) == [sandbox_snapshot.LOCK_FILE_NAME]
    finally:
        for _who, got in held:
            sandbox_snapshot._release_lock(got)

    assert capsys.readouterr().out == ""


def test_the_lock_is_held_for_the_whole_copy_not_just_the_claim(tmp_path, capsys):
    """R1 + R10's in-flight state: the descriptor stays open across the copy.

    "Held for the duration" is the entire fix, and nothing else in this module
    distinguishes it from a claim that takes the lock, writes its record and
    drops it. The probe runs inside the database phase — where the real ~4
    minutes are spent — and asks the kernel, from a fresh descriptor, whether
    the directory is still taken.

    Mutant this kills: `with open(...) as fh: fcntl.flock(fh.fileno(), …)`
    around the write. Every other test in this module passes; this one shows
    the window that reopens the defect.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    into = tmp_path / "sb"
    lock = into / sandbox_snapshot.LOCK_FILE_NAME
    during: list[bool] = []

    def probe_then_copy(target: Path, *, progress=None) -> None:
        during.append(_flockable(lock))
        _fake_main_db(main_db)(target, progress=progress)

    with _env(main_db, None, snapshot=probe_then_copy):
        assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 0

    assert during == [False], (
        "the lock was free DURING the copy: the claim dropped it before the four minutes it "
        "exists to cover, so a second run would start a concurrent copy into the same --into"
    )
    assert not lock.exists(), "and it is released afterwards"
    assert capsys.readouterr().out.splitlines()[0].startswith("# snapshot in ")


# ---------------------------------------------------------------------------
# R2 — the post-acquire identity revalidation is MANDATORY
# ---------------------------------------------------------------------------


def test_a_lock_whose_inode_was_replaced_between_the_open_and_the_flock_is_not_held(
    tmp_path, capsys
):
    """R2: a flock on an inode no longer at the path guards nothing.

    The hazard, verified on this platform: the previous holder unlinks the lock
    between this run's `os.open` and its `fcntl.flock`. The descriptor is then
    an orphan, its flock succeeds (nothing contends for a file with no name),
    and another run holding the FRESH inode's flock at the same path holds a
    lock too. Two holders, one path — the defect in a new disguise, which is
    why the inherited criterion's parenthetical ("an advisory lock retires the
    `(st_dev, st_ino)` comparison") is wrong.

    Mutant this kills: dropping the `os.stat(lock)`-vs-`os.fstat(fd)`
    comparison after the lock is acquired. Without it this run returns a held
    lock while the second run holds the file at the path.
    """
    into = tmp_path / "sb"
    lock = _abandoned_lock(into, _record(_dead_pid()))
    orphan_inode = lock.stat().st_ino
    successor = os.getppid()
    elsewhere: list[int] = []

    def replace_the_inode_under_us(_handle: int) -> None:
        os.unlink(lock)
        handle = os.open(lock, os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.write(handle, _record(successor, "2026-12-05T09:08:07").encode())
        elsewhere.append(handle)

    before = _open_fds()
    try:
        with _in_the_open_flock_gap(replace_the_inode_under_us) as calls:
            with pytest.raises(SandboxSnapshotError) as refused:
                sandbox_snapshot._claim_lock(into)
        leaked = _open_fds() - before - set(elsewhere)
        assert not leaked, (
            f"R2/R3c: the orphan descriptor {sorted(leaked)} was not closed on the "
            f"revalidation mismatch; it holds a lock on an inode nothing can reach"
        )
    finally:
        for handle in elsewhere:
            os.close(handle)

    assert lock.stat().st_ino != orphan_inode, "the fixture replaced the inode"
    assert len(calls) >= 2, (
        "the claim held exactly one flock and returned: it never revalidated, so it is holding "
        "the orphan inode while another run holds the file at the path"
    )
    message = str(refused.value)
    assert _names_pid(message, successor), (
        f"the retry must refuse on the run holding the file at the path: {message}"
    )
    assert message.rstrip().endswith(str(lock))
    assert json.loads(lock.read_text())["pid"] == successor
    assert capsys.readouterr().out == ""


# ---------------------------------------------------------------------------
# R3 — failure discipline across the lock's lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "strerror"),
    [
        (errno.ENOLCK, "No locks available"),
        (errno.EOPNOTSUPP, "Operation not supported"),
        (errno.EACCES, "Permission denied"),
    ],
    ids=["enolck", "eopnotsupp", "eacces"],
)
def test_a_flock_failure_that_is_not_contention_is_a_loud_error(tmp_path, capsys, code, strerror):
    """R3(a): only `BlockingIOError` means another run holds the lock.

    `EOPNOTSUPP` is the realistic one — a filesystem with no advisory locking
    at all — and it is exactly the failure a `except OSError: refuse` would
    turn into "another run is already writing there", sending the operator to
    wait for a run that does not exist. `ENOLCK` and `EACCES` are the same
    mistake with different words.

    Mutants this kills: (1) `except OSError` where `except BlockingIOError`
    belongs; (2) a silent retry of a non-contention failure — the bounded loop
    would spend both attempts and then report "its lock keeps being retaken",
    which is a third wrong diagnosis (no-silent-failures).
    """
    into = tmp_path / "sb"
    into.mkdir()
    lock = into / sandbox_snapshot.LOCK_FILE_NAME
    calls: list[int] = []

    def refuse_to_lock(handle, operation, *args, **kwargs):
        calls.append(operation)
        raise OSError(code, strerror)

    with _no_descriptor_leaks("a loud flock failure"):
        with patch.object(fcntl, "flock", refuse_to_lock):
            with pytest.raises(SandboxSnapshotError) as raised:
                sandbox_snapshot._claim_lock(into)

    message = str(raised.value)
    assert len(calls) == 1, f"R3(a): a loud failure is not retried silently, got {len(calls)}"
    assert strerror in message, f"the message must name what failed: {message}"
    assert message.rstrip().endswith(str(lock)), f"and end in the lock's path: {message}"
    assert "another run is already writing" not in message, (
        "R3(a): a filesystem with no advisory locking is NOT a live holder — telling the "
        "operator to wait for a run that does not exist is the swallow this criterion forbids"
    )
    assert "keeps being retaken" not in message, "nor the exhaustion diagnosis"
    assert capsys.readouterr().out == ""


def test_an_open_failure_on_the_lock_is_a_loud_error(tmp_path, capsys):
    """R3(a), the other syscall: `os.open` fails for reasons that are not contention.

    A read-only `--into`, a directory the operator does not own, a filesystem
    out of inodes. None of them is a holder, and none may arrive as a refusal
    that names one.
    """
    into = tmp_path / "sb"
    into.mkdir()
    lock = into / sandbox_snapshot.LOCK_FILE_NAME
    real_open = os.open

    def refuse_to_open(path, flags, *args, **kwargs):
        if Path(path) == lock and flags & os.O_CREAT:
            raise OSError(errno.EACCES, "Permission denied")
        return real_open(path, flags, *args, **kwargs)

    with _no_descriptor_leaks("a loud open failure"):
        with patch("os.open", refuse_to_open):
            with pytest.raises(SandboxSnapshotError) as raised:
                sandbox_snapshot._claim_lock(into)

    message = str(raised.value)
    assert "Permission denied" in message, f"the message must name what failed: {message}"
    assert message.rstrip().endswith(str(lock))
    assert "another run is already writing" not in message
    assert capsys.readouterr().out == ""


def test_a_loud_claim_failure_does_not_wedge_the_next_run(tmp_path, capsys):
    """R3(a) + R12: the operator's next move after a failure IS a retry.

    The claim opens `snapshot.lock` with `O_CREAT`, so a flock that fails
    afterwards can leave a zero-byte file at the path. Under the advisory
    protocol that file holds no lock and R9 says an empty one is taken over in
    silence — so the retry must succeed, with no line telling anyone to delete
    anything by hand (R11).

    Mutant this kills: a claim whose error path leaves a file the next run
    treats as a holder, which turns one transient `ENOLCK` into a permanently
    refused directory.
    """
    into = tmp_path / "sb"
    into.mkdir()
    lock = into / sandbox_snapshot.LOCK_FILE_NAME

    def refuse_to_lock(handle, operation, *args, **kwargs):
        raise OSError(errno.ENOLCK, "No locks available")

    with patch.object(fcntl, "flock", refuse_to_lock):
        with pytest.raises(SandboxSnapshotError):
            sandbox_snapshot._claim_lock(into)
    capsys.readouterr()

    with _no_descriptor_leaks("the retry after a loud failure"):
        held = _held(into)
        assert json.loads(lock.read_text())["pid"] == os.getpid()
        sandbox_snapshot._release_lock(held)

    captured = capsys.readouterr()
    assert captured.err == "", (
        f"R9/R10: an empty lock file left by a failed claim is taken over in silence, and "
        f"nothing tells the operator to remove a file by hand: {captured.err!r}"
    )
    assert captured.out == ""
    assert _lock_names(into) == []


def test_the_release_unlinks_before_it_closes_the_descriptor(tmp_path, capsys):
    """R3(b): closing first drops the lock while the name still exists.

    The window: this run closes its descriptor, a racer opens the still-named
    file and takes the flock, and this run's `os.unlink` then deletes a LIVE
    holder's lock — the same theft at the other end of the protocol. So the
    order is read, compare, unlink, close, all of it while the lock is still
    held.

    Mutant this kills: `os.close(fd)` before `os.unlink(lock)`. Every other
    release test in this module passes either way; the order is observable only
    from inside the two calls.
    """
    into = tmp_path / "sb"
    into.mkdir()
    lock = into / sandbox_snapshot.LOCK_FILE_NAME
    held = _held(into)
    order: list[str] = []
    real_close, real_unlink = os.close, os.unlink

    def watch_unlink(path, *args, **kwargs):
        if Path(path) == lock:
            order.append("unlink")
        return real_unlink(path, *args, **kwargs)

    def watch_close(handle, *args, **kwargs):
        if handle == held.fd:
            order.append("close")
            order.append("named" if lock.exists() else "gone")
        return real_close(handle, *args, **kwargs)

    with patch("os.unlink", watch_unlink), patch("os.close", watch_close):
        sandbox_snapshot._release_lock(held)

    assert order[: order.index("close") + 1] == ["unlink", "close"], (
        f"R3(b): the lock must be unlinked while this run still holds the flock, got {order}"
    )
    assert "gone" in order, (
        "the lock was still named when the descriptor closed: a racer can take the flock on it "
        "in that window and this run's unlink then deletes a live holder's lock"
    )
    assert not lock.exists()
    assert capsys.readouterr().out == ""


def test_the_release_closes_its_descriptor_even_when_the_unlink_fails(tmp_path, capsys):
    """R3(b) + R3(c): the release must not raise, and must not leak either.

    `_release_lock` runs in `take_snapshot`'s `finally`, so a raise there
    replaces the failure the operator needs to read. The existing AC7 tests
    cover the message; this one covers the descriptor, which is new with the
    advisory protocol: a release that reports its `OSError` and returns without
    closing leaves the directory locked for the rest of the process.
    """
    into = tmp_path / "sb"
    into.mkdir()
    lock = into / sandbox_snapshot.LOCK_FILE_NAME
    real_unlink = os.unlink

    def refuse_to_unlink(path, *args, **kwargs):
        if Path(path) == lock:
            raise OSError(errno.EACCES, "Permission denied")
        return real_unlink(path, *args, **kwargs)

    before = _open_fds()
    held = _held(into)
    with patch("os.unlink", refuse_to_unlink):
        sandbox_snapshot._release_lock(held)  # must not raise

    leaked = _open_fds() - before
    assert not leaked, (
        f"R3(c): the release reported its failure and kept descriptor(s) {sorted(leaked)}; "
        f"the lock file is still there AND still locked, so the next run is refused forever"
    )
    assert lock.exists(), "the unlink failed, so the lock is still there"
    captured = capsys.readouterr()
    assert [ln for ln in captured.err.splitlines() if str(lock) in ln], (
        f"the release's own OSError is reported, not swallowed: {captured.err!r}"
    )
    assert captured.out == ""


def test_no_descriptor_is_left_open_after_a_refusal_or_a_revalidation_retry(tmp_path, capsys):
    """R3(c): every non-returning path in the claim closes its descriptor.

    Both non-returning shapes in one place, because a leak on either has the
    same consequence and neither shows up in any other assertion: the file says
    nothing, the run exits 1 as expected, and the directory is locked by a
    descriptor nothing can name.
    """
    into = tmp_path / "sb"
    into.mkdir()
    lock = into / sandbox_snapshot.LOCK_FILE_NAME

    with _a_real_holder(lock, _record(os.getppid())):
        with _no_descriptor_leaks("a refusal on a live holder"):
            with pytest.raises(SandboxSnapshotError):
                sandbox_snapshot._claim_lock(into)
    capsys.readouterr()

    # Retry exhaustion: the inode is replaced on EVERY round, so every attempt
    # revalidates to a mismatch and the bounded loop runs out.
    lock.write_text(_record(_dead_pid()))
    others: list[int] = []

    def replace_the_inode_every_round(_handle: int) -> None:
        os.unlink(lock)
        handle = os.open(lock, os.O_RDWR | os.O_CREAT, 0o644)
        others.append(handle)

    before = _open_fds()
    try:
        with _in_the_open_flock_gap(replace_the_inode_every_round, every_round=True):
            with pytest.raises(SandboxSnapshotError):
                sandbox_snapshot._claim_lock(into)
        leaked = _open_fds() - before - set(others)
        assert not leaked, f"R3(c): retry exhaustion left descriptor(s) {sorted(leaked)} open"
    finally:
        for handle in others:
            os.close(handle)
    assert capsys.readouterr().out == ""


# ---------------------------------------------------------------------------
# R4 — the retired helpers are DELETED and the ceiling is closed
# ---------------------------------------------------------------------------


def _reaching_files() -> list[Path]:
    """Every file under `server/` that names `sandbox_snapshot` at all.

    The census scope, and NOT "anywhere under server/" as the criterion words
    it. Two of the three retired names are legitimately in use elsewhere in
    this tree: `baxter_chat_run_service._publish_lock` is an unrelated
    `threading.Lock` factory, and `_alive` (word-bounded) appears in
    `doctor_dev_server` and three other test modules. A census over the whole
    tree therefore cannot pass on correct code, while a census over the files
    that can reach this service catches the only thing it is for — a surviving
    caller, or a wrapper keeping a retired helper alive.
    """
    server = Path(__file__).resolve().parents[1]
    here = Path(__file__).resolve()
    # The service itself never names its own module, so it does NOT match the
    # filter below and has to be listed. Found by this stage's break pass: the
    # census passed against the unfixed implementation, which is the one file
    # it exists to look at.
    reaching = [SERVICE_PATH.resolve()]
    reaching += [
        path
        for path in server.rglob("*.py")
        if path.resolve() not in {here, SERVICE_PATH.resolve()}
        and ".venv" not in path.parts
        and "sandbox_snapshot" in path.read_text(errors="ignore")
    ]
    return reaching


@pytest.mark.parametrize("retired", (_DELETED_LOCK_READER, *_RETIRED_HELPERS))
def test_no_reference_to_a_retired_lock_helper_remains(retired):
    """R4(a) (compatibility posture `internal`): retired helpers are DELETED,
    not kept as wrappers.

    A wrapper is what lets the retired protocol survive at a second call site,
    which is the root cause this requirement is about: `_reclaim_stale` kept
    anywhere means the rename-aside/rename-back pair, and so the gap, is still
    reachable. Run by rglob rather than asserted against a list, so a NEW
    caller fails this test instead of quietly becoming a second hole.

    This file is excluded because the names it forbids have to appear in it to
    be forbidden; `_RETIRED_HELPERS` is the one place they survive.
    """
    pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(retired)}(?![A-Za-z0-9_])")
    server = Path(__file__).resolve().parents[1]
    offenders = sorted(
        str(path.relative_to(server))
        for path in _reaching_files()
        if pattern.search(path.read_text(errors="ignore"))
    )
    assert offenders == [], (
        f"{retired} must not survive in any file that reaches sandbox_snapshot: {offenders}"
    )


def test_no_rename_aside_sibling_or_ceiling_marker_remains_in_the_service():
    """R1 + R4(a): `fcntl.flock` at ONE call site, and the non-atomic shape gone.

    The four things the protocol swap has to actually remove, each of which
    would otherwise survive as dead-but-reachable code:

    * `os.rename` — the non-atomic pair. There is no other use of it in this
      module, so its absence is a usable pin rather than a coincidence.
    * the `.stale.` and `.new.` sibling names, which are the publish-and-judge
      protocol's only litter and the reason `_lock_names` had to glob.
    * the `# ceiling:` marker lg-carry-product-2952 left at the rename-back,
      whose named quantity ("3 or more runs starting together on one stale
      lock") is what this ticket closes. A ceiling left behind a fix it
      survives is worse than none: `loregarden_open_claims` enumerates it as
      an open insufficiency forever.
    * a second `fcntl.flock` acquisition site, which would be a second protocol.
    """
    acquisitions = [
        node
        for node in ast.walk(SERVICE_TREE)
        if isinstance(node, ast.Call)
        and getattr(node.func, "attr", None) == "flock"
        and any(isinstance(arg, (ast.Attribute, ast.BinOp, ast.Name)) for arg in node.args[1:2])
    ]
    assert len(acquisitions) == 1, (
        f"R1: `fcntl.flock` must appear at exactly one call site, found {len(acquisitions)}"
    )
    assert "os.rename" not in SERVICE_SOURCE, "the rename-aside/rename-back pair survives"
    for sibling in (".stale.", ".new."):
        assert sibling not in SERVICE_SOURCE, f"the {sibling} sibling name survives"
    assert "# ceiling:" not in SERVICE_SOURCE, (
        "the ceiling marker at the rename-back names this ticket as its upgrade path; it must "
        "go with the shape it described, or it is an open claim against a closed defect"
    )


def test_the_inherited_xfail_repro_is_deleted_rather_than_left_to_report_an_xpass():
    """R4(b): the repro cannot XPASS, so it is removed and its guarantee re-landed.

    Its fixture asserts `hasattr(sandbox_snapshot, "_reclaim_stale")` and that
    its patched hook fired, so once the helper is retired the fixture raises in
    SETUP. Measured on this pytest version, a strict `xfail` ABSORBS a setup
    failure (reported XFAIL, not ERROR), so the repro would not merely fail to
    report the fix — it would stay quietly green forever while proving nothing.

    The guarantee it carried is re-landed as
    `test_three_claims_interleaved_inside_one_flock_call_leave_exactly_one_holder`
    and `test_only_the_run_whose_publish_won_holds_the_snapshot_lock` above.
    """
    repros = Path(__file__).resolve().parents[1] / "tests" / "test_open_defect_repros.py"
    source = repros.read_text()
    assert "lg-carry-product-3071" not in source, (
        "the repro, its fixture or its comment block survives in test_open_defect_repros.py"
    )
    assert "_ThreeRacers" not in source
    assert "three_racers_on_one_stale_lock" not in source


def test_the_lock_reader_stays_a_module_level_single_descriptor_seam():
    """R4(a): `_lock_file` STAYS, and stays module-level.

    It is not part of what this ticket retires. `_release_lock` needs the
    record and that file's identity from ONE descriptor — a record read by one
    syscall and an identity taken by another describe two different files
    whenever a racer replaces the lock between them — and the AC7 read-failure
    test below drives it by refusing `O_RDONLY`, which is only possible while
    it is a named function doing its own `os.open`.
    """
    assert hasattr(sandbox_snapshot, LOCK_READER_NAME), (
        f"the release's seam is missing: the lock read must stay a module-level "
        f"`{LOCK_READER_NAME}(lock)` returning the record together with the file's "
        f"(st_dev, st_ino) from ONE descriptor (R4a)"
    )
    reader = _service_function(LOCK_READER_NAME)
    opens = [
        node
        for node in ast.walk(reader)
        if isinstance(node, ast.Call) and getattr(node.func, "attr", None) == "open"
    ]
    assert len(opens) == 1, (
        f"one descriptor, not {len(opens)}: the identity would not be the record's"
    )
    assert "fstat" in ast.get_source_segment(SERVICE_SOURCE, reader), (
        "the identity must come from the descriptor the record was read through, not from a "
        "second `os.stat` of the path"
    )


# ---------------------------------------------------------------------------
# R9 — the takeover line, and when it is silent
# ---------------------------------------------------------------------------


def test_the_takeover_line_is_verbatim_when_the_abandoned_file_named_a_run(tmp_path, capsys):
    """R9: the takeover line, word for word, and nothing it cannot know.

    The retired wording was "reclaimed a snapshot lock whose holder (pid …) is
    no longer running". This code no longer probes the pid and never could know
    that, so the line says what it does know: the lock was taken, nothing held
    it, and this is who was here.
    """
    into = tmp_path / "sb"
    previous = _dead_pid()
    lock = _abandoned_lock(into, _record(previous, "2026-12-07T10:11:12"))

    held = _held(into)
    sandbox_snapshot._release_lock(held)

    captured = capsys.readouterr()
    expected = (
        f"{TAKEOVER_PREFIX} that nothing holds, left by pid {previous}, "
        f"started 2026-12-07T10:11:12: {lock}"
    )
    lines = captured.err.splitlines()
    assert expected in lines, f"R9's line, verbatim. stderr was:\n{captured.err}"
    assert lines.count(expected) == 1, "one line, not one per phase"
    assert not [cmd for cmd in _sanctioned(into) if cmd in expected], (
        "R7: the takeover line offers no command at all — this run proceeds"
    )
    assert "FAILED" not in expected
    assert expected.rstrip().endswith(str(lock))
    assert captured.out == ""


@pytest.mark.parametrize(
    "payload",
    ["not json at all", "{}", json.dumps({"pid": 0}), json.dumps({"pid": -1})],
    ids=["not-json", "no-pid", "pid-zero", "pid-negative"],
)
def test_an_abandoned_lock_with_no_readable_record_is_taken_over_as_an_unnamed_holder(
    tmp_path, capsys, payload
):
    """R9's second substitution + R12: a file nobody can interpret is still a
    file, the run lands, and the operator is told in one line.

    `pid: 0` and `pid: -1` are the boundary `_LockRecord.pid`'s `Field(gt=0)`
    refuses; they must land on "no readable record", not on a `ValidationError`
    escaping as the operator's whole diagnosis. Driven through the CLI so the
    line is observed where `scripts/sandbox.sh` observes it.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    into = tmp_path / "sb"
    lock = _abandoned_lock(into, payload)

    with _env(main_db, None):
        assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 0

    captured = capsys.readouterr()
    assert (into / "loregarden.db").is_file(), "the database lands"
    expected = f"{TAKEOVER_PREFIX} that nothing holds, left by an unnamed holder: {lock}"
    assert expected in captured.err.splitlines(), f"R9, verbatim. stderr was:\n{captured.err}"
    assert "ValidationError" not in captured.err
    assert captured.out.splitlines()[0].startswith("# snapshot in ")
    assert _lock_names(into) == [], "the run released its own lock"


@pytest.mark.parametrize("state", ["absent", "empty"])
def test_an_absent_or_empty_lock_file_says_nothing_at_all(tmp_path, capsys, state):
    """R9 + R10: an uncontended lock is invisible, and so is an empty file.

    The ordinary first run creates `snapshot.lock` silently, and a zero-byte
    one left by a claim that died between its `os.open` and its record write is
    not a recovery worth narrating either. ZERO OUTPUT is the decided copy for
    both, stated deliberately rather than left unspecified: a reassuring line
    added here fails this criterion.

    Mutant this kills: a takeover line emitted whenever the file already
    existed, which puts a recovery note on every `task sandbox` whose previous
    run was interrupted before it wrote anything.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    into = tmp_path / "sb"
    if state == "empty":
        _abandoned_lock(into, "")

    with _env(main_db, None):
        assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 0

    captured = capsys.readouterr()
    assert TAKEOVER_MARKER not in captured.err, (
        f"R9: nothing is printed for an {state} lock file. stderr was:\n{captured.err}"
    )
    assert "snapshot.lock" not in captured.err, (
        f"R10: the lock is invisible when nothing contends for it: {captured.err!r}"
    )
    assert (into / "loregarden.db").is_file()


# ---------------------------------------------------------------------------
# R8 — the live-holder refusal copy, verbatim
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("names_itself", [True, False], ids=["named", "unnamed"])
def test_the_live_holder_refusal_is_verbatim_for_both_substitutions(tmp_path, capsys, names_itself):
    """R8: the refusal, word for word, with the clause that became false DELETED.

    "if that process is gone, remove its lock" cannot survive the protocol
    swap: under an advisory lock a gone process releases automatically, so the
    sentence is false — and acting on it deletes a LIVE holder's lock and
    reopens this ticket's own defect, on a volume with 6.4 GiB free where a
    second concurrent ~3.3 GB copy does not fit.

    `names_itself=False` is a holder that has taken the lock and not yet
    written its record. It is refused with the same line: the lock is the lock,
    never the record. An implementation that reads the record first and treats
    an unreadable one as "free" hands the directory to a second copy.
    """
    into = tmp_path / "sb"
    into.mkdir()
    lock = into / sandbox_snapshot.LOCK_FILE_NAME
    holder = os.getppid()
    started = "2026-12-05T09:08:07"
    payload = _record(holder, started) if names_itself else None
    who = (
        f"pid {holder} started at {started}"
        if names_itself
        else "an unnamed holder: it holds the lock but has not yet written its record"
    )

    with _a_real_holder(lock, payload):
        with pytest.raises(SandboxSnapshotError) as refused:
            sandbox_snapshot._claim_lock(into)

    assert str(refused.value) == (
        f"refusing to snapshot into {into}: another run is already writing there, {who}. "
        f"Wait for it, or re-run with `task sandbox -- --keep` to reuse the snapshot it "
        f"leaves: {lock}"
    ), f"R8's line, verbatim. Got:\n{refused.value}"
    assert "remove its lock" not in str(refused.value), (
        "the deleted clause: under an advisory lock, acting on it deletes a live holder's lock"
    )
    assert capsys.readouterr().out == ""


def test_no_line_this_module_emits_claims_a_process_is_gone_dead_or_stale():
    """R8: this code never probes a pid, so no line it emits may say one is gone.

    Over the string literals that reach `_say`, a bare `print` and
    `SandboxSnapshotError` — f-string parts included, because that is where
    such a word would most naturally arrive. Docstrings and comments are NOT
    collected: the module's prose still has to be able to explain the protocol
    it replaced, and R8 is about what the operator reads.

    Mutant this kills: the retired wording surviving on one of the three lines,
    which sends the operator to delete a file that a live holder is using.
    """
    said = _emitted_text(SERVICE_TREE)
    assert said, "no operator line found at all — the collector is looking in the wrong place"
    offenders = [
        (word, text)
        for text in said
        for word in FORBIDDEN_LIVENESS_WORDS
        if re.search(rf"(?<![A-Za-z]){re.escape(word)}(?![A-Za-z])", text)
    ]
    assert offenders == [], (
        f"R8: a line asserting a process's liveness, which this code cannot know: {offenders}"
    )


# ---------------------------------------------------------------------------
# R6, R10, R12 — refusal not waiting, zero new output, stdout as a bash contract
# ---------------------------------------------------------------------------


def test_the_claim_makes_no_more_than_two_attempts_and_then_refuses(tmp_path, capsys):
    """R6 + R3(c): the bounded retry survives the protocol swap; nothing waits.

    This is what `test_an_identity_mismatch_every_round_raises_and_still_leaves
    _no_aside_file` became. Replacing the inode on EVERY round makes every
    attempt revalidate to a mismatch, which exhausts `for _ in range(2)` and
    raises with the inherited "keeps being retaken" refusal. The aside file the
    old test counted does not exist any more; the attempt count and the
    refusal's shape do.

    Mutants this kills: (1) an unbounded `while True` retry, which turns a
    pathological directory into a spin instead of a refusal; (2) a retry that
    waits between attempts, which R6 forbids outright (no timeout, no queue).
    """
    into = tmp_path / "sb"
    lock = _abandoned_lock(into, _record(_dead_pid()))
    others: list[int] = []
    attempts: list[int] = []
    real_open = os.open

    def count_opens(path, flags, *args, **kwargs):
        if Path(path) == lock and flags & os.O_CREAT:
            attempts.append(flags)
        return real_open(path, flags, *args, **kwargs)

    def replace_the_inode_every_round(_handle: int) -> None:
        os.unlink(lock)
        others.append(real_open(lock, os.O_RDWR | os.O_CREAT, 0o644))

    try:
        with patch("os.open", count_opens):
            with patch("time.sleep", side_effect=AssertionError("R6: refusal, not waiting")):
                with _in_the_open_flock_gap(replace_the_inode_every_round, every_round=True):
                    with pytest.raises(SandboxSnapshotError) as refused:
                        sandbox_snapshot._claim_lock(into)
    finally:
        for handle in others:
            os.close(handle)

    assert len(attempts) == 2, f"R6: at most two attempts, got {len(attempts)}"
    message = str(refused.value)
    assert "keeps being retaken" in message, f"the inherited exhaustion line: {message}"
    assert message.rstrip().endswith(str(lock))
    named = [cmd for cmd in _sanctioned(into) if cmd in message]
    assert len(named) == 1, f"R12: at most one command, got {named}"
    assert capsys.readouterr().out == ""


def test_the_claim_prints_at_most_one_line_and_only_on_a_takeover():
    """R10: zero new output for loading and empty, pinned at the source.

    `_claim_lock` is `take_snapshot`'s first statement, so anything it prints
    arrives before the operator has any verdict. `fcntl.flock(LOCK_NB)` answers
    in well under 200 ms, so the decided copy for the loading state is nothing
    at all — no spinner, no "checking the snapshot lock…" line — and the same
    for an absent lock file.

    Behavioural tests above cover the two states; this one covers the SHAPE,
    because a line added on a path those tests do not reach (the retry, the
    revalidation mismatch) would pass all of them and still put noise before
    the verdict.
    """
    claim = _service_function("_claim_lock")
    spoken = [
        node
        for node in ast.walk(claim)
        if isinstance(node, ast.Call)
        and (getattr(node.func, "id", None) or getattr(node.func, "attr", None))
        in {"_say", "print"}
    ]
    assert len(spoken) == 1, (
        f"R10: the claim emits exactly one line — R9's takeover line — and nothing else. "
        f"Found {len(spoken)} `_say`/`print` call sites in `_claim_lock`"
    )
    assert TAKEOVER_MARKER in (ast.get_source_segment(SERVICE_SOURCE, spoken[0]) or ""), (
        "the one line the claim emits must be R9's takeover line"
    )


def test_a_refusal_touches_no_file_in_into_and_removes_nothing(tmp_path, capsys):
    """R12: the operator's work survives a refusal, because nothing was written.

    The refusal is the command's exit, so there is no retry affordance to
    print and nothing to dismiss; what has to hold is that the directory is
    exactly as it was. A draft file is placed in `--into` to make that
    observable rather than assumed.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    into = tmp_path / "sb"
    into.mkdir(parents=True)
    draft = into / "notes.md"
    draft.write_text("the operator's own file")
    lock = into / sandbox_snapshot.LOCK_FILE_NAME

    with _a_real_holder(lock, _record(os.getppid())):
        with _env(main_db, None):
            assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 1
        assert draft.read_text() == "the operator's own file", "a refusal removes nothing"
        assert sorted(p.name for p in into.iterdir()) == sorted(
            [sandbox_snapshot.LOCK_FILE_NAME, "notes.md"]
        ), "a refusal wrote a file into the operator's directory"

    captured = capsys.readouterr()
    assert captured.out == "", "R6/R12: stdout is sourced by scripts/sandbox.sh"
    assert not (into / "loregarden.db").exists(), "it refuses BEFORE spending the copy"


def test_every_line_the_lock_emits_ends_in_the_lock_path_and_offers_at_most_one_command(
    tmp_path, capsys
):
    """R6 + R12, swept over every line this protocol can emit in one run.

    Each invariant is asserted on its own line elsewhere; this sweep is what
    catches a line nobody wrote a test for. Three scenarios, chosen because
    they are the three shapes: a takeover (informational), a refusal (a
    failure) and a release that could not clear the lock.
    """
    into = tmp_path / "sb"
    into.mkdir()
    lock = into / sandbox_snapshot.LOCK_FILE_NAME
    lines: list[str] = []

    _abandoned_lock(into, _record(_dead_pid()))
    held = _held(into)
    real_unlink = os.unlink

    def refuse_to_unlink(path, *args, **kwargs):
        if Path(path) == lock:
            raise OSError(errno.EACCES, "Permission denied")
        return real_unlink(path, *args, **kwargs)

    with patch("os.unlink", refuse_to_unlink):
        sandbox_snapshot._release_lock(held)
    lines.extend(capsys.readouterr().err.splitlines())

    with _a_real_holder(lock, _record(os.getppid())):
        with pytest.raises(SandboxSnapshotError) as refused:
            sandbox_snapshot._claim_lock(into)
    lines.append(str(refused.value))
    lines.extend(capsys.readouterr().err.splitlines())

    assert len(lines) >= 3, f"the sweep collected too little to be a sweep: {lines}"
    sanctioned = _sanctioned(into)
    for line in lines:
        assert line.rstrip().endswith(str(lock)), f"must end in the lock's path: {line!r}"
        named = [cmd for cmd in sanctioned if cmd in line]
        assert len(named) <= 1, f"R12: at most one command, got {named} in {line!r}"
        if "FAILED" in line:
            assert len(named) == 1, f"a FAILED line names exactly one command: {line!r}"
        for word in FORBIDDEN_LIVENESS_WORDS:
            assert not re.search(rf"(?<![A-Za-z]){re.escape(word)}(?![A-Za-z])", line), (
                f"R8: {word!r} asserts a liveness this code never probes: {line!r}"
            )
    assert capsys.readouterr().out == ""


# ---------------------------------------------------------------------------
# R5 — the release, unchanged in what it promises and keyed to the file it held
# ---------------------------------------------------------------------------


def _steal_the_lock_during_the_database_phase(source: Path | None, lock: Path, pid_payload: str):
    """A `snapshot_database` stand-in that replaces the lock with another run's.

    `snapshot_database` is the boundary every test in this module already
    patches, and it runs inside `take_snapshot`'s `try`, so this puts a foreign
    lock at the path exactly where the release needs it: in place by the time
    the `finally` runs.

    It unlinks and then writes, so the file at the path afterwards is a NEW
    INODE. That is what the release's `(st_dev, st_ino)` comparison sees, and
    it is why these two tests keep their verbatim lines across the protocol
    swap: the decision that changed is which fact makes the file foreign (the
    identity of the descriptor this run held, rather than the pid in the
    record), not what the operator is told about it.
    """
    inner = _fake_main_db(source) if source is not None else None

    def snapshot(target: Path, *, progress=None) -> None:
        lock.unlink()
        lock.write_text(pid_payload)
        if inner is not None:
            inner(target, progress=progress)

    return snapshot


@pytest.mark.parametrize("holder", ["live", "dead"])
def test_a_lock_that_now_names_another_run_is_left_in_place_and_said_so(tmp_path, capsys, holder):
    """R5: the release removes only the file this run actually held.

    A first run exiting cannot remove a lock another run now owns — the second
    instance of lg-carry-product-2952's root cause, since a bare
    `lock.unlink(missing_ok=True)` removes whatever file is at the path.

    `holder` is parametrized over a live and a reaped foreign pid on purpose:
    the release compares the file it held, and it does not probe liveness. An
    implementation that reached for a liveness check here would unlink the
    reaped-pid case and strand the same defect for a crashed-then-recycled pid
    — which is the behaviour R5(a) drops from the CLAIM and never adds to the
    release.

    The line is asserted word-for-word, and `_say` cannot render it — it
    unconditionally interpolates a `SnapshotPhase`, and this fact belongs to
    neither copy. It is emitted like `CLEANUP_LINE_PREFIX`, as a bare stderr
    `print`.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    into = tmp_path / "sb"
    into.mkdir(parents=True)
    lock = into / sandbox_snapshot.LOCK_FILE_NAME
    other = os.getppid() if holder == "live" else _dead_pid()
    assert other != os.getpid()
    payload = _record(other, "2026-12-05T09:08:07")

    with _env(
        main_db, None, snapshot=_steal_the_lock_during_the_database_phase(main_db, lock, payload)
    ):
        assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 0

    captured = capsys.readouterr()
    assert lock.exists(), "a lock this run did not write is not removed"
    assert json.loads(lock.read_text())["pid"] == other, "it still names the other run"

    expected = (
        f"sandbox: left the snapshot lock in place because it now names pid {other}, "
        f"not this run (pid {os.getpid()}): {lock}"
    )
    lines = captured.err.splitlines()
    assert expected in lines, f"R5's line, verbatim. stderr was:\n{captured.err}"
    assert lines.count(expected) == 1, "one line, not one per phase"
    assert "FAILED" not in expected
    assert not [cmd for cmd in _sanctioned(into) if cmd in expected], (
        "informational, not a failure: it names no sanctioned command"
    )
    assert expected.rstrip().endswith(str(lock))
    assert captured.out.splitlines()[0].startswith("# snapshot in "), "stdout stays sourceable"
    assert _flockable(lock), (
        "R3(c): the release let go of a file it did not hold, but kept its descriptor — the "
        "directory is still locked by this process with nothing on disk saying so"
    )


def test_a_release_leaves_a_lock_whose_record_it_cannot_interpret(tmp_path, capsys):
    """R5's other half: an uninterpretable record also leaves the file.

    Mutant this kills: `record is None -> unlink`. A lock nobody can interpret
    at release time is not this run's lock — this run wrote a parsable one
    through a descriptor whose identity it still has — so removing it is the
    same theft the comparison exists to stop.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    into = tmp_path / "sb"
    into.mkdir(parents=True)
    lock = into / sandbox_snapshot.LOCK_FILE_NAME

    with _env(
        main_db,
        None,
        snapshot=_steal_the_lock_during_the_database_phase(main_db, lock, "not json at all"),
    ):
        assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 0

    captured = capsys.readouterr()
    assert lock.exists(), "a lock this run did not write is not removed"
    assert lock.read_text() == "not json at all", "a record it cannot read is not its own lock"
    said = [line for line in captured.err.splitlines() if str(lock) in line]
    assert said, f"a lock left behind with nothing else to tell the operator: {captured.err}"
    assert "an unnamed holder" in said[0], said[0]
    assert captured.out.splitlines()[0].startswith("# snapshot in ")


def test_a_lock_this_run_owns_or_that_is_already_gone_is_released_silently(tmp_path, capsys):
    """R5 + R9's two silent cases: there is nothing left behind to report.

    Mutant this kills: a release that says its line unconditionally, which
    would put a lock note on every single `task sandbox` — and, on the
    already-gone path, on a run whose lock was removed under it.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    owned = tmp_path / "owned"
    with _env(main_db, None):
        assert cli_main(["sandbox", "snapshot", "--into", str(owned)]) == 0
    err = capsys.readouterr().err
    assert not (owned / sandbox_snapshot.LOCK_FILE_NAME).exists()
    assert "left the snapshot lock" not in err, f"the owned release stays silent: {err}"

    gone = tmp_path / "gone"
    gone.mkdir(parents=True)
    lock = gone / sandbox_snapshot.LOCK_FILE_NAME

    def vanish(target: Path, *, progress=None) -> None:
        lock.unlink()
        _fake_main_db(main_db)(target, progress=progress)

    with _env(main_db, None, snapshot=vanish):
        assert cli_main(["sandbox", "snapshot", "--into", str(gone)]) == 0
    err = capsys.readouterr().err
    assert "left the snapshot lock" not in err, f"the already-gone release stays silent: {err}"
    assert "Error" not in err, f"an absent lock is not a failure: {err}"
    assert _flockable(lock), "R3(c): the descriptor is closed even when the file is gone"


def test_a_release_that_cannot_unlink_reports_it_and_does_not_mask_the_real_failure(
    tmp_path, capsys
):
    """R3(b) + R5: the release runs in a `finally`, so an exception there
    replaces the real `SandboxSnapshotError` and a torn database reaches the
    operator as a lock error.

    Mutants this kills: (1) an unguarded `os.unlink` in the `finally` — the
    operator is told about permissions on a lock file and never about the torn
    database; (2) a bare `except OSError: pass` — the lock is silently stranded
    and the next run is refused by it with nothing in the log saying why.
    """
    into = tmp_path / "sb"
    lock = into / sandbox_snapshot.LOCK_FILE_NAME
    real_unlink = os.unlink

    def refuse_to_unlink(path, *args, **kwargs):
        if Path(path) == lock:
            raise OSError(13, "Permission denied")
        return real_unlink(path, *args, **kwargs)

    with _env(None, None, snapshot=_raising_main_db(sqlite3.DatabaseError("torn"))):
        with patch("os.unlink", refuse_to_unlink):
            assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 1

    captured = capsys.readouterr()
    rendered = [ln for ln in captured.err.splitlines() if ln.startswith("SandboxSnapshotError:")]
    assert len(rendered) == 1, captured.err
    assert "torn" in rendered[0], f"the database phase is what reaches the operator: {rendered[0]}"
    assert "Permission denied" not in rendered[0], "the release must not become the outcome"
    named = [
        ln
        for ln in captured.err.splitlines()
        if str(lock) in ln and "Permission denied" in ln and not ln.startswith("SandboxSnapshot")
    ]
    assert named, f"the release's own OSError is reported, not swallowed: {captured.err}"
    assert lock.exists(), "the unlink failed, so the lock is still there — and said to be"
    assert captured.out == "", "stdout carries nothing on a failed run"
    assert _flockable(lock), "R3(c): and the descriptor is closed even so"


def test_a_release_that_cannot_read_the_lock_reports_it_and_leaves_it_named(tmp_path, capsys):
    """R4(a): `_lock_file`'s read failure, which is why that helper STAYS.

    `_release_lock` reads the record through the module's lock reader, whose
    `os.open` failure is indistinguishable, at the call site, from "the file is
    gone" — so a lock this run cannot open would be treated as nothing left
    behind and reported nowhere. It IS left behind.

    Only `O_RDONLY` is refused, so the claim's own `O_RDWR | O_CREAT` open
    still succeeds and the failure is isolated to the release's read. That
    isolation is only possible while the read is its own named function doing
    its own `os.open`, which is the seam this criterion keeps.
    """
    into = tmp_path / "sb"
    lock = into / sandbox_snapshot.LOCK_FILE_NAME
    real_open = os.open

    def refuse_to_read(path, flags, *args, **kwargs):
        if flags == os.O_RDONLY and Path(path) == lock:
            raise OSError(13, "Permission denied")
        return real_open(path, flags, *args, **kwargs)

    with _env(None, None, snapshot=_raising_main_db(sqlite3.DatabaseError("torn"))):
        with patch("os.open", refuse_to_read):
            assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 1

    captured = capsys.readouterr()
    rendered = [ln for ln in captured.err.splitlines() if ln.startswith("SandboxSnapshotError:")]
    assert len(rendered) == 1, captured.err
    assert "torn" in rendered[0], f"the database phase is what reaches the operator: {rendered[0]}"
    assert lock.exists(), "the lock could not be read, so it was never unlinked"
    named = [
        ln
        for ln in captured.err.splitlines()
        if str(lock) in ln and not ln.startswith("SandboxSnapshot")
    ]
    assert named, (
        f"a lock left behind unreadable is left behind SILENTLY: nothing on stderr names "
        f"{lock}, so the next run is refused by it with no line saying why. stderr was:\n"
        f"{captured.err}"
    )
    assert _flockable(lock), "R3(c): the descriptor is closed on the read-failure path too"


# ---------------------------------------------------------------------------
# R11 — the interrupt contract
# ---------------------------------------------------------------------------


def test_a_keyboard_interrupt_during_the_copy_leaves_no_lock(tmp_path, capsys):
    """R11: Ctrl-C must not leave a lock behind.

    `take_snapshot`'s `finally` runs on a `KeyboardInterrupt` exactly as it
    does on a `SandboxSnapshotError` — which is only true while the release is
    in a `finally` and not at the end of the happy path. The partial-copy
    cleanup line is unchanged by this ticket and is asserted to still be there,
    so a release that swallowed the interrupt would be visible.
    """
    into = tmp_path / "sb"
    lock = into / sandbox_snapshot.LOCK_FILE_NAME

    with _env(
        None,
        None,
        snapshot=_raising_main_db(KeyboardInterrupt(), partial_bytes=2048),
    ):
        with pytest.raises(KeyboardInterrupt):
            sandbox_snapshot.take_snapshot(into)

    captured = capsys.readouterr()
    assert not lock.exists(), (
        "a Ctrl-C left the lock at the path; the next run is refused by a file whose holder "
        "no longer exists, and R11 promises the operator never has to delete one by hand"
    )
    assert _lock_names(into) == []
    assert sandbox_snapshot.CLEANUP_LINE_PREFIX in captured.err, (
        "the existing partial-copy cleanup line is unchanged"
    )
    assert captured.out == ""


def _hold_in_a_real_process(into_str: str, ready) -> None:
    """Claim in a real child and hold, so the parent can kill it mid-hold.

    The hold is a bare `time.sleep` and NOT a `multiprocessing.Event.wait`,
    which is how this test first hung: a process `SIGKILL`ed while waiting on
    an Event dies owning that Event's internal condition, and the parent's
    `set()` then blocks forever on a sleeper that will never wake. Nothing here
    needs a handshake back — the parent kills the child when it is done with
    it, which is the point of the test.
    """
    from loregarden.services import sandbox_snapshot as service

    try:
        held = service._claim_lock(Path(into_str))
    except BaseException as exc:  # noqa: BLE001 - reported to the parent, never swallowed
        ready.put(("error", os.getpid(), repr(exc)))
        return
    ready.put(("won", os.getpid(), str(getattr(held, "path", ""))))
    time.sleep(30)  # the four-minute copy: the holder is still writing


def test_a_sigkilled_holder_releases_the_lock_to_the_next_run(tmp_path, capsys):
    """R11: the kernel releases the flock on process death, so nothing has to
    be deleted by hand.

    This is the property that makes manual recovery unnecessary, and the reason
    R8 forbids the "remove its lock" clause. It cannot be driven in-process: a
    `SIGKILL`ed holder is the only way to produce a lock file whose flock is
    gone but whose record is intact, which is the exact state the takeover line
    describes.
    """
    into = tmp_path / "sb"
    into.mkdir(parents=True)
    lock = into / sandbox_snapshot.LOCK_FILE_NAME
    ctx = multiprocessing.get_context("fork")
    ready = ctx.Queue()
    holder = ctx.Process(target=_hold_in_a_real_process, args=(str(into), ready))
    holder.start()
    try:
        kind, child_pid, detail = ready.get(timeout=30)
        assert kind == "won", f"the child could not take the lock: {detail}"
        assert json.loads(lock.read_text())["pid"] == child_pid
        with pytest.raises(SandboxSnapshotError) as refused:
            sandbox_snapshot._claim_lock(into)
        assert _names_pid(str(refused.value), child_pid), "a live holder is refused"
        os.kill(child_pid, signal.SIGKILL)
    finally:
        if holder.is_alive():
            holder.kill()
        holder.join(timeout=30)
    assert holder.exitcode is not None, "the holder is gone"
    capsys.readouterr()

    held = _held(into)
    try:
        assert json.loads(lock.read_text())["pid"] == os.getpid(), (
            "the next run takes over a lock the kernel released when its holder died"
        )
    finally:
        sandbox_snapshot._release_lock(held)

    captured = capsys.readouterr()
    took_over = [line for line in captured.err.splitlines() if TAKEOVER_MARKER in line]
    assert len(took_over) == 1, f"R9's takeover line, once: {captured.err!r}"
    assert f"left by pid {child_pid}" in took_over[0], took_over[0]
    assert captured.out == ""


# ---------------------------------------------------------------------------
# R1 — the same guarantee, driven by real child processes
# ---------------------------------------------------------------------------


def _claim_in_a_real_process(into_str: str, barrier, outcome, release) -> None:
    """One real `sandbox snapshot` run's claim, started in step with the others.

    Child processes, not a patched seam: the window this opens is between two
    syscalls of the winner's own claim, so no interleaving driven from inside a
    single process can reach it.

    The winner holds until the parent has every answer (`release`), as a real
    run holds for its four-minute copy. Under the retired protocol it mattered
    that it held rather than exiting, because a reaped winner's pid stopped
    answering `os.kill(pid, 0)` and a late loser then found a genuinely stale
    lock and "won" too (lg-carry-product-3109). Under an advisory lock the hold
    matters for a simpler reason: when the process ends the kernel hands the
    lock to the next run, which is correct and is not what this test is about.
    """
    from loregarden.services import sandbox_snapshot as service

    barrier.wait()
    try:
        held = service._claim_lock(Path(into_str))
    except SandboxSnapshotError as exc:
        outcome.put(("refused", os.getpid(), str(exc)))
        return
    except BaseException as exc:  # noqa: BLE001 - reported to the parent, never swallowed
        outcome.put(("error", os.getpid(), repr(exc)))
        return
    outcome.put(("won", os.getpid(), str(getattr(held, "path", ""))))
    release.wait(timeout=60)


def _names_only_the_holder(message: str, winner: int, abandoned: int, losers: set[int]) -> bool:
    """Is this refusal honest about who holds the lock?

    What the protocol guarantees, and what it cannot. The lock is taken by one
    syscall and the record is written by the next, so a run refused in between
    reads whatever is at offset 0: the holder's record once it lands, an empty
    file (R8's "an unnamed holder") while the holder is clearing it, or — in a
    window the service closes to two syscalls and documents at
    `_take_over_the_note` — the abandoned note the holder is about to erase. No
    POSIX call ties a write to a lock acquisition, so all three are correct.

    What would be a defect, and is what this checks: a refusal naming a run
    that LOST. That would mean a loser's own record reached `snapshot.lock`,
    which is the two-live-holders state this ticket exists to close.
    """
    named = {int(found) for found in re.findall(r"\bpid (\d+)\b", message)}
    if named & (losers - {winner}):
        return False
    return named <= {winner, abandoned}


def _race_one_abandoned_lock(into: Path, racers: int):
    """`racers` real runs, released together onto one abandoned lock file."""
    shutil.rmtree(into, ignore_errors=True)
    into.mkdir(parents=True)
    lock = into / sandbox_snapshot.LOCK_FILE_NAME
    abandoned = _dead_pid()
    lock.write_text(_record(abandoned))
    ctx = multiprocessing.get_context("fork")
    barrier, outcome, release = ctx.Barrier(racers), ctx.Queue(), ctx.Event()
    started = [
        ctx.Process(target=_claim_in_a_real_process, args=(str(into), barrier, outcome, release))
        for _ in range(racers)
    ]
    for racer in started:
        racer.start()
    try:
        results = [outcome.get(timeout=60) for _ in started]
    finally:
        release.set()
    for racer in started:
        racer.join(timeout=60)
    return results, lock, abandoned


@pytest.mark.parametrize("racers", [2, 3, 8])
def test_only_the_run_whose_publish_won_holds_the_snapshot_lock(tmp_path, racers):
    """R1, for ANY number of runs starting together on one abandoned lock.

    The prevention test for lg-carry-product-3071, and the one the deleted
    xfail repro was standing in for. `racers=2` is the case
    lg-carry-product-2952 proved; 3 and 8 are the ones AC5's rename-back left
    open, where the measured rate of two live holders was 0 of 60 at 3 and 4 of
    180 at 8 — low enough that a single round proves nothing either way, which
    is why the result below is accumulated over rounds and reported whole.

    What fails under the retired protocol: `snapshot.lock` afterwards does not
    hold the single winner's pid (a loser's rename-back put an earlier record
    back over it), or two runs return from `_claim_lock`, or a loser's refusal
    names a run that is not the holder.

    A correct fix makes every round hold rather than most of them: the kernel
    answers one claim and refuses the rest, with no window in between.
    """
    into = tmp_path / "sb"
    broken: list[str] = []
    rounds = 4
    for round_number in range(rounds):
        results, lock, abandoned = _race_one_abandoned_lock(into, racers)
        assert [r for r in results if r[0] == "error"] == [], results
        winners = [pid for kind, pid, _ in results if kind == "won"]
        refusals = [message for kind, _, message in results if kind == "refused"]
        record = json.loads(lock.read_text()) if lock.exists() else None
        held_pid = record["pid"] if record else None
        litter = _lock_names(into)
        losers = {pid for kind, pid, _ in results if kind == "refused"}
        if (
            len(winners) != 1
            or held_pid != winners[0]
            or len(refusals) != racers - 1
            or not all(_names_only_the_holder(m, winners[0], abandoned, losers) for m in refusals)
            or litter != [sandbox_snapshot.LOCK_FILE_NAME]
        ):
            broken.append(
                f"round {round_number}: winners={winners} snapshot.lock names={held_pid} "
                f"names matching snapshot.lock*={litter} refusals={refusals}"
            )
    assert not broken, (
        f"more than one run held the lock, or a loser could not name the holder, in "
        f"{len(broken)} of {rounds} {racers}-run races:\n" + "\n".join(broken)
    )


def test_a_pid_is_matched_whole_never_as_the_prefix_of_a_longer_one():
    """The CI flake on 2026-12-19: run pid 2354, holder pid starting 2354."""
    message = "another run is already writing there: pid 23541 started at 2026-12-19"
    assert "pid 2354" in message  # the substring test the refusal assertion used
    assert not _names_pid(message, 2354)
    assert _names_pid(message, 23541)
