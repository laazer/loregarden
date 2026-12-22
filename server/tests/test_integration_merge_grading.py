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
from loregarden.models.domain import BlockKind
from loregarden.services import integration_merge_agent
from loregarden.services.integration_merge_agent import _grade
from loregarden.services.organization_gate_service import (
    CheckerResult,
    OrganizationScope,
    check_repo,
)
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


#: A finding `py_silent_except_check` reports, printed as `   <path>:<line>: <why>`
#: rather than the ` - <finding>` the other Python gates print.
_SILENT = (
    "def read(path):\n"
    "    try:\n"
    "        return open(path).read()\n"
    "    except Exception:\n"
    "        return None\n"
)


@pytest.fixture(name="both_sides_silent")
def both_sides_silent_fixture(tmp_path) -> tuple[Path, str, str]:
    """Mid-merge, where each side carries a silent except of its own.

    So the gate fails graded from either tip, on findings neither shares: the
    case a gate whose findings were not read could not narrow, because only a
    gate that *passes* from one tip was dropped without them.
    """
    repo = make_repo(tmp_path)
    _commit(repo, "pkg/shared.py", "VALUE = 0\n", "shared")
    git(repo, "checkout", "-q", "-b", "integration/tree")
    _commit(repo, "pkg/branch_debt.py", _SILENT, "a child landed this before the rule existed")
    branch_sha = _commit(repo, "pkg/shared.py", "VALUE = 1\n", "the branch's side")
    git(repo, "checkout", "-q", "main")
    _commit(repo, "pkg/base_debt.py", _SILENT, "main carries its own")
    base_sha = _commit(repo, "pkg/shared.py", "VALUE = 2\n", "main's side")
    git(repo, "checkout", "-q", "integration/tree")
    merged = subprocess.run(
        ["git", "merge", "-q", "main"], cwd=repo, capture_output=True, text=True, check=False
    )
    assert merged.returncode != 0, "the fixture must conflict"
    return repo, base_sha, branch_sha


def _silent_results(repo: Path, base: str):
    return [
        r
        for r in check_repo(repo, OrganizationScope.WORKTREE, base=base)
        if r.checker == "py_silent_except_check.py"
    ]


def test_a_silent_except_on_each_side_does_not_refuse_a_clean_resolution(both_sides_silent):
    repo, base_sha, branch_sha = both_sides_silent
    _resolve(repo, "VALUE = 3\n")
    # Control: the gate fails from both tips, each naming only the other side's file.
    (from_base,) = _silent_results(repo, base_sha)
    (from_branch,) = _silent_results(repo, branch_sha)
    assert not from_base.ok and not from_branch.ok
    assert [f for f in from_base.findings if "pkg/branch_debt.py:4:" in f]
    assert [f for f in from_branch.findings if "pkg/base_debt.py:4:" in f]

    assert _grade(repo, base="main", base_sha=base_sha, branch_sha=branch_sha).ok


def test_a_silent_except_the_resolution_wrote_still_refuses_the_turn(both_sides_silent):
    repo, base_sha, branch_sha = both_sides_silent
    _resolve(repo, "VALUE = 3\n\n\n" + _SILENT)

    graded = _grade(repo, base="main", base_sha=base_sha, branch_sha=branch_sha)

    assert not graded.ok
    assert "pkg/shared.py" in graded.detail
    assert "branch_debt.py" not in graded.detail and "base_debt.py" not in graded.detail


def test_check_repo_runs_the_gates_together_and_keeps_their_order(monkeypatch, tmp_path):
    """A merge turn's grade runs every gate, twice: run one after another they
    summed to 13.7s on this tree. Run together, the call takes the slowest gate's
    time, and the results still come back in gate order."""
    import threading

    from loregarden.services import organization_gate_service as service
    from loregarden.services.organization_gate_service import CheckerResult

    gates = ["a.py", "b.py", "c.py", "d.py"]
    barrier = threading.Barrier(len(gates), timeout=5)

    def fake_result(checker: str, argv: list[str]) -> CheckerResult:
        barrier.wait()  # only returns once every gate is running at the same time
        return CheckerResult(checker, ok=True)

    monkeypatch.setattr(service, "list_gates", lambda: gates)
    monkeypatch.setattr(service, "_checker_result", fake_result)

    results = check_repo(tmp_path, OrganizationScope.WORKTREE)

    assert [r.checker for r in results] == gates


def _gates_answering(monkeypatch, *, ok: bool, findings: list[str], message: str = "") -> None:
    """Both gradings see the same one gate result."""
    monkeypatch.setattr(
        integration_merge_agent,
        "check_repo",
        lambda *_args, **_kwargs: [
            CheckerResult(checker="py-organization", ok=ok, findings=findings, message=message)
        ],
    )


def test_a_finding_from_both_tips_is_the_turns_to_fix(monkeypatch, tmp_path):
    _gates_answering(monkeypatch, ok=False, findings=["x.py:1 isinstance"])

    graded = _grade(tmp_path, base="main", base_sha="b", branch_sha="t")

    assert (graded.ok, graded.kind) == (False, BlockKind.WORK)
    assert "py-organization: x.py:1 isinstance" in graded.detail


def test_a_gate_that_could_not_run_is_not_the_turns_fault(monkeypatch, tmp_path):
    _gates_answering(monkeypatch, ok=False, findings=[], message="ruff is not installed")

    graded = _grade(tmp_path, base="main", base_sha="b", branch_sha="t")

    assert (graded.ok, graded.kind) == (False, BlockKind.HARNESS)
    assert "py-organization: ruff is not installed" in graded.detail
