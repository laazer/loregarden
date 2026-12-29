"""`.loregarden/merge-checks.yaml`: what it may say, and which commit it is read from."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from loregarden.services.merge_checks_config import (
    CONFIG_FILE,
    MergeCheck,
    MergeChecksInvalid,
    changed_files,
    checks_at,
)


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


@pytest.fixture(name="repo")
def repo_fixture(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q", "-b", "main", ".")
    git(tmp_path, "config", "user.email", "t@example.com")
    git(tmp_path, "config", "user.name", "Test")
    git(tmp_path, "config", "commit.gpgsign", "false")
    _commit(tmp_path, "seed.txt", "one\n")
    return tmp_path


def _commit(repo: Path, name: str, text: str) -> str:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", name)
    return git(repo, "rev-parse", "HEAD")


def test_the_checks_are_the_commits_not_the_checkouts(repo: Path):
    before = git(repo, "rev-parse", "HEAD")
    declared = _commit(repo, CONFIG_FILE, "checks:\n  - name: A\n    command: [run-a]\n")
    (repo / CONFIG_FILE).write_text("checks: []\n")

    assert checks_at(repo, before) is None
    found = checks_at(repo, declared)
    assert found is not None
    assert [(check.name, check.command) for check in found.checks] == [("A", ["run-a"])]


@pytest.mark.parametrize(
    ("text", "says"),
    [
        pytest.param("checks: [", "not valid YAML", id="yaml"),
        pytest.param("", "the file", id="empty"),
        pytest.param("checks: []\n", "checks", id="no-checks"),
        pytest.param("checks:\n  - name: A\n", "checks.0.command", id="no-command"),
        pytest.param(
            "checks:\n  - {name: A, command: [a], tiemout: 3}\n", "checks.0.tiemout", id="typo"
        ),
        pytest.param(
            "checks:\n  - {name: A, command: [a], cwd: ../b}\n", "inside the repository", id="cwd"
        ),
        pytest.param(
            "checks:\n  - {name: A, command: [a], footprint: none}\n", "name a size", id="size"
        ),
        pytest.param(
            "checks:\n  - {name: A, command: [a]}\n  - {name: A, command: [b]}\n",
            "names repeat: A",
            id="repeated",
        ),
    ],
)
def test_a_file_that_cannot_be_used_says_why(repo: Path, text: str, says: str):
    commit = _commit(repo, CONFIG_FILE, text)
    with pytest.raises(MergeChecksInvalid, match=says):
        checks_at(repo, commit)


@pytest.mark.parametrize(
    ("fields", "changed", "covered"),
    [
        pytest.param({}, ["any.txt"], True, id="no-filter"),
        pytest.param({"paths": ["web/*"]}, ["web/a/b.ts"], True, id="paths-cross-directories"),
        pytest.param({"paths": ["web/*"]}, ["docs/a.md"], False, id="paths-miss"),
        pytest.param({"ignore_paths": ["*.md"]}, ["docs/a.md"], False, id="all-ignored"),
        pytest.param({"ignore_paths": ["*.md"]}, ["docs/a.md", "x.gd"], True, id="one-not-ignored"),
        pytest.param(
            {"paths": ["web/*"], "ignore_paths": ["*.md"]}, ["web/a.md", "x.gd"], False, id="both"
        ),
    ],
)
def test_a_check_covers_the_change_its_paths_name(fields, changed, covered):
    assert MergeCheck(name="A", command=["a"], **fields).covers(changed) is covered


def test_a_rename_changes_both_its_paths(repo: Path):
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "mv", "seed.txt", "moved é.txt")
    git(repo, "commit", "-q", "-m", "move")
    assert changed_files(repo, base, "HEAD") == ["moved é.txt", "seed.txt"]
