"""lg-carry-product-3294: landed work that reaches no remote ref.

Each test drives real git repositories in a tmp_path: an "origin" bare repo and
a clone, so a push, a divergence and a fetch are the real operations rather than
a mock's idea of them.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.landing_backup import (
    LANDINGS_REACH_A_REMOTE,
    diverged_remote_tip,
    integration_tips,
    push_branch,
    remote_refs_containing,
)


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _commit(repo: Path, name: str, body: str) -> str:
    (repo / name).write_text(body, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", f"add {name}")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    """A clone of a bare origin, with one commit on main on both sides."""
    origin = tmp_path / "origin.git"
    origin.mkdir()
    _git(origin, "init", "--bare", "--initial-branch=main", ".")
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "--initial-branch=main", ".")
    _git(work, "config", "user.email", "t@example.com")
    _git(work, "config", "user.name", "t")
    _git(work, "remote", "add", "origin", str(origin))
    _commit(work, "base.txt", "base")
    _git(work, "push", "-q", "origin", "main")
    _git(work, "fetch", "-q", "origin")
    return work


def test_an_integration_branch_nothing_pushed_reaches_no_remote(clone: Path) -> None:
    """The state the ticket measured: 20 of 25 branches reachable from no remote."""
    _git(clone, "checkout", "-q", "-b", "integration/lg-milestone-1")
    tip = _commit(clone, "landed.txt", "a child's landed work")

    assert integration_tips(clone) == {"integration/lg-milestone-1": tip}
    assert remote_refs_containing(clone, tip) == []


def test_the_push_is_what_makes_it_reachable(clone: Path) -> None:
    """The repair, and the same call land_ticket makes on every landing."""
    _git(clone, "checkout", "-q", "-b", "integration/lg-milestone-1")
    tip = _commit(clone, "landed.txt", "a child's landed work")

    assert push_branch(clone, "integration/lg-milestone-1") is True
    _git(clone, "fetch", "-q", "origin")

    assert "origin/integration/lg-milestone-1" in remote_refs_containing(clone, tip)


def test_a_branch_the_base_already_carries_is_not_reported(clone: Path) -> None:
    """Work merged to a pushed main is backed up, whatever its own branch does."""
    _git(clone, "checkout", "-q", "-b", "integration/lg-milestone-1")
    tip = _commit(clone, "landed.txt", "landed")
    _git(clone, "checkout", "-q", "main")
    _git(clone, "merge", "-q", "--ff-only", "integration/lg-milestone-1")
    _git(clone, "push", "-q", "origin", "main")
    _git(clone, "fetch", "-q", "origin")

    assert "origin/main" in remote_refs_containing(clone, tip)


def test_a_remote_ahead_of_the_local_tip_is_named_as_diverged(clone: Path) -> None:
    """The blobert loss: a remote carrying commits the local tip does not."""
    branch = "integration/lg-milestone-1"
    _git(clone, "checkout", "-q", "-b", branch)
    _commit(clone, "landed.txt", "landed")
    _git(clone, "push", "-q", "origin", branch)
    remote_only = _commit(clone, "fix.txt", "a fix that made the PR green")
    _git(clone, "push", "-q", "origin", branch)
    _git(clone, "reset", "-q", "--hard", "HEAD~1")
    _git(clone, "fetch", "-q", "origin")

    assert diverged_remote_tip(clone, branch) == remote_only


def test_a_remote_behind_the_local_tip_is_not_diverged(clone: Path) -> None:
    """A plain push fast-forwards it; nothing is overwritten."""
    branch = "integration/lg-milestone-1"
    _git(clone, "checkout", "-q", "-b", branch)
    _commit(clone, "landed.txt", "landed")
    _git(clone, "push", "-q", "origin", branch)
    _commit(clone, "second.txt", "a later landing")
    _git(clone, "fetch", "-q", "origin")

    assert diverged_remote_tip(clone, branch) is None
    assert push_branch(clone, branch) is True


def test_a_branch_with_no_remote_at_all_is_not_diverged(clone: Path) -> None:
    """Nothing to overwrite, so the repair pushes it."""
    _git(clone, "checkout", "-q", "-b", "integration/lg-milestone-1")
    _commit(clone, "landed.txt", "landed")

    assert diverged_remote_tip(clone, "integration/lg-milestone-1") is None


def test_a_push_that_fails_says_so_rather_than_returning_quietly(tmp_path: Path) -> None:
    """A landing is not refused for a failed backup, so the failure must be loud."""
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "--initial-branch=main", ".")
    _git(work, "config", "user.email", "t@example.com")
    _git(work, "config", "user.name", "t")
    _git(work, "remote", "add", "origin", str(tmp_path / "nowhere.git"))
    _commit(work, "base.txt", "base")

    assert push_branch(work, "main") is False


def test_only_integration_branches_are_read(clone: Path) -> None:
    """A ticket branch is not landed work; the tree publish owns the rest."""
    _git(clone, "checkout", "-q", "-b", "loregarden/lg-milestone-1")
    _commit(clone, "wip.txt", "a ticket's own branch")

    assert integration_tips(clone) == {}


def test_the_invariant_is_registered_and_names_its_ticket() -> None:
    assert LANDINGS_REACH_A_REMOTE in INVARIANTS
    assert LANDINGS_REACH_A_REMOTE.ticket == "lg-carry-product-3294"


def test_the_invariant_is_scheduled_so_a_missed_push_is_carried_later() -> None:
    """Registered but unscheduled would mean nothing ever runs the repair."""
    from loregarden.services.reconciliation import PERIODIC_STEPS

    named = [getattr(step, "name", "") for step in PERIODIC_STEPS]
    assert any("landings_reach_a_remote" in name for name in named)


def test_the_landing_pushes_its_target_only_where_the_chain_pushes() -> None:
    """Prevention: `_back_up_target` is the landing's own backup, and a workspace
    whose chain stops before the push publishes nothing by design."""
    source = Path(__file__).resolve().parents[1] / "loregarden/services/land_ticket.py"
    text = source.read_text(encoding="utf-8")

    assert "_back_up_target" in text
    assert 'if "push" not in enabled_steps(resolve_git_automation(workspace, ticket)):' in text
    assert text.count("_back_up_target(repo_root, ticket, workspace, target)") == 2
