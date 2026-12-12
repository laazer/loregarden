"""Headless claude runs get the workspace's context, not the operator's personal setup.

User-scope MCP servers and the personal auto-memory index reached every agent
run and were re-read on every turn. An isolated run keeps the workspace's own
``.mcp.json`` servers, the registry and loregarden; a human's terminal session
keeps everything.
"""

import json
import logging
import os
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents.cli_adapters import (
    resolve_cli_invocation,
    resolve_terminal_handoff_invocation,
)
from loregarden.agents.cli_invocation import ISOLATED_CLAUDE_ENV
from loregarden.agents.mcp_context import (
    MCP_SERVER_NAME,
    append_mcp_cli_args,
    loregarden_mcp_server_entry,
    project_mcp_servers,
)

STRICT = "--strict-mcp-config"
WORKSPACE_SERVER = {"command": "npx", "args": ["-y", "contextplus"]}


@pytest.fixture
def workspace_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / ".mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "contextplus": WORKSPACE_SERVER,
                    MCP_SERVER_NAME: {"type": "http", "url": "http://elsewhere/mcp"},
                }
            }
        ),
        encoding="utf-8",
    )
    return root


@pytest.fixture
def prompt_file(tmp_path: Path) -> Path:
    path = tmp_path / "prompt.md"
    path.write_text("stage prompt", encoding="utf-8")
    return path


@pytest.fixture
def claude_adapter():
    with mock.patch.dict(
        os.environ,
        {"LOREGARDEN_CLI_ADAPTER": "claude", "LOREGARDEN_CLAUDE_BIN": "claude"},
    ):
        os.environ.pop("LOREGARDEN_DISABLE_MCP_CLI", None)
        yield


def _mcp_servers(argv: list[str]) -> dict:
    return json.loads(argv[argv.index("--mcp-config") + 1])["mcpServers"]


def test_project_servers_are_read_from_the_workspace(workspace_root):
    servers = project_mcp_servers(workspace_root)

    assert servers is not None
    assert servers["contextplus"] == WORKSPACE_SERVER


def test_a_workspace_without_mcp_json_declares_nothing(tmp_path):
    assert project_mcp_servers(tmp_path) == {}


def test_an_unreadable_mcp_json_is_reported_not_treated_as_empty(tmp_path, caplog):
    (tmp_path / ".mcp.json").write_text("{not json", encoding="utf-8")

    with caplog.at_level(logging.WARNING):
        assert project_mcp_servers(tmp_path) is None

    assert any(".mcp.json" in r.getMessage() for r in caplog.records)


def test_an_isolated_run_is_strict_and_keeps_workspace_servers(workspace_root, claude_adapter):
    argv: list[str] = []

    append_mcp_cli_args(argv, adapter="claude", isolate_in=workspace_root)

    assert STRICT in argv
    servers = _mcp_servers(argv)
    assert servers["contextplus"] == WORKSPACE_SERVER
    # The workspace may not take the control plane's own name.
    assert servers[MCP_SERVER_NAME] == loregarden_mcp_server_entry()


def test_an_unparseable_mcp_json_keeps_the_run_unstrict(tmp_path, claude_adapter):
    (tmp_path / ".mcp.json").write_text("[]", encoding="utf-8")
    argv: list[str] = []

    append_mcp_cli_args(argv, adapter="claude", isolate_in=tmp_path)

    assert STRICT not in argv
    assert "--mcp-config" in argv


def test_a_stage_run_is_isolated(workspace_root, prompt_file, claude_adapter):
    inv = resolve_cli_invocation(
        agent_id="backend_implementer",
        prompt="stage prompt",
        prompt_file=prompt_file,
        skill_name="",
        workspace_root=workspace_root,
    )

    assert inv.adapter == "claude"
    assert STRICT in inv.argv
    assert "contextplus" in _mcp_servers(inv.argv)
    assert inv.env.items() >= ISOLATED_CLAUDE_ENV.items()


def test_a_human_terminal_handoff_keeps_the_operators_setup(
    workspace_root, prompt_file, claude_adapter
):
    inv = resolve_terminal_handoff_invocation(
        agent_id="backend_implementer",
        prompt="stage prompt",
        prompt_file=prompt_file,
        skill_name="",
        workspace_root=workspace_root,
    )

    assert inv.adapter == "claude"
    assert STRICT not in inv.argv
    assert not inv.env.keys() & ISOLATED_CLAUDE_ENV.keys()
