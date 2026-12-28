"""Home Baxter chat API — persisted sessions, turns, and the approval bridge."""

import json
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from loregarden.agents.executors.bridge_state import BridgeResult
from loregarden.agents.executors.permission_bridge import HOME_CHAT_STAGE_KEY
from loregarden.models.domain import (
    AgentRun,
    BaxterChatSession,
    OrchestrationRun,
    OrchestrationRunStatus,
    RunStatus,
    Ticket,
    TicketState,
    Workspace,
    utcnow,
)
from loregarden.services.baxter_chat_run_service import start_baxter_chat_turn
from loregarden.services.baxter_chat_service import (
    ChatSessionHasUnpublishedWork,
    build_baxter_chat_prompt,
    delete_chat_session,
    resolve_references,
)
from sqlmodel import Session, select


def _new_session(client: TestClient) -> str:
    res = client.post("/api/workspaces/loregarden/baxter-chat/sessions", json={})
    assert res.status_code == 201
    return res.json()["id"]


def test_baxter_chat_turn_persists_both_messages(client: TestClient, monkeypatch):
    monkeypatch.setenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", "Ship the Home polish next.")
    session_id = _new_session(client)

    res = client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/messages",
        json={"content": "What should we ship today?"},
    )
    assert res.status_code == 202

    snapshot = client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").json()
    assert [m["role"] for m in snapshot["messages"]] == ["user", "assistant"]
    assert snapshot["messages"][1]["content"] == "Ship the Home polish next."
    assert snapshot["run_status"] == "idle"


def test_baxter_chat_history_survives_a_fresh_read(client: TestClient, monkeypatch):
    monkeypatch.setenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", "First answer.")
    session_id = _new_session(client)
    client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/messages",
        json={"content": "First question"},
    )

    # A reload is just another GET — the thread must come back from the database.
    snapshot = client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").json()
    assert len(snapshot["messages"]) == 2
    assert snapshot["messages"][0]["content"] == "First question"


def test_baxter_chat_session_titled_from_first_message(client: TestClient, monkeypatch):
    monkeypatch.setenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", "ok")
    session_id = _new_session(client)
    client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/messages",
        json={"content": "Triage the stuck tickets"},
    )

    sessions = client.get("/api/workspaces/loregarden/baxter-chat/sessions").json()
    entry = next(item for item in sessions if item["id"] == session_id)
    assert entry["title"] == "Triage the stuck tickets"
    assert entry["message_count"] == 2
    assert entry["preview"] == "ok"


def _post(client: TestClient, session_id: str, **body):
    return client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/messages", json=body
    )


def _listed(client: TestClient) -> list[dict]:
    return client.get("/api/workspaces/loregarden/baxter-chat/sessions").json()


def test_a_later_turn_keeps_the_title_the_first_one_gave(client: TestClient, monkeypatch):
    monkeypatch.setenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", "ok")
    session_id = _new_session(client)
    _post(client, session_id, content="Triage the stuck tickets")
    _post(client, session_id, content="And the parked ones")

    entry = next(item for item in _listed(client) if item["id"] == session_id)
    assert entry["title"] == "Triage the stuck tickets"


def test_starting_a_turn_moves_its_conversation_up_before_any_reply(
    client: TestClient, db_session: Session
):
    """The reply runs later; the archive reorders when the operator sends."""
    session_id = _new_session(client)
    chat_session = db_session.get(BaxterChatSession, session_id)
    chat_session.updated_at = utcnow() - timedelta(days=1)
    db_session.add(chat_session)
    db_session.commit()
    before = chat_session.updated_at

    start_baxter_chat_turn(db_session, chat_session, "Back to this one")

    db_session.expire_all()
    assert db_session.get(BaxterChatSession, session_id).updated_at > before


def test_a_turn_naming_an_unregistered_skill_is_refused_and_writes_nothing(
    client: TestClient,
):
    session_id = _new_session(client)

    res = _post(client, session_id, content="run it", skill="no-such-skill")

    assert res.status_code == 400
    snapshot = client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").json()
    assert snapshot["messages"] == []


def test_baxter_chat_runtime_round_trips_on_session(client: TestClient):
    session_id = _new_session(client)

    saved = client.patch(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/runtime",
        json={
            "cli_adapter": "cursor",
            "claude_model": "",
            "cursor_model": "gpt-5",
            "codex_model": "",
            "lmstudio_base_url": "",
            "lmstudio_model": "",
            "claude_effort": "",
            "cursor_effort": "",
            "lmstudio_effort": "",
        },
    )

    assert saved.status_code == 200
    assert saved.json()["cli_adapter"] == "cursor"
    assert saved.json()["cursor_model"] == "gpt-5"

    snapshot = client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").json()
    assert snapshot["runtime"]["cli_adapter"] == "cursor"
    assert snapshot["runtime"]["cursor_model"] == "gpt-5"


def test_baxter_chat_fork_copies_settled_messages_and_leaves_source(
    client: TestClient, monkeypatch
):
    monkeypatch.setenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", "Forkable answer.")
    session_id = _new_session(client)
    client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/messages",
        json={"content": "What should we fork from?"},
    )
    client.patch(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/runtime",
        json={
            "cli_adapter": "cursor",
            "claude_model": "",
            "cursor_model": "gpt-5",
            "codex_model": "",
            "lmstudio_base_url": "",
            "lmstudio_model": "",
            "claude_effort": "",
            "cursor_effort": "",
            "lmstudio_effort": "",
        },
    )

    forked = client.post(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/fork")
    assert forked.status_code == 201
    body = forked.json()
    assert body["id"] != session_id
    assert body["title"].startswith("Fork of ")
    assert [m["role"] for m in body["messages"]] == ["user", "assistant"]
    assert body["messages"][0]["content"] == "What should we fork from?"
    assert body["messages"][1]["content"] == "Forkable answer."
    assert body["runtime"]["cli_adapter"] == "cursor"
    assert body["runtime"]["cursor_model"] == "gpt-5"

    source = client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").json()
    assert len(source["messages"]) == 2
    assert source["messages"][0]["content"] == "What should we fork from?"
    # Message ids must not be shared — editing one thread must not rewrite the other.
    assert {m["id"] for m in source["messages"]}.isdisjoint({m["id"] for m in body["messages"]})


def test_baxter_chat_fork_through_message_drops_the_turns_after_it(client: TestClient, monkeypatch):
    """The per-turn Fork action: branch from here, not from the end."""
    monkeypatch.setenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", "First answer.")
    session_id = _new_session(client)
    client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/messages",
        json={"content": "First question"},
    )
    monkeypatch.setenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", "Second answer.")
    client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/messages",
        json={"content": "Second question"},
    )

    source = client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").json()
    assert len(source["messages"]) == 4
    cut_at = source["messages"][1]["id"]

    forked = client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/fork",
        json={"through_message_id": cut_at},
    )
    assert forked.status_code == 201
    body = forked.json()
    assert [m["content"] for m in body["messages"]] == ["First question", "First answer."]

    # The source keeps everything — a fork is a copy, not a truncation.
    after = client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").json()
    assert len(after["messages"]) == 4


def test_baxter_chat_fork_through_foreign_message_is_rejected(client: TestClient, monkeypatch):
    """A cut point from another conversation must not silently copy everything."""
    monkeypatch.setenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", "ok")
    session_id = _new_session(client)
    client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/messages",
        json={"content": "Only turn"},
    )

    res = client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/fork",
        json={"through_message_id": "not-a-message-in-here"},
    )
    assert res.status_code == 400
    assert "not-a-message-in-here" in res.json()["detail"]


def test_baxter_chat_fork_unknown_session(client: TestClient):
    res = client.post("/api/workspaces/loregarden/baxter-chat/sessions/no-such-session/fork")
    assert res.status_code == 404


def test_baxter_chat_rename_and_delete(client: TestClient, monkeypatch):
    monkeypatch.setenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", "ok")
    session_id = _new_session(client)
    client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/messages",
        json={"content": "Anything urgent?"},
    )

    renamed = client.patch(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}",
        json={"title": "Morning triage"},
    )
    assert renamed.status_code == 200
    assert renamed.json()["title"] == "Morning triage"

    assert (
        client.delete(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").status_code
        == 200
    )
    assert (
        client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").status_code
        == 404
    )
    assert client.get("/api/workspaces/loregarden/baxter-chat/sessions").json() == []


def test_baxter_chat_message_rejects_empty(client: TestClient, monkeypatch):
    monkeypatch.delenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", raising=False)
    session_id = _new_session(client)
    res = client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/messages",
        json={"content": "   "},
    )
    assert res.status_code == 400
    assert "required" in res.json()["detail"].lower()


def test_baxter_chat_unknown_workspace(client: TestClient):
    res = client.get("/api/workspaces/no-such-ws/baxter-chat/sessions")
    assert res.status_code == 404


def test_baxter_chat_session_scoped_to_its_workspace(client: TestClient, monkeypatch):
    """An id from another workspace is not readable through this one."""
    monkeypatch.setenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", "ok")
    other = client.post(
        "/api/workspaces",
        json={"slug": "other-ws", "name": "Other", "repo_path": "/tmp/other-ws"},
    )
    assert other.status_code == 201
    session_id = _new_session(client)

    res = client.get(f"/api/workspaces/other-ws/baxter-chat/sessions/{session_id}")
    assert res.status_code == 404


def test_baxter_chat_prompt_includes_snapshot_and_stored_history(client: TestClient, monkeypatch):
    from loregarden.services import agent_turn_runner, baxter_chat_service

    captured: dict[str, object] = {}

    def fake_run(profile, *, workspace, prompt, user_prompt=None, read_only=True, **_kwargs):
        captured["profile_stub_env"] = profile.stub_env
        captured["workspace"] = workspace.slug
        captured["prompt"] = prompt
        captured["read_only"] = read_only
        return "ok from model"

    session_id = _new_session(client)
    monkeypatch.setenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", "Hello")
    client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/messages",
        json={"content": "Hi"},
    )

    monkeypatch.delenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", raising=False)
    # Cursor is oneshot (not the Claude bridge). The prompt under test is the
    # execute prompt — Home chat writes on execute-capable adapters.
    monkeypatch.setattr(baxter_chat_service, "resolve_chat_adapter", lambda **_: "cursor")
    monkeypatch.setattr(agent_turn_runner, "run_cli_agent_turn", fake_run)
    client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/messages",
        json={"content": "What should I look at first?"},
    )

    assert captured["workspace"] == "loregarden"
    assert captured["profile_stub_env"] == "LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE"
    prompt = str(captured["prompt"])
    assert "What should I look at first?" in prompt
    assert "Live snapshot" in prompt
    assert "Chat UI primitives" in prompt
    assert "Never invent ticket/agent ids" in prompt
    assert "Agent execution plan" in prompt
    assert '"primitive":"todo_list"' in prompt
    assert "Execute this agent execution plan now" in prompt
    assert "Re-emit the plan (same `plan_id`)" in prompt
    # A plan is a living card: one per thread, updated in place by its id.
    assert "One plan per thread" in prompt
    assert '"plan_id"' in prompt
    assert "Never for a question" in prompt
    assert "emit `qa`" in prompt
    # History comes from the stored thread, not from the client.
    assert "user: Hi" in prompt
    assert "assistant: Hello" in prompt
    assert "real tool access" in prompt
    assert "advisory only" not in prompt
    assert captured["read_only"] is False


def test_baxter_chat_uses_session_runtime_for_turn(client: TestClient, monkeypatch):
    from loregarden.services import agent_turn_runner

    captured: dict[str, object] = {}

    def fake_run(_profile, *, workspace, **_kwargs):
        captured["adapter"] = workspace.cli_adapter
        captured["cursor_model"] = workspace.cursor_model
        return "ok from selected runtime"

    monkeypatch.delenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", raising=False)
    monkeypatch.setattr(agent_turn_runner, "run_cli_agent_turn", fake_run)

    session_id = _new_session(client)
    client.patch(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/runtime",
        json={
            "cli_adapter": "cursor",
            "claude_model": "",
            "cursor_model": "gpt-5",
            "codex_model": "",
            "lmstudio_base_url": "",
            "lmstudio_model": "",
            "claude_effort": "",
            "cursor_effort": "",
            "lmstudio_effort": "",
        },
    )
    res = client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/messages",
        json={"content": "Which runtime?"},
    )

    assert res.status_code == 202
    assert captured == {"adapter": "cursor", "cursor_model": "gpt-5"}


def test_interrupted_turn_is_settled_not_stranded(client: TestClient, monkeypatch):
    """A turn orphaned by a restart must fail loudly rather than hold the composer."""
    from loregarden.db.session import engine
    from loregarden.models.domain import BaxterChatMessage
    from loregarden.services.baxter_chat_run_service import fail_interrupted_baxter_chat_turns
    from sqlmodel import Session

    session_id = _new_session(client)
    with Session(engine) as db:
        db.add(BaxterChatMessage(session_id=session_id, role="assistant", status="pending"))
        db.commit()

    snapshot = client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").json()
    assert snapshot["run_status"] == "running"

    with Session(engine) as db:
        assert len(fail_interrupted_baxter_chat_turns(db)) == 1

    snapshot = client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").json()
    assert snapshot["run_status"] == "idle"
    assert "interrupted" in snapshot["messages"][-1]["content"].lower()


def test_a_restart_keeps_the_plan_steps_the_interrupted_turn_checked_off(client: TestClient):
    """The reaper used to drop the live row, so a plan two steps in stayed at 0/n."""
    from loregarden.db.session import engine
    from loregarden.models.domain import BaxterChatMessage, ChatTurnThinking
    from loregarden.services.baxter_chat_run_service import fail_interrupted_baxter_chat_turns
    from sqlmodel import Session

    session_id = _new_session(client)
    plan = {
        "primitive": "todo_list",
        "owner": "agent",
        "plan_id": "repro",
        "items": [
            {"id": "a", "text": "Write the repro", "checked": True},
            {"id": "b", "text": "Guard the writer", "checked": False},
        ],
    }
    with Session(engine) as db:
        assistant = BaxterChatMessage(session_id=session_id, role="assistant", status="pending")
        db.add(assistant)
        db.add(
            ChatTurnThinking(
                turn_id=assistant.id, answer=f"```loregarden\n{json.dumps(plan)}\n```", seq=3
            )
        )
        db.commit()
        turn_id = assistant.id

    with Session(engine) as db:
        assert len(fail_interrupted_baxter_chat_turns(db)) == 1
        assert db.get(ChatTurnThinking, turn_id) is None

    message = client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").json()[
        "messages"
    ][-1]
    kinds = [part["primitive"] for part in message["parts"]]
    assert kinds == ["text", "todo_list"]
    assert "interrupted" in message["parts"][0]["content"].lower()
    assert [item["checked"] for item in message["parts"][1]["items"]] == [True, False]


def test_stop_settles_pending_turn_and_unlocks_composer(client: TestClient):
    from loregarden.db.session import engine
    from loregarden.models.domain import BaxterChatMessage
    from sqlmodel import Session

    session_id = _new_session(client)
    with Session(engine) as db:
        db.add(BaxterChatMessage(session_id=session_id, role="assistant", status="pending"))
        db.commit()

    assert (
        client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").json()[
            "run_status"
        ]
        == "running"
    )

    res = client.post(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/stop")
    assert res.status_code == 200
    body = res.json()
    assert body["run_status"] == "idle"
    assert body["active_turn_id"] is None
    assert "stopped" in body["messages"][-1]["content"].lower()

    # Idempotent once nothing is in flight: a stale client snapshot may still
    # show Stop, and that click must refresh it back to idle rather than fail.
    again = client.post(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/stop")
    assert again.status_code == 200
    assert again.json()["run_status"] == "idle"


def test_stop_cancels_orphaned_home_chat_run_without_pending_message(
    client: TestClient, db_session: Session
):
    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
    session_id = _new_session(client)
    run = AgentRun(
        run_code="run_orphan_home_chat",
        ticket_id=None,
        workspace_id=workspace.id,
        agent_id="triage",
        stage_key=HOME_CHAT_STAGE_KEY,
        status=RunStatus.RUNNING,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)

    res = client.post(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/stop")

    assert res.status_code == 200
    body = res.json()
    assert body["run_status"] == "idle"
    assert body["active_turn_id"] is None
    db_session.refresh(run)
    assert run.cancel_requested_at is not None


def test_stop_does_not_let_late_complete_overwrite_cancelled_turn(client: TestClient):
    from loregarden.db.session import engine
    from loregarden.models.domain import BaxterChatMessage
    from loregarden.services.baxter_chat_run_service import _settle
    from sqlmodel import Session

    session_id = _new_session(client)
    with Session(engine) as db:
        pending = BaxterChatMessage(session_id=session_id, role="assistant", status="pending")
        db.add(pending)
        db.commit()
        db.refresh(pending)
        pending_id = pending.id

    assert (
        client.post(
            f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/stop"
        ).status_code
        == 200
    )

    with Session(engine) as db:
        late = _settle(db, pending_id, content="I finished anyway", status="complete")
        assert late is not None
        assert late.status == "failed"
        assert "stopped" in late.content.lower()


def test_second_turn_rejected_while_one_is_in_flight(client: TestClient):
    from loregarden.db.session import engine
    from loregarden.models.domain import BaxterChatMessage
    from sqlmodel import Session

    session_id = _new_session(client)
    with Session(engine) as db:
        db.add(BaxterChatMessage(session_id=session_id, role="assistant", status="pending"))
        db.commit()

    res = client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/messages",
        json={"content": "Another question"},
    )
    assert res.status_code == 409


def test_baxter_chat_interactive_prompt_grants_tools(client: TestClient, monkeypatch):
    from loregarden.services import agent_turn_runner, baxter_chat_service

    captured: dict[str, object] = {}

    def fake_turn(request):
        captured["prompt"] = request.prompt
        captured["workspace"] = request.workspace.slug
        captured["turn_id"] = request.turn_id
        captured["intent"] = request.intent
        from loregarden.services.agent_turn_runner import AgentTurnResult

        return AgentTurnResult(
            reply="patched the flaky test",
            strategy="permission_bridge",
            adapter="claude",
            run_id="run-1",
        )

    monkeypatch.delenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", raising=False)
    monkeypatch.setattr(baxter_chat_service, "resolve_chat_adapter", lambda **_: "claude")
    monkeypatch.setattr(agent_turn_runner, "run_agent_turn", fake_turn)
    monkeypatch.setattr(baxter_chat_service, "run_agent_turn", fake_turn)

    session_id = _new_session(client)
    res = client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/messages",
        json={"content": "Fix the flaky suite"},
    )
    assert res.status_code == 202

    snapshot = client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").json()
    assert snapshot["messages"][-1]["content"] == "patched the flaky test"
    assert "adapter_capabilities" in snapshot
    prompt = str(captured["prompt"])
    assert "real tool access" in prompt
    assert "file read/write, git, shell" in prompt
    assert "no ticket is implied" in prompt
    assert captured["intent"] == "execute"
    # The pending assistant row's id, so the turn's reasoning has a channel.
    assert captured["turn_id"] == snapshot["messages"][-1]["id"]


def test_baxter_chat_execute_plan_uses_selected_codex_writable(
    client: TestClient, monkeypatch, db_session: Session
):
    """Run on an agent plan must stay on Codex — never silently switch to Claude."""
    from loregarden.services import agent_turn_runner, baxter_chat_service

    captured: dict[str, object] = {}

    def fake_oneshot(profile, *, workspace, prompt, read_only=False, run_id="", **_kwargs):
        changed_file = Path(workspace.repo_path) / "home-chat-change.txt"
        changed_file.write_text("updated by Baxter\n", encoding="utf-8")
        captured["prompt"] = prompt
        captured["read_only"] = read_only
        captured["adapter"] = workspace.cli_adapter
        captured["run_id"] = run_id
        captured["changed_file"] = changed_file
        return """ran the plan on codex
```loregarden
{"primitive":"todo_list","owner":"agent","plan_id":"write-plan","items":[{"id":"api","text":"Add history API","checked":true}]}
```"""

    def fail_bridge(*_args, **_kwargs):
        raise AssertionError("Codex execute-plan must not use the Claude permission bridge")

    monkeypatch.delenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", raising=False)
    monkeypatch.setattr(baxter_chat_service, "resolve_chat_adapter", lambda **_: "codex")
    monkeypatch.setattr(agent_turn_runner, "resolve_effective_adapter", lambda **_: "codex")
    monkeypatch.setattr(agent_turn_runner, "run_cli_agent_turn", fake_oneshot)
    monkeypatch.setattr(agent_turn_runner, "_run_permission_bridge", fail_bridge)

    session_id = _new_session(client)
    pinned = client.patch(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/runtime",
        json={
            "cli_adapter": "codex",
            "claude_model": "",
            "cursor_model": "",
            "codex_model": "",
            "lmstudio_base_url": "",
            "lmstudio_model": "",
            "claude_effort": "",
            "cursor_effort": "",
            "lmstudio_effort": "",
        },
    )
    assert pinned.status_code == 200, pinned.text
    res = client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/messages",
        json={
            "content": (
                f"{baxter_chat_service.AGENT_PLAN_EXECUTE_PREFIX} "
                "Complete each unchecked step using tools. As you finish steps, re-emit the "
                'same todo_list with plan_id "write-plan" and checked:true.\n'
                "Plan: Agent execution plan\n"
                "- [ ] Add history API (id: api)"
            )
        },
    )
    assert res.status_code == 202
    snapshot = client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").json()
    assert snapshot["messages"][-1]["content"].startswith("ran the plan on codex")
    assert snapshot["adapter_capabilities"]["adapter"] == "codex"
    assert snapshot["adapter_capabilities"]["plan_execute"] is True
    assert snapshot["adapter_capabilities"]["permission_bridge"] is False
    assert captured["read_only"] is False
    assert captured["adapter"] == "codex"
    assert captured["run_id"]
    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
    assert workspace is not None
    changed_file = Path(str(captured["changed_file"]))
    assert changed_file.read_text(encoding="utf-8") == "updated by Baxter\n"
    assert changed_file.parent == Path(workspace.repo_path)
    prompt = str(captured["prompt"])
    assert "real tool access" in prompt
    assert "selected CLI" in prompt
    assert "advisory only" not in prompt
    assert "do not claim you need Claude" in prompt
    run = db_session.get(AgentRun, str(captured["run_id"]))
    assert run is not None
    assert run.stage_key == HOME_CHAT_STAGE_KEY
    assert run.status == RunStatus.SUCCEEDED


def test_baxter_chat_execute_plan_continues_until_all_four_steps_complete(
    client: TestClient, monkeypatch
):
    from loregarden.services import agent_turn_runner, baxter_chat_service

    prompts: list[str] = []

    def plan_reply(checked: int) -> str:
        items = [
            {
                "id": item_id,
                "text": text,
                "checked": index < checked,
            }
            for index, (item_id, text) in enumerate(
                [
                    ("trace", "Trace the return"),
                    ("loop", "Continue execution"),
                    ("termination", "Enforce termination"),
                    ("regression", "Run regression"),
                ]
            )
        ]
        return (
            "progress\n```loregarden\n"
            + json.dumps(
                {
                    "primitive": "todo_list",
                    "owner": "agent",
                    "plan_id": "four-step-plan",
                    "items": items,
                }
            )
            + "\n```"
        )

    replies = iter([plan_reply(3), plan_reply(4)])

    def fake_oneshot(_profile, *, prompt, read_only=False, **_kwargs):
        assert read_only is False
        prompts.append(prompt)
        return next(replies)

    monkeypatch.delenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", raising=False)
    monkeypatch.setattr(baxter_chat_service, "resolve_chat_adapter", lambda **_: "codex")
    monkeypatch.setattr(agent_turn_runner, "resolve_effective_adapter", lambda **_: "codex")
    monkeypatch.setattr(agent_turn_runner, "run_cli_agent_turn", fake_oneshot)

    session_id = _new_session(client)
    res = client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/messages",
        json={
            "content": (
                f"{baxter_chat_service.AGENT_PLAN_EXECUTE_PREFIX} Complete each unchecked "
                'step using tools. Re-emit the same todo_list with plan_id "four-step-plan".\n'
                "Plan: Four steps\n"
                "- [ ] Trace the return (id: trace)\n"
                "- [ ] Continue execution (id: loop)\n"
                "- [ ] Enforce termination (id: termination)\n"
                "- [ ] Run regression (id: regression)"
            )
        },
    )

    assert res.status_code == 202
    snapshot = client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").json()
    assert snapshot["run_status"] == "idle"
    assert len(prompts) == 2
    assert "Execution continuation" not in prompts[0]
    assert "Execution continuation" in prompts[1]
    assert 'plan_id "four-step-plan"' in prompts[1]
    final_plan = next(
        part for part in snapshot["messages"][-1]["parts"] if part["primitive"] == "todo_list"
    )
    assert all(item["checked"] for item in final_plan["items"])


def test_baxter_chat_interactive_creates_workspace_scoped_run(
    client: TestClient, monkeypatch, db_session: Session
):
    from loregarden.services import agent_turn_runner, baxter_chat_service

    monkeypatch.delenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", raising=False)
    monkeypatch.setattr(baxter_chat_service, "resolve_chat_adapter", lambda **_: "claude")
    monkeypatch.setattr(agent_turn_runner, "resolve_effective_adapter", lambda **_: "claude")
    monkeypatch.setattr(
        agent_turn_runner,
        "build_interactive_invocation",
        lambda **_: MagicMock(adapter="claude", argv=["claude"], cwd="/tmp", resume_session_id=""),
    )
    monkeypatch.setattr(
        agent_turn_runner,
        "resolve_workspace_root",
        lambda _ws: MagicMock(is_dir=lambda: True),
    )

    def fake_bridge_run(self, **kwargs):
        assert kwargs["workspace"].slug == "loregarden"
        assert kwargs.get("ticket") is None
        run = db_session.get(AgentRun, kwargs["run_id"])
        assert run is not None
        assert run.ticket_id is None
        assert run.stage_key == HOME_CHAT_STAGE_KEY
        assert run.status == RunStatus.RUNNING
        return BridgeResult(status=RunStatus.SUCCEEDED, stdout="done", stderr="")

    monkeypatch.setattr(agent_turn_runner.PermissionBridgeRunner, "run", fake_bridge_run)
    monkeypatch.setattr(agent_turn_runner, "extract_triage_reply", lambda stdout: stdout)

    session_id = _new_session(client)
    res = client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/messages",
        json={"content": "Investigate the inbox"},
    )
    assert res.status_code == 202

    snapshot = client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").json()
    assert snapshot["messages"][-1]["content"] == "done"

    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
    finished = db_session.exec(
        select(AgentRun).where(
            AgentRun.workspace_id == workspace.id,
            AgentRun.stage_key == HOME_CHAT_STAGE_KEY,
            AgentRun.status == RunStatus.SUCCEEDED,
        )
    ).all()
    assert finished
    assert finished[-1].ticket_id is None
    assert finished[-1].agent_id == "triage"


def test_baxter_chat_conflict_when_turn_already_running(
    client: TestClient, monkeypatch, db_session: Session
):
    from loregarden.services import baxter_chat_service

    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
    db_session.add(
        AgentRun(
            run_code="run_busy",
            ticket_id=None,
            workspace_id=workspace.id,
            agent_id="triage",
            stage_key=HOME_CHAT_STAGE_KEY,
            status=RunStatus.RUNNING,
        )
    )
    db_session.commit()

    monkeypatch.delenv("LOREGARDEN_BAXTER_CHAT_STUB_RESPONSE", raising=False)
    monkeypatch.setattr(baxter_chat_service, "resolve_chat_adapter", lambda **_: "claude")

    session_id = _new_session(client)
    res = client.post(
        f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}/messages",
        json={"content": "Another question"},
    )
    # Accepted onto the thread — a fresh thread has no pending turn of its own,
    # so the per-session guard does not fire and this is not a 409.
    assert res.status_code == 202

    # A run in no worktree holds the shared checkout, so the turn is rejected
    # inside, which surfaces as a failed assistant message, not a rejected request.
    snapshot = client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").json()
    assert "shared checkout" in snapshot["messages"][-1]["content"].lower()


def _thread_turn(
    db_session: Session, session_id: str, *, isolated: bool, status: RunStatus = RunStatus.RUNNING
) -> AgentRun:
    """An in-flight Home turn stamped on `session_id`'s pending row, in its own
    worktree when `isolated`, else in the shared checkout."""
    from loregarden.models.domain import BaxterChatMessage, Worktree

    workspace = _seeded_workspace(db_session)
    run = AgentRun(
        run_code=f"run_{session_id[:6]}",
        ticket_id=None,
        workspace_id=workspace.id,
        agent_id="triage",
        stage_key=HOME_CHAT_STAGE_KEY,
        status=status,
    )
    db_session.add(run)
    db_session.commit()
    if isolated:
        tree = Worktree(workspace_id=workspace.id, agent_run_id=run.id, chat_session_id=session_id)
        db_session.add(tree)
        db_session.commit()
        run.worktree_id = tree.id
    db_session.add(
        BaxterChatMessage(session_id=session_id, role="assistant", status="pending", run_id=run.id)
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    return run


def test_a_thread_is_blocked_by_its_own_turn_not_by_another_threads_isolated_one(
    client: TestClient, db_session: Session
):
    from loregarden.services.runs.run_concurrency import find_blocking_chat_run

    busy, other = _new_session(client), _new_session(client)
    run = _thread_turn(db_session, busy, isolated=True)
    workspace_id = _seeded_workspace(db_session).id

    def blocking(session_id: str) -> AgentRun | None:
        return find_blocking_chat_run(
            db_session, workspace_id, stage_key=HOME_CHAT_STAGE_KEY, chat_session_id=session_id
        )

    assert blocking(other) is None
    assert blocking(busy).id == run.id


def test_a_turn_in_the_shared_checkout_blocks_every_thread(client: TestClient, db_session: Session):
    from loregarden.services.runs.run_concurrency import find_blocking_chat_run

    busy, other = _new_session(client), _new_session(client)
    run = _thread_turn(db_session, busy, isolated=False)

    blocking = find_blocking_chat_run(
        db_session,
        _seeded_workspace(db_session).id,
        stage_key=HOME_CHAT_STAGE_KEY,
        chat_session_id=other,
    )
    assert blocking is not None and blocking.id == run.id


def test_stop_in_one_thread_leaves_another_threads_turn_running(
    client: TestClient, db_session: Session
):
    busy, other = _new_session(client), _new_session(client)
    run = _thread_turn(db_session, busy, isolated=True)
    _thread_turn(db_session, other, isolated=True)

    res = client.post(f"/api/workspaces/loregarden/baxter-chat/sessions/{other}/stop")

    assert res.status_code == 200
    db_session.refresh(run)
    assert run.cancel_requested_at is None
    assert (
        client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{busy}").json()["run_status"]
        == "running"
    )


def test_a_thread_never_shows_another_running_threads_approvals(
    client: TestClient, db_session: Session
):
    from loregarden.models.domain import Approval, ApprovalKind, ApprovalStatus

    asking, other = _new_session(client), _new_session(client)
    run = _thread_turn(db_session, asking, isolated=True, status=RunStatus.AWAITING_PERMISSION)
    _thread_turn(db_session, other, isolated=True)
    db_session.add(
        Approval(
            ticket_id=None,
            workspace_id=run.workspace_id,
            run_id=run.id,
            kind=ApprovalKind.CLI_QUESTION,
            title="Which shape?",
            stage_key=HOME_CHAT_STAGE_KEY,
            tool_name="AskUserQuestion",
            tool_input_json="{}",
            status=ApprovalStatus.PENDING,
        )
    )
    db_session.commit()

    def snapshot(session_id: str) -> dict:
        return client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").json()

    assert [a["title"] for a in snapshot(asking)["pending_approvals"]] == ["Which shape?"]
    assert snapshot(asking)["run_status"] == "awaiting_input"
    assert snapshot(other)["pending_approvals"] == []
    assert snapshot(other)["run_status"] == "running"

    # A turn whose row is not stamped with a run yet has no asks of its own.
    from loregarden.models.domain import BaxterChatMessage

    unstamped = _new_session(client)
    db_session.add(BaxterChatMessage(session_id=unstamped, role="assistant", status="pending"))
    db_session.commit()
    assert snapshot(unstamped)["pending_approvals"] == []


def test_home_chat_snapshot_surfaces_pending_approvals_and_awaiting_input(
    client: TestClient, db_session: Session
):
    """AskUserQuestion during a Home turn must ride on the session, not only the board."""
    import json

    from loregarden.models.domain import Approval, ApprovalKind, ApprovalStatus, BaxterChatMessage

    session_id = _new_session(client)
    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
    run = AgentRun(
        run_code="run_home_ask",
        ticket_id=None,
        workspace_id=workspace.id,
        agent_id="triage",
        stage_key=HOME_CHAT_STAGE_KEY,
        status=RunStatus.AWAITING_PERMISSION,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)

    db_session.add(
        BaxterChatMessage(
            session_id=session_id, role="user", content="Ship queue history?", status="complete"
        )
    )
    db_session.add(
        BaxterChatMessage(session_id=session_id, role="assistant", status="pending", run_id=run.id)
    )
    db_session.add(
        Approval(
            ticket_id=None,
            workspace_id=workspace.id,
            run_id=run.id,
            kind=ApprovalKind.CLI_QUESTION,
            title="Which shape?",
            stage_key=HOME_CHAT_STAGE_KEY,
            tool_name="AskUserQuestion",
            tool_input_json=json.dumps(
                {
                    "questions": [
                        {
                            "question": "Cards or table?",
                            "header": "Shape",
                            "options": [{"label": "Cards"}, {"label": "Table"}],
                        }
                    ]
                }
            ),
            status=ApprovalStatus.PENDING,
        )
    )
    db_session.commit()

    snapshot = client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").json()
    assert snapshot["run_status"] == "awaiting_input"
    assert len(snapshot["pending_approvals"]) == 1
    assert snapshot["pending_approvals"][0]["title"] == "Which shape?"
    assert snapshot["pending_approvals"][0]["kind"] == "cli_question"

    idle = _new_session(client)
    other = client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{idle}").json()
    assert other["pending_approvals"] == []
    assert other["run_status"] == "idle"


def _seeded_workspace(db_session: Session) -> Workspace:
    return db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()


def test_snapshot_rows_carry_both_ids(db_session: Session):
    """An operator who pastes a ticket UUID must be able to match a snapshot row.

    Rendering only ``external_id`` left Home chat answering "not in the active
    ticket snapshot" about a ticket that was in the snapshot.
    """
    workspace = _seeded_workspace(db_session)
    ticket = Ticket(
        external_id="22-godot-sdf-blend-shell",
        workspace_id=workspace.id,
        title="SDF blend-shell spike",
        state=TicketState.BLOCKED,
    )
    db_session.add(ticket)
    db_session.commit()

    prompt = build_baxter_chat_prompt(
        workspace=workspace,
        history=[],
        latest_user_message="status?",
        approvals=[],
        tickets=[ticket],
    )
    assert "22-godot-sdf-blend-shell" in prompt
    assert f"(id {ticket.id})" in prompt


def test_resolve_references_finds_a_ticket_by_uuid(db_session: Session):
    workspace = _seeded_workspace(db_session)
    ticket = Ticket(
        external_id="22-godot-sdf-blend-shell",
        workspace_id=workspace.id,
        title="SDF blend-shell spike",
        state=TicketState.BLOCKED,
        workflow_stage_key="implement",
        next_agent="engine_integration",
        blocking_issues="Triage is currently running for this ticket",
        state_locked=True,
    )
    db_session.add(ticket)
    db_session.commit()

    references = resolve_references(db_session, f"{ticket.id} is stuck blocked")
    assert [t.id for t in references.tickets] == [ticket.id]

    prompt = build_baxter_chat_prompt(
        workspace=workspace,
        history=[],
        latest_user_message=f"{ticket.id} is stuck blocked",
        approvals=[],
        tickets=[],
        references=references,
    )
    assert "## Resolved references" in prompt
    assert "Triage is currently running for this ticket" in prompt
    assert "locked: yes" in prompt
    assert "next agent: engine_integration" in prompt


def test_resolve_references_finds_a_ticket_by_external_id(db_session: Session):
    workspace = _seeded_workspace(db_session)
    ticket = Ticket(
        external_id="22-godot-sdf-blend-shell",
        workspace_id=workspace.id,
        title="SDF blend-shell spike",
        state=TicketState.BLOCKED,
    )
    db_session.add(ticket)
    db_session.commit()

    references = resolve_references(db_session, "what happened to 22-godot-sdf-blend-shell?")
    assert [t.id for t in references.tickets] == [ticket.id]


def test_resolve_references_crosses_workspaces(db_session: Session):
    """A pasted id resolves wherever it lives — the snapshot's scope is not the lookup's."""
    other = Workspace(slug="blobert", name="Blobert", repo_path="/tmp/blobert")
    db_session.add(other)
    db_session.commit()
    ticket = Ticket(
        external_id="22-elsewhere",
        workspace_id=other.id,
        title="Lives in another workspace",
        state=TicketState.BLOCKED,
    )
    db_session.add(ticket)
    db_session.commit()

    references = resolve_references(db_session, ticket.id)
    assert [t.id for t in references.tickets] == [ticket.id]
    assert references.workspace_slugs[other.id] == "blobert"

    prompt = build_baxter_chat_prompt(
        workspace=_seeded_workspace(db_session),
        history=[],
        latest_user_message=ticket.id,
        approvals=[],
        tickets=[],
        references=references,
    )
    assert "in workspace blobert" in prompt


def test_resolve_references_finds_runs_by_code(db_session: Session):
    workspace = _seeded_workspace(db_session)
    ticket = Ticket(external_id="22-x", workspace_id=workspace.id, title="T")
    db_session.add(ticket)
    db_session.commit()
    run = AgentRun(
        run_code="run_5dc6e0",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        agent_id="triage",
        stage_key="triage",
        status=RunStatus.SUCCEEDED,
    )
    orchestration = OrchestrationRun(
        run_code="orch_e69072",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        status=OrchestrationRunStatus.BLOCKED,
        current_stage_key="implement",
        error_message="Triage is currently running for this ticket",
    )
    db_session.add(run)
    db_session.add(orchestration)
    db_session.commit()

    references = resolve_references(db_session, "run_5dc6e0 then orch_e69072 blocked")
    assert [r.run_code for r in references.agent_runs] == ["run_5dc6e0"]
    assert [r.run_code for r in references.orchestration_runs] == ["orch_e69072"]

    prompt = build_baxter_chat_prompt(
        workspace=workspace,
        history=[],
        latest_user_message="run_5dc6e0 then orch_e69072 blocked",
        approvals=[],
        tickets=[],
        references=references,
    )
    assert "agent run run_5dc6e0" in prompt
    assert "orchestration orch_e69072" in prompt
    assert "error: Triage is currently running for this ticket" in prompt


def test_prose_alone_resolves_nothing(db_session: Session):
    """Ordinary words must not turn every turn into a fan of lookups."""
    references = resolve_references(db_session, "the triage agent seems to be stuck with it")
    assert not references
    prompt = build_baxter_chat_prompt(
        workspace=_seeded_workspace(db_session),
        history=[],
        latest_user_message="the triage agent seems to be stuck with it",
        approvals=[],
        tickets=[],
        references=references,
    )
    assert "## Resolved references" not in prompt


def test_advisory_prompt_forbids_inventing_a_lookup(db_session: Session):
    """Advisory Baxter answered a real UUID with a fabricated `rg` over paths that do not exist."""
    prompt = build_baxter_chat_prompt(
        workspace=_seeded_workspace(db_session),
        history=[],
        latest_user_message="look this up",
        approvals=[],
        tickets=[],
        interactive=False,
    )
    assert "not in this workspace's files" in prompt
    assert "Never grep, `rg`, `find`, or guess" in prompt
    # Advisory is read-only, not toolless: codex/cursor still get Loregarden MCP,
    # so the prompt must not tell them they have no lookup.
    assert "stay available on this read-only turn" in prompt


# --------------------------------------------------------------------------
# Deleting a thread whose checkout will not go — lg-external-harness-954
#
# The only surface a person sees change on this ticket. The 409 detail is
# rendered verbatim by the global MutationCache handler as an error toast
# titled "Delete session failed", so the question these pin is the operator's:
# "why will this chat not delete, and what do I do to make it deletable?"
# --------------------------------------------------------------------------


def _acting_thread_tree(client: TestClient, db: Session, *, commit: bool) -> tuple[str, Path]:
    """A thread with a real checkout of its own, committed or not.

    A commit is landed into the base as a squash merge would, because
    lg-external-harness-1026 made the receipt the FIRST premise: without it
    every caller here refuses on `NO_RECEIPT` and never reaches the seam the
    test is about. `commit=False` is the premise refusal and stays unlanded.
    """
    from loregarden.services.branch_names import chat_session_branch
    from loregarden.services.chat_worktree import resolve_chat_execution_root
    from tests.worktree_helpers import git

    session_id = _new_session(client)
    chat = db.get(BaxterChatSession, session_id)
    assert chat is not None
    workspace = db.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    run = AgentRun(
        run_code="chat-954",
        workspace_id=workspace.id,
        agent_id="triage",
        stage_key="home-chat",
        status=RunStatus.SUCCEEDED,
    )
    db.add(run)
    db.commit()
    db.refresh(run)

    root = resolve_chat_execution_root(db, run, chat, workspace)
    (root / "turn.txt").write_text("what the turn wrote\n")
    if commit:
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "committed by the turn")
        branch = chat_session_branch(chat)
        git(Path(workspace.repo_path), "merge", "-q", "--squash", branch)
        git(Path(workspace.repo_path), "commit", "-q", "-m", f"squash: {branch}")
    return session_id, root


def test_a_checkout_that_will_not_go_is_a_409_that_does_not_blame_the_operator(
    client: TestClient, db_session: Session
):
    """AC8/AC10/AC18 — the words and the status the operator actually meets.

    409 and not 500: the thread becomes deletable the moment the path is
    removable, so this is state, not a server fault. And the detail must not
    carry the uncommitted-work advice — there is nothing here to commit, and
    committing would not make the directory removable.
    """
    from unittest.mock import patch

    from loregarden.services.directory_release import DirectoryReleaseFailed, ReleaseDisposition
    from loregarden.services.worktree_service import CleanupRefusal, WorktreeService

    session_id, root = _acting_thread_tree(client, db_session, commit=True)

    with patch.object(
        WorktreeService,
        "remove_checkout",
        side_effect=DirectoryReleaseFailed(
            "rmtree failed",
            disposition=ReleaseDisposition.STILL_PARKED,
            refusal=CleanupRefusal.REMOVE_RAISED,
            uncleaned_path=str(root),
            parked_path=f"{root}.parked",
        ),
    ):
        res = client.delete(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}")

    assert res.status_code == 409
    detail = res.json()["detail"]
    assert str(root) in detail
    assert "unpublished work" not in detail
    assert "Commit or discard" not in detail
    # AC9 — the action is retrying this same delete, so the row has to still be
    # there to retry it on. The client only invalidates the archive onSuccess,
    # so the thread stays listed and the operator can delete it again.
    assert (
        client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").status_code
        == 200
    )
    assert session_id in [
        row["id"] for row in client.get("/api/workspaces/loregarden/baxter-chat/sessions").json()
    ]
    assert root.is_dir()


def test_an_out_of_base_checkout_is_the_same_409_with_the_never_retryable_words(
    client: TestClient, db_session: Session
):
    """AC11/AC4 — both causes keep the 409, and only the words differ.

    The status is state, not a server fault, for either cause: the single
    existing `except ChatSessionHasUnpublishedWork` handler answers both and
    nothing downstream branches on the code. What must differ is the sentence —
    "Clear the path, then delete again" is an instruction that cannot work when
    the checkout is outside the worktrees folder, and an operator who follows it
    learns nothing. The exact string is pinned against the measured clamp in
    `test_chat_worktree_sandbox.py`; here it is the status, the difference and
    the surviving row.
    """
    from unittest.mock import patch

    from loregarden.services.directory_release import DirectoryOutsideBase, ReleaseDisposition
    from loregarden.services.worktree_service import CleanupRefusal, WorktreeService

    session_id, root = _acting_thread_tree(client, db_session, commit=True)

    with patch.object(
        WorktreeService,
        "remove_checkout",
        side_effect=DirectoryOutsideBase(
            "outside the worktrees folder",
            disposition=ReleaseDisposition.INTACT,
            # The seam stamps its own vocabulary on the way past
            # (lg-external-harness-1026 AC14, AC18 migration):
            # `directory_release` cannot name a `CleanupRefusal` without
            # importing the module that imports it, and the gate's clause
            # lookup is unguarded by design — a cause with no clause must fail
            # loudly rather than inherit the other one's sentence.
            refusal=CleanupRefusal.OUTSIDE_BASE,
            uncleaned_path=str(root),
            parked_path="",
        ),
    ):
        res = client.delete(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}")

    assert res.status_code == 409
    detail = res.json()["detail"]
    assert str(root) in detail
    # The other two messages' clauses, none of which belong here.
    assert "Clear the path" not in detail
    assert "unpublished work" not in detail
    assert "Commit or discard" not in detail
    # The row survives, as it does for every hold — the directory still needs
    # an owner even though no retry on this row will ever clear it.
    assert (
        client.get(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}").status_code
        == 200
    )
    assert root.is_dir()


def test_a_thread_holding_uncommitted_work_is_the_same_409_with_the_other_reason(
    client: TestClient, db_session: Session
):
    """AC8/AC10 — one status, one handler, two reasons. Pinned together because
    the thing that went wrong before was the two collapsing into one answer, and
    a test for either alone cannot see that."""
    session_id, root = _acting_thread_tree(client, db_session, commit=False)

    res = client.delete(f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}")

    assert res.status_code == 409
    detail = res.json()["detail"]
    assert "unpublished work" in detail
    assert str(root) in detail
    assert "Could not remove" not in detail
    # AC22 (lg-external-harness-1167) — the string the clamp was measured
    # against is the string the operator sees. The measurement in
    # `client/scripts/measure-toast-clamp.mjs` is run on the service's own
    # f-string, so it is only valid while the four hops between it and
    # `.toast__message` leave it alone: `baxter_chat.py` raises
    # `HTTPException(409, detail=str(exc))`, `http.ts` sets
    # `ApiError.message = parsed.detail`, `describeError` returns it unchanged
    # and `ToastHost` renders it as the sole child. Asserting that here rather
    # than re-reading those lines: the refusal keeps every row and the
    # directory, so raising it again directly answers the same sentence, and
    # any prefix, wrapper or truncation the API hop adds shows up as a
    # difference. Deliberately NOT a copy of the literal — a re-wording
    # (AC10 leaves the wording open) must not have to be edited in two files.
    chat = db_session.get(BaxterChatSession, session_id)
    assert chat is not None
    with pytest.raises(ChatSessionHasUnpublishedWork) as caught:
        delete_chat_session(db_session, chat)
    assert detail == str(caught.value)
    # And the path is last on the wire too, not only in the service's own
    # string — this is the assertion that would catch a hop appending to it.
    assert detail.endswith(str(root)), detail


def test_unlanded_commits_are_a_structured_409_until_the_operator_confirms(
    client: TestClient, db_session: Session
):
    """The client opens a dialog from `branch`/`commits`, and resends with
    `confirm_unpublished=true` if the operator goes ahead."""
    from tests.worktree_helpers import git

    session_id, root = _acting_thread_tree(client, db_session, commit=False)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "committed by the agent, never landed")
    url = f"/api/workspaces/loregarden/baxter-chat/sessions/{session_id}"

    res = client.delete(url)

    assert res.status_code == 409
    detail = res.json()["detail"]
    assert detail["error"] == "unpublished_commits"
    assert detail["branch"].startswith("chat/")
    assert detail["commits"] == 1
    assert client.get(url).status_code == 200

    confirmed = client.delete(f"{url}?confirm_unpublished=true")

    assert confirmed.status_code == 200
    assert client.get(url).status_code == 404
    assert not root.is_dir()
