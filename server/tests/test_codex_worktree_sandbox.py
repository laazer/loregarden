"""Codex's sandbox must cover a linked worktree's git dirs, or `git add` exits 128."""

import logging
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents.cli_adapters import build_triage_invocation, resolve_cli_invocation
from loregarden.models.domain import Workspace
from loregarden.services.git.git_subprocess import (
    GitDirsUnresolved,
    linked_worktree_git_dirs,
    run_git,
)

_IDENTITY = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]


def _git(args: list[str], cwd: Path) -> None:
    run_git(args, cwd=cwd, check=True, capture_output=True, text=True)


@pytest.fixture
def main_repo(tmp_path: Path) -> Path:
    repo = (tmp_path / "main").resolve()
    repo.mkdir()
    _git(["init", "-q", "-b", "main"], repo)
    _git([*_IDENTITY, "commit", "-q", "--allow-empty", "-m", "init"], repo)
    return repo


@pytest.fixture
def linked_worktree(main_repo: Path, tmp_path: Path) -> Path:
    worktree = (tmp_path / "wt").resolve()
    _git(["worktree", "add", "-q", "-b", "ticket", str(worktree)], main_repo)
    return worktree


@pytest.fixture(autouse=True)
def codex_adapter(monkeypatch):
    monkeypatch.setenv("LOREGARDEN_CLI_ADAPTER", "codex")
    monkeypatch.setenv("LOREGARDEN_CODEX_BIN", "codex")


def _added_dirs(argv: list[str]) -> list[str]:
    return [argv[i + 1] for i, arg in enumerate(argv) if arg == "--add-dir"]


def _stage_argv(workspace_root: Path, tmp_path: Path) -> list[str]:
    prompt_file = tmp_path / "prompt.md"
    prompt_file.write_text("write tests", encoding="utf-8")
    return resolve_cli_invocation(
        agent_id="test_designer",
        prompt="write tests",
        prompt_file=prompt_file,
        skill_name="test",
        workspace_root=workspace_root,
        workspace=Workspace(slug="test", name="Test"),
    ).argv


def _triage_argv(workspace_root: Path, tmp_path: Path, *, read_only: bool) -> list[str]:
    prompt_file = tmp_path / "prompt.md"
    prompt_file.write_text("triage", encoding="utf-8")
    return build_triage_invocation(
        agent_id="triage",
        adapter="codex",
        prompt="triage",
        prompt_file=prompt_file,
        skill_name="",
        workspace_root=workspace_root,
        workspace=Workspace(slug="test", name="Test"),
        read_only=read_only,
    ).argv


def test_stage_run_in_linked_worktree_grants_its_git_dir_and_common_dir(
    main_repo, linked_worktree, tmp_path
):
    argv = _stage_argv(linked_worktree, tmp_path)

    assert _added_dirs(argv) == [
        str(main_repo / ".git" / "worktrees" / "wt"),
        str(main_repo / ".git"),
    ]
    assert argv.index("--add-dir") < argv.index("-")


def test_writable_triage_in_linked_worktree_grants_git_dirs(main_repo, linked_worktree, tmp_path):
    argv = _triage_argv(linked_worktree, tmp_path, read_only=False)

    assert _added_dirs(argv) == [
        str(main_repo / ".git" / "worktrees" / "wt"),
        str(main_repo / ".git"),
    ]


def test_read_only_triage_in_linked_worktree_grants_nothing(linked_worktree, tmp_path):
    argv = _triage_argv(linked_worktree, tmp_path, read_only=True)

    assert _added_dirs(argv) == []
    assert argv[2:4] == ["--sandbox", "read-only"]


def test_main_checkout_grants_nothing(main_repo, tmp_path):
    assert _added_dirs(_stage_argv(main_repo, tmp_path)) == []


def test_directory_outside_any_repository_has_no_git_dirs(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()

    assert linked_worktree_git_dirs(plain) == ()


def test_unresolvable_git_dirs_warn_and_grant_nothing(linked_worktree, tmp_path, caplog):
    with (
        mock.patch(
            "loregarden.agents.cli_adapters.linked_worktree_git_dirs",
            side_effect=GitDirsUnresolved("boom"),
        ),
        caplog.at_level(logging.WARNING, logger="loregarden.agents.cli_adapters"),
    ):
        argv = _stage_argv(linked_worktree, tmp_path)

    assert _added_dirs(argv) == []
    assert any(record.levelno == logging.WARNING for record in caplog.records)


def test_missing_root_raises_rather_than_reporting_no_repository(tmp_path):
    with pytest.raises(GitDirsUnresolved):
        linked_worktree_git_dirs(tmp_path / "absent")
