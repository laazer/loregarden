"""REST + MCP surface for ticket dependency management."""

from __future__ import annotations

import json
from unittest import mock

import pytest
from loregarden.mcp.tools import execute_tool, normalize_tool_arguments, tool_names
from loregarden.models.domain import Ticket, TicketDependency, WorkItemType, Workspace
from loregarden.services.dependency_readiness import unmet_prerequisites_for_start
from loregarden.services.tickets.ticket_service import TicketService
from loregarden.testing.factories import DEFAULT_CRITERIA
from sqlmodel import select


def _ws(session) -> Workspace:
    return session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()


def _milestone(session) -> Ticket:
    ws = _ws(session)
    return session.exec(
        select(Ticket).where(
            Ticket.workspace_id == ws.id, Ticket.work_item_type == WorkItemType.MILESTONE
        )
    ).first()


def _feature(session, title: str) -> Ticket:
    return TicketService(session).create_ticket(
        workspace_slug="loregarden",
        title=title,
        work_item_type=WorkItemType.FEATURE,
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=_milestone(session).id,
    )


# --- REST ------------------------------------------------------------------


def test_add_and_remove_dependency_via_api(client, db_session):
    a = _feature(db_session, "Dep A")
    b = _feature(db_session, "Dep B")

    resp = client.post(f"/api/tickets/{a.id}/dependencies", json={"depends_on": b.external_id})
    assert resp.status_code == 200, resp.text
    detail = resp.json()
    assert [d["id"] for d in detail["dependencies"]] == [b.id]

    # The prerequisite sees A as a dependent.
    b_detail = client.get(f"/api/tickets/{b.id}").json()
    assert [d["id"] for d in b_detail["dependents"]] == [a.id]

    removed = client.delete(f"/api/tickets/{a.id}/dependencies/{b.id}")
    assert removed.status_code == 200
    assert removed.json()["dependencies"] == []


def test_reading_a_ticket_works_out_its_unmet_prerequisites_once(client, db_session):
    """Each pass asks git about every done prerequisite. The detail view needs
    both the unmet and the still-holding lists, and used to ask twice."""
    a = _feature(db_session, "Dep once A")
    b = _feature(db_session, "Dep once B")
    assert (
        client.post(
            f"/api/tickets/{a.id}/dependencies", json={"depends_on": b.external_id}
        ).status_code
        == 200
    )

    with mock.patch(
        "loregarden.services.dependency_hold.unmet_prerequisites_for_start",
        wraps=unmet_prerequisites_for_start,
    ) as asked:
        detail = client.get(f"/api/tickets/{a.id}").json()

    assert asked.call_count == 1
    assert [d["id"] for d in detail["dependencies"]] == [b.id]
    assert detail["dependencies"][0]["unmet_reason"] == "not_done"


def test_api_rejects_dependency_on_parent_with_400(client, db_session):
    parent = _feature(db_session, "Parent Feature")
    child = TicketService(db_session).create_ticket(
        workspace_slug="loregarden",
        title="Child cap",
        work_item_type=WorkItemType.CAPABILITY,
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=parent.id,
    )
    resp = client.post(f"/api/tickets/{child.id}/dependencies", json={"depends_on": parent.id})
    assert resp.status_code == 400, resp.text
    assert "ancestor" in resp.json()["detail"]


def test_mcp_link_dependency_rejects_parent(client, db_session):
    parent = _feature(db_session, "MCP Parent")
    child = TicketService(db_session).create_ticket(
        workspace_slug="loregarden",
        title="MCP Child",
        work_item_type=WorkItemType.CAPABILITY,
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=parent.id,
    )
    with pytest.raises(ValueError, match="ancestor"):
        _call(
            db_session,
            "loregarden_link_dependency",
            {"ticket_id": child.id, "depends_on": parent.id},
        )


def test_api_rejects_dependency_cycle_with_409(client, db_session):
    a = _feature(db_session, "Cycle A")
    b = _feature(db_session, "Cycle B")
    assert (
        client.post(f"/api/tickets/{a.id}/dependencies", json={"depends_on": b.id}).status_code
        == 200
    )
    conflict = client.post(f"/api/tickets/{b.id}/dependencies", json={"depends_on": a.id})
    assert conflict.status_code == 409


def test_api_missing_prerequisite_is_an_error(client, db_session):
    a = _feature(db_session, "Solo")
    resp = client.post(f"/api/tickets/{a.id}/dependencies", json={"depends_on": "no-such-ticket"})
    assert resp.status_code == 404


def test_api_removes_a_prerequisite_named_by_external_ids(client, db_session):
    """The route took `depends_on_id` raw: an external id matched no edge, and
    the 200 it answered claimed a removal that never happened."""
    a = _feature(db_session, "Ext unlink A")
    b = _feature(db_session, "Ext unlink B")
    client.post(f"/api/tickets/{a.id}/dependencies", json={"depends_on": b.id})

    removed = client.delete(f"/api/tickets/{a.external_id}/dependencies/{b.external_id}")

    assert removed.status_code == 200, removed.text
    assert removed.json()["dependencies"] == []
    assert db_session.exec(select(TicketDependency)).all() == []


def test_an_edge_records_who_drew_it_by_transport(client, db_session):
    a = _feature(db_session, "Author A")
    b = _feature(db_session, "Author B")
    c = _feature(db_session, "Author C")
    client.post(f"/api/tickets/{a.id}/dependencies", json={"depends_on": b.id})
    _call(db_session, "loregarden_link_dependency", {"ticket_id": a.id, "depends_on": c.id})

    authors = {
        edge.depends_on_ticket_id: edge.created_by
        for edge in db_session.exec(select(TicketDependency)).all()
    }
    assert authors == {b.id: "user", c.id: "agent"}


# --- MCP -------------------------------------------------------------------


def _call(session, name: str, args: dict) -> dict:
    return json.loads(execute_tool(session, name, normalize_tool_arguments(name, args)))


def test_dependency_tools_are_registered():
    assert "loregarden_link_dependency" in tool_names()
    assert "loregarden_unlink_dependency" in tool_names()


def test_mcp_link_and_unlink_dependency(client, db_session):
    a = _feature(db_session, "MCP Dep A")
    b = _feature(db_session, "MCP Dep B")

    linked = _call(
        db_session,
        "loregarden_link_dependency",
        {"ticket_id": a.external_id, "depends_on": b.external_id},
    )
    assert [d["id"] for d in linked["depends_on"]] == [b.id]

    unlinked = _call(
        db_session,
        "loregarden_unlink_dependency",
        {"ticket_id": a.external_id, "depends_on": b.external_id},
    )
    assert unlinked["depends_on"] == []


def test_mcp_link_dependency_rejects_cycle(client, db_session):
    a = _feature(db_session, "MCP Cycle A")
    b = _feature(db_session, "MCP Cycle B")
    _call(db_session, "loregarden_link_dependency", {"ticket_id": a.id, "depends_on": b.id})
    with pytest.raises(ValueError):
        _call(db_session, "loregarden_link_dependency", {"ticket_id": b.id, "depends_on": a.id})
