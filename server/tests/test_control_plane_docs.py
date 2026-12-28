"""A run's tree gets this control plane's agent docs, and its role prompt points at them.

The role prompts name `agent_context/...` paths that resolve in the workspace's
repository; blobert's held a July fork of the MCP module that sent its ac_gate
agent to a CLI that cannot write from Codex's sandbox (2026-12-08, 12-09).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents.control_plane_docs import (
    STAGED_ROOT,
    StagedDocs,
    point_at_staged_docs,
    stage_control_plane_docs,
)
from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.config import settings
from loregarden.models.domain import AgentRun, MemoryBriefingAssembly, Ticket, Workspace
from loregarden.services.seed import seed_database
from sqlmodel import Session, select

MCP = "agents/common_assets/loregarden_mcp_v1.md"
ROLE = (
    f"Read `agent_context/{MCP}` first. Your own rules are in "
    "`agent_context/agents/common_assets/a_workspace_own_rules_v1.md`; the "
    "profiles are under `agent_context/orchestration/`."
)


def _status(repo: Path) -> str:
    return subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all", "--ignored=no"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


@pytest.fixture(name="workspace_tree")
def workspace_tree_fixture(git_repo: Path) -> Path:
    """A workspace repository holding its own stale fork of the MCP module."""
    fork = git_repo / "agent_context" / MCP
    fork.parent.mkdir(parents=True)
    fork.write_text("stale fork from July\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=git_repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-q", "-m", "fork"], cwd=git_repo, check=True, capture_output=True
    )
    return git_repo


def test_a_workspace_tree_gets_loregardens_docs_and_the_prompt_points_at_them(
    workspace_tree: Path,
):
    staged = stage_control_plane_docs(workspace_tree)

    assert staged.root == workspace_tree / STAGED_ROOT
    copy = workspace_tree / STAGED_ROOT / MCP
    assert copy.read_bytes() == (settings.agent_context_dir / MCP).read_bytes()
    skill = Path("skills/human-verification-brief/SKILL.md")
    assert (workspace_tree / STAGED_ROOT / skill).is_file()
    assert (workspace_tree / "agent_context" / MCP).read_text() == "stale fork from July\n"
    assert _status(workspace_tree) == "", "the copy must never read as the ticket's work"

    rewritten = point_at_staged_docs(ROLE, staged)

    assert f"`.loregarden/agent_context/{MCP}`" in rewritten
    assert "`agent_context/agents/common_assets/a_workspace_own_rules_v1.md`" in rewritten
    assert "`agent_context/orchestration/`" in rewritten
    assert point_at_staged_docs(rewritten, staged) == rewritten, "never prefixed twice"


def test_restaging_follows_loregardens_copy(workspace_tree: Path, tmp_path: Path):
    source = tmp_path / "agent_context"
    for part in ("agents/common_assets", "skills"):
        (source / part).mkdir(parents=True)
    (source / MCP).write_text("v1\n", encoding="utf-8")
    gone = source / "agents/common_assets/retired_v1.md"
    gone.write_text("old\n", encoding="utf-8")
    with mock.patch.object(settings, "agent_context_dir", source):
        stage_control_plane_docs(workspace_tree)
        (source / MCP).write_text("v2\n", encoding="utf-8")
        gone.unlink()
        stage_control_plane_docs(workspace_tree)

    root = workspace_tree / STAGED_ROOT
    assert (root / MCP).read_text() == "v2\n"
    assert not (root / "agents/common_assets/retired_v1.md").exists()


def test_loregardens_own_repository_is_left_alone(workspace_tree: Path):
    with mock.patch.object(settings, "repo_root", workspace_tree):
        staged = stage_control_plane_docs(workspace_tree)

    assert staged.root is None and "own repository" in staged.skipped
    assert not (workspace_tree / STAGED_ROOT).exists()
    assert point_at_staged_docs(ROLE, staged) == ROLE


def test_a_staging_failure_keeps_the_original_paths_and_says_why(
    workspace_tree: Path, tmp_path: Path
):
    with mock.patch.object(settings, "agent_context_dir", tmp_path / "missing"):
        staged = stage_control_plane_docs(workspace_tree)

    assert staged == StagedDocs(None, staged.skipped) and "FileNotFoundError" in staged.skipped
    assert point_at_staged_docs(ROLE, staged) == ROLE


def test_a_stage_prompt_names_the_copy_in_the_runs_tree(db_session: Session, workspace_tree: Path):
    seed_database(db_session)
    ticket = db_session.exec(
        select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
    ).first()
    assert ticket is not None
    workspace = db_session.get(Workspace, ticket.workspace_id)
    assert workspace is not None
    workspace.repo_path = str(workspace_tree)
    db_session.add(workspace)
    db_session.commit()
    run = AgentRun(
        run_code="run_docs",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="static_qa",
        stage_key="testing",
    )
    executor = CliAgentExecutor(db_session)
    agent = {"role_body": ROLE, "adapter": "claude"}
    with mock.patch.dict(os.environ, {"LOREGARDEN_CLI_ADAPTER": "claude"}):
        prompt = executor._build_prompt(
            ticket,
            run,
            agent,
            workspace_tree / "agent_context",
            workspace,
            executor._resolve_stage_def(ticket, run),
            assembly_source=MemoryBriefingAssembly.DISPATCH,
        )

    assert f"`.loregarden/agent_context/{MCP}`" in prompt
    assert f"Read `agent_context/{MCP}`" not in prompt
    assert (workspace_tree / STAGED_ROOT / MCP).is_file()
