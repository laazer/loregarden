"""The duplicate-function catalog covers the graded checkout, not checkouts nested in it.

The gate runs against workspaces with no `server/` or `src/`, where the catalog
walks from the repo root and so meets `.claude/worktrees`. The shape was hit in
blobert: a staged file was refused as a duplicate of its own copy.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from tests.repo_paths import OWN_CHECKOUT_ROOT

_CHECKER_PATH = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts" / "py_organization_check.py"

_FUNCTION = "def compute(x):\n" + "".join(f"    x += {n}\n" for n in range(10)) + "    return x\n"


def _env() -> dict[str, str]:
    # A push hook exports GIT_DIR, which beats cwd and points at the real repo.
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=_env())


def _write(path: Path, text: str = _FUNCTION) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _grade(repo: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(_CHECKER_PATH), "--repo", str(repo), "--scope", "worktree"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
        env=_env(),
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A root-layout repo with `pkg/mod.py` staged on top of its one commit."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main", ".")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    _write(root / ".gitignore", ".claude/worktrees/\nvendor/\n")
    _write(root / "pyproject.toml", "")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    _write(root / "pkg/mod.py")
    _git(root, "add", "-A")
    return root


@pytest.mark.parametrize("nested", [".claude/worktrees/copy", "vendor/copy"])
@pytest.mark.parametrize("marker", ["file", "directory"])
def test_a_copy_in_a_nested_checkout_is_not_a_duplicate(repo: Path, nested: str, marker: str):
    _write(repo / nested / "pkg/mod.py")
    if marker == "file":
        _write(repo / nested / ".git", "gitdir: /nonexistent\n")
    else:
        (repo / nested / ".git").mkdir()

    result = _grade(repo)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "examined 1 file(s)" in result.stdout, result.stdout


def test_a_duplicate_in_a_plain_subdirectory_is_still_reported(repo: Path):
    """Without a `.git` of its own, a directory is part of this checkout."""
    _write(repo / "vendor/plain/other.py")

    result = _grade(repo)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "vendor/plain/other.py:compute@1" in result.stdout


def test_a_worktree_is_itself_walked(repo: Path, tmp_path: Path):
    """The graded root carries a `.git` file here, and must not be skipped for it."""
    # Committed on main: the catalog leaves out the files the change itself touches.
    _git(repo, "mv", "pkg/mod.py", "pkg/other.py")
    _git(repo, "commit", "-qm", "the original")
    worktree = tmp_path / "tree"
    _git(repo, "worktree", "add", "-q", "-b", "other", str(worktree))
    _write(worktree / "pkg/mod.py")
    _git(worktree, "add", "-A")

    result = _grade(worktree)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "pkg/other.py:compute@1" in result.stdout
