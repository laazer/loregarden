"""A failed extraction is not cached as a result (lg-code-knowledge-1146,
criteria 6 and 7).

Two halves of one defect, both read at `b75ef292f7`:

1. `apply_extractions` writes `indexed_sha=sha` and `index_built_at=stamped_at`
   onto EVERY file row with no reference to `extraction.parse_status`
   (store.py:318). A transient read failure — `extraction_for`'s own docstring
   names a mid-edit deleted file and a symlink whose target is gone — is
   therefore stamped as the current answer for that commit.
2. `refresh.py:367` extracts only `sorted(delta.changed)`, which is a git diff.
   So withholding the watermark alone does NOT cause a retry: a path whose
   watermark is behind is not in that set, and the rows already in the bad
   state carry `indexed_sha == head_sha` and are not behind at all. The retry
   predicate has to live in `refresh.py` and has to select PARSE_FAILED rows —
   which is also what repairs the existing rows with no migration.

**The transient failure here is real, not simulated.** `ghost.py` is committed
as a symlink to a path that does not exist yet, so the first build reads
`FileNotFoundError` through `extraction_for` and records PARSE_FAILED. A later
commit adds the target WITHOUT touching `ghost.py`, so git's diff does not name
it. Under the fix, the retry re-reads it and the symbol becomes findable at
`ghost.py`; today it stays PARSE_FAILED until git happens to see that path move.

Criterion 7's field is asserted as `parse_failures`, the name `BuildReport`
already uses (store.py:107) — the asymmetry this closes is between those two
report objects, so a second spelling would be the defect in miniature.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from loregarden.models.domain import ParseStatus, SymbolMapContent, SymbolMapFile
from loregarden.services.symbol_map import (
    build_symbol_map,
    definitions_for,
    refresh_symbol_map,
)
from loregarden.services.symbol_map.freshness import partition_for
from sqlmodel import Session, select
from tests.repo_templates import from_template
from tests.symbol_map_repos import (  # noqa: F401 - fixtures resolved by name
    _commit,
    _git,
    _init,
    _write,
    refresh_repo_fixture,
    session_fixture,
    workspace_fixture,
)

#: The symbol the dangling symlink will eventually resolve to. Distinct from
#: anything else in the fixture tree so a hit is attributable.
GHOST_SYMBOL = "resolved_through_the_symlink"

TARGET_MODULE = f"def {GHOST_SYMBOL}():\n    return 1\n"

#: A path with a supported extension that will never parse. Used for the
#: incremental failure COUNT, where the failure must be in the changed set.
BROKEN_MODULE = "def this_does_not_parse(:\n"


# --------------------------------------------------------------------------
# Fixtures. Every repository is built here, never in a test body.
# --------------------------------------------------------------------------


def _build_ghost_repo(root: Path) -> None:
    """A tree whose `ghost.py` is a symlink with no target yet.

    Also carries `notes.txt`, the UNSUPPORTED_LANGUAGE control: a decline must
    be stamped and must NOT re-queue forever, which is the other half of
    criterion 6 and the thing a blanket "retry everything unparsed" fails.
    """
    root = _init(root)
    _write(root, "pkg/__init__.py", "")
    _write(root, "pkg/alpha.py", "def alpha():\n    return 0\n")
    _write(root, "notes.txt", "not a language this map reads\n")
    os.symlink("target.py", root / "ghost.py")
    _commit(root, "feat: a symlink whose target has not landed yet")


@pytest.fixture(name="ghost_repo")
def ghost_repo_fixture(tmp_path: Path) -> Path:
    return from_template(tmp_path / "ghost", "symbol_map_ghost_symlink", _build_ghost_repo)


@pytest.fixture(name="ghost_built")
def ghost_built_fixture(session: Session, workspace, ghost_repo: Path):
    """The map after the first build: `ghost.py` PARSE_FAILED, `notes.txt`
    UNSUPPORTED_LANGUAGE, and the sha both were written under."""
    report = build_symbol_map(session, workspace.id, ghost_repo)
    assert _status_of(session, workspace.id, ghost_repo, "ghost.py") is ParseStatus.PARSE_FAILED, (
        "fixture: the dangling symlink must have failed to read"
    )
    assert report.parse_failures == 1
    return report


@pytest.fixture(name="target_landed")
def target_landed_fixture(ghost_repo: Path, ghost_built) -> Path:
    """The later commit that gives the symlink something to point at.

    It touches `target.py` only, so `git diff <base> --` does not name
    `ghost.py` and the retry cannot come from the changed set.
    """
    _write(ghost_repo, "target.py", TARGET_MODULE)
    _commit(ghost_repo, "feat: the target lands")
    changed = _git(ghost_repo, "diff", "--name-only", ghost_built.head_sha, "--").stdout.split()
    assert "ghost.py" not in changed, "fixture: git must not name ghost.py as changed"
    return ghost_repo


@pytest.fixture(name="broken_added")
def broken_added_fixture(refresh_repo: Path, session: Session, workspace) -> Path:
    """A clean tree, built, then a commit adding one file that cannot parse.

    Separate from the ghost tree because criterion 7's count is about the paths
    THIS refresh analysed, and a tree carrying a standing PARSE_FAILED row
    would make the healthy-case zero unreachable.
    """
    build_symbol_map(session, workspace.id, refresh_repo)
    _write(refresh_repo, "pkg/unparseable.py", BROKEN_MODULE)
    _commit(refresh_repo, "feat: a file that cannot parse")
    return refresh_repo


# --------------------------------------------------------------------------
# Row readers.
# --------------------------------------------------------------------------


def _file_row(session: Session, workspace_id: str, root: Path, path: str) -> SymbolMapFile:
    partition = partition_for(session, workspace_id, root)
    assert partition is not None
    row = session.exec(
        select(SymbolMapFile).where(
            SymbolMapFile.partition_id == partition.id, SymbolMapFile.path == path
        )
    ).first()
    assert row is not None, f"no file row for {path}"
    return row


def _status_of(session: Session, workspace_id: str, root: Path, path: str) -> ParseStatus:
    row = _file_row(session, workspace_id, root, path)
    content = session.get(SymbolMapContent, row.content_id)
    assert content is not None
    return content.parse_status


# --------------------------------------------------------------------------
# Criterion 6 — the retry.
# --------------------------------------------------------------------------


def test_a_parse_failed_path_is_re_extracted_with_no_git_visible_change_to_it(
    session: Session, workspace, target_landed: Path
):
    """Criterion 6's core assertion, stated as an OUTCOME and not as a call.

    `ghost.py` failed transiently and git does not name it in this refresh's
    delta. If the refresh retries it, the symlink now resolves and the symbol
    becomes findable AT `ghost.py` — a fact no amount of re-stamping could fake.
    `target.py` carries the same symbol under its own qualified name, so the
    assertion is on the PATH, not on the name being found at all.
    """
    report = refresh_symbol_map(session, workspace.id, target_landed)
    assert report.ok, report.reason

    rows = definitions_for(session, workspace.id, target_landed, GHOST_SYMBOL).rows
    paths = {row.path for row in rows}
    assert "ghost.py" in paths, (
        "a transiently failed extraction was cached as the answer: the refresh "
        "re-read nothing but git's changed set, so the symlink stays broken in "
        "the index forever at this commit"
    )
    assert _status_of(session, workspace.id, target_landed, "ghost.py") is ParseStatus.PARSED


def test_a_parse_failed_row_written_before_this_change_repairs_itself(
    session: Session, workspace, ghost_built, target_landed: Path
):
    """No migration: the rows already in the bad state carry
    `indexed_sha == head_sha`, so a predicate keyed on being BEHIND would never
    select them. This test writes that exact pre-change shape back onto the row
    and requires the refresh to repair it anyway.
    """
    row = _file_row(session, workspace.id, target_landed, "ghost.py")
    row.indexed_sha = ghost_built.head_sha
    session.add(row)
    session.commit()

    assert refresh_symbol_map(session, workspace.id, target_landed).ok
    assert _status_of(session, workspace.id, target_landed, "ghost.py") is ParseStatus.PARSED


def test_a_parse_failed_extraction_does_not_advance_its_own_watermark(
    session: Session, workspace, ghost_repo: Path, ghost_built
):
    """The stamp half of criterion 6, at store.py:318.

    The row may hold "" or an older sha; what it may NOT hold is the sha of the
    commit whose extraction failed, because that is the claim "this path is
    indexed as of this commit" made about a read that did not happen.
    """
    row = _file_row(session, workspace.id, ghost_repo, "ghost.py")
    assert row.indexed_sha != ghost_built.head_sha, (
        "a failed extraction was watermarked as the current answer for this sha"
    )


def test_an_unsupported_language_path_is_stamped_and_is_not_retried(
    session: Session, workspace, target_landed: Path, ghost_built
):
    """Mutation killed: "retry everything that is not PARSED".

    An UNSUPPORTED_LANGUAGE row is a DECLINE, not a failure — the file is never
    read at all — so it is stamped like any other and must not re-queue on
    every refresh forever. Its watermark is the proof: a retried path is
    re-stamped with the new sha.
    """
    before = _file_row(session, workspace.id, target_landed, "notes.txt").indexed_sha
    assert before == ghost_built.head_sha, "fixture: a decline is stamped at build time"

    report = refresh_symbol_map(session, workspace.id, target_landed)
    assert report.ok
    assert report.head_sha != ghost_built.head_sha, "fixture: the refresh advanced the sha"

    after = _file_row(session, workspace.id, target_landed, "notes.txt")
    assert after.indexed_sha == before, (
        "an unsupported file was re-extracted; a decline that re-queues forever "
        "is a per-refresh cost nobody asked for"
    )
    assert _status_of(session, workspace.id, target_landed, "notes.txt") is (
        ParseStatus.UNSUPPORTED_LANGUAGE
    )


def test_a_retried_path_that_still_fails_does_not_wedge_the_refresh(
    session: Session, workspace, ghost_repo: Path, ghost_built
):
    """The unbounded-retry arm the spec took as an assumption (risk 4).

    Nothing has given `ghost.py` a target, so the retry fails again. The
    refresh must still report `ok` and still advance the partition: a path that
    cannot be read is not a reason to decline the whole pass.
    """
    _write(ghost_repo, "pkg/alpha.py", "def alpha():\n    return 1\n")
    _commit(ghost_repo, "chore: move the sha")

    report = refresh_symbol_map(session, workspace.id, ghost_repo)
    assert report.ok, report.reason
    assert _status_of(session, workspace.id, ghost_repo, "ghost.py") is ParseStatus.PARSE_FAILED
    assert report.parse_failures >= 1, (
        "a retry that failed again is a failure this pass produced, and "
        "criterion 7 is what makes it visible rather than silent"
    )


# --------------------------------------------------------------------------
# Criterion 7 — the incremental report counts what it produced.
# --------------------------------------------------------------------------


def test_an_incremental_refresh_counts_the_paths_that_failed_to_parse(
    session: Session, workspace, broken_added: Path
):
    """The criterion's own example, reduced: a refresh may no longer report
    `ok=True, files_reanalyzed=N` and nothing else while files in that N failed.
    """
    report = refresh_symbol_map(session, workspace.id, broken_added)
    assert report.ok
    assert report.files_reanalyzed >= 1
    assert report.parse_failures == 1, (
        "RefreshReport carries no parse-failure count, so an incremental pass "
        "where most of the changed set failed looks exactly like a clean one"
    )


def test_a_healthy_refresh_reports_zero_failures_and_not_none(
    session: Session, workspace, refresh_repo: Path
):
    """`0` and `None` are different claims: none failed, versus nobody counted.
    `ParseCoverage` already makes that distinction one layer down, and a count
    that arrives as `None` on the healthy path puts it back."""
    build_symbol_map(session, workspace.id, refresh_repo)
    _write(refresh_repo, "pkg/alpha.py", "def alpha():\n    return 2\n")
    _commit(refresh_repo, "chore: a change that parses")

    report = refresh_symbol_map(session, workspace.id, refresh_repo)
    assert report.ok
    assert report.parse_failures == 0
    assert report.parse_failures is not None


def test_a_cold_full_build_carries_the_count_the_build_report_measured(
    session: Session, workspace, ghost_repo: Path
):
    """Mutation killed: the count wired into ONE of the three arms.

    `_full_build` and `_declined` both mint a `RefreshReport`, and a count
    added only to `_refresh_from` reports a clean zero on the arm where a whole
    tree was just parsed. `BuildReport.parse_failures` already holds the
    number; this arm has only to carry it across.
    """
    report = refresh_symbol_map(session, workspace.id, ghost_repo)
    assert report.cold and report.ok
    assert report.parse_failures == 1


def test_the_parse_failure_count_has_no_default(session: Session, workspace, refresh_repo: Path):
    """Mutation killed: `parse_failures: int = 0`.

    `MapStatus.coverage` and `MapStatus.indexed_sha` are both deliberately
    without a default, for the stated reason that a default lets an arm nobody
    decided inherit a claim it never measured. A declined refresh is exactly
    such an arm, and `0` there is a measurement nobody took — but it must at
    least be a decision somebody wrote down.
    """
    from loregarden.services.symbol_map.refresh import RefreshReport

    assert "parse_failures" in RefreshReport.model_fields
    assert RefreshReport.model_fields["parse_failures"].is_required(), (
        "every arm that mints a RefreshReport must state the count, the way "
        "every arm already states `files_behind`"
    )
