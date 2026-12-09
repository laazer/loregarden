"""The snapshot lock: a claim and a release both keyed to the holder they name.

Split out of `test_sandbox_snapshot.py` (which is at its 2500-line cap) with no
change to a single assertion — the lock protocol is one cohesive requirement
with its own seam, and the module it came from is about what the snapshot
copies. The two modules share `_db`/`_env` through `test_sandbox_snapshot`
rather than through a second copy of either.

The seam for every interleaving below is the module-level lock reader
`sandbox_snapshot._lock_file`, patched with `patch.object` (constraint C5: no
test-only hook, flag or injection point is added to the service).
"""

import json
import multiprocessing
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest
from loregarden.cli.main import main as cli_main
from loregarden.services import sandbox_snapshot
from loregarden.services.sandbox_snapshot import SandboxSnapshotError
from tests.test_sandbox_snapshot import (
    _db,
    _env,
    _fake_main_db,
    _raising_main_db,
    _sanctioned,
)

# ---------------------------------------------------------------------------
# Requirement 2952 — the lock's claim and release are both keyed to their holder
#
# The seam for every interleaving below is the module-level lock reader
# `sandbox_snapshot._lock_file`, patched with `patch.object` (constraint C5: no
# test-only hook, flag or injection point is added to the service). Each test
# delegates to the real reader and acts in the gap between the read and the
# reclaim, so nothing here depends on the reader's return *shape* — only on it
# staying a module-level function with that name. If the implementation inlines
# the read into `_claim_lock`, AC1, AC3's race and AC5 become unprovable
# (spec risk R7).
# ---------------------------------------------------------------------------

STALE_STARTED_AT = "2026-12-03T11:22:33"
#: The three-step reader this requirement deletes outright (C4, posture `internal`).
_DELETED_LOCK_READER = "_lock_record"

#: The module-level seam AC1 and AC5 patch with `patch.object` (C5: no
#: test-only hook in the service). Named once, so a rename is one edit here
#: and the failure message says what is missing rather than `AttributeError`.
LOCK_READER_NAME = "_lock_file"
RECLAIM_MARKER = "reclaimed a snapshot lock"


def _dead_pid() -> int:
    """A pid nothing can answer `os.kill(pid, 0)` for.

    The reaped-`Popen` trick `test_a_lock_whose_pid_is_gone_is_reclaimed` uses:
    `run()` returns a `CompletedProcess`, which carries no pid.
    """
    reaped = subprocess.Popen([sys.executable, "-c", ""])  # noqa: S603
    assert reaped.wait() == 0
    return reaped.pid


def _stale_lock(into: Path, payload: str, keeper: Path) -> Path:
    """A `snapshot.lock` whose inode stays allocated after the lock is removed.

    The hard link is not decoration. `(st_dev, st_ino)` is what AC1 and AC5
    compare, and a filesystem is free to hand a just-freed inode number
    straight back to the next `O_CREAT`. Keeping the stale inode referenced
    from OUTSIDE `--into` (so it is not a `snapshot.lock*` sibling AC6 counts)
    makes "a different file" genuinely different on every run, so neither test
    can pass or fail on inode reuse.
    """
    into.mkdir(parents=True, exist_ok=True)
    lock = into / sandbox_snapshot.LOCK_FILE_NAME
    lock.write_text(payload)
    os.link(lock, keeper)
    return lock


def _lock_names(into: Path) -> list[str]:
    """Every name in `--into` matching `snapshot.lock*` — AC6's litter check."""
    return sorted(p.name for p in into.glob(f"{sandbox_snapshot.LOCK_FILE_NAME}*"))


@contextmanager
def _as_pid(pid: int):
    """Claim as if from another process, so two racers in ONE process write
    distinguishable locks and a refusal can name the winner rather than
    "whoever we are"."""
    with patch("os.getpid", return_value=pid):
        yield


def _require_the_reader_seam() -> None:
    """The one thing these tests need from the implementation's shape.

    C5 forbids a test-only hook in the service, so the ONLY seam between the
    read and the reclaim is the read itself being a module-level function. If
    it is inlined into `_claim_lock`, AC1, AC3's race and AC5 cannot be driven
    at all (spec risk R7) — so say that, rather than leaking an `AttributeError`
    from `patch.object`.
    """
    assert hasattr(sandbox_snapshot, LOCK_READER_NAME), (
        f"AC1/AC5 seam missing: the lock read must be a module-level "
        f"`{LOCK_READER_NAME}(lock)` on sandbox_snapshot, returning the record together "
        f"with the file's (st_dev, st_ino) from ONE descriptor (spec step 1, C5, R7)"
    )


@contextmanager
def _in_the_read_decide_gap(act):
    """Run `act(lock)` once, between the real read and the reclaim that follows it.

    This is the whole race, made deterministic: the caller resumes holding the
    record and identity it read BEFORE `act` ran, which is precisely the state
    the three-step read-decide-unlink sequence left reachable.
    """
    _require_the_reader_seam()
    real_reader = sandbox_snapshot._lock_file
    fired: list[Path] = []

    def reader(lock: Path):
        held = real_reader(lock)
        if not fired:
            fired.append(lock)
            act(lock)
        return held

    with patch.object(sandbox_snapshot, "_lock_file", reader):
        yield fired

    assert fired, "the gap never opened — `_lock_file` was not consulted on the existing lock"


@pytest.mark.parametrize("stale", ["dead-pid", "unparsable"])
@pytest.mark.parametrize("host_reads_first_as", ["this-run", "another-run"])
def test_two_runs_reading_one_stale_lock_cannot_both_claim_it(
    tmp_path, capsys, stale, host_reads_first_as
):
    """AC1 (+ AC3's "through the same atomic path", + AC6).

    Of two runs that read the SAME stale record, exactly one proceeds and the
    other refuses naming the winner's pid. Run in both racer orders
    (`host_reads_first_as`) so it cannot pass only for the interleaving the
    implementation happens to favour, and over both reclaimable records
    (`stale`) so an implementation that keeps `unlink()`-then-create for the
    record-less branch and only renames for the dead-pid branch still fails.

    Mutants this kills: (1) the shipped reclaim (`unlink` then a separate
    `O_EXCL` create) — both racers return a lock; (2) a rename-aside not keyed
    to the record that was read — the host moves the winner's LIVE lock aside,
    reclaims it, and both proceed.
    """
    dead = _dead_pid()
    payload = (
        "not json at all"
        if stale == "unparsable"
        else json.dumps({"pid": dead, "started_at": STALE_STARTED_AT})
    )
    into = tmp_path / "sb"
    lock = _stale_lock(into, payload, tmp_path / "stale-inode-keeper")

    this_run, other_run = os.getpid(), os.getppid()
    host_pid = this_run if host_reads_first_as == "this-run" else other_run
    winner = other_run if host_reads_first_as == "this-run" else this_run
    assert host_pid != winner, "the two racers must be distinguishable in the refusal"

    claimed: dict[str, Path] = {}

    def let_the_other_racer_finish(_lock: Path) -> None:
        with _as_pid(winner):
            claimed["winner"] = sandbox_snapshot._claim_lock(into)

    with _in_the_read_decide_gap(let_the_other_racer_finish):
        with _as_pid(host_pid), pytest.raises(SandboxSnapshotError) as refused:
            sandbox_snapshot._claim_lock(into)

    assert claimed["winner"] == lock, "the racer that cleared the stale lock holds it"
    message = str(refused.value)
    assert f"pid {winner}" in message, f"the refusal must name the winner's pid: {message}"
    assert f"pid {host_pid}" not in message, "the refusal must not name the run being refused"
    assert "another run is already writing" in message
    assert message.rstrip().endswith(str(lock))
    assert json.loads(lock.read_text())["pid"] == winner, "snapshot.lock holds the winner's pid"

    err = capsys.readouterr().err
    reclaimed = [line for line in err.splitlines() if RECLAIM_MARKER in line]
    assert len(reclaimed) == 1, f"only the racer that cleared the stale lock reclaims it: {err}"
    assert reclaimed[0].rstrip().endswith(str(lock)), "never the aside path"
    assert ".stale." not in reclaimed[0]
    assert _lock_names(into) == [sandbox_snapshot.LOCK_FILE_NAME], "AC6: no aside file left behind"


def test_the_reclaim_cannot_move_a_lock_that_became_live_after_the_read(tmp_path, capsys):
    """AC5 + AC6 — the ABA hole the ticket's own "fix shape" sketch leaves open.

    A rename is atomic but, keyed only to the PATH, it is not keyed to the
    record that was read: A reads a stale lock, B takes the path, and A's later
    rename then moves B's LIVE lock. So the lock's bytes and its
    `(st_dev, st_ino)` must come from one descriptor and be compared against
    the file the rename actually moved.

    Mutant this kills: the rename-aside with no identity comparison. It
    reclaims the live holder's lock, prints a reclaim line for a reclaim that
    did not happen, and returns a lock — with B still copying.
    """
    dead = _dead_pid()
    into = tmp_path / "sb"
    lock = _stale_lock(
        into,
        json.dumps({"pid": dead, "started_at": STALE_STARTED_AT}),
        tmp_path / "stale-inode-keeper",
    )
    live = os.getppid()
    replacement = json.dumps({"pid": live, "started_at": "2026-12-05T09:08:07"})

    def replace_with_a_live_holder(path: Path) -> None:
        path.unlink()  # the stale inode stays allocated through the keeper link
        path.write_text(replacement)

    with _in_the_read_decide_gap(replace_with_a_live_holder):
        with pytest.raises(SandboxSnapshotError) as refused:
            sandbox_snapshot._claim_lock(into)

    message = str(refused.value)
    assert f"pid {live}" in message, f"it must refuse on the now-live holder: {message}"
    assert message.rstrip().endswith(str(lock))
    assert lock.read_text() == replacement, "the live holder's lock is still at snapshot.lock"
    err = capsys.readouterr().err
    assert RECLAIM_MARKER not in err, f"no reclaim line for a reclaim that did not happen: {err}"
    assert _lock_names(into) == [sandbox_snapshot.LOCK_FILE_NAME], "AC6: the aside was renamed back"


def test_a_live_lock_on_the_stale_locks_reused_inode_is_not_reclaimed(tmp_path, capsys):
    """The same ABA hole, reached through inode reuse rather than a new inode.

    An inode number names a file only while it exists. The winner unlinks the
    stale lock and publishes its own in the same directory a moment later, and
    ext4 hands the new file the freed inode, so `(st_dev, st_ino)` alone
    matched the racer's stale read: it deleted the winner's live lock and won
    too. `test_two_real_runs_racing_one_stale_lock_leave_the_winner_holding_it`
    caught that in CI, 1 of 24 rounds, as two winners. Rewriting the file in
    place gives the live holder the stale inode on every filesystem, so this
    reaches the hole deterministically.

    Mutant this kills: the reclaim comparing `(st_dev, st_ino)` and not the
    record. It deletes the live lock, prints a reclaim line, and returns a lock.
    """
    into = tmp_path / "sb"
    into.mkdir()
    lock = into / sandbox_snapshot.LOCK_FILE_NAME
    lock.write_text(json.dumps({"pid": _dead_pid(), "started_at": STALE_STARTED_AT}))
    live = os.getppid()
    replacement = json.dumps({"pid": live, "started_at": "2026-12-05T09:08:07"})
    stale_inode = lock.stat().st_ino

    def a_live_holder_on_the_same_inode(path: Path) -> None:
        path.write_text(replacement)  # in place: the inode is the stale lock's
        assert path.stat().st_ino == stale_inode

    with _in_the_read_decide_gap(a_live_holder_on_the_same_inode):
        with pytest.raises(SandboxSnapshotError) as refused:
            sandbox_snapshot._claim_lock(into)

    assert f"pid {live}" in str(refused.value), (
        f"it must refuse on the live holder: {refused.value}"
    )
    assert lock.read_text() == replacement, "the live holder's lock is still at snapshot.lock"
    assert RECLAIM_MARKER not in capsys.readouterr().err
    assert _lock_names(into) == [sandbox_snapshot.LOCK_FILE_NAME], "the aside was renamed back"


def test_an_identity_mismatch_every_round_raises_and_still_leaves_no_aside_file(tmp_path, capsys):
    """AC6 over the path that RAISES rather than returns.

    Replacing the lock in the gap on EVERY iteration makes each round mismatch,
    which exhausts the existing `for _ in range(2)` and raises. The aside file
    of each round must still have been renamed back, so an error between the
    rename and its cleanup leaves no litter either.

    Mutant this kills: a mismatch branch that only `continue`s, leaving
    `snapshot.lock.stale.<pid>.<uuid>` in `--into` once per round — and, worse,
    leaving no `snapshot.lock` at all, so the next racer's `O_EXCL` succeeds
    against a live holder.
    """
    into = tmp_path / "sb"
    lock = _stale_lock(
        into,
        json.dumps({"pid": _dead_pid(), "started_at": STALE_STARTED_AT}),
        tmp_path / "keeper-0",
    )
    rounds: list[Path] = []

    def replace_every_round(path: Path) -> None:
        payload = json.dumps({"pid": _dead_pid(), "started_at": STALE_STARTED_AT})
        path.unlink()
        path.write_text(payload)
        keeper = tmp_path / f"keeper-{len(rounds) + 1}"
        os.link(path, keeper)
        rounds.append(keeper)

    # fires on every read, not only the first: each round must undo its own rename
    _require_the_reader_seam()
    real_reader = sandbox_snapshot._lock_file

    def reader(path: Path):
        held = real_reader(path)
        # Another run takes `snapshot.lock`; the reclaim's own read of the
        # aside file it just moved is not a round.
        if path == lock:
            replace_every_round(path)
        return held

    # a pass-through spy, not a mock: the aside path exists for microseconds and
    # is renamed back, so this is the only place its NAME is observable at all,
    # and R4's "unique per attempt, not per pid" is otherwise unprovable
    renames: list[tuple[Path, Path]] = []
    real_rename = os.rename

    def spy_on_rename(src, dst, *args, **kwargs):
        renames.append((Path(src), Path(dst)))
        return real_rename(src, dst, *args, **kwargs)

    with patch.object(sandbox_snapshot, "_lock_file", reader), patch("os.rename", spy_on_rename):
        with pytest.raises(SandboxSnapshotError) as refused:
            sandbox_snapshot._claim_lock(into)

    assert len(rounds) >= 2, "the loop must have spent more than one iteration"

    asides = [dst for src, dst in renames if src == lock]
    assert len(asides) == len(rounds), "one rename-aside per attempt"
    assert len({aside.name for aside in asides}) == len(asides), (
        f"R4: the aside name must be unique per ATTEMPT, not per pid. Two attempts in one "
        f"process share `os.getpid()` and collide on `snapshot.lock.stale.<pid>`: {asides}"
    )
    for aside in asides:
        assert aside.parent == lock.parent, "a cross-directory rename can raise EXDEV"
        prefix = f"{sandbox_snapshot.LOCK_FILE_NAME}.stale.{os.getpid()}."
        assert aside.name.startswith(prefix), aside.name
        assert re.fullmatch(r"[0-9a-f]{32}", aside.name[len(prefix) :]), aside.name
    assert [(src, dst) for src, dst in renames if dst == lock] == [
        (aside, lock) for aside in asides
    ], "every attempt renamed its own aside file back to snapshot.lock"
    message = str(refused.value)
    assert "keeps being retaken" in message
    assert message.rstrip().endswith(str(lock))
    assert lock.exists(), "the file the rename moved was renamed back"
    assert _lock_names(into) == [sandbox_snapshot.LOCK_FILE_NAME], "AC6: no aside file survives"
    assert RECLAIM_MARKER not in capsys.readouterr().err


@pytest.mark.parametrize(
    "payload",
    ["not json at all", "", "{}", json.dumps({"pid": 0}), json.dumps({"pid": -1})],
    ids=["not-json", "empty", "no-pid", "pid-zero", "pid-negative"],
)
def test_a_lock_naming_no_usable_holder_is_reclaimed_and_the_run_lands(tmp_path, capsys, payload):
    """AC3 + AC6: unparsable JSON, no pid, and a non-positive pid are all
    reclaimable, the run exits 0 and the database lands.

    `pid: 0` and `pid: -1` are the boundary `_LockRecord.pid`'s `Field(gt=0)`
    refuses; they must land on "nothing can be said about a holder", not on a
    `ValidationError` escaping as the operator's whole diagnosis. The reclaim
    line's shape is unchanged (C6): `an unnamed holder`, ending in
    `snapshot.lock`'s absolute path and never the aside path.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    into = tmp_path / "sb"
    lock = _stale_lock(into, payload, tmp_path / "stale-inode-keeper")

    with _env(main_db, None):
        assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 0

    captured = capsys.readouterr()
    assert (into / "loregarden.db").is_file(), "the database lands"
    reclaimed = [line for line in captured.err.splitlines() if RECLAIM_MARKER in line]
    assert len(reclaimed) == 1, captured.err
    assert "an unnamed holder" in reclaimed[0]
    assert reclaimed[0].rstrip().endswith(str(lock)), f"never the aside path: {reclaimed[0]}"
    assert ".stale." not in reclaimed[0]
    assert "ValidationError" not in captured.err
    assert captured.out.splitlines()[0].startswith("# snapshot in ")
    assert _lock_names(into) == [], "AC6: no aside file, and the run released its own lock"


def _steal_the_lock_during_the_database_phase(source: Path | None, lock: Path, pid_payload: str):
    """A `snapshot_database` stand-in that replaces the lock with another run's.

    `snapshot_database` is the boundary every test in this module already
    patches, and it runs inside `take_snapshot`'s `try`, so this puts a foreign
    lock at the path exactly where AC2 needs it: in place by the time the
    `finally` release runs.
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
    """AC2 + AC4: the release unlinks only when the record names `os.getpid()`.

    A first run exiting cannot remove a lock another run now owns — which is
    the second instance of this ticket's root cause, since today's
    `lock.unlink(missing_ok=True)` removes whatever file is at the path.

    `holder` is parametrized over a live and a DEAD foreign pid on purpose
    (assumption A3): the release compares pids, it does not probe liveness. An
    implementation that reused `_alive` here would unlink the dead-pid case and
    strand the same defect for a crashed-then-reused path.

    AC4's line is asserted word-for-word, and `_say` cannot render it — it
    unconditionally interpolates a `SnapshotPhase`, and this fact belongs to
    neither copy. The spec stage settled the contradiction in favour of the
    quoted wording, emitted like `CLEANUP_LINE_PREFIX` (a bare stderr `print`).
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    into = tmp_path / "sb"
    into.mkdir(parents=True)
    lock = into / sandbox_snapshot.LOCK_FILE_NAME
    other = os.getppid() if holder == "live" else _dead_pid()
    assert other != os.getpid()
    payload = json.dumps({"pid": other, "started_at": "2026-12-05T09:08:07"})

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
    assert expected in lines, f"AC4's line, verbatim. stderr was:\n{captured.err}"
    assert lines.count(expected) == 1, "one line, not one per phase"
    assert "FAILED" not in expected
    assert not [cmd for cmd in _sanctioned(into) if cmd in expected], (
        "informational, not a failure: it names no sanctioned command (see the :337 invariant)"
    )
    assert expected.rstrip().endswith(str(lock))
    assert captured.out.splitlines()[0].startswith("# snapshot in "), "stdout stays sourceable"


def test_a_release_leaves_a_lock_whose_record_it_cannot_interpret(tmp_path, capsys):
    """AC2's other half: "any other pid, OR an uninterpretable record, leaves the file".

    Mutant this kills: `record is None -> unlink` (the reclaim rule read into
    the release). A lock nobody can interpret at release time is not this run's
    lock — this run wrote a parsable one — so removing it is the same theft the
    pid check exists to stop.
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
    assert captured.out.splitlines()[0].startswith("# snapshot in ")


def test_a_lock_this_run_owns_or_that_is_already_gone_is_released_silently(tmp_path, capsys):
    """AC4's two silent cases: there is nothing left behind to report.

    Mutant this kills: a release that says its line unconditionally, which
    would put a lock note on every single `task sandbox` — and, on the
    already-gone path, on a run that lost its lock to the very theft AC2 fixes.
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


def test_a_release_that_cannot_unlink_reports_it_and_does_not_mask_the_real_failure(
    tmp_path, capsys
):
    """AC7 + spec risk R2: the release runs in a `finally`, so an exception
    there replaces the real `SandboxSnapshotError` and a torn database reaches
    the operator as a lock error.

    Mutants this kills: (1) an unguarded `lock.unlink()` in the `finally` — the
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


def test_a_release_that_cannot_read_the_lock_reports_it_and_leaves_it_named(tmp_path, capsys):
    """AC7's other half: "an `OSError` from READING or unlinking the lock".

    `_release_lock` reads the record through the module's lock reader, whose
    `os.open` failure is indistinguishable, at the call site, from "the file is
    gone" — so a lock this run cannot open is treated as nothing left behind
    and reported nowhere. It IS left behind: the next run is refused by it with
    nothing in the log saying why, which is the second mutant AC7's unlink test
    sets out to kill ("a bare `except OSError: pass` — the lock is silently
    stranded").

    Only `O_RDONLY` is refused, so the claim's own `O_CREAT|O_EXCL` create still
    succeeds and the failure is isolated to the release's read.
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


def test_no_reference_to_the_old_lock_reader_remains(tmp_path):
    """C4 (compatibility posture `internal`): the old reader is DELETED, not kept
    as a wrapper around the new single-descriptor reader.

    A wrapper is what lets the three-step read survive at a second call site,
    which is the root cause this requirement is about. The census is run by
    rglob rather than asserted, so a NEW caller fails this test instead of
    quietly becoming a second hole.
    """
    server = Path(__file__).resolve().parents[1]
    here = Path(__file__).resolve()
    # this file is excluded because the name it forbids has to appear in it to
    # be forbidden; `_DELETED_LOCK_READER` is the one place it survives
    offenders = sorted(
        str(path.relative_to(server))
        for path in server.rglob("*.py")
        if path.resolve() != here and _DELETED_LOCK_READER in path.read_text()
    )
    assert offenders == [], (
        f"{_DELETED_LOCK_READER} must not survive anywhere under server/: {offenders}"
    )


def _claim_in_a_real_process(into_str: str, barrier, outcome, release) -> None:
    """One real `sandbox snapshot` run's claim, started in step with the other.

    A child process, not a patched reader: the window this opens is between two
    syscalls of the WINNER's own claim, so no interleaving driven from inside a
    single process can reach it.

    The winner holds until the parent has both answers (`release`), as a real
    run holds for its four-minute copy. It used to hold for 50 ms and exit, and
    then only its zombie kept its pid "alive" for the loser's liveness check:
    once anything reaped it (measured with SIGCHLD ignored: 10 of 10 rounds) a
    loser scheduled more than 50 ms late found a genuinely stale lock, reclaimed
    it correctly, and the round read as two winners. CI saw that in 2 and 4 of
    24 rounds (lg-carry-product-3109).
    """
    from loregarden.services import sandbox_snapshot as service

    barrier.wait()
    try:
        service._claim_lock(Path(into_str))
    except SandboxSnapshotError as exc:
        outcome.put(("refused", os.getpid(), str(exc)))
        return
    except BaseException as exc:  # noqa: BLE001 - reported to the parent, never swallowed
        outcome.put(("error", os.getpid(), repr(exc)))
        return
    outcome.put(("won", os.getpid(), ""))
    release.wait(timeout=30)  # the four-minute copy: the holder is still writing


def _race_one_stale_lock(into: Path) -> tuple[list[tuple[str, int, str]], Path]:
    """Two real runs, released together onto one stale lock."""
    shutil.rmtree(into, ignore_errors=True)
    into.mkdir(parents=True)
    lock = into / sandbox_snapshot.LOCK_FILE_NAME
    lock.write_text(json.dumps({"pid": _dead_pid(), "started_at": STALE_STARTED_AT}))
    ctx = multiprocessing.get_context("fork")
    barrier, outcome, release = ctx.Barrier(2), ctx.Queue(), ctx.Event()
    racers = [
        ctx.Process(target=_claim_in_a_real_process, args=(str(into), barrier, outcome, release))
        for _ in range(2)
    ]
    for racer in racers:
        racer.start()
    try:
        results = [outcome.get(timeout=30) for _ in racers]
    finally:
        release.set()
    for racer in racers:
        racer.join(timeout=30)
    return results, lock


def test_two_real_runs_racing_one_stale_lock_leave_the_winner_holding_it(tmp_path):
    """AC1, driven by two real processes rather than by one patched reader.

    `_claim_lock` publishes its lock in TWO syscalls: `os.open(O_CREAT|O_EXCL)`
    creates a zero-byte `snapshot.lock`, and the record is written afterwards
    (`sandbox_snapshot.py:541`). A racer reading in that window gets
    `record=None` — "nothing can be said about a holder" — judges the file
    reclaimable, renames the WINNER'S LIVE LOCK aside (the identity matches,
    because that IS the file it just read) and unlinks it. The winner is left
    copying into `--into` with no lock on disk, so the next run's `O_EXCL`
    succeeds at once and two 8.11 GB writes land in one directory: exactly the
    harm this ticket exists to prevent.

    AC1's asserted outcomes are what fail: `snapshot.lock` does not hold the
    winner's pid afterwards (it is gone), and the loser's refusal does not name
    the winner's pid — it reports "its lock keeps being retaken".

    Many rounds rather than one, because the window is real rather than
    scheduled: each round fails on its own about half the time, so the suite
    must not depend on which way one round happened to fall. Every round must
    hold, and a correct fix (publishing the record before the lock is visible at
    all, so no racer can ever read it record-less) makes every round hold.
    """
    into = tmp_path / "sb"
    broken: list[str] = []
    for round_number in range(24):
        results, lock = _race_one_stale_lock(into)
        assert [r for r in results if r[0] == "error"] == [], results
        winners = [pid for kind, pid, _ in results if kind == "won"]
        refusals = [message for kind, _, message in results if kind == "refused"]
        held = json.loads(lock.read_text())["pid"] if lock.exists() else None
        litter = _lock_names(into)
        if (
            len(winners) != 1
            or held != winners[0]
            or not all(f"pid {winners[0]}" in message for message in refusals)
            or litter != [sandbox_snapshot.LOCK_FILE_NAME]
        ):
            broken.append(
                f"round {round_number}: winners={winners} snapshot.lock names={held} "
                f"names matching snapshot.lock*={litter} refusals={refusals}"
            )
    assert not broken, (
        "a live holder's lock was taken from it, or the loser could not name the holder, in "
        f"{len(broken)} of 24 two-run races:\n" + "\n".join(broken)
    )
