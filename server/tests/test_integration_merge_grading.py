"""A merge turn is graded on what its resolution wrote, not on the branch it merged into.

lor-shared-groundwork-52's merge turns resolved both conflicts and were refused
twice, for an `isinstance` and a silent except its children had landed weeks
earlier, under rules adopted after. Every child in the tree stayed blocked on
debt the merge did not write and could not clear.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from loregarden.services.integration_merge_agent import _grade
from loregarden.services.organization_gate_service import OrganizationScope, check_repo
from tests.worktree_helpers import git, make_repo

#: A finding `py_organization_check` reports on any line that adds it.
_ISINSTANCE = "def judge(value: object) -> bool:\n    return isinstance(value, dict)\n"


def _commit(repo: Path, path: str, text: str, message: str) -> str:
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD").stdout.strip()


@pytest.fixture(name="merging")
def merging_fixture(tmp_path) -> tuple[Path, str, str]:
    """A tree mid-merge: its branch carries debt, and `shared.py` conflicts with main."""
    repo = make_repo(tmp_path)
    _commit(repo, "pkg/shared.py", "VALUE = 0\n", "shared")
    git(repo, "checkout", "-q", "-b", "integration/tree")
    _commit(repo, "pkg/debt.py", _ISINSTANCE, "a child landed this before the rule existed")
    branch_sha = _commit(repo, "pkg/shared.py", "VALUE = 1\n", "the branch's side")
    git(repo, "checkout", "-q", "main")
    base_sha = _commit(repo, "pkg/shared.py", "VALUE = 2\n", "main's side")
    git(repo, "checkout", "-q", "integration/tree")
    merged = subprocess.run(
        ["git", "merge", "-q", "main"], cwd=repo, capture_output=True, text=True, check=False
    )
    assert merged.returncode != 0, "the fixture must conflict"
    return repo, base_sha, branch_sha


def _resolve(repo: Path, text: str) -> None:
    (repo / "pkg/shared.py").write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--no-edit", "--no-verify")


def _findings(repo: Path, base: str) -> list[str]:
    return [f for r in check_repo(repo, OrganizationScope.WORKTREE, base=base) for f in r.findings]


def test_branch_debt_does_not_refuse_a_clean_resolution(merging):
    repo, base_sha, branch_sha = merging
    _resolve(repo, "VALUE = 3\n")
    # Control: graded from the base tip alone, the branch's debt is a finding.
    assert any("pkg/debt.py" in f for f in _findings(repo, base_sha))

    assert _grade(repo, base="main", base_sha=base_sha, branch_sha=branch_sha).ok


def test_a_finding_the_resolution_wrote_refuses_the_turn(merging):
    repo, base_sha, branch_sha = merging
    _resolve(repo, "VALUE = 3\n\n\n" + _ISINSTANCE)

    graded = _grade(repo, base="main", base_sha=base_sha, branch_sha=branch_sha)

    assert not graded.ok
    assert "pkg/shared.py" in graded.detail
    assert "pkg/debt.py" not in graded.detail
