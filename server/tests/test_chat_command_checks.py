"""A chat turn is launched with the agent's command checks, whichever path runs it."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from loregarden.agents.cli_invocation import CliInvocation
from loregarden.agents.executors.bridge_state import BridgeResult
from loregarden.agents.rule_command_guard import RULE_CHECKS_ENV
from loregarden.models.domain import CliAdapter, RunStatus, Workspace
from loregarden.models.domain.agent_rules_tables import RuleBreakAction, RuleCheckKind
from loregarden.services import agent_turn_runner, baxter_chat_service, cli_agent_runner
from loregarden.services.branch_triage_chat_service import BRANCH_TRIAGE_CLI_PROFILE
from sqlmodel import Session
from tests.test_run_rule_check_settlement import turn_on


@pytest.fixture(name="checked")
def checked_fixture(db_session: Session) -> None:
    turn_on(
        db_session,
        "git push",
        kind=RuleCheckKind.COMMANDS,
        on_break=RuleBreakAction.REFUSE,
        every_agent=True,
        slug="triage",
    )


def _patterns(configured: str) -> list[list[str]]:
    return [check["patterns"] for check in json.loads(configured)["checks"]]


def test_a_one_shot_turn(checked, monkeypatch, tmp_path: Path):
    seen = tmp_path / "seen.json"
    turn = CliInvocation(argv=["sh", "-c", f'printf %s "${RULE_CHECKS_ENV}" > {seen}; echo hi'])
    monkeypatch.setattr(cli_agent_runner, "build_triage_invocation", lambda **_: turn)
    monkeypatch.setattr(cli_agent_runner, "extract_triage_reply", lambda stdout: stdout)
    cli_agent_runner.run_cli_agent_turn(
        BRANCH_TRIAGE_CLI_PROFILE,
        workspace=Workspace(slug="w", name="w", repo_path=str(tmp_path)),
        prompt="p",
        workspace_root=tmp_path,
        adapter=CliAdapter.CLAUDE,
    )
    assert _patterns(seen.read_text()) == [["git push"]]


def test_a_turn_on_the_permission_bridge(checked, client: TestClient, monkeypatch):
    launched: list[CliInvocation] = []

    def bridge(_self, **kwargs):
        launched.append(kwargs["invocation"])
        return BridgeResult(status=RunStatus.SUCCEEDED, stdout="done", stderr="")

    monkeypatch.delenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", raising=False)
    monkeypatch.setattr(baxter_chat_service, "resolve_chat_adapter", lambda **_: "claude")
    monkeypatch.setattr(agent_turn_runner, "resolve_effective_adapter", lambda **_: "claude")
    monkeypatch.setattr(
        agent_turn_runner,
        "build_interactive_invocation",
        lambda **_: CliInvocation(argv=["claude"], adapter="claude", cwd="/tmp"),
    )
    monkeypatch.setattr(
        agent_turn_runner, "resolve_workspace_root", lambda _ws: MagicMock(is_dir=lambda: True)
    )
    monkeypatch.setattr(agent_turn_runner.PermissionBridgeRunner, "run", bridge)
    monkeypatch.setattr(agent_turn_runner, "extract_triage_reply", lambda stdout: stdout)
    chats = "/api/workspaces/loregarden/baxter-chat/sessions"
    session_id = client.post(chats, json={}).json()["id"]
    sent = client.post(f"{chats}/{session_id}/messages", json={"content": "Look at the inbox"})
    assert sent.status_code == 202
    (invocation,) = launched
    assert _patterns(invocation.env[RULE_CHECKS_ENV]) == [["git push"]]
