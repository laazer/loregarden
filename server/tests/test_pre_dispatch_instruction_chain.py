"""Behavioral tests for pre-dispatch instruction-chain gating and disclosure (R7-R8).

Spec: artifact 79d992b3 (lg-carry-product-3423); census a752ae70 (lg-carry-product-3503).
"""

from __future__ import annotations

import os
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
    BoundaryVerdict,
    DoctorCheck,
    DoctorFinding,
    DoctorStatus,
    RunStatus,
    Ticket,
    Workspace,
)
from loregarden.services.instruction_chain.record import recorded_instruction_chain
from loregarden.services.instruction_chain.resolve import InstructionChain
from loregarden.services.worktree_snapshot import TreeSnapshot, read_tree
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


def test_clean_chain_is_visible_to_boundary_from_a_separate_session(
    db_session: Session, dispatch_ctx
):
    """AC1: Boundary verification must observe committed chain provenance, not memory state."""
    executor, ticket, workspace, repo, make_run = dispatch_ctx
    run = make_run(code="r-ic-commit-before-boundary")
    run_id = run.id
    observed: dict[str, InstructionChain | None] = {}

    def verify_after_commit(_session, _run, _ticket):
        with Session(db_session.get_bind()) as observer:
            persisted = observer.get(AgentRun, run_id)
            assert persisted is not None
            observed["chain"] = recorded_instruction_chain(persisted)
        return BoundaryVerdict.MATCH

    with mock.patch(
        "loregarden.agents.executors.pre_dispatch_checks.verify_run_boundary",
        side_effect=verify_after_commit,
    ):
        parked = executor._record_and_check_boundary(
            run, ticket, workspace, repo_root=repo, before=read_tree(repo)
        )

    assert parked is None
    assert observed["chain"] is not None
    assert observed["chain"].verdict == "PASS"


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
    entry = next(f for f in chain.files if Path(f.path).resolve() == ancestor.resolve())
    assert entry.classification == "uncontrolled"
    assert entry.scope == "above_checkout"
    assert entry.reason.strip()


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
    assert "does not exist" in chain.error


def _recorded_chain(db_session: Session, run: AgentRun) -> InstructionChain:
    # Expunge first so this is a database read, not an assertion on the object
    # that record_instruction_chain mutated before its commit.
    run_id = run.id
    db_session.expunge_all()
    refreshed = db_session.get(AgentRun, run_id)
    assert refreshed is not None
    chain = recorded_instruction_chain(refreshed)
    assert chain is not None
    return chain


def _assert_cannot_run_park(db_session: Session, run: AgentRun, parked) -> InstructionChain:
    assert parked is not None
    assert parked.status is RunStatus.CANCELLED
    chain = _recorded_chain(db_session, run)
    assert chain.verdict == "FAIL"
    assert chain.error
    assert chain.examined_dirs == []
    return chain


def test_home_settings_are_recorded_uncontrolled_and_do_not_park(
    db_session: Session, dispatch_ctx, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """R3/R7 C5/C14: Dispatch records home settings and MCP as uncontrolled and does not park.

    park_unless_fit_to_run injects neither home nor env, so Path.home is patched
    and CLAUDE_CONFIG_DIR / CODEX_HOME are cleared.
    """
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    executor, ticket, workspace, repo, make_run = dispatch_ctx
    fake_home = tmp_path / "fake_home"
    (fake_home / ".claude").mkdir(parents=True)
    settings = fake_home / ".claude" / "settings.json"
    settings.write_text("{}\n", encoding="utf-8")
    claude_mcp = fake_home / ".claude.json"
    claude_mcp.write_text("{}\n", encoding="utf-8")
    run = make_run(code="r-ic-home")

    with mock.patch("pathlib.Path.home", return_value=fake_home):
        parked = executor._record_and_check_boundary(
            run, ticket, workspace, repo_root=repo, before=read_tree(repo)
        )

    assert parked is None
    chain = _recorded_chain(db_session, run)
    assert chain.verdict == "PASS"
    by_path = {Path(f.path).resolve(): f for f in chain.files}
    settings_entry = by_path[settings.resolve()]
    assert settings_entry.classification == "uncontrolled"
    assert settings_entry.scope == "home"
    # Live PASS records store this exact reason for ~/.claude/settings.json.
    assert settings_entry.reason == "home file outside checkout"
    mcp_entry = by_path[claude_mcp.resolve()]
    assert mcp_entry.classification == "uncontrolled"
    assert mcp_entry.harnesses == []
    assert mcp_entry.reason == "present, not read by claude (--strict-mcp-config)"


def test_file_as_repo_root_parks_with_fail_record(db_session: Session, dispatch_ctx):
    """R5 A2: A regular file as repo_root records FAIL and parks. Doctor may also fail."""
    executor, ticket, workspace, repo, make_run = dispatch_ctx
    not_a_dir = repo.parent / "not-a-checkout"
    not_a_dir.write_text("file\n", encoding="utf-8")
    run = make_run(code="r-ic-filecwd")

    parked = executor._record_and_check_boundary(
        run, ticket, workspace, repo_root=not_a_dir, before=read_tree(repo)
    )

    chain = _assert_cannot_run_park(db_session, run, parked)
    assert "not a directory" in chain.error


def test_preflight_failure_is_parked_only_after_chain_is_committed(
    db_session: Session, dispatch_ctx
):
    """AC2: A failed environment check must not discard its chain provenance."""
    executor, ticket, workspace, repo, make_run = dispatch_ctx
    run = make_run(code="r-ic-preflight-fail-persisted")
    forced_failure = DoctorFinding(
        check=DoctorCheck.GIT_CORE_BARE,
        status=DoctorStatus.FAIL,
        finding="forced preflight failure for persistence coverage",
    )

    with mock.patch(
        "loregarden.agents.executors.pre_dispatch_checks.preflight_run",
        return_value=[forced_failure],
    ):
        parked = executor._record_and_check_boundary(
            run, ticket, workspace, repo_root=repo, before=read_tree(repo)
        )

    assert parked is not None
    assert parked.status is RunStatus.CANCELLED
    chain = _recorded_chain(db_session, run)
    assert chain.files or chain.examined_dirs


def test_waived_chain_failure_proceeds_with_committed_fail_record(
    db_session: Session, dispatch_ctx
):
    """AC3: A waiver suppresses parking, never recording of a failing chain."""
    executor, ticket, workspace, repo, make_run = dispatch_ctx
    not_a_dir = repo.parent / "r-ic-chain-failure-not-a-directory"
    not_a_dir.write_text("file\n", encoding="utf-8")
    run = make_run(waiver="appr-waive-chain", code="r-ic-waived-chain-fail")

    parked = executor._record_and_check_boundary(
        run, ticket, workspace, repo_root=not_a_dir, before=read_tree(repo)
    )

    assert parked is None
    chain = _recorded_chain(db_session, run)
    assert chain.verdict == "FAIL"
    assert "not a directory" in chain.error


@pytest.mark.skipif(os.geteuid() == 0, reason="root lists a mode-000 directory regardless")
def test_unreadable_repo_root_parks_with_fail_record(db_session: Session, dispatch_ctx):
    """R5 A3: An unreadable repo_root records FAIL, examined_dirs=[], and parks."""
    executor, ticket, workspace, repo, make_run = dispatch_ctx
    unread = repo.parent / "unread-checkout"
    unread.mkdir()
    os.chmod(unread, 0o000)
    run = make_run(code="r-ic-unread")
    try:
        parked = executor._record_and_check_boundary(
            run, ticket, workspace, repo_root=unread, before=read_tree(repo)
        )
    finally:
        os.chmod(unread, 0o700)

    chain = _assert_cannot_run_park(db_session, run, parked)
    assert "unreadable" in chain.error


def test_git_cannot_answer_parks_with_instruction_chain_prefix(db_session: Session, dispatch_ctx):
    """R5 A4: dirty_paths=None on a checkout that contains CLAUDE.md records FAIL and parks.

    The live git repo is healthy, so doctor passes and the STAGE_PARK impact
    carries the instruction-chain prefix. An empty checkout would never call
    tracked() and is out of scope.
    """
    executor, ticket, workspace, repo, make_run = dispatch_ctx
    run = make_run(code="r-ic-gitfail")
    before = TreeSnapshot(
        repo_root=repo,
        head_sha="",
        branch="",
        dirty_paths=None,
        unreadable_reason="git status unreadable",
    )

    parked = executor._record_and_check_boundary(
        run, ticket, workspace, repo_root=repo, before=before
    )

    _assert_cannot_run_park(db_session, run, parked)
    approval = db_session.exec(
        select(Approval).where(
            Approval.ticket_id == ticket.id,
            Approval.stage_key == run.stage_key,
            Approval.kind == ApprovalKind.STAGE_PARK,
        )
    ).first()
    assert approval is not None
    assert EXPECTED_PREFIX in (approval.impact or "")
    assert "FAIL" in (approval.impact or "")


def test_cwd_with_no_git_does_not_park_and_records_uncontrolled(
    db_session: Session, dispatch_ctx, tmp_path: Path
):
    """R5 A6: A cwd with no .git is not an error: files uncontrolled, verdict PASS, no park."""
    executor, ticket, workspace, repo, make_run = dispatch_ctx
    plain = tmp_path / "no_git_dir"
    plain.mkdir()
    doc = plain / "CLAUDE.md"
    doc.write_text("# orphan\n", encoding="utf-8")
    run = make_run(code="r-ic-nogit")

    parked = executor._record_and_check_boundary(
        run, ticket, workspace, repo_root=plain, before=read_tree(plain)
    )

    assert parked is None
    chain = _recorded_chain(db_session, run)
    assert chain.verdict == "PASS"
    assert not chain.error
    assert chain.checkout_root is None
    entry = next(f for f in chain.files if Path(f.path).resolve() == doc.resolve())
    assert entry.classification == "uncontrolled"
    assert entry.reason == "no checkout found"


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
