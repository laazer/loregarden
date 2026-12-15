"""A blocking gate records the tree it ran against (lg-carry-product-3344).

`lg-carry-product-831`'s implement stage blocked twice with the identical gate
output, and both times the tree was the difference — once mid-merge, once missing
a workflow step the test reads — while the block held the pytest output and
nothing about the tree. These pin the fields that make the tree answerable
without re-running the gate.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from loregarden.config import settings
from loregarden.models.domain import GateOutcome, Ticket, TicketState, Workspace
from loregarden.services.gates.gate_observability import record_gate_evaluation, tree_rows
from loregarden.services.gates.gate_producer import (
    operation_in_progress_at,
    snapshot_worktree,
)
from loregarden.services.gates.gate_runner import GateRunResult, run_transition_gates
from loregarden.services.orchestration_profile import GatesConfig, OrchestrationProfile
from sqlmodel import Session
from tests.factories import make_ticket, make_workspace


@pytest.fixture(autouse=True)
def _no_gate_lease(monkeypatch):
    """The capacity ledger names workspace and ticket by foreign key; the
    `run_transition_gates` test here uses in-memory ones, as test_gate_runner does."""
    monkeypatch.setattr(settings, "docker_capacity_enabled", False)


@pytest.fixture(name="session_with_repo")
def session_with_repo_fixture(isolated_db):
    """`run_transition_gates` exports the ticket's handoff; these tickets have
    none, which is the normal no-handoff-yet path (test_gate_runner says the same)."""
    with Session(isolated_db) as db:
        yield db


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def _git_allowing_failure(root: Path, *args: str) -> int:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True).returncode


def _conflicting_branches(root: Path) -> None:
    """Two branches that edit `seed.txt` differently, `main` checked out."""
    _git(root, "checkout", "-q", "-b", "main")
    (root / "seed.txt").write_text("ours\n")
    _git(root, "commit", "-qam", "ours")
    _git(root, "checkout", "-q", "-b", "theirs", "HEAD~1")
    (root / "seed.txt").write_text("theirs\n")
    _git(root, "commit", "-qam", "theirs")
    _git(root, "checkout", "-q", "main")


def test_a_clean_worktree_is_recorded_clean_and_a_dirty_one_dirty(git_repo):
    assert snapshot_worktree(git_repo).dirty is False

    (git_repo / "seed.txt").write_text("edited\n")

    snapshot = snapshot_worktree(git_repo)
    assert snapshot.dirty is True
    assert snapshot.head_sha == _git(git_repo, "rev-parse", "HEAD")
    assert snapshot.operation_in_progress == ""


def test_an_untracked_file_alone_makes_the_tree_dirty(git_repo):
    (git_repo / "report.txt").write_text("gate output\n")

    assert snapshot_worktree(git_repo).dirty is True


def test_a_mid_merge_worktree_names_the_merge(git_repo):
    _conflicting_branches(git_repo)
    assert _git_allowing_failure(git_repo, "merge", "theirs") != 0

    snapshot = snapshot_worktree(git_repo)
    assert snapshot.operation_in_progress == "merge"
    assert snapshot.dirty is True
    assert operation_in_progress_at(git_repo) == "merge"


def test_a_mid_rebase_worktree_names_the_rebase(git_repo):
    _conflicting_branches(git_repo)
    assert _git_allowing_failure(git_repo, "rebase", "theirs") != 0

    # A conflicted rebase writes MERGE_HEAD too; "rebase" is what a reader has to
    # finish or abort, so it is what the snapshot says.
    assert snapshot_worktree(git_repo).operation_in_progress == "rebase"


def test_outside_a_repository_the_tree_is_unknown_rather_than_clean(tmp_path):
    snapshot = snapshot_worktree(tmp_path)

    assert snapshot.dirty is None
    assert snapshot.error
    assert operation_in_progress_at(tmp_path) == ""


def test_a_gate_failing_mid_merge_says_so_before_its_output(session_with_repo, git_repo):
    _conflicting_branches(git_repo)
    assert _git_allowing_failure(git_repo, "merge", "theirs") != 0
    gate = git_repo / "gate.sh"
    gate.write_text("#!/bin/sh\necho 'registry-checks: server half FAILED' >&2\nexit 1\n")
    gate.chmod(0o755)
    ws = Workspace(slug="demo", name="Demo", repo_path=str(git_repo))
    ticket = Ticket(id="tid", external_id="M57-07", workspace_id="ws", title="Test")
    profile = OrchestrationProfile(
        slug="demo", gates=GatesConfig(enabled=True, commands=[str(gate)])
    )

    result = run_transition_gates(
        session_with_repo,
        profile,
        ws,
        ticket,
        from_stage="implement",
        to_stage="static_qa",
    )

    assert not result.ok
    assert result.outcome is GateOutcome.FAILED
    assert result.message.startswith("the worktree was mid-merge")
    # The gate's own words survive the note; the note explains them, not replaces them.
    assert "registry-checks: server half FAILED" in result.message


def test_a_gate_failing_on_a_settled_tree_adds_no_note(session_with_repo, git_repo):
    gate = git_repo / "gate.sh"
    gate.write_text("#!/bin/sh\necho 'lint FAILED' >&2\nexit 1\n")
    gate.chmod(0o755)
    ws = Workspace(slug="demo", name="Demo", repo_path=str(git_repo))
    ticket = Ticket(id="tid", external_id="M57-08", workspace_id="ws", title="Test")
    profile = OrchestrationProfile(
        slug="demo", gates=GatesConfig(enabled=True, commands=[str(gate)])
    )

    result = run_transition_gates(
        session_with_repo,
        profile,
        ws,
        ticket,
        from_stage="implement",
        to_stage="static_qa",
    )

    assert not result.ok
    assert "mid-" not in result.message
    assert "lint FAILED" in result.message


def _rows(callbacks: MagicMock) -> dict[str, str]:
    content = callbacks.attach_artifact.call_args.kwargs["content"]
    return {row["k"]: row["v"] for row in content["rows"]}


def _block_rows(db_session: Session, git_repo: Path, slug: str) -> dict[str, str]:
    ws = make_workspace(db_session, slug=slug, repo_path=str(git_repo))
    ticket = make_ticket(
        db_session, workspace_id=ws.id, external_id=f"{slug}-1", state=TicketState.IN_PROGRESS
    )
    callbacks = MagicMock()
    record_gate_evaluation(
        db_session,
        callbacks,
        ticket,
        None,
        GateRunResult(
            ok=False, outcome=GateOutcome.FAILED, message="registry-checks: server half FAILED"
        ),
        from_stage="implement",
        to_stage="static_qa",
    )
    return _rows(callbacks)


def test_a_block_from_a_dirty_worktree_records_head_and_dirty(db_session: Session, git_repo):
    (git_repo / "seed.txt").write_text("the stage's uncommitted work\n")

    rows = _block_rows(db_session, git_repo, "dirty-ws")

    assert rows["HEAD"] == _git(git_repo, "rev-parse", "HEAD")
    assert rows["Tree"]
    assert rows["Working tree"] == "dirty"
    assert rows["In progress"] == "none"


def test_a_block_from_a_mid_merge_worktree_records_the_merge(db_session: Session, git_repo):
    _conflicting_branches(git_repo)
    assert _git_allowing_failure(git_repo, "merge", "theirs") != 0

    rows = _block_rows(db_session, git_repo, "merging-ws")

    assert rows["In progress"] == "merge"
    assert rows["Working tree"] == "dirty"
    assert rows["HEAD"] == _git(git_repo, "rev-parse", "HEAD")


def test_a_tree_nothing_could_read_says_unrecorded_rather_than_clean():
    rows = {
        row["k"]: row["v"]
        for row in tree_rows(
            {
                "head_sha": None,
                "tree_sha": None,
                "tree_dirty": None,
                "operation_in_progress": None,
                "snapshot_error": "rev-parse HEAD: not a git repository",
            }
        )
    }

    assert rows["HEAD"] == "unrecorded"
    assert rows["Working tree"] == "unrecorded"
    assert rows["In progress"] == "unrecorded"
    assert rows["Tree unreadable"] == "rev-parse HEAD: not a git repository"
