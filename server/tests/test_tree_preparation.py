"""Every tree loregarden runs code in is prepared the same way, by one module.

`tree_preparation` is the consolidation of what each tree-cutting site used to
do for itself (or not at all). These pin its two entry points on a real
repository: what `prepare_tree` runs and in what order, and that a throwaway
tree exists, is prepared, and is gone afterwards however the block ended.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from loregarden.models.domain import Workspace
from loregarden.services import tree_preparation, worktree_environment
from loregarden.services.push_checkout import push_checkout
from loregarden.services.tree_preparation import prepare_tree, throwaway_tree
from loregarden.services.worktree_environment import (
    EnvironmentReport,
    StepOutcome,
    WorktreeSetupStep,
    provision_worktree,
)
from tests.worktree_helpers import commit_on, git, make_repo


@pytest.fixture(name="calls")
def calls_fixture(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Path, object]]:
    """Record the two preparation steps instead of running them."""
    seen: list[tuple[str, Path, object]] = []

    def link(repo_root: Path, tree: Path) -> None:
        seen.append(("link", tree, repo_root))

    def provision(workspace: object, repo_root: Path, tree: Path) -> EnvironmentReport:
        seen.append(("provision", tree, workspace))
        return EnvironmentReport(ok=True)

    monkeypatch.setattr(tree_preparation, "link_ignored_toolchains", link)
    monkeypatch.setattr(tree_preparation, "provision_worktree", provision)
    return seen


def _registered(repo: Path) -> list[str]:
    listed = git(repo, "worktree", "list", "--porcelain").stdout
    return [line.split(" ", 1)[1] for line in listed.splitlines() if line.startswith("worktree ")]


def test_prepare_tree_links_dependencies_before_installing_environments(tmp_path, calls):
    # The environments may need what the links provide (an editable install
    # that builds against node tooling); the reverse is never true.
    repo = make_repo(tmp_path)
    workspace = Workspace(slug="w", name="w", repo_path=str(repo))

    prepare_tree(repo, tmp_path / "tree", workspace)

    assert [(step, tree) for step, tree, _ in calls] == [
        ("link", tmp_path / "tree"),
        ("provision", tmp_path / "tree"),
    ]
    assert calls[1][2] is workspace


def test_a_throwaway_tree_is_cut_at_the_commit_prepared_and_removed(tmp_path, calls):
    repo = make_repo(tmp_path)
    first = commit_on(repo, "main", "a.txt", "one\n")
    commit_on(repo, "main", "a.txt", "two\n")

    with throwaway_tree(repo, first, prefix="loregarden-test-tree-", workspace=None) as cut:
        assert cut.path is not None and cut.holder is not None
        tree, holder = cut.path, cut.holder
        assert (tree / "a.txt").read_text() == "one\n"
        assert git(tree, "rev-parse", "HEAD").stdout.strip() == first
        assert str(tree) in _registered(repo)
        assert cut.environment is not None and cut.environment.ok

    assert [step for step, *_ in calls] == ["link", "provision"]
    assert not holder.exists()
    assert str(tree) not in _registered(repo)


def test_a_throwaway_tree_is_removed_when_the_block_raises(tmp_path, calls):
    repo = make_repo(tmp_path)
    head = commit_on(repo, "main", "a.txt", "one\n")

    with pytest.raises(RuntimeError, match="the caller failed"):
        with throwaway_tree(repo, head, prefix="loregarden-test-tree-", workspace=None) as cut:
            tree = cut.path
            raise RuntimeError("the caller failed")

    assert tree is not None and not tree.exists()
    assert str(tree) not in _registered(repo)


def test_prepare_false_leaves_the_preparation_to_the_caller(tmp_path, calls):
    # Land verification installs under a capacity lease it takes after the cut.
    repo = make_repo(tmp_path)
    head = commit_on(repo, "main", "a.txt", "one\n")

    with throwaway_tree(
        repo, head, prefix="loregarden-test-tree-", workspace=None, prepare=False
    ) as cut:
        assert cut.path is not None
        assert cut.environment is None

    assert calls == []


def test_a_commit_that_cannot_be_cut_is_a_refusal_naming_gits_words(tmp_path, calls):
    repo = make_repo(tmp_path)
    commit_on(repo, "main", "a.txt", "one\n")

    with throwaway_tree(repo, "0" * 40, prefix="loregarden-test-tree-", workspace=None) as cut:
        assert cut.path is None and cut.holder is None
        assert cut.refusal
        assert "0000000" in cut.refusal or "invalid" in cut.refusal.lower()

    assert calls == []


def test_the_push_checkout_is_prepared_once_it_is_on_the_pushed_commit(tmp_path, calls):
    # Its pre-push hook runs the commit's suites; before this the checkout had
    # neither node_modules nor a .venv, and the hook refused good commits.
    repo = make_repo(tmp_path)
    head = commit_on(repo, "main", "a.txt", "one\n")

    with push_checkout(repo, head) as checkout:
        assert git(checkout, "rev-parse", "HEAD").stdout.strip() == head
        assert [(step, tree) for step, tree, _ in calls] == [
            ("link", checkout),
            ("provision", checkout),
        ]


def test_an_environment_the_record_vouches_for_but_is_gone_is_installed_again(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    # The push checkout's `git clean -x` deletes every `.venv` and leaves the
    # record (it lives in the git directory). Trusting the record alone, the
    # next push's hook ran with no environment at all.
    repo = make_repo(tmp_path)
    commit_on(repo, "main", "py/pyproject.toml", "[project]\nname='p'\n")
    (repo / "py" / ".venv").mkdir()  # the parent installed it, so the tree is installed too
    tree = tmp_path / "tree"
    git(repo, "worktree", "add", "-q", "--detach", str(tree))
    runs: list[tuple[str, ...]] = []

    def install(step: WorktreeSetupStep, where: Path) -> StepOutcome:
        # Stands in for `uv venv` / `uv pip install`: what they leave is the .venv.
        runs.append(step.command)
        (where / step.dir / ".venv").mkdir(parents=True, exist_ok=True)
        (where / step.dir / ".venv" / "pyvenv.cfg").write_text("home = /usr\n")
        return StepOutcome(dir=step.dir, command=step.command, returncode=0, seconds=0.0)

    monkeypatch.setattr(worktree_environment, "_run_step", install)

    first = provision_worktree(None, repo, tree)
    again = provision_worktree(None, repo, tree)
    shutil.rmtree(tree / "py" / ".venv")
    after_clean = provision_worktree(None, repo, tree)

    assert first.ok and not first.reused
    assert again.reused, "an unchanged tree whose environment is there costs a hash"
    assert not after_clean.reused, "a record whose .venv is gone must not be trusted"
    assert (tree / "py" / ".venv").is_dir()
    assert len(runs) == 4  # the two detected steps, run twice
