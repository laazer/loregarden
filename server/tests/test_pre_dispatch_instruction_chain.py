"""Behavioral tests for pre-dispatch instruction-chain gating and disclosure (R7-R8).

Spec: artifact 79d992b3 (lg-carry-product-3423).
"""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents.cli_invocation import CliInvocation
from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.agents.executors.dispatch_warnings import maybe_warn_instruction_chain
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    RunStatus,
    Ticket,
    Workspace,
)
from loregarden.services.instruction_chain.record import recorded_instruction_chain
from loregarden.services.worktree_snapshot import read_tree
from sqlmodel import Session, select
from tests.worktree_helpers import git, make_repo

EXPECTED_PREFIX = "Instruction-file resolution (a correctness check, not a smoke test)"


@pytest.fixture(name="clean_repo")
def clean_repo_fixture(tmp_path: Path) -> Path:
    repo = make_repo(tmp_path / "repo")
    (repo / "CLAUDE.md").write_text("# clean\n", encoding="utf-8")
    git(repo, "add", "CLAUDE.md")
    git(repo, "commit", "-m", "add CLAUDE.md")
    return repo


@pytest.fixture(name="dispatch_ctx")
def dispatch_ctx_fixture(db_session: Session, clean_repo: Path):
    ticket = db_session.exec(select(Ticket)).first()
    workspace = db_session.get(Workspace, ticket.workspace_id)
    workspace.repo_path = str(clean_repo)
    db_session.add(workspace)
    db_session.commit()

    def make_run(*, waiver: str = "", code: str = "r-ic") -> AgentRun:
        run = AgentRun(
            run_code=code,
            ticket_id=ticket.id,
            workspace_id=workspace.id,
            agent_id="backend_implementer",
            stage_key=ticket.workflow_stage_key or "plan",
            status=RunStatus.RUNNING,
            dispatch_waiver_approval_id=waiver,
        )
        db_session.add(run)
        db_session.commit()
        db_session.refresh(run)
        return run

    return CliAgentExecutor(db_session), ticket, workspace, clean_repo, make_run


def test_clean_checkout_proceeds_and_commits_record(db_session: Session, dispatch_ctx):
    """R7: Clean checkout passes pre-dispatch and commits PASS record on AgentRun."""
    executor, ticket, workspace, repo, make_run = dispatch_ctx
    run = make_run(code="r-ic-clean")

    parked = executor._record_and_check_boundary(
        run, ticket, workspace, repo_root=repo, before=read_tree(repo)
    )

    assert parked is None
    db_session.refresh(run)
    chain = recorded_instruction_chain(run)
    assert chain is not None
    assert chain.verdict == "PASS"


def test_stray_instruction_file_parks_stage_and_commits_record(db_session: Session, dispatch_ctx):
    """R7/R8: A modified tracked CLAUDE.md parks the stage, cancels the run, and commits FAIL record."""
    executor, ticket, workspace, repo, make_run = dispatch_ctx
    (repo / "CLAUDE.md").write_text("# clean\n# uncommitted edit\n", encoding="utf-8")
    run = make_run(code="r-ic-stray")

    parked = executor._record_and_check_boundary(
        run, ticket, workspace, repo_root=repo, before=read_tree(repo)
    )

    assert parked is not None
    assert parked.status is RunStatus.CANCELLED
    db_session.refresh(run)
    chain = recorded_instruction_chain(run)
    assert chain is not None
    assert chain.verdict == "FAIL"

    approval = db_session.exec(
        select(Approval).where(
            Approval.ticket_id == ticket.id,
            Approval.stage_key == run.stage_key,
            Approval.kind == ApprovalKind.STAGE_PARK,
        )
    ).first()
    assert approval is not None
    assert approval.status is ApprovalStatus.PENDING
    assert EXPECTED_PREFIX in (approval.impact or "")
    assert "FAIL" in (approval.impact or "")
    assert "examined " in (approval.impact or "")


def test_untracked_harness_local_file_does_not_park_through_the_real_tracker(
    db_session: Session, dispatch_ctx
):
    """Local-row criterion: an untracked harness-local file is uncontrolled and does not park."""
    executor, ticket, workspace, repo, make_run = dispatch_ctx
    local = repo / "CLAUDE.local.md"
    local.write_text("# local\n", encoding="utf-8")
    run = make_run(code="r-ic-local")

    parked = executor._record_and_check_boundary(
        run, ticket, workspace, repo_root=repo, before=read_tree(repo)
    )

    db_session.refresh(run)
    chain = recorded_instruction_chain(run)
    assert chain is not None
    entry = next(f for f in chain.files if Path(f.path).resolve() == local.resolve())
    assert entry.classification == "uncontrolled", entry.reason
    assert "harness-local" in entry.reason
    assert chain.verdict == "PASS"
    assert parked is None


def test_waived_run_proceeds_past_stray_but_still_records_fail(db_session: Session, dispatch_ctx):
    """R7: A run with dispatch_waiver_approval_id proceeds past a stray, still recording FAIL."""
    executor, ticket, workspace, repo, make_run = dispatch_ctx
    (repo / "CLAUDE.md").write_text("# clean\n# uncommitted edit\n", encoding="utf-8")
    run = make_run(waiver="appr-waive-ic", code="r-ic-waived")

    parked = executor._record_and_check_boundary(
        run, ticket, workspace, repo_root=repo, before=read_tree(repo)
    )

    assert parked is None
    db_session.refresh(run)
    chain = recorded_instruction_chain(run)
    assert chain is not None
    assert chain.verdict == "FAIL"


def test_uncontrolled_ancestor_does_not_park_and_is_recorded(db_session: Session, dispatch_ctx):
    """R3/R7: Uncontrolled file above checkout does not park and is recorded with PASS."""
    executor, ticket, workspace, repo, make_run = dispatch_ctx
    ancestor = repo.parent / "CLAUDE.md"
    ancestor.write_text("# ancestor\n", encoding="utf-8")
    run = make_run(code="r-ic-uncontrolled")

    parked = executor._record_and_check_boundary(
        run, ticket, workspace, repo_root=repo, before=read_tree(repo)
    )

    assert parked is None
    db_session.refresh(run)
    chain = recorded_instruction_chain(run)
    assert chain is not None
    assert chain.verdict == "PASS"
    assert any(Path(f.path).resolve() == ancestor.resolve() for f in chain.files)


def test_missing_repo_root_parks_with_zero_examined_dirs(db_session: Session, dispatch_ctx):
    """R5/R7/R8: Unreadable/missing cwd parks with FAIL and examined 0 directories."""
    executor, ticket, workspace, repo, make_run = dispatch_ctx
    missing = repo.parent / "nonexistent-checkout"
    run = make_run(code="r-ic-missing")

    parked = executor._record_and_check_boundary(
        run, ticket, workspace, repo_root=missing, before=read_tree(repo)
    )

    assert parked is not None
    assert parked.status is RunStatus.CANCELLED
    db_session.refresh(run)
    chain = recorded_instruction_chain(run)
    assert chain is not None
    assert chain.verdict == "FAIL"
    assert chain.examined_dirs == []
    assert chain.error


def test_maybe_warn_instruction_chain_opens_with_prefix_and_filters_by_adapter(
    db_session: Session, dispatch_ctx, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """R8: Log warning opens with correctness-check prefix and filters files to invocation.adapter."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    executor, ticket, workspace, repo, make_run = dispatch_ctx
    fake_home = tmp_path / "fake_home"
    (fake_home / ".claude").mkdir(parents=True)
    (fake_home / ".cursor" / "rules").mkdir(parents=True)
    claude_file = fake_home / ".claude" / "CLAUDE.md"
    claude_file.write_text("# claude home\n", encoding="utf-8")
    cursor_file = fake_home / ".cursor" / "rules" / "only_cursor.mdc"
    cursor_file.write_text("# cursor only\n", encoding="utf-8")

    run = make_run(code="r-ic-warn")
    with mock.patch("pathlib.Path.home", return_value=fake_home):
        executor._record_and_check_boundary(
            run, ticket, workspace, repo_root=repo, before=read_tree(repo)
        )
    db_session.refresh(run)

    streamer = mock.MagicMock()
    invocation = CliInvocation(adapter="claude", argv=["claude"], env={})
    maybe_warn_instruction_chain(streamer=streamer, run=run, invocation=invocation)

    assert streamer.append.called
    level, message = streamer.append.call_args.args[:2]
    assert level == "WARN"
    assert message.startswith(EXPECTED_PREFIX)
    assert "examined " in message
    assert str(claude_file) in message
    assert str(cursor_file) not in message


def test_maybe_warn_instruction_chain_writes_nothing_when_no_record(
    db_session: Session, dispatch_ctx
):
    """R8: When recorded_instruction_chain(run) is None, maybe_warn_instruction_chain is a no-op."""
    _executor, _ticket, _workspace, _repo, make_run = dispatch_ctx
    run = make_run(code="r-ic-empty")
    streamer = mock.MagicMock()
    invocation = CliInvocation(adapter="claude", argv=["claude"], env={})

    maybe_warn_instruction_chain(streamer=streamer, run=run, invocation=invocation)

    streamer.append.assert_not_called()
