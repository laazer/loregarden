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
from loregarden.services import sandbox_snapshot
from loregarden.services.review_kit import capture_path, snapshot_captures
from loregarden.services.sandbox_snapshot import (
    CLEANUP_LINE_PREFIX,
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
    """AC11 (CUTTABLE): two concurrent 8.11 GB writes into one directory against
    the measured 38 GiB free. Refusing is cheaper than racing."""
    main_db = _db(tmp_path / "loregarden.db", "main")
    into = tmp_path / "sb"
    into.mkdir(parents=True)
    lock = into / "snapshot.lock"
    lock.write_text(json.dumps({"pid": os.getpid(), "started_at": "2026-12-03T11:22:33"}))

    with _env(main_db, None):
        code = cli_main(["sandbox", "snapshot", "--into", str(into)])

    captured = capsys.readouterr()
    assert code == 1
    message = next(ln for ln in captured.err.splitlines() if "SandboxSnapshotError:" in ln)
    assert str(os.getpid()) in message
    assert "2026-12-03T11:22:33" in message
    assert "task sandbox -- --keep" in message
    assert message.rstrip().endswith(str(lock))
    assert not (into / "loregarden.db").exists(), "it refuses BEFORE spending the copy"
    assert lock.exists(), "another run's lock is not stolen"
    assert captured.out == ""


def test_a_lock_whose_pid_is_gone_is_reclaimed(tmp_path, capsys):
    """AC11: a crashed run must not wedge the sandbox forever."""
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
    assert "reclaim" in err.lower()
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
