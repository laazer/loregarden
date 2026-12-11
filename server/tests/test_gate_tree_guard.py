"""A transition gate that rewrites the tree it judges did not pass it (lg-milestone-that-2831).

blobert's lint gate ran `ruff check --fix`, which exits 0 once it has fixed
everything: blob-sprite-studio-185 passed every transition while the gate
rewrote four files, and the land refused the branch on exactly those errors.
"""

from __future__ import annotations

import shlex
import sys
from pathlib import Path

import pytest
from loregarden.models.domain import GateOutcome
from loregarden.services.gates import gate_runner
from loregarden.services.gates.gate_tree_guard import TreeFingerprint, fingerprint, rewritten
from tests.worktree_helpers import git, make_repo


@pytest.fixture(name="repo")
def repo_fixture(tmp_path: Path) -> Path:
    repo = make_repo(tmp_path)
    (repo / "mod.py").write_text("import sys\nimport os\n")
    git(repo, "add", "mod.py")
    git(repo, "commit", "-q", "-m", "mod")
    return repo


def _python(code: str) -> str:
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


def _gate(repo: Path, code: str):
    return gate_runner._run_judging_an_unchanged_tree(_python(code), repo, env={}, timeout=60)


def test_a_passing_gate_that_rewrites_a_tracked_file_fails_naming_it(repo):
    result = _gate(repo, "open('mod.py','w').write('import os\\nimport sys\\n')")

    assert (result.ok, result.outcome) == (False, GateOutcome.FAILED)
    assert "mod.py" in result.message


def test_a_rewrite_of_the_agents_uncommitted_edit_fails(repo):
    (repo / "new.py").write_text("import sys\nimport os\n")  # the stage's own new file

    result = _gate(repo, "open('new.py','w').write('import os\\nimport sys\\n')")

    assert result.outcome is GateOutcome.FAILED and "new.py" in result.message


def test_a_gate_that_only_reads_passes_over_a_dirty_tree(repo):
    (repo / "mod.py").write_text("edited by the stage\n")
    (repo / "new.py").write_text("x = 1\n")

    result = _gate(repo, "open('mod.py').read(); open('new.py').read()")

    assert (result.ok, result.outcome) == (True, GateOutcome.PASSED)


def test_a_gate_that_writes_new_output_passes(repo):
    result = _gate(repo, "open('report.txt','w').write('3 findings')")

    assert result.ok, result.message


def test_a_failing_gate_keeps_its_own_verdict(repo):
    result = _gate(repo, "import sys; open('mod.py','w').write('x'); sys.exit(1)")

    assert result.outcome is GateOutcome.FAILED
    assert "rewrote" not in result.message, "its own failure is the verdict"


def test_a_file_put_back_to_head_counts_as_a_rewrite():
    before = TreeFingerprint(contents={"mod.py": "a"}, untracked=frozenset())
    after = TreeFingerprint(contents={}, untracked=frozenset())

    assert rewritten(before, after) == ["mod.py"]


def test_a_rename_is_parsed_without_swallowing_the_next_entry(repo):
    git(repo, "mv", "mod.py", "moved.py")
    (repo / "other.py").write_text("y = 2\n")

    found = fingerprint(repo)

    assert found is not None
    assert set(found.contents) == {"moved.py", "other.py"}
    assert found.untracked == frozenset({"other.py"})
