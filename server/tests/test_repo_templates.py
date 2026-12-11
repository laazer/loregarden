"""What every test starts from: repo copies hold only what a repository is, not what a git
process holds, and each test's database and scratch are its own and cheap to make."""

from __future__ import annotations

from pathlib import Path

from tests.repo_templates import copy_repo
from tests.worktree_helpers import git


def test_copy_leaves_behind_a_lock_a_git_process_holds_in_the_template(tmp_path: Path):
    source = tmp_path / "template"
    source.mkdir()
    git(source, "init", "-q", "-b", "main")
    git(
        source,
        "-c",
        "user.email=t@example.com",
        "-c",
        "user.name=Test",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "seed",
    )
    # What a still-running `git maintenance run --auto --detach` leaves mid-copy.
    (source / ".git" / "objects" / "maintenance.lock").write_text("")
    (source / ".git" / "index.lock").write_text("")

    destination = tmp_path / "copy"
    copy_repo(source, destination)

    assert not (destination / ".git" / "objects" / "maintenance.lock").exists()
    assert not (destination / ".git" / "index.lock").exists()
    assert git(destination, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() == "main"


def test_copy_leaves_behind_the_sample_hooks_and_keeps_a_tracked_sample(tmp_path: Path):
    """The ``*.sample`` scripts ``git init`` writes are never run, so a copy skips
    them; a tracked file that happens to end in ``.sample`` is the repository's."""
    source = tmp_path / "template"
    (source / "config").mkdir(parents=True)
    git(source, "init", "-q", "-b", "main")
    (source / "config" / "app.sample").write_text("tracked\n")
    git(source, "add", "-A")
    git(source, "-c", "user.email=t@example.com", "-c", "user.name=Test", "commit", "-qm", "seed")
    assert list((source / ".git" / "hooks").glob("*.sample")), "git init wrote no sample hooks"

    destination = tmp_path / "copy"
    copy_repo(source, destination)

    assert (destination / ".git" / "hooks").is_dir()
    assert not list((destination / ".git" / "hooks").glob("*.sample"))
    assert (destination / "config" / "app.sample").read_text() == "tracked\n"
    assert git(destination, "status", "--porcelain").stdout == ""


def test_a_tests_database_commits_without_waiting_on_the_disk(isolated_db):
    with isolated_db.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA synchronous").scalar() == 0
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"


def test_each_test_gets_its_own_scratch_outside_its_tmp_path(tmp_path: Path, per_test_dir):
    first, second = per_test_dir("scratch"), per_test_dir("scratch")

    assert first != second and first.is_dir() and second.is_dir()
    assert tmp_path not in first.parents
