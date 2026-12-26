import json
import re

from fastapi.testclient import TestClient
from loregarden.agents.cli_adapters import build_triage_invocation
from loregarden.models.domain import Ticket, TriageMessage
from loregarden.services.cli_agent_runner import resolve_agent_timeout
from loregarden.services.cli_output import extract_triage_reply
from loregarden.services.cli_settings import DEFAULT_CHAT_CLAUDE_MODEL, WEAK_MCP_CLAUDE_MODELS
from loregarden.services.triage_service import TRIAGE_CLI_PROFILE, build_triage_prompt
from sqlmodel import Session
from tests.repo_paths import OWN_CHECKOUT_ROOT


def _triage_timeout(agent: dict) -> int:
    return resolve_agent_timeout(agent, TRIAGE_CLI_PROFILE.timeout_env)


def test_resolve_triage_timeout_defaults_to_settings():
    assert _triage_timeout({}) == 300
    assert _triage_timeout({"timeout": 180}) == 180


def test_resolve_triage_timeout_env_override(monkeypatch):
    monkeypatch.setenv("LOREGARDEN_TRIAGE_TIMEOUT", "600")
    assert _triage_timeout({"timeout": 120}) == 600


def test_resolve_agent_timeout_floors_a_too_small_env_override(monkeypatch):
    monkeypatch.setenv("LOREGARDEN_TRIAGE_TIMEOUT", "5")
    assert _triage_timeout({"timeout": 120}) == 30


def test_build_triage_prompt_omits_full_mcp_module(client: TestClient):
    from loregarden.db.session import engine

    ticket_id = client.get("/api/tickets").json()[0]["id"]
    with Session(engine) as session:
        ticket = session.get(Ticket, ticket_id)
        assert ticket is not None
        prompt = build_triage_prompt(
            ticket,
            [TriageMessage(ticket_id=ticket.id, role="user", content="prior question")],
            "latest question",
            session=session,
        )
    assert "## Loregarden MCP module" not in prompt
    assert "## Loregarden MCP reference" in prompt
    assert "latest question" in prompt


def test_extract_triage_reply_plain_text():
    assert extract_triage_reply("Hello operator") == "Hello operator"


def test_extract_triage_reply_stream_json():
    stdout = "\n".join(
        [
            '{"type":"assistant","message":{"content":[{"type":"text","text":"First part"}]}}',
            '{"type":"result","result":"Final answer"}',
        ]
    )
    assert extract_triage_reply(stdout) == "Final answer"


def test_extract_triage_reply_codex_jsonl():
    stdout = "\n".join(
        [
            '{"type":"thread.started","thread_id":"t1"}',
            '{"type":"turn.started"}',
            '{"type":"item.started","item":{"id":"item_0","type":"command_execution","command":"ls","status":"in_progress"}}',
            '{"type":"item.completed","item":{"id":"item_0","type":"command_execution","command":"ls","status":"completed"}}',
            '{"type":"item.completed","item":{"id":"item_1","type":"agent_message","text":"Listed the files."}}',
            '{"type":"turn.completed","usage":{"input_tokens":1,"output_tokens":2}}',
        ]
    )
    assert extract_triage_reply(stdout) == "Listed the files."


def test_extract_triage_reply_codex_uses_final_agent_message():
    stdout = "\n".join(
        [
            '{"type":"item.completed","item":{"type":"agent_message","text":"I’ll inspect the runner first."}}',
            '{"type":"item.completed","item":{"type":"command_execution","command":"rg runner","status":"completed"}}',
            '{"type":"item.completed","item":{"type":"agent_message","text":"The runner uses the main checkout."}}',
            '{"type":"turn.completed","usage":{"input_tokens":1,"output_tokens":2}}',
        ]
    )

    assert extract_triage_reply(stdout) == "The runner uses the main checkout."


def test_extract_triage_reply_stream_json_without_result():
    stdout = '{"type":"assistant","message":{"content":[{"type":"text","text":"Only assistant"}]}}'
    assert extract_triage_reply(stdout) == "Only assistant"


def test_build_triage_invocation_uses_print_mode_not_stream_json(tmp_path, monkeypatch):
    monkeypatch.setenv("LOREGARDEN_CLI_ADAPTER", "claude")
    prompt_file = tmp_path / "prompt.md"
    prompt_file.write_text("context", encoding="utf-8")
    inv = build_triage_invocation(
        agent_id="triage",
        adapter="claude",
        prompt="context",
        prompt_file=prompt_file,
        skill_name="",
        workspace_root=tmp_path,
        workspace=None,
    )
    assert inv.interactive is False
    assert "stream-json" not in inv.argv
    assert "text" in inv.argv
    assert "--add-dir" not in inv.argv
    assert DEFAULT_CHAT_CLAUDE_MODEL in inv.argv
    assert "bypassPermissions" in inv.argv
    # Triage oneshot must wire MCP (not orchestrated — create_ticket stays open).
    assert "--mcp-config" in inv.argv
    mcp_idx = inv.argv.index("--mcp-config")
    assert "LOREGARDEN_MCP_ORCHESTRATED" not in inv.argv[mcp_idx + 1]


def test_build_triage_invocation_codex_auto_approves_mcp_without_orchestrated(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("LOREGARDEN_CLI_ADAPTER", "codex")
    monkeypatch.setenv("LOREGARDEN_CODEX_BIN", "codex")
    prompt_file = tmp_path / "prompt.md"
    prompt_file.write_text("context", encoding="utf-8")
    inv = build_triage_invocation(
        agent_id="triage",
        adapter="codex",
        prompt="context",
        prompt_file=prompt_file,
        skill_name="",
        workspace_root=tmp_path,
        workspace=None,
        read_only=False,
    )
    assert any(arg.startswith("mcp_servers.loregarden.command=") for arg in inv.argv)
    assert 'mcp_servers.loregarden.default_tools_approval_mode="approve"' in inv.argv
    assert not any("LOREGARDEN_MCP_ORCHESTRATED" in arg for arg in inv.argv)


def test_reasoning_is_not_returned_as_the_reply():
    """A thinking block reaching OUT made the model's reasoning the answer."""
    stdout = "\n".join(
        [
            json.dumps(
                {
                    "type": "assistant",
                    "message": {"content": [{"thinking": "The ticket looks stale."}]},
                }
            ),
            json.dumps(
                {"type": "assistant", "message": {"content": [{"text": "It is still open."}]}}
            ),
        ]
    )
    assert extract_triage_reply(stdout) == "It is still open."


def test_a_chat_turn_with_no_model_set_never_falls_back_to_one_too_weak_for_its_tools():
    assert not any(weak in DEFAULT_CHAT_CLAUDE_MODEL for weak in WEAK_MCP_CLAUDE_MODELS)
    for source in ("agents/cli_claude.py", "services/agent_turn_runner.py"):
        text = (OWN_CHECKOUT_ROOT / "server/loregarden" / source).read_text(encoding="utf-8")
        assert "or DEFAULT_CHAT_CLAUDE_MODEL" in text, source
        assert not re.search(r"""\bor ["']""" + "|".join(WEAK_MCP_CLAUDE_MODELS), text), source
