"""Criterion 12: the captures site refuses a target that IS its own source.

The scope round (lg-carry-product-3165, with lg-carry-product-3164 folded in)
made `review_kit.snapshot_captures` the third site of this ticket's guard
rather than its backstop. Its own overlap check is lexical `is_relative_to`, so
a case-variant `target` passes it, `shutil.rmtree` deletes the live captures
root, `source.is_dir()` is then False, the `else` arm recreates it empty and
the call returns a successful snapshot: exit 0, clean transcript, every
screenshot gone and every `capture_id` row pointing at nothing.

A separate module from `test_sandbox_snapshot.py` only because that file is at
its 2500-line organization cap; criterion 12 places these tests in
`server/tests/`, and criterion 2's `test_sandbox_snapshot.py` requirement
covers the database and memory collisions, which stay there. The shared
boundary helpers are IMPORTED from that module rather than copied — a second
`_collide_env` whose patches drift from the first is the same defect this
ticket's R5 is about, one level up.
"""

import shutil
from pathlib import Path
from unittest.mock import patch

import pytest
from loregarden.cli.main import main as cli_main
from loregarden.config import settings
from loregarden.models.domain import SnapshotPhase
from loregarden.services.review_kit import captures_root, snapshot_captures
from loregarden.services.sandbox_snapshot import (
    CAPTURES_DIR_NAME,
    SandboxSnapshotError,
    take_snapshot,
)
from tests.test_sandbox_snapshot import _collide_env, _db

# --- criterion 12: the captures site, by identity AND by containment ------
#
# Replaces `test_the_captures_guard_this_ticket_does_not_write_still_refuses_
# both_ways`, whose claim these runs falsified. What survives of it is the
# nesting half: containment must be PRESERVED, because `--into <repo>/data` is
# the refusal the description credits with hiding the database hole, and
# exact-equality-only would regress it. What replaces the rest is the identity
# half and the no-silent-success half.

SHOT_BYTES = b"\x89PNG\r\n\x1a\nIRREPLACEABLE"


def _live_captures(root: Path) -> tuple[Path, Path]:
    """A real captures root holding a real file, because R6 applies here too.

    "An exception was raised" passes while every screenshot is gone, which is
    the whole harm. So every test below reads these bytes back.
    """
    live = root / CAPTURES_DIR_NAME
    (live / "lg-ticket-1").mkdir(parents=True)
    shot = live / "lg-ticket-1" / "IRREPLACEABLE.png"
    shot.write_bytes(SHOT_BYTES)
    return live, shot


def _case_insensitive(tmp_path: Path) -> bool:
    """Whether THIS filesystem folds case — asked of it, not inferred.

    The control plane develops on APFS, which folds; a case-sensitive volume or
    a Linux CI host makes a case-variant path a genuinely different directory,
    where accepting it is correct. Probed in-run rather than from
    `sys.platform`, so a case-sensitive volume on macOS does not turn a skip
    into a false pass.
    """
    (tmp_path / "case-probe").mkdir(exist_ok=True)
    return (tmp_path / "CASE-PROBE").is_dir()


@pytest.mark.parametrize("nest", ["target_under_source", "source_under_target"], ids=str)
def test_the_captures_guard_still_refuses_both_nested_cases(tmp_path, nest):
    """Criterion 12 / R9: containment is PRESERVED, in both directions.

    WEAKNESS this kills: an implementer who "unifies" the three guards onto the
    exact-identity comparison the database and memory sites use. Both targets
    here have their OWN inode, so identity alone reports no collision, both
    nestings are accepted, and `snapshot_captures` `rmtree`s a directory that
    contains (or is contained by) the live captures root. `--into <repo>/data`
    is the live instance of the second case.
    """
    live, shot = _live_captures(tmp_path / "live")
    target = live / "nested" if nest == "target_under_source" else live.parent

    with patch.object(settings, "review_captures_dir", live):
        assert captures_root().resolve() == live.resolve()
        with pytest.raises(ValueError) as raised:
            snapshot_captures(target)

    assert str(live.resolve()) in str(raised.value), (
        f"the refusal must name the live captures root: {raised.value}"
    )
    assert live.is_dir()
    assert shot.read_bytes() == SHOT_BYTES, "the live screenshot must still be READABLE"


def test_a_case_variant_captures_target_is_refused_before_the_rmtree(tmp_path):
    """Criterion 12 (S6) at the unit: IDENTITY, not path strings.

    WEAKNESS this kills: the guard added as resolved-string equality, or left
    as the lexical `is_relative_to` it is today.

    `<root>/shots` and `<root>/SHOTS` are ONE directory with one inode on
    APFS/HFS+, so `into/review-captures` IS the live captures root while the
    two resolved strings differ and neither is `relative_to` the other. Today
    that passes the check, `rmtree(target)` deletes the live root,
    `source.is_dir()` is then False, the `else` arm recreates it empty, and the
    call RETURNS a successful snapshot — exit 0, clean transcript, every
    screenshot gone, every `capture_id` row pointing at nothing.
    """
    if not _case_insensitive(tmp_path):
        pytest.skip("case-sensitive filesystem: the two paths are genuinely different directories")
    live, shot = _live_captures(tmp_path / "shots")
    variant = tmp_path / "SHOTS" / CAPTURES_DIR_NAME
    assert variant.is_dir(), "the probe said this filesystem folds case"

    with patch.object(settings, "review_captures_dir", live):
        with pytest.raises(ValueError) as raised:
            snapshot_captures(variant)

    assert str(live.resolve()) in str(raised.value), str(raised.value)
    assert shot.read_bytes() == SHOT_BYTES, "a one-keystroke --into deleted every screenshot"


def test_a_symlinked_captures_target_is_refused_and_keeps_the_screenshot(tmp_path):
    """Criterion 12's other two spellings of one directory: a symlink.

    WEAKNESS this kills: a guard that compares the TYPED paths. The operator
    types the link; the live root is under the real directory. Unlike the case
    variant this needs no particular filesystem, so it holds on every host.
    """
    live, shot = _live_captures(tmp_path / "real")
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "real", target_is_directory=True)

    with patch.object(settings, "review_captures_dir", live):
        with pytest.raises(ValueError) as raised:
            snapshot_captures(link / CAPTURES_DIR_NAME)

    assert str(live.resolve()) in str(raised.value), str(raised.value)
    assert shot.read_bytes() == SHOT_BYTES


def test_a_refused_captures_target_is_not_then_deleted_by_the_cleanup_rmtree(tmp_path, capsys):
    """Criterion 12, the half that needs NO unusual filesystem — and the harm
    the old census row missed entirely.

    WEAKNESS this kills: a guard added only inside `review_kit.
    snapshot_captures`. `--into <repo>/data` is the case the description calls
    "usually refused" and credits with hiding the database hole. It IS refused
    — and then `_copy_captures`' own `except` arm runs `shutil.rmtree(target,
    ignore_errors=True)` on a `target` that IS the live captures root, so the
    refusal is undone one line later. Measured on this tree at HEAD, with the
    database and memory pointed elsewhere:

        RAISED: sandbox: captures: FAILED — … it overlaps the live captures in
                <root>/data/review-captures. The partial copy was removed; …
        after : False   live root dir: False

    No case variant, no symlink, no hostile `LOREGARDEN_REVIEW_CAPTURES_DIR`:
    the documented `--into` deletes every stored screenshot and tells the
    operator it removed "the partial copy". So the cleanup `rmtree` needs the
    same comparison, or must not run on a target the phase never replaced.
    """
    data = tmp_path / "data"
    live, shot = _live_captures(data)

    with _collide_env(
        database=_db(tmp_path / "elsewhere" / "loregarden.db", "main"), memory=None, captures=live
    ):
        with pytest.raises(SandboxSnapshotError) as raised:
            take_snapshot(data)

    message = str(raised.value)
    assert message.startswith(f"sandbox: {SnapshotPhase.CAPTURES.value}: "), message
    assert str(live.resolve()) in message, message
    assert live.is_dir(), "the refusal was undone by the cleanup rmtree"
    assert shot.read_bytes() == SHOT_BYTES, "every stored screenshot was deleted after a REFUSAL"
    assert "The partial copy was removed" not in message, (
        "nothing was removed, and criterion 4 makes 'is my live data still there' the one "
        "question this line has to answer correctly"
    )


def test_a_case_variant_into_through_take_snapshot_refuses_and_keeps_every_screenshot(
    tmp_path, capsys
):
    """Criterion 12 (S6) end to end, through the real `take_snapshot`.

    The database and memory are pointed at non-colliding paths, so criterion
    1's precheck correctly passes and this exercises the captures site alone.
    At HEAD this run prints three green phase lines, returns a
    `SandboxSnapshot` and exits 0 with the directory present and empty — the
    worst shape a destructive bug can take, because nothing in the transcript
    says anything happened.

    The database source is a REAL file at a non-colliding path, deliberately:
    with a database that cannot be opened, this test fails on `sandbox:
    database: FAILED — … unable to open database file` and never grades the
    captures site at all. A test that fails for the wrong reason is one that
    stops failing for the wrong reason too.
    """
    if not _case_insensitive(tmp_path):
        pytest.skip("case-sensitive filesystem: the two paths are genuinely different directories")
    live, shot = _live_captures(tmp_path / "shots")
    variant = tmp_path / "SHOTS"

    with _collide_env(
        database=_db(tmp_path / "elsewhere" / "loregarden.db", "main"), memory=None, captures=live
    ):
        with pytest.raises(SandboxSnapshotError) as raised:
            take_snapshot(variant)

    message = str(raised.value)
    assert message.startswith(f"sandbox: {SnapshotPhase.CAPTURES.value}: "), message
    assert str(live.resolve()) in message, message
    assert shot.read_bytes() == SHOT_BYTES
    assert "copied" not in capsys.readouterr().err, "a refused phase must not report a copy"


def test_the_captures_collision_exits_non_zero_with_the_line_on_stderr(tmp_path, capsys):
    """Criterion 12: "a non-zero outcome", at the CLI boundary that produces it.

    WEAKNESS this kills: a refusal raised somewhere `_copy_captures` swallows
    it, or downgraded to a warning. The captures phase is the one that runs
    FIRST, and a non-fatal captures refusal would hand the sandbox a
    `review-captures` directory that is the live one. `scripts/sandbox.sh`
    sources stdout, so the line goes to stderr and stdout stays empty — and a
    shell `&&` chain has to stop.

    The nested `--into <repo>/data` collision is used rather than the case
    variant, so this holds on every filesystem.
    """
    data = tmp_path / "data"
    live, shot = _live_captures(data)

    with _collide_env(
        database=_db(tmp_path / "elsewhere" / "loregarden.db", "main"), memory=None, captures=live
    ):
        assert cli_main(["sandbox", "snapshot", "--into", str(data)]) == 1

    captured = capsys.readouterr()
    assert captured.out == "", "stdout is sourced by scripts/sandbox.sh and must stay empty"
    assert f"sandbox: {SnapshotPhase.CAPTURES.value}: " in captured.err
    assert str(live.resolve()) in captured.err
    assert shot.is_file(), "the refused run deleted the live screenshots it refused to touch"
    assert shot.read_bytes() == SHOT_BYTES


def test_snapshot_captures_never_reports_success_after_its_source_vanished(tmp_path):
    """Criterion 12's last clause, on the ONE corner `out_of_scope` leaves open.

    Nested-PLUS-case-variant — live root `<root>/shots/review-captures/sub`,
    target `<root>/SHOTS/review-captures` — falls between the guard's two
    halves: identity sees two different inodes, lexical sees two
    differently-spelled paths. `out_of_scope` accepts that the collision is not
    DETECTED. It does not accept the run REPORTING SUCCESS over a directory it
    just deleted, and criterion 12 says so in as many words.

    Measured at HEAD: returns `<root>/SHOTS/review-captures`, `is_dir: True`,
    contents `[]`, the live file gone, exit 0.
    """
    if not _case_insensitive(tmp_path):
        pytest.skip("case-sensitive filesystem: this corner is not reachable here")
    live, shot = _live_captures(tmp_path / "shots" / CAPTURES_DIR_NAME)
    variant = tmp_path / "SHOTS" / CAPTURES_DIR_NAME

    with patch.object(settings, "review_captures_dir", live):
        with pytest.raises(ValueError) as raised:
            snapshot_captures(variant)

    assert CAPTURES_DIR_NAME in str(raised.value), str(raised.value)
    assert not (variant.is_dir() and shot.exists() is False and list(variant.iterdir()) == []), (
        "an empty directory was reported as a successful snapshot of a deleted source"
    )


def test_the_vanished_source_backstop_holds_on_a_case_sensitive_filesystem_too(tmp_path):
    """The same clause, deterministically, on every host.

    FAULT INJECTION, named as such: `rmtree` is wrapped so that removing the
    target also removes the source — which is exactly what ONE `rmtree` does
    on a case-folding volume. The assertion is on behaviour, not on the call:
    once the directory `copytree` was about to read is gone, the function must
    not return a path at all.

    WEAKNESS this kills: a guard that closes only the collisions it can detect
    and leaves the `else: target.mkdir(parents=True)` arm free to report a
    successful snapshot of nothing. The two case-variant tests above skip on a
    case-sensitive host, so without this one the clause is unpinned there and
    the suite's coverage silently depends on which volume `tmp_path` landed on.
    """
    live, shot = _live_captures(tmp_path / "live")
    target = tmp_path / "sb" / CAPTURES_DIR_NAME
    target.mkdir(parents=True)
    real_rmtree = shutil.rmtree

    def rmtree_that_also_takes_the_source(path, *args, **kwargs):
        real_rmtree(path, *args, **kwargs)
        if live.is_dir():
            real_rmtree(live)

    with (
        patch.object(settings, "review_captures_dir", live),
        patch(
            "loregarden.services.review_kit.shutil.rmtree",
            rmtree_that_also_takes_the_source,
        ),
    ):
        with pytest.raises(ValueError) as raised:
            snapshot_captures(target)

    assert not shot.exists(), "the injection must actually remove the source, as one rmtree does"
    assert CAPTURES_DIR_NAME in str(raised.value), str(raised.value)


def test_the_target_task_sandbox_itself_uses_still_copies_every_screenshot(tmp_path):
    """Criterion 12 / S4 for the captures half: the new guard must be INVISIBLE.

    WEAKNESS this kills: an identity check written over `into` rather than the
    captures pair, or one comparing the wrong two paths — both of which refuse
    the target `task sandbox` actually exports. The live root is
    `<repo>/data/review-captures` and the target is
    `<repo>/data/sandbox/review-captures`: two siblings, two inodes, neither
    nested in the other. Break this and the operator gets a sandbox with a
    broken image per screenshot, which is the defect `snapshot_captures` exists
    to prevent.
    """
    live, shot = _live_captures(tmp_path / "data")
    target = tmp_path / "data" / "sandbox" / CAPTURES_DIR_NAME

    with patch.object(settings, "review_captures_dir", live):
        copied = snapshot_captures(target)

    assert (copied / "lg-ticket-1" / "IRREPLACEABLE.png").read_bytes() == SHOT_BYTES
    assert shot.read_bytes() == SHOT_BYTES
