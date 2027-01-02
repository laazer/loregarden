"""A chat's ticket plan: proposed by Baxter, reviewed and created by the operator.

Through the real paths: the MCP tool (`execute_tool`), the REST routes the
`ticket_plan` card calls, and real ticket rows. The one injected failure
interrupts `create_ticket` part way, the only way to observe a half-created plan.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from loregarden.mcp.tool_ids import AUTO_APPROVED_MCP_TOOLS, ORCHESTRATED_DENIED_MCP_TOOLS, McpTool
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import (
    BaxterChatSession,
    Ticket,
    TicketDependency,
    TicketPlan,
    TicketPlanStatus,
    WorkItemType,
)
from loregarden.services.baxter_chat_service import delete_chat_session
from loregarden.services.tickets import ticket_service as ticket_service_module
from loregarden.services.tickets.ticket_service import TicketService
from sqlmodel import Session, select

CHATS = "/api/workspaces/loregarden/baxter-chat/sessions"
TOOL = McpTool.PROPOSE_TICKET_PLAN.value


@pytest.fixture
def chat_id(client: TestClient) -> str:
    return client.post(CHATS, json={}).json()["id"]


def _item(ref: str, **fields) -> dict:
    fields.setdefault("work_item_type", "feature")
    fields.setdefault("title", f"Item {ref}")
    fields.setdefault("acceptance_criteria", ["It works."])
    return {"ref": ref, **fields}


TREE = [
    _item("m", work_item_type="milestone", title="Dark mode"),
    _item("api", parent_ref="m", acceptance_criteria=["GET /theme returns the theme"]),
    _item("ui", parent_ref="m", depends_on=["api"]),
]


def _propose(db_session: Session, chat_id: str, items=TREE, **extra) -> dict:
    raw = execute_tool(
        db_session,
        TOOL,
        {"chat_session_id": chat_id, "title": "Dark mode", "items": items, **extra},
    )
    return json.loads(raw)


def _milestone(db_session: Session) -> Ticket:
    return TicketService(db_session).create_ticket(
        workspace_slug="loregarden", title="Theming", work_item_type=WorkItemType.MILESTONE
    )


def _tickets(db_session: Session) -> list[Ticket]:
    db_session.expire_all()
    return list(db_session.exec(select(Ticket)).all())


# --- proposing ---------------------------------------------------------------------


def test_a_proposal_creates_no_ticket_and_returns_the_card_fence(db_session, chat_id):
    before = len(_tickets(db_session))

    proposed = _propose(db_session, chat_id)

    assert len(_tickets(db_session)) == before
    assert proposed["items"] == 3
    assert proposed["home_workspace"] == "loregarden"
    fence = proposed["show"]
    assert fence.startswith("```loregarden\n") and fence.endswith("\n```")
    assert json.loads(fence.split("\n")[1]) == {
        "primitive": "ticket_plan",
        "plan_id": proposed["plan_id"],
    }


def test_an_item_naming_no_workspace_is_stored_in_the_one_it_will_be_created_in(
    db_session, chat_id
):
    items = [*TREE, _item("i", work_item_type="initiative", title="Polish")]
    proposed = _propose(db_session, chat_id, items=items)

    plan = db_session.get(TicketPlan, proposed["plan_id"])
    stored = {item["ref"]: item.get("workspace_slug", "") for item in json.loads(plan.draft_json)}
    assert stored == {"m": "loregarden", "api": "loregarden", "ui": "loregarden", "i": ""}


def test_the_tool_is_auto_approved_and_kept_from_pipeline_stages():
    assert McpTool.PROPOSE_TICKET_PLAN in AUTO_APPROVED_MCP_TOOLS
    assert McpTool.PROPOSE_TICKET_PLAN in ORCHESTRATED_DENIED_MCP_TOOLS


def test_an_invalid_proposal_is_refused_naming_every_problem(db_session, chat_id):
    items = [
        _item("m", work_item_type="milestone"),
        # A task cannot sit directly under a milestone.
        _item("t", work_item_type="task", parent_ref="m"),
        _item("a", parent_ref="m", depends_on=["ghost"]),
        _item("b", parent_ref="m", workspace_slug="no-such-workspace"),
        _item("c", parent_ref="m", acceptance_criteria=[f"criterion {n}" for n in range(13)]),
    ]

    with pytest.raises(ValueError) as refused:
        _propose(db_session, chat_id, items=items)

    message = str(refused.value)
    for named in ("t (task)", "'ghost'", "no-such-workspace", "13 acceptance criteria"):
        assert named in message
    assert db_session.exec(select(TicketPlan)).all() == []


def test_an_edge_to_a_ticket_that_does_not_exist_is_refused(db_session, chat_id):
    items = [*TREE[:2], _item("ui", parent_ref="m", depends_on=["lg-nothing-here-999"])]

    with pytest.raises(ValueError, match="lg-nothing-here-999"):
        _propose(db_session, chat_id, items=items)


def test_a_new_proposal_supersedes_the_chats_earlier_draft(db_session, chat_id):
    first = _propose(db_session, chat_id)

    second = _propose(db_session, chat_id)

    assert second["superseded_plan_ids"] == [first["plan_id"]]
    db_session.expire_all()
    assert db_session.get(TicketPlan, first["plan_id"]).status == TicketPlanStatus.SUPERSEDED
    assert db_session.get(TicketPlan, second["plan_id"]).status == TicketPlanStatus.DRAFT


def test_a_proposal_names_an_unknown_chat(db_session):
    with pytest.raises(ValueError, match="Chat session not found"):
        _propose(db_session, "no-such-chat")


def test_a_plan_under_a_parent_ticket_lands_in_its_workspace(db_session, chat_id):
    parent = _milestone(db_session)
    items = [_item("api"), _item("ui", depends_on=["api"])]

    proposed = _propose(db_session, chat_id, items=items, parent_ticket=parent.external_id)

    plan = db_session.get(TicketPlan, proposed["plan_id"])
    assert plan.parent_ticket_id == parent.id


# --- reading and editing over REST --------------------------------------------------


def test_the_card_reads_the_plan(client, db_session, chat_id):
    plan_id = _propose(db_session, chat_id)["plan_id"]

    view = client.get(f"/api/ticket-plans/{plan_id}")

    assert view.status_code == 200, view.text
    body = view.json()
    assert body["status"] == "draft"
    assert [item["ref"] for item in body["draft"]] == ["m", "api", "ui"]
    assert body["plan_workspaces"][0] == "loregarden"
    assert body["commit_ledger"]["items"] == {}


def test_an_unknown_plan_is_a_404(client):
    assert client.get("/api/ticket-plans/nope").status_code == 404


def test_the_operator_edits_and_deselects_items(client, db_session, chat_id):
    plan_id = _propose(db_session, chat_id)["plan_id"]
    draft = client.get(f"/api/ticket-plans/{plan_id}").json()["draft"]
    draft[1]["title"] = "Theme API"
    draft[2]["selected"] = False

    saved = client.patch(f"/api/ticket-plans/{plan_id}/draft", json={"items": draft})

    assert saved.status_code == 200, saved.text
    assert saved.json()["draft"][1]["title"] == "Theme API"
    assert saved.json()["draft"][2]["selected"] is False


def test_an_edit_that_breaks_the_draft_is_a_422_listing_why(client, db_session, chat_id):
    plan_id = _propose(db_session, chat_id)["plan_id"]
    draft = client.get(f"/api/ticket-plans/{plan_id}").json()["draft"]
    draft[2]["depends_on"] = ["ui"]

    refused = client.patch(f"/api/ticket-plans/{plan_id}/draft", json={"items": draft})

    assert refused.status_code == 422
    assert "ui: depends_on names itself" in refused.json()["detail"]


# --- creating -------------------------------------------------------------------------


def test_create_makes_the_selected_tree_with_its_edges(client, db_session, chat_id):
    plan_id = _propose(db_session, chat_id)["plan_id"]
    before = {ticket.id for ticket in _tickets(db_session)}

    created = client.post(f"/api/ticket-plans/{plan_id}/commit")

    assert created.status_code == 200, created.text
    new = [ticket for ticket in _tickets(db_session) if ticket.id not in before]
    by_title = {ticket.title: ticket for ticket in new}
    assert {"Dark mode", "Item api", "Item ui"} <= set(by_title)
    assert by_title["Item api"].parent_ticket_id == by_title["Dark mode"].id
    edges = db_session.exec(select(TicketDependency)).all()
    assert any(
        edge.ticket_id == by_title["Item ui"].id
        and edge.depends_on_ticket_id == by_title["Item api"].id
        for edge in edges
    )
    view = client.get(f"/api/ticket-plans/{plan_id}").json()
    assert view["status"] == "committed"
    assert set(view["commit_ledger"]["items"]) == {"m", "api", "ui"}
    assert created.json()["root_ticket_id"] == by_title["Dark mode"].id


def test_a_deselected_item_and_its_documents_are_not_created(client, db_session, chat_id):
    documents = [
        {"ref": "d1", "ticket_ref": "ui", "kind": "design", "title": "UI notes", "summary": "x"}
    ]
    plan_id = _propose(db_session, chat_id, documents=documents)["plan_id"]
    draft = client.get(f"/api/ticket-plans/{plan_id}").json()["draft"]
    draft[2]["selected"] = False
    client.patch(f"/api/ticket-plans/{plan_id}/draft", json={"items": draft})

    created = client.post(f"/api/ticket-plans/{plan_id}/commit")

    assert created.status_code == 200, created.text
    titles = {ticket.title for ticket in _tickets(db_session)}
    assert "Item api" in titles and "Item ui" not in titles


def test_a_deselected_edge_target_is_refused_at_create(client, db_session, chat_id):
    plan_id = _propose(db_session, chat_id)["plan_id"]
    draft = client.get(f"/api/ticket-plans/{plan_id}").json()["draft"]
    draft[1]["selected"] = False  # `ui` waits for it
    client.patch(f"/api/ticket-plans/{plan_id}/draft", json={"items": draft})
    before = len(_tickets(db_session))

    refused = client.post(f"/api/ticket-plans/{plan_id}/commit")

    assert refused.status_code == 400
    assert "not selected" in refused.json()["detail"]
    assert len(_tickets(db_session)) == before


def test_a_created_plan_cannot_be_edited_or_created_again(client, db_session, chat_id):
    plan_id = _propose(db_session, chat_id)["plan_id"]
    client.post(f"/api/ticket-plans/{plan_id}/commit")
    draft = client.get(f"/api/ticket-plans/{plan_id}").json()["draft"]

    assert client.post(f"/api/ticket-plans/{plan_id}/commit").status_code == 409
    assert (
        client.patch(f"/api/ticket-plans/{plan_id}/draft", json={"items": draft}).status_code == 409
    )


def test_an_interrupted_create_resumes_without_creating_anything_twice(
    client, db_session, chat_id, monkeypatch
):
    plan_id = _propose(db_session, chat_id)["plan_id"]
    real = ticket_service_module.TicketService.create_ticket
    calls = {"n": 0}

    def interrupted(self, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] > 2:
            raise ValueError("commit interrupted")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(ticket_service_module.TicketService, "create_ticket", interrupted)
    stopped = client.post(f"/api/ticket-plans/{plan_id}/commit")
    monkeypatch.undo()

    assert stopped.status_code == 400
    half = client.get(f"/api/ticket-plans/{plan_id}").json()
    assert half["status"] == "draft"
    assert len(half["commit_ledger"]["items"]) == 2
    # A newer proposal must not strand a half-created plan.
    _propose(db_session, chat_id)
    db_session.expire_all()
    assert db_session.get(TicketPlan, plan_id).status == TicketPlanStatus.DRAFT

    resumed = client.post(f"/api/ticket-plans/{plan_id}/commit")

    assert resumed.status_code == 200, resumed.text
    titles = [ticket.title for ticket in _tickets(db_session)]
    assert titles.count("Item api") == 1 and titles.count("Item ui") == 1


# --- what other deletes owe a plan ----------------------------------------------------


def test_deleting_the_chat_deletes_its_plans(db_session, chat_id):
    plan_id = _propose(db_session, chat_id)["plan_id"]

    delete_chat_session(db_session, db_session.get(BaxterChatSession, chat_id))

    db_session.expire_all()
    assert db_session.get(TicketPlan, plan_id) is None


def test_deleting_the_parent_ticket_keeps_the_plan_without_it(db_session, chat_id):
    parent = _milestone(db_session)
    plan_id = _propose(db_session, chat_id, items=[_item("api")], parent_ticket=parent.id)[
        "plan_id"
    ]

    TicketService(db_session).delete_ticket(parent.id)

    db_session.expire_all()
    plan = db_session.get(TicketPlan, plan_id)
    assert plan is not None and plan.parent_ticket_id is None
