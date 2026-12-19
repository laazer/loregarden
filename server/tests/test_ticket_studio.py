import json

import pytest
from fastapi.testclient import TestClient
from loregarden.mcp.shaped_errors import UnknownWorkspaceSlug
from loregarden.models.domain import TicketStudioSession, TicketStudioSessionStatus
from loregarden.models.domain.ticket_studio_schemas import (
    TicketStudioSessionCreate,
    TicketStudioSessionUpdate,
)
from loregarden.services.tickets.ticket_studio_service import (
    TicketStudioService,
    clarifying_questions_resolved,
    format_studio_reply_for_display,
    parse_scope_documents,
    parse_scope_payload,
)
from loregarden.testing.factories import make_ticket, make_workspace
from sqlmodel import Session

SCOPE_STUB = """Here is the scoped breakdown:

```json
{
  "summary": "Ticket Studio MVP for feature scoping",
  "clarifying_questions": [],
  "tickets": [
    {
      "ref": "feature-1",
      "work_item_type": "feature",
      "parent_ref": null,
      "title": "Ticket Studio",
      "description": "Agent-assisted feature scoping UI",
      "acceptance_criteria": ["Operator can generate draft tickets"],
      "priority": 2,
      "suggested_agent": "planner"
    },
    {
      "ref": "cap-1",
      "work_item_type": "capability",
      "parent_ref": "feature-1",
      "title": "Ticket Studio API",
      "description": "Backend session and commit endpoints",
      "acceptance_criteria": ["Sessions CRUD works", "Commit creates hierarchy"],
      "priority": 2,
      "suggested_agent": "backend_implementer"
    },
    {
      "ref": "task-1",
      "work_item_type": "task",
      "parent_ref": "cap-1",
      "title": "Add ticket studio routes",
      "description": "REST API for sessions",
      "acceptance_criteria": ["Tests pass"],
      "priority": 2,
      "suggested_agent": "backend_implementer"
    }
  ]
}
```
"""

CLARIFY_STUB = """I need a bit more context before scoping.

```json
{
  "summary": "Ticket Studio needs scope decisions on persistence and UX.",
  "clarifying_questions": [
    "Should scope sessions persist after commit?",
    "Is ticket generation always manual?"
  ],
  "tickets": []
}
```
"""


SECOND_ROUND_STUB = """One more thing before I scope.

```json
{
  "summary": "Persistence settled; rollout still open.",
  "clarifying_questions": [
    "Which environments get this first?",
    "Who approves the rollout?"
  ],
  "tickets": []
}
```
"""

READY_STUB = """That covers it.

```json
{
  "summary": "I have everything I need to generate tickets.",
  "clarifying_questions": [],
  "tickets": []
}
```
"""


def test_format_studio_reply_for_display_strips_json():
    display = format_studio_reply_for_display(SCOPE_STUB)
    assert "Ticket Studio MVP" in display
    assert "```json" not in display
    assert "3 draft ticket" in display


def test_clarifying_questions_resolved():
    assert clarifying_questions_resolved([], [])
    assert not clarifying_questions_resolved(["Q1"], [])
    assert clarifying_questions_resolved(["Q1"], ["A1"])
    assert not clarifying_questions_resolved(["Q1", "Q2"], ["A1", ""])


def test_parse_scope_payload_extracts_tickets():
    summary, questions, items = parse_scope_payload(SCOPE_STUB)
    assert "Ticket Studio MVP" in summary
    assert len(questions) == 0
    assert len(items) == 3
    assert items[0].work_item_type.value == "feature"
    assert items[1].parent_ref == "feature-1"


def test_parse_scope_payload_tolerates_a_dropped_suggested_agent():
    """`suggested_agent` was removed because nothing routed on it, but sessions
    saved before that still carry the key and models still volunteer it."""
    payload = json.dumps(
        {
            "summary": "s",
            "clarifying_questions": [],
            "tickets": [
                {
                    "ref": "t1",
                    "work_item_type": "task",
                    "title": "Build it",
                    "suggested_agent": "backend_implementer",
                }
            ],
        }
    )
    _, _, items = parse_scope_payload(f"```json\n{payload}\n```")
    assert len(items) == 1
    assert not hasattr(items[0], "suggested_agent")


def test_parse_scope_documents_reads_the_index_off_a_reply():
    """The scope prompt now asks for a `documents` array, so something has to read
    it: a field a prompt requests and no parser reads is discarded in silence."""
    payload = json.dumps(
        {
            "summary": "s",
            "clarifying_questions": [],
            "tickets": [],
            "documents": [
                {
                    "ref": "doc-1",
                    "ticket_ref": "init",
                    "kind": "architecture",
                    "title": "Dependency graph",
                    "summary": "What waits on what",
                },
                {"title": "Phasing plan"},
                {"summary": "no title, so no entry anyone could approve"},
            ],
        }
    )
    documents = parse_scope_documents(f"```json\n{payload}\n```")

    assert [doc.title for doc in documents] == ["Dependency graph", "Phasing plan"]
    assert documents[0].ticket_ref == "init"
    assert documents[0].kind == "architecture"
    # Defaulted rather than dropped: an untitled entry is what gets dropped.
    assert documents[1].ref == "doc-2"
    assert documents[1].kind == "document"


def test_parse_scope_documents_reports_an_unreadable_array_rather_than_guessing(caplog):
    payload = json.dumps(
        {"summary": "s", "clarifying_questions": [], "tickets": [], "documents": ["just a string"]}
    )
    with caplog.at_level("WARNING"):
        assert parse_scope_documents(f"```json\n{payload}\n```") == []
    assert "documents" in caplog.text


def test_parse_scope_documents_is_silent_on_a_reply_that_carries_none():
    assert parse_scope_documents(SCOPE_STUB) == []


def test_ticket_studio_session_crud(client: TestClient):
    create = client.post(
        "/api/ticket-studio/sessions",
        json={
            "workspace_slug": "loregarden",
            "title": "Scope test feature",
            "brief": "Build a widget for operators.",
        },
    )
    assert create.status_code == 200, create.text
    body = create.json()
    session_id = body["id"]
    assert body["title"] == "Scope test feature"
    assert body["status"] == "draft"
    assert body["draft"] == []

    listed = client.get("/api/ticket-studio/sessions?workspace=loregarden")
    assert listed.status_code == 200
    assert any(item["id"] == session_id for item in listed.json())

    detail = client.get(f"/api/ticket-studio/sessions/{session_id}")
    assert detail.status_code == 200
    assert detail.json()["brief"].startswith("Build a widget")

    delete = client.delete(f"/api/ticket-studio/sessions/{session_id}")
    assert delete.status_code == 200
    assert client.get(f"/api/ticket-studio/sessions/{session_id}").status_code == 404


def test_ticket_studio_scope_and_commit(client: TestClient, monkeypatch):
    monkeypatch.setenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", SCOPE_STUB)

    milestone_id = next(
        t["id"]
        for t in client.get("/api/tickets?workspace=loregarden").json()
        if t["work_item_type"] == "milestone"
    )

    create = client.post(
        "/api/ticket-studio/sessions",
        json={
            "workspace_slug": "loregarden",
            "title": "Ticket Studio feature",
            "brief": "Scope the ticket studio MVP.",
            "parent_ticket_id": milestone_id,
        },
    )
    assert create.status_code == 200
    session_id = create.json()["id"]

    scope = client.post(f"/api/ticket-studio/sessions/{session_id}/scope")
    assert scope.status_code == 202, scope.text
    scoped = scope.json()
    assert len(scoped["draft"]) == 3
    assert scoped["summary"]
    assert scoped["clarifying_questions"] == []

    commit = client.post(f"/api/ticket-studio/sessions/{session_id}/commit")
    assert commit.status_code == 200, commit.text
    result = commit.json()
    # feature + capability + task, plus one auto-added integration-review capability
    # under the feature (which now has a child).
    assert result["created_count"] == 4
    assert len(result["created_ticket_ids"]) == 4
    assert result["root_ticket_id"] == milestone_id
    assert sum(result["breakdown"].values()) == result["created_count"]

    session_after = client.get(f"/api/ticket-studio/sessions/{session_id}").json()
    assert session_after["status"] == "committed"

    tickets = client.get("/api/tickets?workspace=loregarden&search=Ticket+Studio").json()
    assert any(t["title"] == "Ticket Studio" and t["work_item_type"] == "feature" for t in tickets)
    assert any(
        t["title"] == "Add ticket studio routes" and t["work_item_type"] == "task" for t in tickets
    )

    dup_commit = client.post(f"/api/ticket-studio/sessions/{session_id}/commit")
    assert dup_commit.status_code == 400


def test_ticket_studio_scope_surfaces_root_milestone_in_draft(client: TestClient, monkeypatch):
    monkeypatch.setenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", SCOPE_STUB)

    create = client.post(
        "/api/ticket-studio/sessions",
        json={
            "workspace_slug": "loregarden",
            "title": "Ticket Studio feature",
            "brief": "Scope the ticket studio MVP.",
        },
    )
    assert create.status_code == 200
    session_id = create.json()["id"]

    scope = client.post(f"/api/ticket-studio/sessions/{session_id}/scope")
    assert scope.status_code == 202, scope.text
    draft = scope.json()["draft"]
    # 3 model-proposed tickets + 1 milestone synthesized to give the root feature a legal parent
    assert len(draft) == 4
    milestone_item = next(item for item in draft if item["work_item_type"] == "milestone")
    assert milestone_item["title"] == "Ticket Studio feature"
    feature_item = next(item for item in draft if item["title"] == "Ticket Studio")
    assert feature_item["parent_ref"] == milestone_item["ref"]

    commit = client.post(f"/api/ticket-studio/sessions/{session_id}/commit")
    assert commit.status_code == 200, commit.text
    result = commit.json()
    # 3 draft tickets + 1 synthesized milestone parent, plus 2 auto-added
    # integration-review children (one under the milestone, one under the feature —
    # each now has a child).
    assert result["created_count"] == 6
    assert len(result["created_ticket_ids"]) == 6

    tickets = {
        t["id"]: t
        for t in client.get("/api/tickets?workspace=loregarden&search=Ticket+Studio").json()
    }
    feature = next(
        t
        for t in tickets.values()
        if t["title"] == "Ticket Studio" and t["work_item_type"] == "feature"
    )
    milestone = tickets[feature["parent_ticket_id"]]
    assert milestone["work_item_type"] == "milestone"
    assert milestone["title"] == "Ticket Studio feature"
    assert result["root_ticket_id"] == milestone["id"]
    assert result["breakdown"].get("milestone") == 1


def test_ticket_studio_scope_survives_large_json_payload(client: TestClient, monkeypatch):
    from loregarden.agents.cli_local_runners import local_invocation
    from loregarden.services import cli_agent_runner

    tickets = [
        {
            "ref": f"task-{i}",
            "work_item_type": "task",
            "parent_ref": None,
            "title": f"Task {i}: migrate subsystem component {i}",
            "description": "Detailed migration steps and constraints. " * 20,
            "acceptance_criteria": [f"Criterion {j} for task {i}" for j in range(5)],
            "priority": 2,
            "suggested_agent": "backend_implementer",
        }
        for i in range(60)
    ]
    payload = {
        "summary": "Large decomposition covering many independent migration tasks",
        "clarifying_questions": [],
        "tickets": tickets,
    }
    large_reply = "Here is the scoped breakdown:\n\n```json\n" + json.dumps(payload) + "\n```\n"
    # Sanity check the fixture actually exceeds the old blanket truncation cap.
    assert len(large_reply) > 12000

    class FakeStdout:
        """The pipe a scoper turn is now read from line by line."""

        def __init__(self, text: str) -> None:
            self._lines = text.splitlines(keepends=True)

        def readline(self) -> str:
            return self._lines.pop(0) if self._lines else ""

    class FakeProc:
        returncode = 0

        def __init__(self) -> None:
            self.stdout = FakeStdout(large_reply)
            self.stderr = None

        def poll(self):
            return 0 if not self.stdout._lines else None

        def communicate(self, timeout=None):
            rest = "".join(self.stdout._lines)
            self.stdout._lines = []
            return (rest.encode("utf-8"), b"")

        def kill(self):
            return None

    def fake_resolve(**kwargs):
        return local_invocation(
            agent_id=kwargs["agent_id"],
            skill_name=kwargs["skill_name"],
            prompt_file=kwargs["prompt_file"],
        )

    monkeypatch.setattr(cli_agent_runner, "build_triage_invocation", fake_resolve)
    monkeypatch.setattr(cli_agent_runner.subprocess, "Popen", lambda *args, **kwargs: FakeProc())
    monkeypatch.delenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", raising=False)

    create = client.post(
        "/api/ticket-studio/sessions",
        json={
            "workspace_slug": "loregarden",
            "title": "Large scope",
            "brief": "Decompose a big migration into many independent tasks.",
        },
    )
    assert create.status_code == 200
    session_id = create.json()["id"]

    scope = client.post(f"/api/ticket-studio/sessions/{session_id}/scope")
    assert scope.status_code == 202, scope.text
    draft = scope.json()["draft"]
    # Every model-proposed task survives the large payload...
    assert sum(1 for item in draft if item["work_item_type"] == "task") == 60
    # ...under one synthesized milestone → feature → capability spine, since a task may
    # not hang off a milestone directly.
    assert len(draft) == 63
    assert [item["work_item_type"] for item in draft[:3]] == ["milestone", "feature", "capability"]
    commit = client.post(f"/api/ticket-studio/sessions/{session_id}/commit")
    assert commit.status_code == 200, commit.text


def test_ticket_studio_clarify_then_scope(client: TestClient, monkeypatch):
    monkeypatch.setenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", CLARIFY_STUB)

    create = client.post(
        "/api/ticket-studio/sessions",
        json={
            "workspace_slug": "loregarden",
            "title": "Clarify flow",
            "brief": "Ambiguous feature brief.",
        },
    )
    session_id = create.json()["id"]

    clarify = client.post(f"/api/ticket-studio/sessions/{session_id}/clarify")
    assert clarify.status_code == 202, clarify.text
    body = clarify.json()
    assert len(body["clarifying_questions"]) == 2
    assert body["clarifying_resolved"] is False
    assert body["draft"] == []

    blocked = client.post(f"/api/ticket-studio/sessions/{session_id}/scope")
    assert blocked.status_code == 400

    saved = client.patch(
        f"/api/ticket-studio/sessions/{session_id}/clarifications",
        json={"answers": ["Yes, keep sessions.", "Manual commit only."]},
    )
    assert saved.status_code == 202
    assert saved.json()["clarifying_resolved"] is True

    monkeypatch.setenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", SCOPE_STUB)
    scope = client.post(f"/api/ticket-studio/sessions/{session_id}/scope")
    assert scope.status_code == 202, scope.text
    # 3 model-proposed tickets + 1 milestone synthesized for the parentless root feature
    assert len(scope.json()["draft"]) == 4


def _clarified_session(client: TestClient, title: str) -> str:
    create = client.post(
        "/api/ticket-studio/sessions",
        json={"workspace_slug": "loregarden", "title": title, "brief": "Ambiguous brief."},
    )
    session_id = create.json()["id"]
    client.post(f"/api/ticket-studio/sessions/{session_id}/clarify")
    return session_id


def test_saving_answers_hands_straight_back_to_the_scoper(client: TestClient, monkeypatch):
    """The operator answers; the scoper picks it up without another button press."""
    monkeypatch.setenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", CLARIFY_STUB)
    session_id = _clarified_session(client, "Auto-continue")

    monkeypatch.setenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", READY_STUB)
    saved = client.patch(
        f"/api/ticket-studio/sessions/{session_id}/clarifications",
        json={"answers": ["Yes, keep them.", "Manual only."]},
    )
    assert saved.status_code == 202, saved.text
    body = saved.json()

    # The scoper had nothing left to ask, so the round is closed out rather than left
    # on screen, and it says so.
    assert body["clarifying_questions"] == []
    assert body["clarifying_resolved"] is True
    assert "everything I need" in body["summary"]

    # The answers and the reply are both in the conversation, newest last.
    roles = [message["role"] for message in body["messages"]]
    assert roles[-2:] == ["user", "assistant"]
    answers_message = body["messages"][-2]["content"]
    assert "Yes, keep them." in answers_message
    assert "Should scope sessions persist after commit?" in answers_message

    # Generation is unblocked without a further round trip.
    monkeypatch.setenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", SCOPE_STUB)
    assert client.post(f"/api/ticket-studio/sessions/{session_id}/scope").status_code == 202


def test_a_follow_up_round_of_questions_starts_blank(client: TestClient, monkeypatch):
    """Answers used to carry over by position onto entirely different questions."""
    monkeypatch.setenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", CLARIFY_STUB)
    session_id = _clarified_session(client, "Second round")

    monkeypatch.setenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", SECOND_ROUND_STUB)
    saved = client.patch(
        f"/api/ticket-studio/sessions/{session_id}/clarifications",
        json={"answers": ["Yes, keep them.", "Manual only."]},
    )
    assert saved.status_code == 202, saved.text
    body = saved.json()

    assert body["clarifying_questions"] == [
        "Which environments get this first?",
        "Who approves the rollout?",
    ]
    assert body["clarifying_answers"] == ["", ""]
    assert body["clarifying_resolved"] is False

    # The first round's answers survive in the conversation rather than being dropped.
    assert any("Manual only." in message["content"] for message in body["messages"])


def test_a_repeated_question_keeps_its_answer(client: TestClient, monkeypatch):
    monkeypatch.setenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", CLARIFY_STUB)
    session_id = _clarified_session(client, "Same round again")

    # The stub replies with the very same questions, so the answers still apply.
    saved = client.patch(
        f"/api/ticket-studio/sessions/{session_id}/clarifications",
        json={"answers": ["Yes, keep them.", "Manual only."]},
    )
    assert saved.status_code == 202, saved.text
    assert saved.json()["clarifying_answers"] == ["Yes, keep them.", "Manual only."]
    assert saved.json()["clarifying_resolved"] is True


def test_ticket_studio_chat_applies_scope_from_stub(client: TestClient, monkeypatch):
    monkeypatch.setenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", SCOPE_STUB)

    create = client.post(
        "/api/ticket-studio/sessions",
        json={
            "workspace_slug": "loregarden",
            "title": "Chat scope test",
            "brief": "Feature brief",
        },
    )
    session_id = create.json()["id"]

    msg = client.post(
        f"/api/ticket-studio/sessions/{session_id}/messages",
        json={"content": "Please scope this into tickets"},
    )
    assert msg.status_code == 202, msg.text
    body = msg.json()
    assert len(body["messages"]) == 2
    assert body["messages"][-1]["display_content"]
    assert "```json" not in body["messages"][-1]["display_content"]
    assert len(body["draft"]) == 0


def test_ticket_studio_draft_validation(client: TestClient, monkeypatch):
    monkeypatch.setenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", SCOPE_STUB)

    create = client.post(
        "/api/ticket-studio/sessions",
        json={
            "workspace_slug": "loregarden",
            "title": "Invalid draft",
            "brief": "Test",
        },
    )
    session_id = create.json()["id"]
    client.post(f"/api/ticket-studio/sessions/{session_id}/scope")

    bad = client.patch(
        f"/api/ticket-studio/sessions/{session_id}/draft",
        json={
            "items": [
                {
                    "ref": "task-1",
                    "work_item_type": "task",
                    "parent_ref": None,
                    "title": "Orphan task",
                    "description": "",
                    "acceptance_criteria": [],
                    "priority": 3,
                    "suggested_agent": "",
                    "selected": True,
                }
            ]
        },
    )
    assert bad.status_code == 400


def test_ticket_studio_runtime_persists(client: TestClient):
    create = client.post(
        "/api/ticket-studio/sessions",
        json={
            "workspace_slug": "loregarden",
            "title": "Runtime test",
            "brief": "",
        },
    )
    session_id = create.json()["id"]

    res = client.patch(
        f"/api/ticket-studio/sessions/{session_id}/runtime",
        json={
            "cli_adapter": "lmstudio",
            "claude_model": "",
            "cursor_model": "",
            "lmstudio_base_url": "http://127.0.0.1:1234/v1",
            "lmstudio_model": "studio-model",
        },
    )
    assert res.status_code == 200
    assert res.json()["lmstudio_model"] == "studio-model"

    detail = client.get(f"/api/ticket-studio/sessions/{session_id}").json()
    assert detail["runtime"]["cli_adapter"] == "lmstudio"


def _draft_session(client: TestClient, title: str) -> str:
    create = client.post(
        "/api/ticket-studio/sessions",
        json={"workspace_slug": "loregarden", "title": title, "brief": "Feature brief"},
    )
    assert create.status_code == 200
    return create.json()["id"]


def test_scope_turn_does_not_run_on_the_request_thread(client: TestClient, monkeypatch):
    """The POST records the turn and hands off — it does not call the CLI inline.

    Patching the scheduler proves it: the old blocking endpoint held the request
    open for the length of a scope call, so a reload or a restart lost the work.
    """
    from unittest.mock import patch

    monkeypatch.setenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", SCOPE_STUB)
    session_id = _draft_session(client, "Async scope")

    with patch("loregarden.api.ticket_studio.schedule_studio_turn") as scheduled:
        res = client.post(f"/api/ticket-studio/sessions/{session_id}/scope")

    assert res.status_code == 202
    assert scheduled.call_count == 1
    body = res.json()
    assert body["run_status"] == "running"
    assert body["active_turn_id"]
    # Nothing was applied: the turn has not run.
    assert body["draft"] == []


def test_pending_turn_is_not_shown_as_a_message(client: TestClient, monkeypatch):
    from unittest.mock import patch

    monkeypatch.setenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", SCOPE_STUB)
    session_id = _draft_session(client, "Pending turn")

    with patch("loregarden.api.ticket_studio.schedule_studio_turn"):
        client.post(f"/api/ticket-studio/sessions/{session_id}/scope")

    detail = client.get(f"/api/ticket-studio/sessions/{session_id}").json()
    # The operator's turn is there; the empty assistant row in flight is not.
    assert [m["role"] for m in detail["messages"]] == ["user"]
    assert detail["run_status"] == "running"


def test_second_turn_rejected_while_one_is_in_flight(client: TestClient, monkeypatch):
    from unittest.mock import patch

    monkeypatch.setenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", SCOPE_STUB)
    session_id = _draft_session(client, "Busy session")

    with patch("loregarden.api.ticket_studio.schedule_studio_turn"):
        assert client.post(f"/api/ticket-studio/sessions/{session_id}/scope").status_code == 202
        clash = client.post(
            f"/api/ticket-studio/sessions/{session_id}/messages",
            json={"content": "and another thing"},
        )
    assert clash.status_code == 409
    assert "still working" in clash.json()["detail"]


def test_interrupted_studio_turn_is_settled_not_stranded(client: TestClient, monkeypatch):
    """A turn orphaned by a restart must fail loudly rather than block the session."""
    from unittest.mock import patch

    from loregarden.db.session import engine
    from loregarden.services.tickets.ticket_studio_run_service import fail_interrupted_studio_turns
    from sqlmodel import Session

    monkeypatch.setenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", SCOPE_STUB)
    session_id = _draft_session(client, "Interrupted")

    with patch("loregarden.api.ticket_studio.schedule_studio_turn"):
        client.post(f"/api/ticket-studio/sessions/{session_id}/scope")

    with Session(engine) as db:
        assert len(fail_interrupted_studio_turns(db)) == 1

    detail = client.get(f"/api/ticket-studio/sessions/{session_id}").json()
    assert detail["run_status"] == "idle"
    assert "interrupted" in detail["messages"][-1]["content"].lower()
    # And the session takes work again rather than staying wedged.
    assert client.post(f"/api/ticket-studio/sessions/{session_id}/scope").status_code == 202


def test_failed_turn_is_recorded_as_failed(client: TestClient, monkeypatch):
    from loregarden.services.tickets import ticket_studio_service

    def boom(*_args, **_kwargs):
        raise RuntimeError("model exploded")

    monkeypatch.delenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", raising=False)
    session_id = _draft_session(client, "Failing turn")
    monkeypatch.setattr(ticket_studio_service, "run_cli_agent_turn", boom)

    res = client.post(f"/api/ticket-studio/sessions/{session_id}/scope")
    assert res.status_code == 202
    body = res.json()
    # Settled, not stuck — and the failure reads in the thread.
    assert body["run_status"] == "idle"
    assert "unavailable" in body["messages"][-1]["content"]
    assert "model exploded" in body["messages"][-1]["content"]


def test_bootstrap_clarify_chains_scope_when_nothing_is_unclear(client: TestClient, monkeypatch):
    """New-session bootstrap: no questions means generate, without a second call.

    The chain used to live in the client, which awaited two blocking requests —
    a reload between them left the session on an empty draft forever.
    """
    monkeypatch.setenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", SCOPE_STUB)
    session_id = _draft_session(client, "Bootstrap")

    res = client.post(
        f"/api/ticket-studio/sessions/{session_id}/clarify", json={"auto_scope": True}
    )
    assert res.status_code == 202
    body = res.json()
    assert body["clarifying_questions"] == []
    # The scope turn ran off the back of the clarify turn: the draft is populated
    # (under the synthesized root the repair adds for a parentless session).
    titles = [item["title"] for item in body["draft"]]
    assert "Ticket Studio" in titles
    assert "Add ticket studio routes" in titles
    assert body["run_status"] == "idle"


def test_bootstrap_clarify_stops_when_the_scoper_has_questions(client: TestClient, monkeypatch):
    monkeypatch.setenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", CLARIFY_STUB)
    session_id = _draft_session(client, "Bootstrap with questions")

    body = client.post(
        f"/api/ticket-studio/sessions/{session_id}/clarify", json={"auto_scope": True}
    ).json()
    assert body["clarifying_questions"]
    # Questions are open, so nothing was generated over the top of them.
    assert body["draft"] == []


def test_ticket_studio_prompt_and_turn_grant_ticket_mcp(client: TestClient, monkeypatch):
    """Scoper turns must advertise and grant ticket MCP tools (create/update/list/get)."""
    from loregarden.db.session import engine
    from loregarden.mcp.tool_ids import TICKET_STUDIO_MCP_TOOLS, mcp_tool_values
    from loregarden.models.domain import TicketStudioSession, Workspace
    from loregarden.services.tickets import ticket_studio_service
    from loregarden.services.tickets.ticket_studio_service import (
        build_studio_prompt,
        invoke_ticket_studio_model,
    )
    from sqlmodel import Session, select

    captured: dict[str, object] = {}

    def fake_turn(profile, *, prompt, granted_tools=None, **_kwargs):
        captured["prompt"] = prompt
        captured["granted_tools"] = granted_tools
        return "ok"

    monkeypatch.delenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", raising=False)
    monkeypatch.setattr(ticket_studio_service, "run_cli_agent_turn", fake_turn)

    session_id = _draft_session(client, "MCP grant check")
    with Session(engine) as db:
        row = db.get(TicketStudioSession, session_id)
        workspace = db.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
        assert row is not None and workspace is not None
        prompt = build_studio_prompt(row, workspace, [], "hello", session=db, mode="chat")
        assert "## Loregarden MCP" in prompt
        assert "loregarden_create_ticket" in prompt
        assert "loregarden_update_ticket" in prompt
        invoke_ticket_studio_model(db, row, "hello", mode="chat")

    expected = mcp_tool_values(TICKET_STUDIO_MCP_TOOLS)
    assert captured["granted_tools"] == expected
    assert "loregarden_create_ticket" in captured["granted_tools"]


def test_stopping_a_studio_turn_unlocks_the_session(client: TestClient, monkeypatch):
    """A hung model call outlives the restart reaper — the panel needs an exit.

    Until this endpoint existed the only way out was restarting the server,
    because a `pending` row blocks every later turn on the session.
    """
    from unittest.mock import patch

    monkeypatch.setenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", SCOPE_STUB)
    session_id = _draft_session(client, "Hung session")

    with patch("loregarden.api.ticket_studio.schedule_studio_turn"):
        assert client.post(f"/api/ticket-studio/sessions/{session_id}/scope").status_code == 202
    assert client.get(f"/api/ticket-studio/sessions/{session_id}").json()["run_status"] != "idle"

    res = client.post(f"/api/ticket-studio/sessions/{session_id}/stop")
    assert res.status_code == 200
    body = res.json()
    assert body["run_status"] == "idle"

    # Unlocked only if the session takes work again — the 409 above is the proof
    # that a pending row would still be refusing it.
    assert client.post(f"/api/ticket-studio/sessions/{session_id}/scope").status_code == 202


def test_stopping_an_idle_studio_session_is_a_no_op(client: TestClient):
    """The recovery path must answer from whatever state the panel is showing."""
    session_id = _draft_session(client, "Quiet session")

    res = client.post(f"/api/ticket-studio/sessions/{session_id}/stop")
    assert res.status_code == 200
    assert res.json()["run_status"] == "idle"


def test_stopping_an_unknown_studio_session_is_a_404(client: TestClient):
    res = client.post("/api/ticket-studio/sessions/does-not-exist/stop")
    assert res.status_code == 404


def test_a_late_reply_does_not_resurrect_a_stopped_turn(client: TestClient, monkeypatch):
    """The model call is in-process and uninterruptible, so the reply lands late.

    Settling it then would undo the stop — and `apply_settled_turn` would rewrite
    the session's summary, questions and draft from a turn the operator ended.
    """
    from unittest.mock import patch

    from loregarden.services.tickets import ticket_studio_run_service
    from loregarden.services.tickets.ticket_studio_run_service import execute_studio_turn_background

    monkeypatch.setenv("LOREGARDEN_TICKET_STUDIO_STUB_RESPONSE", SCOPE_STUB)
    session_id = _draft_session(client, "Stopped mid-flight")

    with patch("loregarden.api.ticket_studio.schedule_studio_turn"):
        client.post(f"/api/ticket-studio/sessions/{session_id}/scope")
    turn_id = client.get(f"/api/ticket-studio/sessions/{session_id}").json()["active_turn_id"]
    assert turn_id

    # The operator stops while the model is still working...
    client.post(f"/api/ticket-studio/sessions/{session_id}/stop")
    stopped = client.get(f"/api/ticket-studio/sessions/{session_id}").json()
    assert stopped["run_status"] == "idle"
    assert stopped["draft"] == []

    # ...and the reply arrives afterwards.
    execute_studio_turn_background(turn_id)

    after = client.get(f"/api/ticket-studio/sessions/{session_id}").json()
    assert after["run_status"] == "idle"
    assert after["messages"][-1]["content"] == ticket_studio_run_service.CANCELLED_TURN_MESSAGE
    # The half that is not cosmetic: the scope was never applied.
    assert after["draft"] == []


def test_grilled_answers_survive_past_the_history_window(client: TestClient):
    """A long grill must not lose its first answers before scope is generated."""
    from loregarden.db.session import engine
    from loregarden.models.domain import TicketStudioMessage, TicketStudioSession, Workspace
    from loregarden.services.tickets.ticket_studio_service import (
        ANSWERS_MESSAGE_HEADER,
        MAX_STUDIO_HISTORY_MESSAGES,
        build_studio_prompt,
    )
    from sqlmodel import Session, select

    session_id = _draft_session(client, "Long grill")
    first_round = (
        f"{ANSWERS_MESSAGE_HEADER}\n- Who is it for?\n  Operators running unattended milestones"
    )
    history = [TicketStudioMessage(session_id=session_id, role="user", content=first_round)]
    history += [
        TicketStudioMessage(session_id=session_id, role="assistant", content=f"filler {index}")
        for index in range(MAX_STUDIO_HISTORY_MESSAGES)
    ]
    with Session(engine) as db:
        row = db.get(TicketStudioSession, session_id)
        workspace = db.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
        assert row is not None and workspace is not None
        prompt = build_studio_prompt(row, workspace, history, "go", session=db, mode="scope")
        # Rounds still inside the window are not repeated as settled decisions.
        recent = build_studio_prompt(row, workspace, history[:2], "go", session=db, mode="scope")

    assert "## Settled decisions" in prompt
    assert "Operators running unattended milestones" in prompt.split("## Conversation")[0]
    assert "## Settled decisions" not in recent


def test_create_session_refuses_a_blank_title_and_stores_trimmed_text(db_session):
    service = TicketStudioService(db_session)
    with pytest.raises(ValueError):
        service.create_session(TicketStudioSessionCreate(workspace_slug="loregarden", title="   "))

    created = service.create_session(
        TicketStudioSessionCreate(
            workspace_slug="loregarden", title="  Scope it  ", brief="  why  "
        )
    )
    assert (created.title, created.brief) == ("Scope it", "why")
    assert created.is_preview is False
    assert created.draft == []


def test_create_session_refuses_an_unknown_workspace(db_session):
    with pytest.raises(UnknownWorkspaceSlug):
        TicketStudioService(db_session).create_session(
            TicketStudioSessionCreate(workspace_slug="no-such-workspace", title="Scope it")
        )


def test_create_session_takes_a_parent_only_from_its_own_workspace(db_session):
    home = make_workspace(db_session, slug="loregarden")
    other = make_workspace(db_session, slug="elsewhere")
    foreign = make_ticket(db_session, workspace_id=other.id, title="Foreign milestone")
    own = make_ticket(db_session, workspace_id=home.id, title="Own milestone")
    service = TicketStudioService(db_session)

    for parent_id in (foreign.id, "no-such-ticket"):
        with pytest.raises(ValueError):
            service.create_session(
                TicketStudioSessionCreate(
                    workspace_slug="loregarden", title="Scope it", parent_ticket_id=parent_id
                )
            )

    created = service.create_session(
        TicketStudioSessionCreate(
            workspace_slug="loregarden", title="Scope it", parent_ticket_id=own.id
        )
    )
    assert created.parent_ticket_id == own.id


def test_create_session_preview_flag_alone_makes_a_preview(db_session):
    created = TicketStudioService(db_session).create_session(
        TicketStudioSessionCreate(workspace_slug="loregarden", title="Scope it", is_preview=True)
    )
    assert created.is_preview is True
    assert created.draft == []


def test_create_session_turns_imported_tickets_into_a_selected_preview_draft(db_session):
    imported = [
        {
            "external_id": "imp-a",
            "title": "First",
            "acceptance_criteria": ["a works"],
            "priority": 1,
        },
        {"title": "Second"},
    ]
    created = TicketStudioService(db_session).create_session(
        TicketStudioSessionCreate(
            workspace_slug="loregarden", title="Scope it", imported_tickets=imported
        )
    )

    assert created.is_preview is True
    assert created.imported_tickets == imported
    by_ref = {item.ref: item for item in created.draft}
    assert {"imp-a", "imported-1"} <= set(by_ref)
    assert all(item.selected for item in created.draft)
    first = by_ref["imp-a"]
    assert (first.title, first.acceptance_criteria, first.priority) == ("First", ["a works"], 1)
    assert by_ref["imported-1"].title == "Second"


def _studio_with_parent(db_session):
    home = make_workspace(db_session, slug="loregarden")
    own = make_ticket(db_session, workspace_id=home.id, title="Own milestone")
    service = TicketStudioService(db_session)
    created = service.create_session(
        TicketStudioSessionCreate(
            workspace_slug="loregarden", title="Scope it", brief="b", parent_ticket_id=own.id
        )
    )
    return service, created, home, own


def _stored(db_session, session_id) -> TicketStudioSession:
    with Session(db_session.get_bind()) as fresh:
        row = fresh.get(TicketStudioSession, session_id)
        fresh.expunge(row)
        return row


def test_update_session_saves_a_trimmed_title_and_brief_and_keeps_the_parent(db_session):
    service, created, _, own = _studio_with_parent(db_session)

    view = service.update_session(
        created.id, TicketStudioSessionUpdate(title="  Renamed  ", brief="  New brief  ")
    )

    assert (view.title, view.brief, view.parent_ticket_id) == ("Renamed", "New brief", own.id)
    assert view.updated_at > created.updated_at
    stored = _stored(db_session, created.id)
    assert (stored.title, stored.brief, stored.parent_ticket_id) == ("Renamed", "New brief", own.id)


def test_update_session_with_only_a_brief_keeps_the_title(db_session):
    service, created, _, _ = _studio_with_parent(db_session)

    view = service.update_session(created.id, TicketStudioSessionUpdate(brief="Only brief"))

    assert (view.title, view.brief) == ("Scope it", "Only brief")


def test_update_session_moves_and_clears_the_parent(db_session):
    service, created, home, _ = _studio_with_parent(db_session)
    other = make_ticket(db_session, workspace_id=home.id, title="Other milestone")

    moved = service.update_session(created.id, TicketStudioSessionUpdate(parent_ticket_id=other.id))
    assert moved.parent_ticket_id == other.id

    cleared = service.update_session(created.id, TicketStudioSessionUpdate(parent_ticket_id=""))
    assert cleared.parent_ticket_id is None
    assert _stored(db_session, created.id).parent_ticket_id is None


@pytest.mark.parametrize(
    "update",
    [
        TicketStudioSessionUpdate(title="   "),
        TicketStudioSessionUpdate(parent_ticket_id="no-such-ticket"),
        TicketStudioSessionUpdate(parent_ticket_id="FOREIGN"),
    ],
)
def test_update_session_refuses_a_bad_edit_and_changes_nothing(db_session, update):
    service, created, _, own = _studio_with_parent(db_session)
    if update.parent_ticket_id == "FOREIGN":
        other = make_workspace(db_session, slug="elsewhere")
        update.parent_ticket_id = make_ticket(db_session, workspace_id=other.id).id

    with pytest.raises(ValueError):
        service.update_session(created.id, update)

    stored = _stored(db_session, created.id)
    assert (stored.title, stored.parent_ticket_id) == ("Scope it", own.id)


def test_update_session_refuses_an_unknown_or_committed_session(db_session):
    service, created, _, _ = _studio_with_parent(db_session)
    with pytest.raises(ValueError):
        service.update_session("no-such-session", TicketStudioSessionUpdate(title="x"))

    row = db_session.get(TicketStudioSession, created.id)
    row.status = TicketStudioSessionStatus.COMMITTED
    db_session.add(row)
    db_session.commit()

    with pytest.raises(ValueError):
        service.update_session(created.id, TicketStudioSessionUpdate(title="Renamed"))
    assert _stored(db_session, created.id).title == "Scope it"
