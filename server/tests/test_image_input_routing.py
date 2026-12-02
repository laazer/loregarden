"""An agent that judges images runs on a harness that shows it the pixels.

blob-sprite-studio-189's visual review ran on cursor "Auto", whose read tool
gave the model text descriptions of the PNGs; it passed criteria it never saw.
"""

import pytest
from loregarden.agents.cli_adapters import resolve_cli_invocation
from loregarden.models.domain import Workspace
from loregarden.services.cli_settings import (
    image_reroute_note_for_run,
    resolve_effective_adapter,
)
from loregarden.services.image_input import needs_image_reroute


@pytest.fixture(autouse=True)
def _workspace_picks_the_adapter(monkeypatch):
    """conftest pins LOREGARDEN_CLI_ADAPTER=local session-wide; the env tier outranks
    every other, so clear it to exercise the ticket and workspace tiers."""
    monkeypatch.delenv("LOREGARDEN_CLI_ADAPTER", raising=False)


def _cursor_workspace() -> Workspace:
    return Workspace(slug="blobert", name="blobert", cli_adapter="cursor", claude_model="")


@pytest.mark.parametrize(
    ("agent_id", "adapter", "rerouted"),
    [
        ("visual_qa", "cursor", True),
        ("visual_qa", "codex", True),
        ("visual_qa", "opencode", True),
        ("visual_qa", "lmstudio", True),
        ("visual_qa", "claude", False),
        ("visual_qa", "local", False),
        ("sprite-artist", "cursor", False),
        ("planner", "cursor", False),
    ],
)
def test_only_an_image_judge_on_a_harness_without_pixels_is_rerouted(
    agent_id: str, adapter: str, rerouted: bool
):
    assert needs_image_reroute(agent_id, adapter) is rerouted


def test_visual_qa_leaves_a_cursor_workspace_for_claude():
    ws = _cursor_workspace()

    assert resolve_effective_adapter(workspace=ws, agent_id="visual_qa") == "claude"
    assert resolve_effective_adapter(workspace=ws, agent_id="sprite-artist") == "cursor"
    assert resolve_effective_adapter(workspace=ws) == "cursor"


def test_a_ticket_pin_to_cursor_is_rerouted_too():
    ws = Workspace(slug="ws", name="ws", cli_adapter="claude")

    assert (
        resolve_effective_adapter(workspace=ws, ticket_adapter="cursor", agent_id="visual_qa")
        == "claude"
    )


def test_the_env_override_still_forces_the_harness(monkeypatch):
    monkeypatch.setenv("LOREGARDEN_CLI_ADAPTER", "cursor")
    ws = _cursor_workspace()

    assert resolve_effective_adapter(workspace=ws, agent_id="visual_qa") == "cursor"
    assert (
        image_reroute_note_for_run(workspace=ws, ticket_adapter="default", agent_id="visual_qa")
        == ""
    )


def test_the_run_log_names_the_reroute_and_its_reason():
    note = image_reroute_note_for_run(
        workspace=_cursor_workspace(), ticket_adapter="default", agent_id="visual_qa"
    )

    assert "visual_qa" in note and "cursor" in note and "claude" in note
    assert (
        image_reroute_note_for_run(
            workspace=_cursor_workspace(), ticket_adapter="default", agent_id="planner"
        )
        == ""
    )


def test_the_invocation_actually_launches_claude(tmp_path, monkeypatch):
    """The argv is what runs; every tier agreeing on paper is not enough."""
    monkeypatch.setenv("LOREGARDEN_ALLOW_PERMISSION_BYPASS", "1")
    monkeypatch.setenv("LOREGARDEN_CLAUDE_BIN", "claude")
    monkeypatch.setenv("LOREGARDEN_CURSOR_BIN", "cursor-agent")
    prompt_file = tmp_path / "prompt.md"
    prompt_file.write_text("judge the sheet", encoding="utf-8")

    def invoke(agent_id: str):
        return resolve_cli_invocation(
            agent_id=agent_id,
            prompt="judge the sheet",
            prompt_file=prompt_file,
            skill_name="",
            workspace_root=tmp_path,
            workspace=_cursor_workspace(),
        )

    assert invoke("visual_qa").adapter == "claude"
    assert invoke("planner").adapter == "cursor"
