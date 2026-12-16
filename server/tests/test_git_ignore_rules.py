"""`ignoring_rule`: which rule ignores a path, decided without trusting `-v`'s exit code."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from loregarden.services.git.git_ignore_rules import ignoring_rule


@pytest.fixture(name="repo")
def repo_fixture(tmp_path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text(".lg/*\n!.lg/keep.yaml\n", encoding="utf-8")
    return tmp_path


def test_an_ignored_path_names_its_file_line_and_pattern(repo: Path):
    assert ignoring_rule(repo, ".lg/scratch.txt") == ".gitignore:1:.lg/*"


def test_a_path_re_included_by_a_negation_is_not_ignored(repo: Path):
    """`check-ignore -v` prints the `!` rule and exits 0 for this path."""
    shown = subprocess.run(
        ["git", "check-ignore", "-v", "--", ".lg/keep.yaml"], cwd=repo, capture_output=True
    )
    assert shown.returncode == 0, "the control: -v alone would call it ignored"
    assert ignoring_rule(repo, ".lg/keep.yaml") is None


def test_a_path_no_rule_names_is_not_ignored(repo: Path):
    assert ignoring_rule(repo, "README.md") is None


def test_a_directory_that_is_not_a_repository_raises(tmp_path: Path):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(ValueError, match="check-ignore failed"):
        ignoring_rule(plain, "x.txt")
