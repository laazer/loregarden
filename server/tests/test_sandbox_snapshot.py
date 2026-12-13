"""`task sandbox` copies the database and every memory graph, and says what it lost.

Two phases, DATABASE then MEMORY, each labelled on stderr; stdout stays
shell-parseable because `scripts/sandbox.sh:62-68` sources it. A memory graph
that cannot be read costs its own workspace and nothing else: it is named,
skipped, and the run still exits 0, because dying costs the measured ~4-minute
ticket-database copy again.

Every test patches `snapshot_database` and `resolved_memory_sqlite_path`, as the
original six did. Nothing here touches the live 8.11 GB database or the iCloud
vault.
"""

import ast
import fcntl
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest
from loregarden.cli.main import main as cli_main
from loregarden.config import settings
from loregarden.models.domain import MemoryGraphStatus, SnapshotPhase
from loregarden.services import path_resolve, review_kit, sandbox_snapshot
from loregarden.services.path_resolve import sqlite_url_for_path
from loregarden.services.review_kit import capture_path, snapshot_captures
from loregarden.services.sandbox_snapshot import (
    CAPTURES_DIR_NAME,
    CLEANUP_LINE_PREFIX,
    MEMORY_DIR_NAME,
    SANCTIONED_COMMANDS,
    SandboxSnapshotError,
    take_snapshot,
)
from loregarden.services.sqlite_header import SQLITE_HEADER, sniff_sqlite_header

DATABASE_PREFIX = "sandbox: database: "
MEMORY_PREFIX = "sandbox: memory: "

# ---------------------------------------------------------------------------
# fixtures and helpers
# ---------------------------------------------------------------------------


def _db(path: Path, marker: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE t (v TEXT)")
        conn.execute("INSERT INTO t VALUES (?)", (marker,))
    return path


def _read(path: Path) -> str:
    with sqlite3.connect(path) as conn:
        return conn.execute("SELECT v FROM t").fetchone()[0]


def _garbage(path: Path) -> Path:
    """A source that EXISTS and is not a database — the live failure this ticket reproduces.

    `sqlite3.connect(…mode=ro)` + `backup()` over this raises
    `DatabaseError: file is not a database` and leaves a 0-byte destination,
    which is the exact pair the dogfooder reported.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"iCloud placeholder, not a database at all" * 4)
    return path


def _header_only_garbage(path: Path) -> Path:
    """Passes the 16-byte sniff and still fails `backup()`.

    This is the only way a destination file can be created and then left
    partial once the sniff lands, so it is what AC6's cleanup must handle.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(SQLITE_HEADER + b"\xff" * 2048)
    return path


def _fake_main_db(source: Path):
    """A stand-in for `snapshot_database` that accepts the new progress callback."""

    def snapshot(target: Path, *, progress=None) -> None:
        with sqlite3.connect(source) as src, sqlite3.connect(target) as dst:
            src.backup(dst)
        if progress is not None:
            progress(0, 0, 1)

    return snapshot


def _raising_main_db(exc: BaseException, *, partial_bytes: int = 0, sidecars: bool = False):
    """A `snapshot_database` that fails, optionally leaving a partial file behind."""

    def snapshot(target: Path, *, progress=None) -> None:
        if partial_bytes:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"\x00" * partial_bytes)
            if sidecars:
                for suffix in ("-wal", "-shm", "-journal"):
                    Path(f"{target}{suffix}").write_bytes(b"\x00")
        raise exc

    return snapshot


def _progress_main_db(source: Path, *, calls: int = 5, pagecount: int = 1_979_411):
    """Drives the progress callback the way `Connection.backup(pages=…)` does."""

    def snapshot(target: Path, *, progress=None) -> None:
        with sqlite3.connect(source) as src, sqlite3.connect(target) as dst:
            src.backup(dst)
        for i in range(calls):
            if progress is not None:
                progress(0, pagecount - (i + 1) * 2048, pagecount)

    return snapshot


def _vault(root: Path, *, valid=(), invalid=(), header_only=(), bare=(), base="base") -> Path:
    """A memory root shaped like the live one: a base graph, per-slug graphs, vault dirs."""
    memory = root / "memory.db"
    if base is not None:
        _db(memory, base)
    else:
        memory.parent.mkdir(parents=True, exist_ok=True)
    for slug in valid:
        _db(root / slug / "memory.db", slug)
    for slug in invalid:
        _garbage(root / slug / "memory.db")
    for slug in header_only:
        _header_only_garbage(root / slug / "memory.db")
    for name in bare:
        (root / name).mkdir(parents=True, exist_ok=True)
    return memory


@contextmanager
def _env(main_db: Path | None, memory: Path | None, *, snapshot=None, captures: Path | None = None):
    """Patch the two boundaries every snapshot test patches, and nothing else.

    The captures source is pointed at an empty throwaway directory so the
    screenshot phase stays a no-op and never reaches the live captures root.
    """
    snapshot = snapshot if snapshot is not None else _fake_main_db(main_db)
    with tempfile.TemporaryDirectory(prefix="lg-captures-") as empty:
        with (
            patch.object(sandbox_snapshot, "snapshot_database", snapshot),
            patch.object(sandbox_snapshot, "resolved_memory_sqlite_path", return_value=memory),
            patch.object(settings, "review_captures_dir", captures or Path(empty)),
        ):
            yield


@contextmanager
def _a_live_holder(lock: Path, record: str):
    """Another run holding the lock the way the service does since
    lg-carry-product-3071: `fcntl.flock` on its own descriptor.

    A lock FILE no longer refuses anything — R5(a) drops liveness by
    `os.kill(pid, 0)`, so an abandoned file is taken over whatever its pid
    says. `fcntl.flock` is keyed to the open file description rather than the
    process, so a second descriptor on the same path conflicts even inside one
    process, which is what lets a contended case be set up here rather than
    raced. The protocol itself is tested in `test_sandbox_snapshot_lock.py`.
    """
    lock.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(lock, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.write(handle, record.encode())
        yield handle
    finally:
        os.close(handle)


def _lines(captured: str, prefix: str = "") -> list[str]:
    return [line for line in captured.splitlines() if line.startswith(prefix)]


def _sanctioned(into: Path) -> tuple[str, ...]:
    return tuple(cmd.replace("<into>", str(into)) for cmd in SANCTIONED_COMMANDS)


def _outcome(snap, workspace: str):
    found = [o for o in snap.memory if o.workspace == workspace]
    assert len(found) == 1, f"{workspace} appears {len(found)} times in {snap.memory}"
    return found[0]


# ---------------------------------------------------------------------------
# the original six, migrated to `memory: list[MemoryGraphOutcome]` (R6)
# ---------------------------------------------------------------------------


def test_copies_the_database_and_each_workspace_graph(tmp_path, capsys):
    main_db = _db(tmp_path / "main" / "loregarden.db", "main")
    memory = _vault(tmp_path / "vault", valid=("loregarden", "blobert"), bare=("Learnings",))
    out = tmp_path / "sandbox"

    with _env(main_db, memory):
        snap = take_snapshot(out)

    assert _read(snap.database) == "main"
    assert snap.memory_sqlite == out / "memory" / "memory.db"
    assert _read(snap.memory_sqlite) == "base"
    assert [o.workspace for o in snap.copied] == ["blobert", "loregarden"]
    assert [o.workspace for o in snap.absent] == ["Learnings"]
    assert snap.unreadable == []
    assert _read(out / "memory" / "loregarden" / "memory.db") == "loregarden"
    assert _read(out / "memory" / "blobert" / "memory.db") == "blobert"


def test_no_memory_graph_means_no_memory_copy(tmp_path, capsys):
    main_db = _db(tmp_path / "loregarden.db", "main")
    with _env(main_db, None):
        snap = take_snapshot(tmp_path / "sandbox")

    assert snap.memory_sqlite is None
    assert snap.memory == []


def test_the_cli_prints_a_sandboxed_env_that_blanks_the_vault(tmp_path, capsys):
    main_db = _db(tmp_path / "loregarden.db", "main")
    with _env(main_db, None):
        assert cli_main(["sandbox", "snapshot", "--into", str(tmp_path / "sb")]) == 0

    out = capsys.readouterr().out
    assert "export LOREGARDEN_SANDBOX=1" in out
    assert "export LOREGARDEN_OBSIDIAN_VAULT_DIR=''" in out
    assert "export LOREGARDEN_MEMORY_SQLITE_URL=''" in out
    assert "loregarden.db" in out.split("LOREGARDEN_DATABASE_URL=")[1].splitlines()[0]


def test_the_screenshots_the_database_names_come_with_it(tmp_path, capsys):
    main_db = _db(tmp_path / "loregarden.db", "main")
    ticket, capture = "18d6d081-268a-4b1f-ab84-d955c3f71a26", f"{'a' * 32}.png"
    live = tmp_path / "live-captures"
    (live / ticket).mkdir(parents=True)
    (live / ticket / capture).write_bytes(b"png")
    into = tmp_path / "sb"
    stale = into / "review-captures" / "gone-ticket"
    stale.mkdir(parents=True)

    with _env(main_db, None, captures=live):
        assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 0

    exported = capsys.readouterr().out.split("LOREGARDEN_REVIEW_CAPTURES_DIR=")[1].splitlines()[0]
    with patch.object(settings, "review_captures_dir", Path(exported)):
        found = capture_path(ticket, capture)
    assert found == into / "review-captures" / ticket / capture
    assert found.read_bytes() == b"png"
    assert not stale.exists()
    assert (live / ticket / capture).exists()


def test_no_screenshots_still_gives_the_sandbox_a_directory_of_its_own(tmp_path):
    with patch.object(settings, "review_captures_dir", tmp_path / "none"):
        copied = snapshot_captures(tmp_path / "sb" / "review-captures")

    assert copied.is_dir()
    assert list(copied.iterdir()) == []


@pytest.mark.parametrize("target", ["live", "live/inside", "."])
def test_a_copy_that_would_delete_the_live_screenshots_is_refused(tmp_path, target):
    live = tmp_path / "live"
    live.mkdir()
    (live / "shot.png").write_bytes(b"png")

    with (
        patch.object(settings, "review_captures_dir", live),
        pytest.raises(ValueError, match="overlaps the live captures"),
    ):
        snapshot_captures(tmp_path / target)

    assert (live / "shot.png").read_bytes() == b"png"


# ---------------------------------------------------------------------------
# AC1 — absent is skipped and counted; present-but-invalid is named and skipped
# ---------------------------------------------------------------------------


def test_a_workspace_with_no_graph_is_skipped_in_one_counted_line(tmp_path, capsys):
    """AC1 + AC10: 4 of the live 9 children never hold a graph, so they cost ONE line.

    `sandbox_snapshot.py:83` already skipped these silently; what the fix adds
    is the counted line, with every name on it and no failure word.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    memory = _vault(
        tmp_path / "vault",
        valid=("blobert", "lore-eden", "loregarden", "loremaker", "tinkercg"),
        bare=("BlogPosts", "Checkpoints", "Learnings", "Memory"),
    )

    with _env(main_db, memory):
        snap = take_snapshot(tmp_path / "sb")

    skipped = [line for line in _lines(capsys.readouterr().err, MEMORY_PREFIX) if "skipped" in line]
    assert len(skipped) == 1, f"one line for all skips, got {skipped}"
    line = skipped[0]
    assert "5 graphs copied" in line
    assert "4 directories held none, skipped" in line
    for name in ("BlogPosts", "Checkpoints", "Learnings", "Memory"):
        assert name in line
    assert "FAIL" not in line and "error" not in line.lower()
    assert [o.status for o in snap.memory if o.workspace == "Learnings"] == [
        MemoryGraphStatus.ABSENT
    ]


def test_an_unreadable_graph_is_named_and_not_fatal(tmp_path, capsys):
    """AC1's live half: a PRESENT source that is not a database.

    The plan stage proved the absent case was already non-fatal; this is the one
    that produced `DatabaseError: file is not a database` with nothing named.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    memory = _vault(tmp_path / "vault", valid=("loregarden", "tinkercg"), invalid=("blobert",))
    out = tmp_path / "sb"

    with _env(main_db, memory):
        snap = take_snapshot(out)

    err = capsys.readouterr().err
    bad = memory.parent / "blobert" / "memory.db"
    failed = [line for line in _lines(err, MEMORY_PREFIX) if "FAILED" in line]
    assert len(failed) == 1
    assert "blobert" in failed[0]
    assert str(bad) in failed[0]
    # the underlying diagnosis is present, and the raw SQLite wording is NOT the
    # whole message (AC3): nothing was opened, so there is no SQLite error to quote
    assert "SQLite format 3" in failed[0]
    assert failed[0] != f"{MEMORY_PREFIX}file is not a database"

    outcome = _outcome(snap, "blobert")
    assert outcome.status is MemoryGraphStatus.UNREADABLE
    assert outcome.source == bad
    assert outcome.target is None
    assert outcome.error != ""
    # every remaining workspace still copied
    assert [o.workspace for o in snap.copied] == ["loregarden", "tinkercg"]
    assert _read(out / "memory" / "loregarden" / "memory.db") == "loregarden"
    assert _read(out / "memory" / "tinkercg" / "memory.db") == "tinkercg"


# ---------------------------------------------------------------------------
# AC2 / AC9 — line shape
# ---------------------------------------------------------------------------


def test_every_non_pass_line_ends_in_the_path_and_names_one_command(tmp_path, capsys):
    """AC2 + AC9: a non-PASS line ends in the absolute path at fault and names one command.

    The spec's R10 operationalizes this as "every line containing FAILED or
    skipped", which also catches R5's *success* line ("4 directories held none,
    skipped (…)") — a PASS line that AC10 says carries no path-at-fault and no
    command. The acceptance criterion's own test name settles it: the invariant
    is over NON-PASS lines, i.e. the failure word, with the AC11 cleanup line as
    the one declared exception.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    memory = _vault(
        tmp_path / "vault",
        valid=("loregarden",),
        invalid=("blobert", "zz-last"),
        bare=("Learnings",),
    )
    into = tmp_path / "sb"

    with _env(main_db, memory):
        take_snapshot(into)

    err = capsys.readouterr().err
    sanctioned = _sanctioned(into)
    non_pass = [
        line
        for line in err.splitlines()
        if "FAILED" in line and not line.startswith(CLEANUP_LINE_PREFIX)
    ]
    assert len(non_pass) == 2, f"one line per unreadable graph, got {non_pass}"
    for line in non_pass:
        named = [cmd for cmd in sanctioned if cmd in line]
        assert len(named) == 1, f"exactly one sanctioned command in {line!r}, found {named}"
        last = line.rstrip().rsplit(" ", 1)[-1]
        assert last.startswith("/"), f"{line!r} must end in an absolute path, ended in {last!r}"
        assert Path(last).is_absolute()
        assert last.endswith("memory.db")


def test_the_cleanup_line_is_the_only_exception_and_is_named_as_one(tmp_path):
    """AC11 + AMB-2: the exception is a module constant, so the test excludes it
    by name rather than by accident. A mutant that drops the constant, or spells
    the line differently, must not silently widen the invariant."""
    assert CLEANUP_LINE_PREFIX
    assert CLEANUP_LINE_PREFIX.startswith("sandbox: ")
    assert "removed the partial copy" in CLEANUP_LINE_PREFIX
    assert set(SANCTIONED_COMMANDS) == {
        "task sandbox -- --seeded",
        "task sandbox -- --keep",
        "rm -rf <into>",
    }


# ---------------------------------------------------------------------------
# AC3 — no bare storage-layer error, through the rendering main.py actually does
# ---------------------------------------------------------------------------


def test_a_database_failure_message_carries_phase_path_and_remediation(tmp_path, capsys):
    """AC3 + RISK-2: `cli/main.py:98` prints only `TypeName: str(exc)`, no traceback.

    So the one line the operator gets must itself carry the phase, the absolute
    path, what was attempted, the remediation and the underlying error. The
    original defect was precisely this line reading `DatabaseError: file is not
    a database`.
    """
    into = tmp_path / "sb"
    underlying = sqlite3.DatabaseError("file is not a database")

    with (
        _env(None, None, snapshot=_raising_main_db(underlying)),
        pytest.raises(SandboxSnapshotError),
    ):
        take_snapshot(into)
    capsys.readouterr()

    with _env(None, None, snapshot=_raising_main_db(underlying)):
        code = cli_main(["sandbox", "snapshot", "--into", str(into)])

    captured = capsys.readouterr()
    assert code == 1
    rendered = [line for line in captured.err.splitlines() if "SandboxSnapshotError:" in line]
    assert len(rendered) == 1, captured.err
    message = rendered[0]
    assert "database" in message
    assert str(into / "loregarden.db") in message
    assert "DatabaseError: file is not a database" in message
    assert any(cmd in message for cmd in _sanctioned(into))
    # the storage error is carried *after* a human sentence, not instead of it
    assert not message.startswith("SandboxSnapshotError: DatabaseError")
    assert len(message) > len("SandboxSnapshotError: DatabaseError: file is not a database") + 40


def test_an_unreadable_graph_does_not_quote_a_sqlite_error_it_never_got(tmp_path, capsys):
    """AC3/R4: a sniff rejection opened nothing, so there is no SQLite error to
    quote — the diagnosis is the bytes read. A mutant that opens the file to
    produce a quotable error would also create the destination AC5 forbids."""
    main_db = _db(tmp_path / "loregarden.db", "main")
    memory = _vault(tmp_path / "vault", invalid=("blobert",))

    with _env(main_db, memory):
        take_snapshot(tmp_path / "sb")

    failed = [ln for ln in _lines(capsys.readouterr().err, MEMORY_PREFIX) if "FAILED" in ln]
    assert len(failed) == 1
    assert "first 16 bytes" in failed[0]
    assert "not a database" not in failed[0], "nothing was opened; there is no SQLite error"


# ---------------------------------------------------------------------------
# AC4 — the two phases are distinguishable, in success and in failure
# ---------------------------------------------------------------------------


def test_both_phases_are_prefixed_and_the_summary_names_both(tmp_path, capsys):
    main_db = _db(tmp_path / "loregarden.db", "main")
    memory = _vault(tmp_path / "vault", valid=("loregarden", "blobert"), invalid=("tinkercg",))
    into = tmp_path / "sb"

    with _env(main_db, memory):
        assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 0

    captured = capsys.readouterr()
    human = [ln for ln in captured.err.splitlines() if ln.startswith("sandbox: ")]
    assert human, "the phases announce themselves on stderr"
    assert any(ln.startswith(DATABASE_PREFIX) for ln in human)
    assert any(ln.startswith(MEMORY_PREFIX) for ln in human)
    for line in human:
        assert line.startswith((DATABASE_PREFIX, MEMORY_PREFIX, CLEANUP_LINE_PREFIX)), line

    summary = captured.out.splitlines()[0]
    assert summary.startswith("# ")
    assert "snapshot in" in summary
    assert "2 copied" in summary
    assert "1 unreadable (tinkercg)" in summary
    # a run that copied the database and lost one workspace does not read as total failure
    assert "FAILED" not in summary


def test_the_phase_vocabulary_is_an_enum_not_a_string(tmp_path):
    """R1: a closed set of phases is an enum, per CLAUDE.md's no-stringly-typed rule.

    Three, not the two R1 named: `take_snapshot`'s FIRST copy is the review
    screenshots, and leaving that one unlabelled is what let a `shutil.Error`
    tuple repr reach the operator as the whole diagnosis. CAPTURES prints no
    human line of its own, so AC4's two prefixes (asserted by
    `test_both_phases_are_prefixed_and_the_summary_names_both`) are unaffected
    — it exists so the failure message can name its phase from the vocabulary
    rather than from a loose string.
    """
    assert {phase.value for phase in SnapshotPhase} == {"captures", "database", "memory"}
    assert {status.value for status in MemoryGraphStatus} == {"copied", "absent", "unreadable"}


# ---------------------------------------------------------------------------
# AC5 — sniff before open; no zero-byte destination
# ---------------------------------------------------------------------------


def test_an_unreadable_graph_leaves_no_destination_file(tmp_path, capsys):
    """AC5: the header is sniffed BEFORE any destination is opened or created.

    The original defect created the destination first (`sqlite3.connect(target)`
    in `_backup`), so a failed backup left a 0-byte `memory.db` that the next
    reader sees as corrupt.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    memory = _vault(tmp_path / "vault", valid=("loregarden",), invalid=("blobert",))
    out = tmp_path / "sb"
    opened: list[str] = []
    real_connect = sqlite3.connect

    def recording_connect(target, *args, **kwargs):
        opened.append(str(target))
        return real_connect(target, *args, **kwargs)

    with _env(main_db, memory), patch.object(sqlite3, "connect", recording_connect):
        take_snapshot(out)

    bad_target = out / "memory" / "blobert" / "memory.db"
    assert not bad_target.exists()
    for suffix in ("-wal", "-shm", "-journal"):
        assert not Path(f"{bad_target}{suffix}").exists()
    assert not any(str(bad_target) in path for path in opened), (
        f"the destination was opened despite the sniff: {opened}"
    )
    assert (out / "memory" / "loregarden" / "memory.db").is_file()


def test_an_absent_graph_opens_nothing_either(tmp_path):
    """AC5 names "a source path that does not exist" alongside a bad header."""
    main_db = _db(tmp_path / "loregarden.db", "main")
    memory = _vault(tmp_path / "vault", valid=("loregarden",), bare=("Learnings",))
    out = tmp_path / "sb"

    with _env(main_db, memory):
        snap = take_snapshot(out)

    assert not (out / "memory" / "Learnings").exists()
    outcome = _outcome(snap, "Learnings")
    assert outcome.status is MemoryGraphStatus.ABSENT
    assert outcome.target is None
    assert outcome.error == ""
    assert outcome.source == memory.parent / "Learnings" / "memory.db"


def test_an_unreadable_base_graph_is_reported_and_not_fatal(tmp_path, capsys):
    """AC5 says "a source path", not "a workspace's source path" — the base
    `memory.db` is a candidate too, and today it crashes the run identically.

    SPEC GAP, resolved the other way from GAP-3 after measuring: R6 does not say
    what `memory_sqlite` becomes when the base is unreadable, and `None` was the
    wrong answer. The CLI exports it as the sandbox's graph URL, and
    `LOREGARDEN_MEMORY_SQLITE_URL=''` is NOT read as "none" —
    `config._memory_sqlite_base_path` falls through to the Obsidian vault and
    then the iCloud root, i.e. to the LIVE production graph, which the sandbox
    would then read and write. So it stays a path under `--into` with no file
    behind it, and the sandbox creates its own empty graph there.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    memory = _vault(tmp_path / "vault", valid=("loregarden",), base=None)
    _garbage(memory)
    out = tmp_path / "sb"

    with _env(main_db, memory):
        snap = take_snapshot(out)

    err = capsys.readouterr().err
    assert not (out / "memory" / "memory.db").exists(), "the unreadable base was not copied"
    assert str(memory) in err
    assert snap.memory_sqlite == out / "memory" / "memory.db", (
        "the sandbox's graph must stay inside --into, or the export resolves to the live graph"
    )
    assert (out / "memory" / "loregarden" / "memory.db").is_file()


@pytest.mark.parametrize(
    ("payload", "readable"),
    [
        (SQLITE_HEADER, True),
        (SQLITE_HEADER + b"\x00" * 4096, True),
        (SQLITE_HEADER[:15], False),
        (SQLITE_HEADER[:15] + b"X", False),
        (b"", False),
        (b"SQLite format 2\x00", False),
        (b"sqlite format 3\x00", False),
    ],
)
def test_the_sniff_is_exactly_the_first_sixteen_bytes(tmp_path, payload, readable):
    """Boundary matrix for the shared helper (R11).

    Kills an off-by-one that reads 15 bytes (`SQLite format 3` without its NUL
    terminator passes), one that reads 17, and a case-insensitive compare.
    """
    path = tmp_path / "graph.db"
    path.write_bytes(payload)

    reason = sniff_sqlite_header(path)

    assert (reason == "") is readable, f"{payload!r} -> {reason!r}"
    if not readable:
        assert "SQLite format 3" in reason


def test_the_sniff_reports_a_path_it_cannot_read_rather_than_raising(tmp_path):
    """R12 FAILs when a graph "cannot be read" — so the helper reports the OSError."""
    missing = tmp_path / "nope" / "graph.db"

    reason = sniff_sqlite_header(missing)

    assert reason != ""


# ---------------------------------------------------------------------------
# AC6 — partial copies, interruption, and what was kept
# ---------------------------------------------------------------------------


def test_a_partial_copy_is_removed_and_what_was_kept_is_named(tmp_path, capsys):
    """AC6 + AC11: the destination mid-write goes, sidecars included; the
    completed 4-minute ticket-database copy is kept DELIBERATELY and named.

    A source whose first 16 bytes ARE the header and whose body is not a
    database is the only way past the sniff, so it is the case the cleanup
    exists for.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    memory = _vault(tmp_path / "vault", valid=("loregarden",), header_only=("blobert",))
    into = tmp_path / "sb"

    with _env(main_db, memory):
        snap = take_snapshot(into)

    err = capsys.readouterr().err
    partial = into / "memory" / "blobert" / "memory.db"
    assert not partial.exists()
    for suffix in ("-wal", "-shm", "-journal"):
        assert not Path(f"{partial}{suffix}").exists()

    cleanup = [line for line in err.splitlines() if line.startswith(CLEANUP_LINE_PREFIX)]
    assert len(cleanup) == 1, err
    line = cleanup[0]
    assert str(partial) in line
    assert "Kept" in line
    assert str(snap.database) in line or "loregarden.db" in line
    assert "task sandbox -- --keep" in line
    assert f"rm -rf {into}" in line
    assert line.rstrip().endswith("discard.")
    assert len(re.findall(r"\(\d+(?:\.\d+)? ?[KMGT]?i?B\)", line)) == 2, f"two sizes in {line!r}"

    # kept deliberately: the completed copies are still there and still readable
    assert _read(snap.database) == "main"
    assert _read(into / "memory" / "loregarden" / "memory.db") == "loregarden"


def test_when_nothing_completed_the_cleanup_line_says_there_is_nothing_to_reuse(tmp_path, capsys):
    """AC11's second wording. A mutant that always prints "Kept …" would claim a
    copy the operator does not have."""
    into = tmp_path / "sb"

    with _env(
        None, None, snapshot=_raising_main_db(sqlite3.DatabaseError("torn"), partial_bytes=4096)
    ):
        assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 1

    err = capsys.readouterr().err
    cleanup = [line for line in err.splitlines() if line.startswith(CLEANUP_LINE_PREFIX)]
    assert len(cleanup) == 1, err
    assert "Nothing else was copied, so there is nothing to reuse" in cleanup[0]
    assert cleanup[0].rstrip().endswith(str(into))
    assert not (into / "loregarden.db").exists()


def test_the_partial_copys_sidecars_go_with_it(tmp_path, capsys):
    """A `-journal` sidecar was measured beside the 4.00 GB partial. Removing the
    file and leaving the sidecar is a mutant the plain cleanup test passes."""
    into = tmp_path / "sb"
    failing = _raising_main_db(sqlite3.DatabaseError("torn"), partial_bytes=4096, sidecars=True)

    with _env(None, None, snapshot=failing):
        assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 1

    target = into / "loregarden.db"
    assert not target.exists()
    for suffix in ("-wal", "-shm", "-journal"):
        assert not Path(f"{target}{suffix}").exists()


def test_a_keyboard_interrupt_mid_copy_removes_the_partial_copy(tmp_path, capsys):
    """AC11: Ctrl-C is a CLI's focus analogue, and R8 requires a `finally` with no
    `except` to waive — so a `try/except Exception` mutant leaks the partial."""
    into = tmp_path / "sb"
    failing = _raising_main_db(KeyboardInterrupt(), partial_bytes=4096)

    with _env(None, None, snapshot=failing), pytest.raises(KeyboardInterrupt):
        take_snapshot(into)

    assert not (into / "loregarden.db").exists()
    assert CLEANUP_LINE_PREFIX in capsys.readouterr().err


def test_a_successful_snapshot_keeps_every_copy_it_made(tmp_path, capsys):
    """RISK-6: the tracking local must be CLEARED after each backup returns.

    Left set, the `finally` deletes the last good copy on a clean return — and
    every other test here would still pass.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    memory = _vault(tmp_path / "vault", valid=("blobert", "loregarden"))
    into = tmp_path / "sb"

    with _env(main_db, memory):
        snap = take_snapshot(into)

    assert _read(snap.database) == "main"
    assert _read(snap.memory_sqlite) == "base"
    for slug in ("blobert", "loregarden"):
        assert _read(into / "memory" / slug / "memory.db") == slug
    err = capsys.readouterr().err
    assert CLEANUP_LINE_PREFIX not in err
    assert "FAILED" not in err


# ---------------------------------------------------------------------------
# AC8 — a skip and a failure in one run
# ---------------------------------------------------------------------------


def test_a_skip_and_a_failure_in_one_run_are_both_named_and_neither_is_fatal(tmp_path, capsys):
    """AC8, over the live shape: 9 directories, one with no graph, one unreadable.

    The bad graphs are first and last alphabetically, so a loop that stops at
    the first failure, or that drops the tail, is visible.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    memory = _vault(
        tmp_path / "vault",
        valid=("lore-eden", "loregarden", "loremaker", "tinkercg"),
        invalid=("blobert", "zz-trailing"),
        bare=("BlogPosts", "Checkpoints", "Learnings"),
    )
    into = tmp_path / "sb"

    with _env(main_db, memory):
        code = cli_main(["sandbox", "snapshot", "--into", str(into)])

    captured = capsys.readouterr()
    assert code == 0, captured.err

    err = captured.err
    assert str(memory.parent / "blobert" / "memory.db") in err
    assert str(memory.parent / "zz-trailing" / "memory.db") in err
    skipped = [ln for ln in _lines(err, MEMORY_PREFIX) if "skipped" in ln]
    assert len(skipped) == 1
    assert "3 directories held none" in skipped[0]
    for name in ("BlogPosts", "Checkpoints", "Learnings"):
        assert name in skipped[0]

    for slug in ("lore-eden", "loregarden", "loremaker", "tinkercg"):
        assert _read(into / "memory" / slug / "memory.db") == slug
    for slug in ("blobert", "zz-trailing"):
        assert not (into / "memory" / slug / "memory.db").exists()


def test_the_outcome_list_is_one_entry_per_directory_in_a_stable_order(tmp_path):
    """Determinism: same input, same result. The summary's slug lists and the
    skipped line's names are built from this order, so an unsorted
    `Path.iterdir()` makes both non-reproducible."""
    main_db = _db(tmp_path / "loregarden.db", "main")
    memory = _vault(
        tmp_path / "vault",
        valid=("loregarden", "blobert"),
        invalid=("tinkercg",),
        bare=("Memory", "Learnings"),
    )

    with _env(main_db, memory):
        first = take_snapshot(tmp_path / "a")
    with _env(main_db, memory):
        second = take_snapshot(tmp_path / "b")

    names = [o.workspace for o in first.memory]
    assert names == sorted(names)
    assert names == ["Learnings", "Memory", "blobert", "loregarden", "tinkercg"]
    assert [(o.workspace, o.status) for o in first.memory] == [
        (o.workspace, o.status) for o in second.memory
    ]


def test_a_copied_outcome_carries_its_target_and_no_error(tmp_path):
    """R6's own invariant: `target` is None unless COPIED, `error` is "" unless
    UNREADABLE. A model that always fills both reads as a failure everywhere."""
    main_db = _db(tmp_path / "loregarden.db", "main")
    memory = _vault(
        tmp_path / "vault", valid=("loregarden",), invalid=("blobert",), bare=("Memory",)
    )
    into = tmp_path / "sb"

    with _env(main_db, memory):
        snap = take_snapshot(into)

    for outcome in snap.memory:
        assert outcome.source.is_absolute()
        if outcome.status is MemoryGraphStatus.COPIED:
            assert outcome.target == into / "memory" / outcome.workspace / "memory.db"
            assert outcome.error == ""
        else:
            assert outcome.target is None
        assert (outcome.error != "") is (outcome.status is MemoryGraphStatus.UNREADABLE)


# ---------------------------------------------------------------------------
# AC9 — stdout stays shell-parseable (the hard constraint)
# ---------------------------------------------------------------------------


#: lg-carry-product-2951 criterion 1. A memory-root directory NAME reaches the
#: single `#` summary comment, and `scripts/sandbox.sh` sources that stdout, so
#: each of these five characters gets its own scenario.
#:
#: The label is the parametrize parameter and the hostile name is the value,
#: because the label reaches both the `env-{scenario}.sh` filename and pytest's
#: node id — a `\n` or a `/` in either is a failure of the harness rather than
#: of the thing under test.
#:
#: Each name is planted with `invalid=`, and that is the whole point: only the
#: `unreadable` clause of `cli/sandbox._memory_summary` INTERPOLATES a directory
#: name. `valid=` is copied and merely counted, `bare=` becomes "N directories
#: held none" and is never named — so the same scenario built either of those
#: ways passes `bash -n` while the hostile name never reaches stdout at all.
HOSTILE_MEMORY_DIR_NAMES = {
    "newline": "we\nird",
    "backtick": "we`id`ird",
    "dollar": "we$(id)ird",
    "quote": "we'ird",
    "semicolon": "we;ird",
}

#: What the `#` comment must be seen to say, per scenario. The newline case is
#: FLATTENED by `cli/sandbox._one_line`, and asserting the flattened form is
#: what proves `_one_line` ran rather than the fixture having asserted nothing.
HOSTILE_NAME_IN_COMMENT = {**HOSTILE_MEMORY_DIR_NAMES, "newline": "we ird"}


@pytest.mark.parametrize(
    "scenario",
    [
        "skip",
        "fail",
        "both",
        "clean",
        "unconfigured",
        "empty_root",
        *HOSTILE_MEMORY_DIR_NAMES,
    ],
)
def test_stdout_still_parses_as_shell(tmp_path, capsys, scenario):
    """HARD CONSTRAINT: `scripts/sandbox.sh:62-68` redirects this command's stdout
    into `env.sh` and `source`s it. A human line there is a bash syntax error and
    the sandbox dies ON THE FIX. Checked twice: per line, and with `bash -n`.

    The five hostile-name scenarios are lg-carry-product-2951 criterion 1: a
    memory-root directory whose name holds a newline, a backtick, a `$`, a quote
    or a `;` cannot change the SHAPE of the comment. They assert the name is on
    stdout as well as that bash accepted the file, because a scenario that only
    ran `bash -n` would pass while proving nothing (R1).
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    builds = {
        "skip": {"valid": ("loregarden",), "bare": ("Learnings", "Memory")},
        "fail": {"invalid": ("blobert",), "valid": ("loregarden",)},
        "both": {"invalid": ("blobert",), "valid": ("loregarden",), "bare": ("Learnings",)},
        "clean": {"valid": ("blobert", "loregarden")},
        "empty_root": {"bare": ("BlogPosts", "Checkpoints")},
        **{
            label: {"invalid": (name,), "valid": ("loregarden",)}
            for label, name in HOSTILE_MEMORY_DIR_NAMES.items()
        },
    }
    memory = None if scenario == "unconfigured" else _vault(tmp_path / "vault", **builds[scenario])
    into = tmp_path / "sb"

    with _env(main_db, memory):
        assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 0

    out = capsys.readouterr().out
    for line in out.splitlines():
        assert line.startswith("# ") or line.startswith("export "), (
            f"{scenario}: {line!r} on stdout would be sourced by scripts/sandbox.sh"
        )
    assert out.count("\n#") == 0, "exactly one `#` comment, the line the wrapper echoes"

    if scenario in HOSTILE_MEMORY_DIR_NAMES:
        comment = next(line for line in out.splitlines() if line.startswith("# "))
        expected = HOSTILE_NAME_IN_COMMENT[scenario]
        assert f"1 unreadable ({expected})" in comment, (
            f"{scenario}: the lost workspace is not named in {comment!r}; a scenario that "
            "does not put the hostile name on stdout proves nothing about sanitizing it"
        )
        # The raw name may only appear in its flattened form: a surviving
        # newline would have split the comment and re-opened the injection.
        assert HOSTILE_MEMORY_DIR_NAMES[scenario] in comment or scenario == "newline"
        assert "we\nird" not in out

    bash = shutil.which("bash")
    assert bash, "bash is the shell scripts/sandbox.sh sources this with"
    script = tmp_path / f"env-{scenario}.sh"
    script.write_text(out)
    parsed = subprocess.run([bash, "-n", str(script)], capture_output=True, text=True)
    assert parsed.returncode == 0, parsed.stderr


# ---------------------------------------------------------------------------
# AC10 — the five states of the memory phase
# ---------------------------------------------------------------------------


def test_the_five_states_of_the_memory_phase(tmp_path, capsys):
    """AC10, all five, in one place so none can be quietly dropped."""
    main_db = _db(tmp_path / "loregarden.db", "main")

    # LOADING: each phase announces itself before it copies
    memory = _vault(tmp_path / "v1", valid=("loregarden",))
    with _env(main_db, memory):
        take_snapshot(tmp_path / "s1")
    err = capsys.readouterr().err
    assert any(ln.startswith(DATABASE_PREFIX) for ln in err.splitlines())
    assert any(ln.startswith(MEMORY_PREFIX) for ln in err.splitlines())

    # EMPTY (a): no graph configured — no path-at-fault, no failure word
    with _env(main_db, None):
        take_snapshot(tmp_path / "s2")
    err = capsys.readouterr().err
    expected = (
        f"{MEMORY_PREFIX}none configured (LOREGARDEN_MEMORY_SQLITE_URL is unset)"
        " — the sandbox starts with an empty graph"
    )
    assert expected in err.splitlines()
    assert "FAILED" not in err and "skipped" not in err

    # EMPTY (b): directories, none holding a graph
    memory = _vault(
        tmp_path / "v3",
        base=None,
        bare=("BlogPosts", "Checkpoints", "Learnings", "Memory", "a", "b", "c", "d", "e"),
    )
    with _env(main_db, memory):
        take_snapshot(tmp_path / "s3")
    err = capsys.readouterr().err
    assert f"{MEMORY_PREFIX}0 of 9 directories held a graph — nothing to copy" in err.splitlines()
    assert "FAILED" not in err

    # ERROR: per workspace, non-fatal, remaining workspaces still copied
    memory = _vault(tmp_path / "v4", valid=("loregarden",), invalid=("blobert",))
    with _env(main_db, memory):
        snap = take_snapshot(tmp_path / "s4")
    err = capsys.readouterr().err
    assert "FAILED blobert" in err
    assert [o.workspace for o in snap.copied] == ["loregarden"]

    # SKIPS: one line with a count and every name, not one line each
    memory = _vault(tmp_path / "v5", valid=("loregarden",), bare=("Learnings", "Memory"))
    with _env(main_db, memory):
        take_snapshot(tmp_path / "s5")
    err = capsys.readouterr().err
    skipped = [ln for ln in _lines(err, MEMORY_PREFIX) if "skipped" in ln]
    assert len(skipped) == 1
    assert "2 directories held none, skipped (Learnings, Memory)" in skipped[0]


def test_the_two_empty_wordings_never_name_a_path_at_fault(tmp_path, capsys):
    """AC10 says so verbatim. A mutant that reuses the FAILED formatter for an
    empty memory root would end those lines in a path and name a command."""
    main_db = _db(tmp_path / "loregarden.db", "main")
    memory = _vault(tmp_path / "v", base=None, bare=("Learnings",))
    into = tmp_path / "sb"

    with _env(main_db, None):
        take_snapshot(into)
    unconfigured = capsys.readouterr().err
    with _env(main_db, memory):
        take_snapshot(tmp_path / "sb2")
    empty = capsys.readouterr().err

    for err in (unconfigured, empty):
        line = next(
            ln
            for ln in _lines(err, MEMORY_PREFIX)
            if "nothing to copy" in ln or "none configured" in ln
        )
        assert "FAIL" not in line
        assert not any(cmd in line for cmd in _sanctioned(into))
        assert not line.rstrip().endswith(".db")


def test_the_skipped_clause_is_omitted_when_nothing_was_skipped(tmp_path, capsys):
    """R5: "the skipped clause is omitted when the count is 0". A mutant that
    always renders it prints "0 directories held none, skipped ()"."""
    main_db = _db(tmp_path / "loregarden.db", "main")
    memory = _vault(tmp_path / "vault", valid=("blobert", "loregarden"))

    with _env(main_db, memory):
        take_snapshot(tmp_path / "sb")

    # Scoped to the memory phase's own lines: this test's `tmp_path` is named
    # after the test, so every path printed anywhere contains "skipped" and a
    # whole-stderr assertion is a false positive rather than a mutant.
    memory_lines = _lines(capsys.readouterr().err, MEMORY_PREFIX)
    assert not [line for line in memory_lines if "skipped" in line], memory_lines
    assert f"{MEMORY_PREFIX}2 graphs copied (blobert, loregarden)" in memory_lines


def test_progress_is_reported_only_on_a_tty(tmp_path, capsys):
    """AC10 + RISK-4: ~966 callbacks on the live 1,979,411-page database. In a
    captured log (what `scripts/sandbox.sh` creates) only start and done appear.
    """

    class _Tty:
        def __init__(self) -> None:
            self.text = ""

        def write(self, chunk: str) -> int:
            self.text += chunk
            return len(chunk)

        def flush(self) -> None:
            return None

        def isatty(self) -> bool:
            return True

    main_db = _db(tmp_path / "loregarden.db", "main")
    tty = _Tty()
    with _env(main_db, None, snapshot=_progress_main_db(main_db)), patch.object(sys, "stderr", tty):
        take_snapshot(tmp_path / "tty")
    on_tty = [ln for ln in tty.text.splitlines() if "%" in ln]
    assert on_tty, f"a true percentage is available before the copy: {tty.text!r}"
    assert all(ln.startswith(DATABASE_PREFIX) for ln in on_tty)

    with _env(main_db, None, snapshot=_progress_main_db(main_db)):
        take_snapshot(tmp_path / "log")
    captured = capsys.readouterr().err
    assert "%" not in captured, f"a captured log gets start and done only: {captured!r}"
    database_lines = _lines(captured, DATABASE_PREFIX)
    assert len(database_lines) == 2, database_lines
    assert str(tmp_path / "log" / "loregarden.db") in database_lines[-1]
    assert re.search(r"\d+(\.\d+)?\s*s", database_lines[-1]), database_lines[-1]


def test_the_progress_lines_are_rate_limited(tmp_path):
    """RISK-4's other half: 966 unthrottled lines flood even a TTY. Five
    callbacks inside one 2.0 s window must not produce five lines."""

    class _Tty:
        def __init__(self) -> None:
            self.text = ""

        def write(self, chunk: str) -> int:
            self.text += chunk
            return len(chunk)

        def flush(self) -> None:
            return None

        def isatty(self) -> bool:
            return True

    main_db = _db(tmp_path / "loregarden.db", "main")
    tty = _Tty()
    with (
        _env(main_db, None, snapshot=_progress_main_db(main_db, calls=200)),
        patch.object(sys, "stderr", tty),
    ):
        take_snapshot(tmp_path / "tty")

    assert len([ln for ln in tty.text.splitlines() if "%" in ln]) <= 2


# ---------------------------------------------------------------------------
# AC11 — exit status, the degraded summary, and the lock
# ---------------------------------------------------------------------------


def test_a_memory_failure_exits_zero_and_a_database_failure_does_not(tmp_path, capsys):
    """AC11: the operator's goal is a running sandbox, and dying costs the
    measured ~4-minute copy again. Non-zero only when the database phase failed.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    memory = _vault(tmp_path / "vault", invalid=("blobert",), bare=("Learnings",))

    with _env(main_db, memory):
        assert cli_main(["sandbox", "snapshot", "--into", str(tmp_path / "ok")]) == 0
    out = capsys.readouterr().out
    assert "export LOREGARDEN_SANDBOX=1" in out, "a degraded run still prints its env"

    with _env(None, None, snapshot=_raising_main_db(sqlite3.DatabaseError("torn"))):
        assert cli_main(["sandbox", "snapshot", "--into", str(tmp_path / "bad")]) == 1
    assert capsys.readouterr().out == ""


def test_the_summary_comment_names_the_lost_workspace(tmp_path, capsys):
    """AC11: `scripts/sandbox.sh:65` echoes only `head -1 "$ENV_FILE"`, so the
    `#` comment itself must carry the degradation. A snapshot that lost a
    workspace's memories while that line reads as success fails this criterion.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    memory = _vault(
        tmp_path / "vault",
        valid=("lore-eden", "loregarden", "loremaker", "tinkercg"),
        invalid=("blobert",),
        bare=("Learnings",),
    )
    into = tmp_path / "sb"

    with _env(main_db, memory):
        assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 0

    summary = capsys.readouterr().out.splitlines()[0]
    assert summary == (
        f"# snapshot in {into}; memory graphs: 4 copied, 1 unreadable (blobert), "
        "1 directories held none"
    )


@pytest.mark.parametrize(
    ("build", "expected"),
    [
        ({"valid": ("blobert", "loregarden")}, "memory graphs: 2 copied"),
        (
            {"valid": ("loregarden",), "bare": ("Learnings",)},
            "memory graphs: 1 copied, 1 directories held none",
        ),
        (
            {"valid": ("loregarden",), "invalid": ("blobert",)},
            "memory graphs: 1 copied, 1 unreadable (blobert)",
        ),
        ({"base": None}, "memory graphs: none found"),
    ],
)
def test_the_summary_omits_zero_counts(tmp_path, capsys, build, expected):
    """R7: clauses with a zero count are omitted, and all three zero renders
    `none found`. A mutant that always prints all three reads
    "2 copied, 0 unreadable (), 0 directories held none"."""
    main_db = _db(tmp_path / "loregarden.db", "main")
    memory = _vault(tmp_path / "vault", **build)
    into = tmp_path / "sb"

    with _env(main_db, memory):
        assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 0

    summary = capsys.readouterr().out.splitlines()[0]
    assert summary == f"# snapshot in {into}; {expected}"


def test_an_unconfigured_graph_summary_says_so(tmp_path, capsys):
    main_db = _db(tmp_path / "loregarden.db", "main")
    into = tmp_path / "sb"

    with _env(main_db, None):
        assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 0

    assert capsys.readouterr().out.splitlines()[0] == (
        f"# snapshot in {into}; no memory graph configured"
    )


def test_a_second_run_refuses_and_names_the_holder(tmp_path, capsys):
    """AC11 (CUTTABLE): two concurrent ~3.3 GB writes into one directory against
    the measured 6.4 GiB free. Refusing is cheaper than racing.

    lg-carry-product-3071 changed WHAT makes the holder a holder, and this test
    had to change with it: a lock FILE naming a live pid no longer refuses
    anything, because an abandoned file is taken over whatever its pid says.
    The holder here therefore holds what the service now holds — an advisory
    lock on its own descriptor, which conflicts across descriptions even inside
    one process. The behaviour dropped is liveness by `os.kill(pid, 0)`; the
    refusal, its wording and its path-at-the-end are unchanged.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    into = tmp_path / "sb"
    into.mkdir(parents=True)
    lock = into / "snapshot.lock"
    holder = os.getppid()
    record = json.dumps({"pid": holder, "started_at": "2026-12-03T11:22:33"})

    with _a_live_holder(lock, record):
        with _env(main_db, None):
            code = cli_main(["sandbox", "snapshot", "--into", str(into)])
        captured = capsys.readouterr()
        assert lock.exists(), "another run's lock is not stolen"

    assert code == 1
    message = next(ln for ln in captured.err.splitlines() if "SandboxSnapshotError:" in ln)
    assert str(holder) in message
    assert "2026-12-03T11:22:33" in message
    assert "task sandbox -- --keep" in message
    assert message.rstrip().endswith(str(lock))
    assert not (into / "loregarden.db").exists(), "it refuses BEFORE spending the copy"
    assert captured.out == ""


def test_a_lock_whose_pid_is_gone_is_reclaimed(tmp_path, capsys):
    """AC11: a crashed run must not wedge the sandbox forever.

    lg-carry-product-3071 keeps the guarantee and drops the word. The old
    assertion was `"reclaim" in err.lower()`, and there is no reclaim left: an
    abandoned lock file holds no advisory lock, so it is TAKEN OVER, and the
    line says so without claiming the pid it names is gone — which this code
    never probes and cannot know. The pid still has to appear, because it is
    the one fact the file carries about who was here.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    into = tmp_path / "sb"
    into.mkdir(parents=True)
    # a reaped child's pid is free; nothing can answer os.kill(pid, 0) for it.
    # Popen, not run(): CompletedProcess carries no pid.
    reaped = subprocess.Popen([sys.executable, "-c", ""])  # noqa: S603
    assert reaped.wait() == 0
    dead = reaped.pid
    lock = into / "snapshot.lock"
    lock.write_text(json.dumps({"pid": dead, "started_at": "2026-12-03T11:22:33"}))

    with _env(main_db, None):
        assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 0

    err = capsys.readouterr().err
    assert str(dead) in err
    assert "took over a snapshot lock" in err, err
    assert "reclaim" not in err.lower(), "the retired wording went with the retired behaviour"
    assert (into / "loregarden.db").is_file()


def test_the_lock_is_released_so_the_next_run_is_not_refused(tmp_path, capsys):
    """R9 "released in a finally". A lock that is taken and never released makes
    the SECOND `task sandbox` refuse — and every other lock test still passes."""
    main_db = _db(tmp_path / "loregarden.db", "main")
    into = tmp_path / "sb"

    with _env(main_db, None):
        assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 0
        capsys.readouterr()
        assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 0

    assert not (into / "snapshot.lock").exists()
    assert "SandboxSnapshotError" not in capsys.readouterr().err


def test_the_lock_is_released_even_when_the_database_phase_fails(tmp_path, capsys):
    """The failure path is the one that strands a lock, and it is the path a
    retry takes. A `finally` is required; a release at the end of the happy
    path passes the test above and wedges the retry."""
    into = tmp_path / "sb"

    with _env(None, None, snapshot=_raising_main_db(sqlite3.DatabaseError("torn"))):
        assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 1

    assert not (into / "snapshot.lock").exists()


@pytest.mark.parametrize("base_state", ["absent", "unreadable"])
def test_a_base_graph_that_is_absent_or_unreadable_is_reported_and_keeps_the_sandbox_sandboxed(
    tmp_path, capsys, base_state
):
    """AC5: "A source path that does not exist, or whose first 16 bytes are not
    `b'SQLite format 3\\x00'`, is reported".

    The base `memory.db` is such a source. An absent one is reported by no line
    at all today, and both routes set `memory_sqlite=None`, which `cli/sandbox.py`
    exports as `LOREGARDEN_MEMORY_SQLITE_URL=''`. An empty value is NOT read as
    "none": `config._memory_sqlite_base_path` falls through to the Obsidian vault
    and then to the iCloud root, so the sandbox server reads and WRITES the live
    production memory graph instead of the copy this snapshot just made.
    """
    main_db = _db(tmp_path / "loregarden.db", "main")
    memory = _vault(tmp_path / "vault", valid=("loregarden",), base=None)
    if base_state == "unreadable":
        _garbage(memory)
    into = tmp_path / "sb"

    with _env(main_db, memory):
        assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 0

    captured = capsys.readouterr()
    assert str(memory) in captured.err, (
        f"a base graph that is {base_state} is a source path AC5 says must be reported"
    )
    exported = [
        line for line in captured.out.splitlines() if "LOREGARDEN_MEMORY_SQLITE_URL=" in line
    ]
    assert exported, captured.out
    url = exported[0].split("=", 1)[1].strip("'")
    assert url, (
        "an empty LOREGARDEN_MEMORY_SQLITE_URL falls through to the live iCloud graph, "
        "so the sandbox would read and write production's memories"
    )
    assert str(into) in url, f"the sandbox's graph must live under {into}, not at {url}"


def test_a_captures_failure_is_not_a_bare_storage_error(tmp_path, capsys):
    """AC3 over the FIRST copy `take_snapshot` makes, not only the two it labels.

    `take_snapshot` calls `snapshot_captures` before it reaches the database,
    and nothing wraps it. An unreadable screenshot makes `shutil.copytree`
    raise, the exception escapes unwrapped, and `cli/main.py:98` renders it as
    `Error: [Errno 13] Permission denied: '…'` — one line, no phase, no attempt,
    no remediation. That is the exact shape of the defect this ticket is about
    ("a SQLite error is reported verbatim as the whole diagnosis"), surviving on
    the one phase that runs first. Labelling the captures copy is inside the
    ticket's scope: its exclusion is "beyond labelling it".
    """
    main_db = _db(tmp_path / "main" / "loregarden.db", "main")
    captures = tmp_path / "captures"
    unreadable = captures / "t1" / "shot.png"
    unreadable.parent.mkdir(parents=True)
    unreadable.write_bytes(b"\x89PNG\r\n\x1a\n")
    unreadable.chmod(0o000)
    into = tmp_path / "sb"

    try:
        with _env(main_db, None, captures=captures):
            code = cli_main(["sandbox", "snapshot", "--into", str(into)])
    finally:
        unreadable.chmod(0o600)

    captured = capsys.readouterr()
    assert code == 1
    rendered = [line for line in captured.err.splitlines() if "Error" in line]
    assert len(rendered) == 1, captured.err
    message = rendered[0]
    assert message.startswith("SandboxSnapshotError:"), message
    assert "screenshot" in message or "captures" in message
    assert str(into / "review-captures") in message
    assert "PermissionError" in message or "Error: [Errno 13]" in message
    assert any(cmd in message for cmd in _sanctioned(into))


# ---------------------------------------------------------------------------
# SNAP-COLLIDE — a snapshot refuses an `--into` that resolves onto its own source
#
# Criteria 1-3 (behaviour, one helper, the census) and criteria 4-12 (ui-design).
# The two refusal messages are pinned VERBATIM by criteria 8 and 9, so they live
# here as the templates the tests substitute into, once, rather than retyped per
# test — a second copy in a second test is a second rule that can drift.
# ---------------------------------------------------------------------------

#: Criterion 8, VERBATIM. Only `{source}` and `{target}` are substituted, both
#: absolute and resolved (in a collision they render as the same string, which
#: is assumption 1: the line still ends in the path at fault).
DATABASE_REFUSAL = (
    "sandbox: database: REFUSED — the snapshot would write the live control-plane database "
    "over itself and delete it: the live file is {source} and --into makes its copy {target}, "
    "the same file. Nothing was removed. Pass a --into whose directory holds neither the live "
    "database nor the memory graphs: {target}"
)

#: Criterion 9, VERBATIM. `{source_root}` is `resolved_memory_sqlite_path().parent`,
#: `{memory_root}` is `into / "memory"`. ONE line for every graph, not one per
#: workspace: one `--into` is the single cause.
MEMORY_REFUSAL = (
    "sandbox: memory: REFUSED — the snapshot would write the live memory graphs over "
    "themselves and delete them: the live graphs are in {source_root} and --into makes their "
    "copy {memory_root}, the same directory. Nothing was removed. Pass a --into whose "
    "directory holds neither the live database nor the memory graphs: {memory_root}"
)

MODULE_SOURCE = Path(sandbox_snapshot.__file__).read_text()
MODULE_TREE = ast.parse(MODULE_SOURCE)
REVIEW_KIT_SOURCE = Path(review_kit.__file__).read_text()
REVIEW_KIT_TREE = ast.parse(REVIEW_KIT_SOURCE)
PATH_RESOLVE_SOURCE = Path(path_resolve.__file__).read_text()
PATH_RESOLVE_TREE = ast.parse(PATH_RESOLVE_SOURCE)
#: Criterion 12: the comparison lives in ONE module both consumers import, and
#: the count that proves "one implementation" has to span all three — after the
#: move, a count over `sandbox_snapshot` alone reads 0 on correct code and
#: cannot see a second copy written into `review_kit`.
GUARDED_MODULES = {
    "sandbox_snapshot": (MODULE_TREE, MODULE_SOURCE),
    "review_kit": (REVIEW_KIT_TREE, REVIEW_KIT_SOURCE),
    "path_resolve": (PATH_RESOLVE_TREE, PATH_RESOLVE_SOURCE),
}
#: Module-level functions that were already shared between two or more of the
#: three guarded sites before this ticket. Named so the "one comparison helper"
#: test excludes them deliberately rather than by accident.
PRE_EXISTING_SHARED_HELPERS = frozenset({"_clear", "_writing", "_say", "_size", "_discard_partial"})


@contextmanager
def _collide_env(*, database: Path, memory: Path | None, captures: Path | None = None):
    """The real boundaries, not the fakes — this is what R3 is about.

    `_env` patches `snapshot_database` away, and its fake reads a path that has
    nothing to do with `settings.database_url`; a collision test built on it
    passes under the UNFIXED code, because the fake never deletes the real
    source. So this patches `settings.database_url` itself and leaves
    `snapshot_database` alone. `settings.repo_root` is irrelevant here because
    every path is absolute.

    The captures source is pointed at an empty throwaway directory outside
    `into`, so the captures phase's own guard passes and the database/memory
    guards are what the test is actually exercising. (That guard is this
    ticket's third site as of the scope round; the tests that drive IT pass
    `captures=` explicitly.)
    """
    with tempfile.TemporaryDirectory(prefix="lg-captures-") as empty:
        with (
            patch.object(settings, "database_url", sqlite_url_for_path(database)),
            patch.object(sandbox_snapshot, "resolved_memory_sqlite_path", return_value=memory),
            patch.object(settings, "review_captures_dir", captures or Path(empty)),
        ):
            yield


def _sidecars(path: Path) -> list[Path]:
    return [Path(f"{path}{suffix}") for suffix in ("-wal", "-shm", "-journal")]


# --- criterion 1, 8, 11, 12: the database phase ----------------------------


def test_a_snapshot_into_the_live_databases_own_directory_refuses_and_keeps_the_row(
    tmp_path, capsys
):
    """Criteria 1, 8, 11, 12 (S1): the live database survives, with its row.

    R6: asserting "something raised" passes while the file is gone, which is the
    whole harm. So the source is a REAL database holding a known row, and the
    row is read back afterwards. Under the unfixed code `_copy_database`
    unlinks `into/loregarden.db` — which IS the live file — before
    `snapshot_database` resolves its source from `settings.database_url`, so
    the read-back is what fails.

    R4/criterion 7: the refusal is a PRECHECK, so `_copy_captures` has not yet
    replaced `into/review-captures` inside the operator's live data directory.
    R8/criterion 12: the lock is claimed first and released by the existing
    `finally`, so nothing is left behind.
    """
    into = tmp_path / "data"
    live = _db(into / "loregarden.db", "IRREPLACEABLE")
    memory = _vault(tmp_path / "vault", valid=("loregarden",))

    with _collide_env(database=live, memory=memory):
        with pytest.raises(SandboxSnapshotError) as raised:
            take_snapshot(into)

    resolved = str(live.resolve())
    assert str(raised.value) == DATABASE_REFUSAL.format(source=resolved, target=resolved)
    assert live.exists(), "the live control-plane database was deleted by a refusal"
    assert _read(live) == "IRREPLACEABLE"
    assert [s for s in _sidecars(live) if s.exists()] == [], "a sidecar was unlinked"
    assert not (into / CAPTURES_DIR_NAME).exists(), (
        "the captures phase ran before the refusal, inside the operator's live data directory"
    )
    assert not (into / "snapshot.lock").exists(), "the refusal left its lock behind"
    assert not (into / "memory").exists()

    captured = capsys.readouterr()
    assert "copying" not in captured.out + captured.err, (
        "criterion 11: a refused run must never print a `copying …` or progress line"
    )
    assert captured.out == "", "a refusal prints nothing on the shell-parsed stdout channel"


def test_a_colliding_database_with_memory_unconfigured_refuses_with_the_database_line(
    tmp_path, capsys
):
    """Criterion 2's `None` arm (S3): no memory configured is not an AttributeError.

    Assumption 3: `resolved_memory_sqlite_path()` returning `None` means there
    is no memory source to collide with, so the memory half of the precheck is
    SKIPPED and the database half still refuses. The mutant this kills is a
    precheck that reads `.parent` off the `None` before testing it.
    """
    into = tmp_path / "data"
    live = _db(into / "loregarden.db", "IRREPLACEABLE")

    with _collide_env(database=live, memory=None):
        with pytest.raises(SandboxSnapshotError) as raised:
            take_snapshot(into)

    resolved = str(live.resolve())
    assert str(raised.value) == DATABASE_REFUSAL.format(source=resolved, target=resolved)
    assert _read(live) == "IRREPLACEABLE"


def test_copy_database_refuses_the_collision_with_the_precheck_bypassed(tmp_path):
    """Criterion 2's backstop, half one (S5): `_copy_database` called directly.

    R4's mutant in reverse — a guard that exists ONLY in `take_snapshot` leaves
    the `_clear` at `_copy_database` unguarded for every other caller and for
    every later refactor that moves the call. The criterion names the `_clear`
    site as a backstop, so the site itself must refuse.
    """
    into = tmp_path / "data"
    live = _db(into / "loregarden.db", "IRREPLACEABLE")
    state = sandbox_snapshot._Writing(into=into)

    with _collide_env(database=live, memory=None):
        with pytest.raises(SandboxSnapshotError):
            sandbox_snapshot._copy_database(into, state)

    assert _read(live) == "IRREPLACEABLE"
    assert [s for s in _sidecars(live) if s.exists()] == []


# --- criterion 2, 9, 10: the memory phase ----------------------------------


def _colliding_memory_root(tmp_path: Path) -> tuple[Path, Path]:
    """A live memory root an `--into` resolves straight onto.

    `_copy_memory` derives every memory target from `into / "memory"`, so the
    ONE condition is `resolved_memory_sqlite_path().parent == into / "memory"`.
    A root literally named `memory` with `--into` its parent is that condition,
    and it covers the base graph and every per-workspace graph at once.
    """
    root = tmp_path / "vault" / MEMORY_DIR_NAME
    base = _vault(root, valid=("loregarden", "blobert"), base="BASE-GRAPH")
    return base, root.parent


def test_a_snapshot_into_the_live_memory_root_refuses_and_keeps_every_graph(tmp_path, capsys):
    """Criteria 2, 9, 12 (S2): the base graph and every workspace graph survive.

    One line for all of them, not one per workspace (criterion 9), because one
    `--into` is the single cause. The rows are read back: a refusal that raised
    after `_backup` had already `_clear`ed the base graph passes an
    "it raised" assertion and has still destroyed the operator's memories.
    """
    base, into = _colliding_memory_root(tmp_path)
    live_db = _db(tmp_path / "live" / "loregarden.db", "main")

    with _collide_env(database=live_db, memory=base):
        with pytest.raises(SandboxSnapshotError) as raised:
            take_snapshot(into)

    root = str(base.parent.resolve())
    assert str(raised.value) == MEMORY_REFUSAL.format(source_root=root, memory_root=root)
    assert _read(base) == "BASE-GRAPH"
    assert _read(base.parent / "loregarden" / "memory.db") == "loregarden"
    assert _read(base.parent / "blobert" / "memory.db") == "blobert"
    assert _read(live_db) == "main", "the database phase ran at all on a memory collision"
    assert not (into / "loregarden.db").exists()
    assert not (into / CAPTURES_DIR_NAME).exists()
    assert not (into / "snapshot.lock").exists()

    captured = capsys.readouterr()
    assert "copying" not in captured.out + captured.err
    assert captured.out == ""


def test_the_memory_refusal_is_fatal_and_reaches_the_operator(tmp_path, capsys):
    """Criterion 10 / R1: swallowed, this refusal is WORSE than the bug.

    `_copy_graph` and `_copy_base_graph` each wrap their `_backup` in a broad
    `except Exception` that converts any failure into a non-fatal UNREADABLE
    outcome. A `SandboxSnapshotError` caught there means: exit 0, the operator
    reads "unreadable graph", and `snap.memory_sqlite` is handed back as the
    LIVE base graph for the sandbox server to open read-WRITE. A prevented
    deletion becomes live-graph corruption.

    So this drives the whole CLI: non-zero exit, the REFUSED line on stderr,
    nothing on the shell-parsed stdout, and no UNREADABLE wording anywhere.
    """
    base, into = _colliding_memory_root(tmp_path)
    live_db = _db(tmp_path / "live" / "loregarden.db", "main")

    with _collide_env(database=live_db, memory=base):
        assert cli_main(["sandbox", "snapshot", "--into", str(into)]) == 1

    captured = capsys.readouterr()
    assert captured.out == "", "a refused run exported a sandbox environment anyway"
    root = str(base.parent.resolve())
    expected = MEMORY_REFUSAL.format(source_root=root, memory_root=root)
    assert f"SandboxSnapshotError: {expected}" in captured.err
    assert "unreadable" not in captured.err.lower(), (
        "the refusal was downgraded to a non-fatal unreadable-graph outcome"
    )
    assert _read(base) == "BASE-GRAPH"


def test_backup_refuses_a_target_that_is_its_own_source(tmp_path):
    """Criterion 2's backstop, half two (S5): `_backup` called directly.

    `_backup` is the ONE site that unlinks a memory file, and it is the only
    place where both source and target are already in scope. A guard only at
    the `_copy_memory` boundary leaves it destructive for every caller.
    """
    source = _db(tmp_path / "vault" / "memory.db", "BASE-GRAPH")
    state = sandbox_snapshot._Writing(into=tmp_path / "sb")

    with pytest.raises(SandboxSnapshotError):
        sandbox_snapshot._backup(source, source, state)

    assert _read(source) == "BASE-GRAPH"
    assert [s for s in _sidecars(source) if s.exists()] == []


# --- criterion 6: the refusal names no command -----------------------------


@pytest.mark.parametrize(
    ("template", "fields"),
    [
        (DATABASE_REFUSAL, {"source": "/live/loregarden.db", "target": "/live/loregarden.db"}),
        (MEMORY_REFUSAL, {"source_root": "/live/memory", "memory_root": "/live/memory"}),
    ],
    ids=["database", "memory"],
)
def test_neither_refusal_names_a_command(template, fields):
    """Criterion 6 / R2: the advice would be the original harm, or a needless loss.

    `rm -rf <into>` (SANCTIONED_COMMANDS[2]) tells the operator to delete the
    live data directory; `task sandbox -- --seeded` ([0]) tells them to abandon
    a database that is intact; `--keep` ([1]) offers to reuse a snapshot that
    was never made. The one real next action is "pass a different --into", and
    it is not a command, so these lines name none.
    """
    line = template.format(**fields)
    for forbidden in ("rm -rf", "--seeded", "--keep"):
        assert forbidden not in line, f"{forbidden!r} must not appear in {line!r}"
    assert "task sandbox" not in line
    assert "--into" in line, "the one next action is a change to that argument"


@pytest.mark.parametrize(
    ("template", "fields"),
    [
        (DATABASE_REFUSAL, {"source": "/live/loregarden.db", "target": "/live/loregarden.db"}),
        (MEMORY_REFUSAL, {"source_root": "/live/memory", "memory_root": "/live/memory"}),
    ],
    ids=["database", "memory"],
)
def test_a_refusal_line_still_ends_in_the_absolute_path_at_fault(template, fields):
    """Criterion 8 + assumption 1: the module's one-path-at-the-end invariant.

    Printing both paths in a collision renders the same string twice, which is
    the recorded assumption; what the invariant needs is that the LAST token is
    still the absolute path at fault, so no new exception beside
    `CLEANUP_LINE_PREFIX` is required.
    """
    line = template.format(**fields)
    assert "REFUSED" in line and "FAILED" not in line, "nothing was attempted, so not FAILED"
    assert "Nothing was removed." in line, "the operator's first question, answered first"
    assert not line.startswith(CLEANUP_LINE_PREFIX)
    last = line.rstrip().rsplit(" ", 1)[-1]
    assert Path(last).is_absolute(), f"{line!r} must end in an absolute path, ended in {last!r}"


# --- criterion 1, 2: one comparison, from the one source of truth ----------


def _module_functions() -> dict[str, ast.FunctionDef]:
    return {
        node.name: node
        for node in MODULE_TREE.body
        if isinstance(node, ast.FunctionDef)  # py-org: allow-isinstance - stdlib ast nodes
    }


def _call_name(call: ast.Call) -> str:
    """The called name, whether it is called bare or through its module.

    Both spellings have to count, because criterion 12 moves the comparison to
    a module both consumers import and does not say which import style they
    use: `_collides(...)` after `from … import _collides`, and
    `path_resolve._collides(...)` after `from … import path_resolve`, are the
    same single implementation. A reachability pin that only saw the first
    would fail on a correct implementation that chose the second.
    """
    func = call.func
    if isinstance(func, ast.Name):  # py-org: allow-isinstance - stdlib ast nodes
        return func.id
    if isinstance(func, ast.Attribute):  # py-org: allow-isinstance - stdlib ast nodes
        return func.attr
    return ""


def _called_names(node: ast.AST) -> set[str]:
    return {
        _call_name(child)
        for child in ast.walk(node)
        if isinstance(child, ast.Call)  # py-org: allow-isinstance - stdlib ast nodes
    } - {""}


def _functions(tree: ast.AST, source: str) -> dict[str, tuple[ast.FunctionDef, str]]:
    """Every module-level function in `tree`, with its own source segment."""
    return {
        node.name: (node, ast.get_source_segment(source, node))
        for node in tree.body
        if isinstance(node, ast.FunctionDef)  # py-org: allow-isinstance - stdlib ast nodes
    }


def _comparison_helpers() -> dict[str, str]:
    """`{qualified name: module}` for every function that resolves AND compares."""
    return {
        f"{module}.{name}": module
        for module, (tree, source) in GUARDED_MODULES.items()
        for name, (_node, body) in _functions(tree, source).items()
        if _compares_resolved_paths(body)
    }


def _the_one_comparison() -> str:
    helpers = _comparison_helpers()
    assert len(helpers) == 1, f"expected exactly one comparison helper, found {sorted(helpers)}"
    return next(iter(helpers)).split(".")[1]


def _reachable(entry: str, functions: dict[str, ast.FunctionDef]) -> set[str]:
    """Every module-level function `entry` can reach, transitively.

    Transitive rather than direct, because a precheck may legitimately be its
    own function (`take_snapshot` → `_refuse_collisions` → the comparison)
    while the two `_clear` sites call the comparison directly. The criterion is
    one comparison IMPLEMENTATION, not one call depth.
    """
    seen: set[str] = set()
    queue = [entry]
    while queue:
        name = queue.pop()
        for called in _called_names(functions[name]):
            if called in seen:
                continue
            seen.add(called)
            # Recurse only into this module's own functions; an IMPORTED name is
            # still recorded as reached. Criterion 12 moves the comparison out of
            # this module, so a walker that dropped non-local names would report
            # every site as no longer reaching it — on correct code.
            if called in functions:
                queue.append(called)
    return seen


def test_one_comparison_helper_serves_every_site_that_can_destroy_its_own_source():
    """Criteria 2, 12 / R5, R9: ONE identity comparison in the repo, not two.

    The inherited learning is exactly this shape — one rule enforced in two
    places, written twice, where the second copy gets the message wrong. The
    scope round adds a FOURTH reaching site in a SECOND module, so the pin
    changes in two ways and the old version of this test fails on correct code:

    1. The count spans `sandbox_snapshot`, `review_kit` and `path_resolve`
       rather than `sandbox_snapshot` alone. Counted in one module only, the
       move reads 0 here and cannot see a second copy written into `review_kit`
       — which is precisely R9's second failure mode.
    2. `review_kit.snapshot_captures` must reach the same helper.

    The helper's HOME is asserted, not just its uniqueness: it has to live in a
    module both consumers can import, because the alternative that satisfies
    "one function" locally is `review_kit` importing from `sandbox_snapshot`,
    and `sandbox_snapshot` already imports `snapshot_captures` from
    `review_kit` — that direction is an import cycle, not a shared helper.

    No shim and no dual path (posture is `internal`): neither consumer may keep
    a definition of its own beside the import.

    `.resolve()`-with-`==` appears in no function of any of the three modules
    today except the helper itself, which is what makes the count a usable pin
    rather than a coincidence.
    """
    helpers = _comparison_helpers()
    assert len(helpers) == 1, (
        f"exactly one path-comparison helper across {sorted(GUARDED_MODULES)}, found "
        f"{sorted(helpers)} — a second copy of the rule is a second place to get the "
        "message wrong, and R9 names that as the likely way this change goes wrong"
    )
    qualified, home = next(iter(helpers.items()))
    helper = qualified.split(".")[1]
    assert home == "path_resolve", (
        f"the comparison lives in {home}; it must live in a module BOTH "
        f"`sandbox_snapshot` and `review_kit` can import ({qualified})"
    )
    assert helper not in PRE_EXISTING_SHARED_HELPERS

    for module in ("sandbox_snapshot", "review_kit"):
        tree, source = GUARDED_MODULES[module]
        assert helper not in _functions(tree, source), (
            f"{module} still defines {helper} beside the shared one: a shim, not a move"
        )
        assert helper in source, f"{module} does not reach the shared comparison at all"

    sandbox_functions = _module_functions()
    for site in ("take_snapshot", "_copy_database", "_backup"):
        assert helper in _reachable(site, sandbox_functions) | {site}, (
            f"{site} does not reach {helper}: that site's comparison is a second copy"
        )

    kit = _functions(REVIEW_KIT_TREE, REVIEW_KIT_SOURCE)
    assert helper in _called_names(kit["snapshot_captures"][0]), (
        f"review_kit.snapshot_captures does not reach {helper}: the captures site either "
        "has no identity check or has a second copy of one"
    )


def test_the_live_database_path_comes_from_config_and_not_a_second_inline_resolve():
    """Criterion 1: `config.resolved_database_path()` is the one source of truth.

    It already answers "where is the live database file" for `cli/sandbox.py`
    and `services/doctor.py`. A second inline
    `resolve_sqlite_path(settings.database_url, settings.repo_root)` here is a
    third copy of that expression, free to drift from both.
    """
    assert "resolved_database_path" in MODULE_SOURCE
    assert "resolve_sqlite_path" not in MODULE_SOURCE, (
        "a second inline copy of the live-database expression"
    )
    assert "settings.database_url" not in MODULE_SOURCE


def test_the_comparison_resolves_without_strict_so_a_missing_path_is_not_a_crash():
    """Assumption 4 / R7: `--into` and the live paths may legitimately not exist.

    `strict=False` is `Path.resolve()`'s default, so the guard must not pass
    `strict=True` — a refusal that crashes with `FileNotFoundError` instead of
    `SandboxSnapshotError` answers neither half of the operator's question.
    Driven behaviourally too: nothing in this scenario exists on disk yet.
    """
    functions = _module_functions()
    comparing = [
        node
        for node in functions.values()
        if ".resolve()" in ast.get_source_segment(MODULE_SOURCE, node)
    ]
    for node in comparing:
        assert "strict=True" not in ast.get_source_segment(MODULE_SOURCE, node)


def test_a_collision_between_two_paths_that_do_not_exist_yet_still_refuses(tmp_path, capsys):
    """R7, behaviourally: the refusal precedes the creation of either path.

    The live database has never been created (a fresh machine, or a
    `LOREGARDEN_DATABASE_URL` pointing at a file the operator has not made
    yet), so `resolve(strict=True)` would raise `FileNotFoundError` from inside
    the guard and `cli/main.py` would print that instead of the refusal.
    """
    into = tmp_path / "data"
    live = into / "loregarden.db"
    assert not live.exists()

    with _collide_env(database=live, memory=None):
        with pytest.raises(SandboxSnapshotError) as raised:
            take_snapshot(into)

    resolved = str(live.resolve())
    assert str(raised.value) == DATABASE_REFUSAL.format(source=resolved, target=resolved)
    assert not live.exists(), "the guard created the file it was comparing"


# --- criterion 3: the three-site census, and the unchanged happy path ------


def test_the_destructive_site_census_is_exactly_three_and_each_is_accounted_for():
    """Criterion 3: the CLASS, not the instance.

    Three sites destroy something in this module: `_copy_database`'s `_clear`,
    `_backup`'s `_clear` (reached from both `_copy_base_graph` and
    `_copy_graph`), and `_copy_captures`' replace-and-`rmtree`. ALL THREE are
    this ticket's, as of the scope round.

    The old version of this docstring said the third "is already refused by
    `review_kit.snapshot_captures`' own two-way overlap check and is
    unchanged". Two runs falsified that: the check is lexical
    `is_relative_to`, so a case-variant target passes it, and the row asserted
    a safety one shift key defeats. Row 3 is now PROVEN — by the ordering pin
    below (the shared identity comparison runs before any `rmtree`) and by the
    behavioural tests in the captures section, one of which needs no unusual
    filesystem at all.

    `_discard_partial`'s `_clear` is NOT a fourth site: `state.path` is set only
    by `_writing`, which is entered AFTER the guarded `_clear` at the first two,
    so once those refuse no partial path can ever resolve to a live source. This
    test asserts that ordering rather than assuming it — a refactor that moves
    `_clear` inside `_writing` reopens the hole and must fail here.
    """
    functions = _module_functions()
    clearing = sorted(name for name, node in functions.items() if "_clear" in _called_names(node))
    assert clearing == ["_backup", "_copy_database", "_discard_partial"], (
        f"the unlink census changed: {clearing}"
    )

    removing_trees = sorted(
        name
        for name, node in functions.items()
        if "shutil.rmtree" in ast.get_source_segment(MODULE_SOURCE, node)
    )
    assert removing_trees == ["_copy_captures"]

    for site in ("_copy_database", "_backup"):
        node = functions[site]
        clears = [
            child.lineno
            for child in ast.walk(node)
            if isinstance(child, ast.Call)  # py-org: allow-isinstance - stdlib ast nodes
            and isinstance(child.func, ast.Name)  # py-org: allow-isinstance - stdlib ast nodes
            and child.func.id == "_clear"
        ]
        writings = [
            child.lineno
            for child in ast.walk(node)
            if isinstance(child, ast.With)  # py-org: allow-isinstance - stdlib ast nodes
            and "_writing(" in ast.get_source_segment(MODULE_SOURCE, child).split("\n")[0]
        ]
        assert clears and writings, f"{site} must keep its `_clear` outside `_writing`"
        assert max(clears) < min(writings), (
            f"{site}'s `_clear` moved inside `_writing`, so `_discard_partial` becomes a "
            "fourth destructive site and the census above is no longer true"
        )

    # `_copy_graph` and `_copy_base_graph` are the two callers that reach
    # `_backup`, i.e. the two paths the memory backstop covers.
    assert "_backup" in _called_names(functions["_copy_graph"])
    assert "_backup" in _called_names(functions["_copy_base_graph"])

    # Row 3. The comparison has to run BEFORE the `rmtree` it exists to
    # prevent: a check placed after it refuses a directory that is already
    # gone, which is the difference between a guard and an epitaph. And the
    # two-way containment check STAYS — `--into <repo>/data` must keep
    # refusing, and exact equality alone would accept it (R9).
    helper = _the_one_comparison()
    node, body = _functions(REVIEW_KIT_TREE, REVIEW_KIT_SOURCE)["snapshot_captures"]
    compares = [
        child.lineno
        for child in ast.walk(node)
        if isinstance(child, ast.Call)  # py-org: allow-isinstance - stdlib ast nodes
        and _call_name(child) == helper
    ]
    removals = [
        child.lineno
        for child in ast.walk(node)
        if isinstance(child, ast.Call)  # py-org: allow-isinstance - stdlib ast nodes
        and _call_name(child) == "rmtree"
    ]
    assert compares, f"snapshot_captures never calls {helper}"
    assert removals, "snapshot_captures no longer replaces its target; the census row is stale"
    assert min(compares) < min(removals), (
        f"{helper} is called at line {min(compares)}, after the rmtree at {min(removals)}: "
        "the live captures root is already deleted by the time the guard answers"
    )
    assert "is_relative_to" in body, (
        "the two-way containment check was dropped for exact equality: `--into <repo>/data` "
        "would stop refusing, which is the protection that hid the database hole (R9)"
    )


def test_a_non_colliding_into_is_unchanged_in_every_line_outcome_and_field(tmp_path, capsys):
    """Criterion 3 / S4: silence is the pass state (criterion 11's empty state).

    The guard must be invisible for every `--into` that does not collide: the
    same phase lines, the same `MemoryGraphOutcome` list and the same
    `SandboxSnapshot` fields as today. The mutant this kills is a guard written
    as containment rather than exact equality, or one comparing `into` against
    the wrong source — both of which refuse a perfectly good `--into` and leave
    the operator with no sandbox at all.
    """
    live_db = _db(tmp_path / "live" / "loregarden.db", "main")
    memory = _vault(tmp_path / "vault", valid=("loregarden", "blobert"), bare=("Learnings",))
    into = tmp_path / "sandbox"

    with _collide_env(database=live_db, memory=memory):
        snap = take_snapshot(into)

    assert _read(snap.database) == "main"
    assert snap.database == into / "loregarden.db"
    assert snap.memory_sqlite == into / "memory" / "memory.db"
    assert _read(snap.memory_sqlite) == "base"
    assert [(o.workspace, o.status) for o in snap.memory] == [
        ("Learnings", MemoryGraphStatus.ABSENT),
        ("blobert", MemoryGraphStatus.COPIED),
        ("loregarden", MemoryGraphStatus.COPIED),
    ]
    assert snap.unreadable == []
    assert snap.captures == into / CAPTURES_DIR_NAME

    err = capsys.readouterr().err
    assert "REFUSED" not in err, "a non-colliding --into printed a refusal"
    assert f"{DATABASE_PREFIX}copying the control-plane database into the sandbox: " in err
    assert re.search(rf"^{re.escape(DATABASE_PREFIX)}copied .+ in [\d.]+ s: ", err, re.M)
    assert (
        f"{MEMORY_PREFIX}2 graphs copied (blobert, loregarden); "
        "1 directories held none, skipped (Learnings)" in err
    )


# ---------------------------------------------------------------------------
# SNAP-COLLIDE, break pass — the mutants the tests above let through
#
# Each test below names the weakness it exposes: a smallest-possible wrong
# implementation that satisfies every assertion in the section above.
# ---------------------------------------------------------------------------


def _compares_resolved_paths(source: str) -> bool:
    """A function that both resolves and compares, so a raise site that only formats
    a `.resolve()`d path into its message is not miscounted as a second rule."""
    return ".resolve()" in source and "==" in source


def test_a_symlinked_into_pointing_at_the_live_directory_still_refuses(tmp_path, capsys):
    """WEAKNESS: every other collision test uses an already-resolved `tmp_path`,
    so a guard comparing the paths RAW (`into / name == live`) passes all of
    them. It also makes an unresolved path in the message pass by coincidence.

    A symlinked `--into` separates the two: the operator types the symlink, the
    live file is under the real directory, and the only thing that can see the
    collision is `Path.resolve()`. Criteria 8 and 9 also require both paths
    rendered ABSOLUTE AND RESOLVED, so the message must name the real
    directory, not the link the operator typed.
    """
    real = tmp_path / "real"
    live = _db(real / "loregarden.db", "IRREPLACEABLE")
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)

    with _collide_env(database=live, memory=None):
        with pytest.raises(SandboxSnapshotError) as raised:
            take_snapshot(link)

    resolved = str(live.resolve())
    assert str(raised.value) == DATABASE_REFUSAL.format(source=resolved, target=resolved)
    assert str(link) not in str(raised.value), "the message names the typed path, not the real one"
    assert _read(live) == "IRREPLACEABLE"


def test_a_case_variant_into_on_a_case_insensitive_filesystem_still_refuses(tmp_path, capsys):
    """WEAKNESS: `Path.resolve()` does not fold case, but APFS and HFS+ do.

    The symlink tests above prove the guard resolves; they do not prove it
    compares the right thing. On the macOS filesystem this control plane runs
    on, `--into <live>/DATA` and the live `<live>/data` are the SAME DIRECTORY
    — one inode, one set of bytes — so `into/loregarden.db` IS the live file
    that criterion 1 says must be refused. String equality over two resolved
    paths cannot see it: the two render differently and `_collides` returns
    `None`, so `_clear(target)` unlinks the live database and the operator
    reads the original `FAILED — copying … did not finish` line with its
    `--seeded` recommendation.

    A case-variant `--into` is a one-character typo, not a crafted symlink, so
    this is the cheapest way to reach the harm the ticket is about. Skipped
    where the filesystem really is case-sensitive, because there the two paths
    are genuinely different files and accepting them is correct.
    """
    into = tmp_path / "data"
    live = _db(into / "loregarden.db", "IRREPLACEABLE")
    variant = tmp_path / "DATA"
    if not (variant / "loregarden.db").exists():
        pytest.skip("case-sensitive filesystem: the two paths are genuinely different files")

    with _collide_env(database=live, memory=None):
        with pytest.raises(SandboxSnapshotError) as raised:
            take_snapshot(variant)

    assert "REFUSED" in str(raised.value), str(raised.value)
    assert live.exists(), "the live control-plane database was deleted by a case-variant --into"
    assert _read(live) == "IRREPLACEABLE"

    captured = capsys.readouterr()
    assert "copying" not in captured.out + captured.err, (
        "criterion 11: a refused run must never print a `copying …` line"
    )


def test_a_case_variant_into_on_the_live_memory_root_still_refuses(tmp_path, capsys):
    """WEAKNESS: the same case-folding mutant on the memory half, where it is worse.

    The database arm at least raises. Here the comparison misses, `_backup`
    `_clear`s both live graphs, the copy then fails to read what it just
    unlinked, and `_copy_graph`/`_copy_base_graph`'s broad `except Exception`
    turns that into a non-fatal UNREADABLE outcome: `take_snapshot` RETURNS,
    the CLI exits 0, and `snap.memory_sqlite` is handed back pointing into the
    directory the live graphs were just deleted from, for the sandbox server to
    open read-write. That is R1's own scenario reached without any swallowed
    refusal, so criterion 2's "an `--into` pointed at the memory root cannot
    delete the live `memory.db` or a workspace graph" is what fails.
    """
    live_root = tmp_path / "MEMORY"
    base = _db(live_root / "memory.db", "BASE")
    workspace = _db(live_root / "loregarden" / "memory.db", "GRAPH")
    database = _db(tmp_path / "elsewhere" / "loregarden.db", "DB")
    if not (tmp_path / "memory" / "memory.db").exists():
        pytest.skip("case-sensitive filesystem: the two paths are genuinely different files")

    with _collide_env(database=database, memory=base):
        with pytest.raises(SandboxSnapshotError) as raised:
            take_snapshot(tmp_path)

    assert "REFUSED" in str(raised.value), str(raised.value)
    assert base.exists() and workspace.exists(), "a live memory graph was deleted by a refusal"
    assert _read(base) == "BASE"
    assert _read(workspace) == "GRAPH"


def test_a_symlinked_into_pointing_at_the_live_memory_root_still_refuses(tmp_path, capsys):
    """WEAKNESS: the same raw-comparison mutant, on the memory half.

    The memory condition is one comparison of two DIRECTORIES, so it has its
    own chance to be written raw; a guard fixed on the database half only is
    exactly the shape this ticket's own history warns about.
    """
    root = tmp_path / "real" / MEMORY_DIR_NAME
    base = _vault(root, valid=("loregarden",), base="BASE-GRAPH")
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "real", target_is_directory=True)
    live_db = _db(tmp_path / "live" / "loregarden.db", "main")

    with _collide_env(database=live_db, memory=base):
        with pytest.raises(SandboxSnapshotError) as raised:
            take_snapshot(link)

    resolved_root = str(root.resolve())
    assert str(raised.value) == MEMORY_REFUSAL.format(
        source_root=resolved_root, memory_root=resolved_root
    )
    assert str(link) not in str(raised.value)
    assert _read(base) == "BASE-GRAPH"
    assert _read(root / "loregarden" / "memory.db") == "loregarden"


def test_an_into_nested_under_the_live_data_directory_is_accepted(tmp_path, capsys):
    """WEAKNESS: a guard written as CONTAINMENT passes every refusal test above
    and refuses perfectly good `--into` values nobody asked it to refuse.

    This pins the recorded limit rather than endorsing it: the acceptance
    criteria are exact resolved equality, `out_of_scope` records the nested case
    with its reason, and criteria 8 and 9's pinned wording ("the same file" /
    "the same directory") would be FALSE of a containment check. `--into
    <repo>/data/sandbox` is the live case, and it is the one `task sandbox`
    itself uses. A later stage that wants containment must change these words
    first.
    """
    data = tmp_path / "data"
    live = _db(data / "loregarden.db", "main")
    memory = _vault(data / "vault", valid=("loregarden",))
    into = data / "sandbox"

    with _collide_env(database=live, memory=memory):
        snap = take_snapshot(into)

    assert _read(snap.database) == "main"
    assert _read(live) == "main"
    assert _read(snap.memory_sqlite) == "base"
    assert "REFUSED" not in capsys.readouterr().err


def test_a_live_lock_on_a_colliding_into_still_refuses_on_the_lock(tmp_path, capsys):
    """WEAKNESS: a precheck placed BEFORE `_claim_lock` satisfies every
    "nothing was left behind" assertion above, because it never takes a lock to
    leave behind. Nothing else distinguishes the two placements.

    Criterion 12 pins the precheck as the first statement INSIDE
    `take_snapshot`'s `try`, after `_claim_lock(into)`, so that the existing
    `finally: _release_lock(lock)` releases it on a refusal. The observable
    consequence is the order of the two refusals: a live run holding the lock is
    refused on the LOCK, and that run's lock is not touched. A precheck ahead of
    the lock answers with the collision instead and reads, to the operator, as
    if nothing else were running.
    """
    into = tmp_path / "data"
    live = _db(into / "loregarden.db", "IRREPLACEABLE")
    lock = into / "snapshot.lock"
    holder = os.getppid()
    record = json.dumps({"pid": holder, "started_at": "2026-12-03T11:22:33"})

    # lg-carry-product-3071: a lock FILE no longer refuses anything, so the
    # holder has to hold what the service holds. `holder` is another pid than
    # this one, which is also the stronger assertion — the refusal must name
    # the run that holds the lock and not the run being refused.
    with _a_live_holder(lock, record), _collide_env(database=live, memory=None):
        with pytest.raises(SandboxSnapshotError) as raised:
            take_snapshot(into)
        assert lock.exists(), "another run's lock is not stolen"

    message = str(raised.value)
    assert "another run is already writing there" in message, (
        "the collision precheck ran ahead of `_claim_lock`, so it answers before the lock does"
    )
    assert str(holder) in message
    assert str(os.getpid()) not in message, "the refusal names the holder, not the refused run"
    assert _read(live) == "IRREPLACEABLE"


def test_a_colliding_graph_copy_is_not_downgraded_to_an_unreadable_outcome(tmp_path):
    """WEAKNESS: the `_backup` backstop is reached through two broad
    `except Exception` handlers that turn ANY exception into a non-fatal
    UNREADABLE outcome.

    `test_backup_refuses_a_target_that_is_its_own_source` calls `_backup`
    directly, so it never crosses those handlers, and the boundary precheck
    keeps them unreached in normal flow. That leaves criterion 10's second half
    — re-raise `SandboxSnapshotError` ahead of both broad excepts — untested,
    and an implementation that omits it silently converts the backstop into
    "unreadable graph", exit 0, with the LIVE graph handed to the sandbox
    server to open read-write.

    So each handler is crossed on purpose here: a `MemoryGraphOutcome` returned
    instead of a raise is the defect.
    """
    source = _db(tmp_path / "vault" / "memory.db", "BASE-GRAPH")
    state = sandbox_snapshot._Writing(into=tmp_path / "sb")

    with pytest.raises(SandboxSnapshotError):
        sandbox_snapshot._copy_graph("loregarden", source, source, state)
    with pytest.raises(SandboxSnapshotError):
        sandbox_snapshot._copy_base_graph(source, source, state)

    assert _read(source) == "BASE-GRAPH"
    assert [s for s in _sidecars(source) if s.exists()] == []


def test_the_database_guard_is_not_satisfied_by_the_memory_guard_alone(tmp_path, capsys):
    """WEAKNESS: ONE precheck that refuses when EITHER condition holds, written
    so that the two messages can be swapped, passes both collision tests above
    only if each test's other half is quiet — which it is, since each scenario
    collides in exactly one phase.

    This drives a run where BOTH collide at once. One `--into` is the single
    cause, and the database phase is the one the module reaches first (criterion
    7's ordering: captures, database, memory), so the database refusal is the
    one the operator must read. A mutant that reports the memory phase here is
    telling them to look at the wrong thing.
    """
    into = tmp_path / "data"
    live = _db(into / "loregarden.db", "IRREPLACEABLE")
    base = _vault(into / MEMORY_DIR_NAME, valid=("loregarden",), base="BASE-GRAPH")

    with _collide_env(database=live, memory=base):
        with pytest.raises(SandboxSnapshotError) as raised:
            take_snapshot(into)

    resolved = str(live.resolve())
    assert str(raised.value) == DATABASE_REFUSAL.format(source=resolved, target=resolved)
    assert _read(live) == "IRREPLACEABLE"
    assert _read(base) == "BASE-GRAPH"
    assert _read(base.parent / "loregarden" / "memory.db") == "loregarden"
    assert capsys.readouterr().out == ""


def test_a_refusal_is_deterministic_over_repeated_identical_runs(tmp_path, capsys):
    """WEAKNESS: a guard that refuses the FIRST time and then, having left a
    lock, a partial, or a created-by-`resolve` file behind, answers differently
    on the retry. The operator's next move after a refusal IS a retry, and the
    criteria describe a refusal that leaves nothing behind.

    Same input, same answer, three times, with the row read back each round.
    """
    into = tmp_path / "data"
    live = _db(into / "loregarden.db", "IRREPLACEABLE")
    answers = set()

    for _ in range(3):
        with _collide_env(database=live, memory=None):
            with pytest.raises(SandboxSnapshotError) as raised:
                take_snapshot(into)
        answers.add(str(raised.value))
        assert _read(live) == "IRREPLACEABLE"
        assert not (into / "snapshot.lock").exists()
        assert not (into / CAPTURES_DIR_NAME).exists()

    assert len(answers) == 1, f"the refusal is not deterministic: {answers}"
    assert sorted(p.name for p in into.iterdir()) == ["loregarden.db"], (
        "a refused run left something in the operator's live data directory"
    )
