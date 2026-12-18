"""The pre-push suites skip only a merge-queue staging push (lg-milestone-that-967).

`.lefthook/scripts/staged-push.sh` is a lefthook `skip` condition: exit 0 skips
the suite. It must skip exactly one shape — the commit the push names, new to the fetched
remote base and cut as a single commit on a commit the base's first-parent line
stood at — and run the suite for every other push, including one that sets the
variable on an ordinary commit.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from tests.repo_paths import REPO_ROOT
from tests.worktree_helpers import commit_on, git, make_repo

SCRIPT = REPO_ROOT / ".lefthook" / "scripts" / "staged-push.sh"


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    """A clone whose origin/main is fetched, with the script at its usual path."""
    repo = make_repo(tmp_path)
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "-q", "-u", "origin", "main")
    scripts = repo / ".lefthook" / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(SCRIPT, scripts / SCRIPT.name)
    return repo


def _skips(repo: Path, **env: str) -> bool:
    scrubbed = {
        k: v for k, v in os.environ.items() if not k.startswith(("LOREGARDEN_PUSH_", "GIT_"))
    }
    result = subprocess.run(
        ["bash", str(repo / ".lefthook" / "scripts" / SCRIPT.name), "server-tests"],
        env=scrubbed | env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode in (0, 1), result.stderr
    return result.returncode == 0


def test_an_ordinary_push_runs_the_suite(repo):
    assert not _skips(repo)


def test_a_commit_cut_on_the_bases_tip_skips_it(repo):
    git(repo, "branch", "publish/x", "main")
    staged = commit_on(repo, "publish/x", "work.txt", "work\n")

    assert _skips(repo, LOREGARDEN_PUSH_STAGED=staged, LOREGARDEN_PUSH_STAGED_BASE="main")


def test_the_bases_tip_itself_runs_the_suite(repo):
    tip = git(repo, "rev-parse", "origin/main").stdout.strip()

    assert not _skips(repo, LOREGARDEN_PUSH_STAGED=tip)


def test_a_cut_the_base_moved_past_still_skips_it(repo):
    """lg-carry-product-817: main took two PRs during the publish's land tests.

    The push checkout shares refs, so origin/main moved between the cut and the
    push. The merge queue re-stages any entry whose base moved, so the cut is
    still one the queue tests before it lands.
    """
    git(repo, "branch", "publish/x", "main")
    staged = commit_on(repo, "publish/x", "work.txt", "work\n")
    commit_on(repo, "main", "other.txt", "other\n")
    git(repo, "push", "-q", "origin", "main")

    assert _skips(repo, LOREGARDEN_PUSH_STAGED=staged, LOREGARDEN_PUSH_STAGED_BASE="main")


def test_a_commit_cut_off_the_bases_line_runs_the_suite(repo):
    """An ordinary branch commit's parent: never a commit main stood at."""
    git(repo, "branch", "feature", "main")
    side = commit_on(repo, "feature", "side.txt", "side\n")
    git(repo, "branch", "publish/x", side)
    staged = commit_on(repo, "publish/x", "work.txt", "work\n")

    assert not _skips(repo, LOREGARDEN_PUSH_STAGED=staged)


def test_a_branch_merged_into_the_base_is_not_on_its_line(repo):
    """Reachable from main through a merge is not a commit main's tip ever was."""
    git(repo, "branch", "feature", "main")
    side = commit_on(repo, "feature", "side.txt", "side\n")
    commit_on(repo, "main", "other.txt", "other\n")
    git(repo, "merge", "-q", "--no-edit", "feature")
    git(repo, "push", "-q", "origin", "main")
    git(repo, "branch", "publish/x", side)
    staged = commit_on(repo, "publish/x", "work.txt", "work\n")

    assert not _skips(repo, LOREGARDEN_PUSH_STAGED=staged)


def test_a_commit_with_two_parents_runs_the_suite(repo):
    git(repo, "branch", "feature", "main")
    commit_on(repo, "feature", "side.txt", "side\n")
    git(repo, "checkout", "-q", "-b", "publish/x", "main")
    commit_on(repo, "publish/x", "work.txt", "work\n")
    git(repo, "merge", "-q", "--no-edit", "feature")
    merged = git(repo, "rev-parse", "HEAD").stdout.strip()

    assert not _skips(repo, LOREGARDEN_PUSH_STAGED=merged)


def test_a_commit_already_on_the_base_runs_the_suite(repo):
    older = git(repo, "rev-parse", "origin/main").stdout.strip()
    commit_on(repo, "main", "other.txt", "other\n")
    git(repo, "push", "-q", "origin", "main")
    landed = git(repo, "rev-parse", "origin/main").stdout.strip()

    assert older != landed
    assert not _skips(repo, LOREGARDEN_PUSH_STAGED=landed)


def test_a_name_that_is_not_a_commit_runs_the_suite(repo):
    assert not _skips(repo, LOREGARDEN_PUSH_STAGED="f" * 40)
