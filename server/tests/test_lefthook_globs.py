"""lefthook globs read `**/` as zero directories or more.

lefthook's default matcher reads `**/` as one directory or more, so a gate on
`P/**/S` silently skipped every file directly in `P`. Measured against the tree
before `glob_matcher: doublestar` was set: client-dup and registry-checks
skipped client/src/App.tsx and main.tsx, registry-checks skipped
server/tests/conftest.py, every TS gate skipped client/vite.config.ts, and
pre-push client-tests skipped client/package.json and package-lock.json, so a
dependency-only push ran no jest. Each skip printed "no files for inspection",
which reads like a pass.
"""

from __future__ import annotations

import os
import subprocess

import pytest
import yaml
from loregarden.testing import lefthook_config
from loregarden.testing.lefthook_config import hook_jobs
from tests.repo_paths import REPO_ROOT

# A registry check: runs on pre-commit (.lefthook/scripts/registry-checks.sh).
pytestmark = pytest.mark.registry


REPO = REPO_ROOT


def test_globs_use_the_doublestar_matcher():
    config = yaml.safe_load((REPO / "lefthook.yml").read_text(encoding="utf-8"))
    assert config.get("glob_matcher") == "doublestar"


# --------------------------------------------------------------------------- #
# C9 — the one convention that is purely "no changed file may match this glob"
#
# AGENTS.md:155/:196 bans ticket IDs in filenames ("produces the TICKET_<id>_*
# sprawl that was just deleted") and no checker enforced it. It needs none: the
# glob *is* the predicate. That is also its hazard — a glob with no checker has
# no output to debug, so too broad fails honest work and too narrow enforces
# nothing. Both edges are pinned here with named files.
# --------------------------------------------------------------------------- #

MUST_MATCH = (
    "TICKET_831_notes.md",
    "server/tests/test_82_findings.py",
    "docs/lg-carry-product-831-notes.md",
)
MUST_NOT_MATCH = (
    "server/tests/test_open_defect_repros.py",
    "server/tests/test_diff_capture_non_utf8.py",
    "client/src-tauri/icons/128x128.png",
)


def _pre_commit_jobs() -> dict:
    return hook_jobs(REPO / "lefthook.yml", "pre-commit")


def _glob_only_jobs() -> dict:
    """Jobs whose glob is the whole predicate — they call no checker script."""
    return {
        name: job
        for name, job in _pre_commit_jobs().items()
        if "glob" in job and ".lefthook/scripts/" not in job["run"]
    }


def test_one_pre_commit_job_has_no_checker_script():
    """C9a. The glob alone decides; there is no script to crash."""
    assert len(_glob_only_jobs()) == 1, _glob_only_jobs()


def test_the_glob_only_job_prints_what_it_matched_and_fails():
    """C9a. A job that matches and exits 0 enforces nothing."""
    (job,) = _glob_only_jobs().values()

    assert "{staged_files}" in job["run"], job["run"]
    assert "exit 1" in job["run"], job["run"]
    # One glob, not a list: the glob is the predicate, so it lives in one place.
    assert isinstance(job["glob"], str), job["glob"]


def test_the_glob_only_job_says_why_it_runs_only_when_a_file_matches():
    """C9a. lefthook skips a job whose glob matches no files — the mechanism."""
    lines = (REPO / "lefthook.yml").read_text(encoding="utf-8").splitlines()
    (name,) = _glob_only_jobs()
    start = next(i for i, line in enumerate(lines) if line.strip() == f"- name: {name}")
    stanza = "\n".join(lines[start : start + 8])

    assert "glob" in stanza and ("skip" in stanza or "no files" in stanza), stanza


@pytest.mark.parametrize("path", MUST_MATCH)
def test_a_ticket_id_shaped_filename_matches(path):
    """C9b. Too narrow enforces nothing: each of AGENTS.md's three shapes."""
    (job,) = _glob_only_jobs().values()

    assert lefthook_config.matches_glob(job["glob"], path), f"{path} must match {job['glob']}"


@pytest.mark.parametrize("path", MUST_NOT_MATCH)
def test_an_honest_filename_does_not_match(path):
    """C9b. Too broad fails honest work, with no output to tell anyone why.

    `test_open_defect_repros.py` and `test_diff_capture_non_utf8.py` are the
    near misses (a `test_` module, and a digit in the name but not after the
    prefix); the icon is a basename that is digits and an `x`.
    """
    (job,) = _glob_only_jobs().values()

    assert not lefthook_config.matches_glob(job["glob"], path), (
        f"{path} must not match {job['glob']}"
    )


def test_no_tracked_file_in_the_repository_matches_the_glob():
    """C9b. The new job must fail no file that is already here.

    `pr_fix_coverage_check_pre_1384.py.txt` carries a ticket number and matches
    none of the three shapes; widening the glob to catch it would fail every
    commit that touches it.
    """
    (job,) = _glob_only_jobs().values()
    tracked = subprocess.run(
        ["git", "ls-files"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
        env={k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")},
    ).stdout.split()

    matched = [path for path in tracked if lefthook_config.matches_glob(job["glob"], path)]

    assert matched == [], matched


def test_no_tracked_file_matches_the_glob_as_lefthook_itself_matches_it():
    """C9b, against the matcher that actually runs.

    `matches_glob` is case-sensitive; lefthook's is not. Staging an edit to
    `server/loregarden/api/ticket_claims.py` and running
    `lefthook run pre-commit --job ticket-ids-in-filenames` prints
    "no ticket IDs in filenames. Rename server/loregarden/api/ticket_claims.py"
    and exits 1 — `**/TICKET_*` matches a lowercase `ticket_` basename, and 59
    tracked files have one. A job with no checker has no output to debug, so
    the glob has to be the predicate lefthook will apply, not the one a test
    reimplementation applies.
    """
    (job,) = _glob_only_jobs().values()
    tracked = subprocess.run(
        ["git", "ls-files"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
        env={k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")},
    ).stdout.split()

    matched = [
        path for path in tracked if lefthook_config.matches_glob(job["glob"].lower(), path.lower())
    ]

    assert matched == [], f"{len(matched)} tracked files fail this commit: {matched[:5]}"
