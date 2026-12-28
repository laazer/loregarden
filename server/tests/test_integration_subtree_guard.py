"""ORM before_flush guard enforcing single-workspace integration-point subtrees (AC9 + AC8).

Covers every refusal path (a)-(e), whole-subtree moves, initiatives, error message
contract, rollback cleanliness, hot-path zero-walk guarantee, and edge cases.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from loregarden.mcp.tools import execute_tool, normalize_tool_arguments
from loregarden.models.domain import Ticket, TicketState, WorkItemType, Workspace
from sqlalchemy import event, text
from sqlmodel import Session, select


def _workspaces(session: Session) -> tuple[Workspace, Workspace]:
    ws_a = session.exec(select(Workspace).where(Workspace.slug == "alpha")).first()
    if ws_a is None:
        ws_a = Workspace(slug="alpha", name="Alpha", repo_path="/tmp/alpha")
        session.add(ws_a)
    ws_b = session.exec(select(Workspace).where(Workspace.slug == "beta")).first()
    if ws_b is None:
        ws_b = Workspace(slug="beta", name="Beta", repo_path="/tmp/beta")
        session.add(ws_b)
    session.commit()
    session.refresh(ws_a)
    session.refresh(ws_b)
    return ws_a, ws_b


def _make_ticket(
    session: Session,
    *,
    external_id: str,
    workspace: Workspace | None,
    work_item_type: WorkItemType = WorkItemType.FEATURE,
    parent: Ticket | None = None,
    is_integration_point: bool = False,
) -> Ticket:
    ticket = Ticket(
        external_id=external_id,
        workspace_id=workspace.id if workspace is not None else None,
        title=external_id,
        state=TicketState.BACKLOG,
        work_item_type=work_item_type,
        parent_ticket_id=parent.id if parent is not None else None,
        is_integration_point=is_integration_point,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def _assert_guard_error(
    exc: ValueError,
    *,
    integration_point: Ticket,
    offender: Ticket,
    slug_a: str = "alpha",
    slug_b: str = "beta",
) -> None:
    """AC9: error is a ValueError subclass naming the integration point, offender, and both slugs."""
    assert type(exc) is not ValueError, "Guard must raise a dedicated ValueError subclass"
    msg = str(exc)
    assert integration_point.external_id in msg or integration_point.id in msg
    assert offender.external_id in msg or offender.id in msg
    assert slug_a in msg
    assert slug_b in msg


# ---- AC9(a): creating a ticket under an integration point or its descendant ----


def test_refuses_creating_child_directly_under_cross_workspace_integration_point(
    db_session: Session,
):
    """AC9(a): creating a ws-B ticket directly under a ws-A integration point is refused."""
    ws_a, ws_b = _workspaces(db_session)
    ip = _make_ticket(
        db_session,
        external_id="alpha-ip-1",
        workspace=ws_a,
        work_item_type=WorkItemType.MILESTONE,
        is_integration_point=True,
    )
    offender = Ticket(
        external_id="beta-child-1",
        workspace_id=ws_b.id,
        title="Cross-workspace child",
        work_item_type=WorkItemType.FEATURE,
        parent_ticket_id=ip.id,
    )
    db_session.add(offender)

    with pytest.raises(ValueError) as exc_info:
        db_session.flush()

    _assert_guard_error(exc_info.value, integration_point=ip, offender=offender)
    db_session.rollback()
    assert (
        db_session.exec(select(Ticket).where(Ticket.external_id == "beta-child-1")).first() is None
    )


def test_refuses_creating_child_under_deep_descendant_of_integration_point(db_session: Session):
    """AC9(a): creating a ws-B ticket under a descendant of a ws-A integration point is refused."""
    ws_a, ws_b = _workspaces(db_session)
    ip = _make_ticket(
        db_session,
        external_id="alpha-ip-deep",
        workspace=ws_a,
        work_item_type=WorkItemType.MILESTONE,
        is_integration_point=True,
    )
    mid = _make_ticket(
        db_session,
        external_id="alpha-mid",
        workspace=ws_a,
        work_item_type=WorkItemType.FEATURE,
        parent=ip,
    )
    offender = Ticket(
        external_id="beta-grandchild",
        workspace_id=ws_b.id,
        title="Cross-workspace grandchild",
        work_item_type=WorkItemType.TASK,
        parent_ticket_id=mid.id,
    )
    db_session.add(offender)

    with pytest.raises(ValueError) as exc_info:
        db_session.flush()

    _assert_guard_error(exc_info.value, integration_point=ip, offender=offender)
    db_session.rollback()
    assert (
        db_session.exec(select(Ticket).where(Ticket.external_id == "beta-grandchild")).first()
        is None
    )


# ---- AC9(b): reparenting a ticket under a cross-workspace integration point ----


def test_refuses_reparenting_ticket_under_cross_workspace_integration_point(db_session: Session):
    """AC9(b): reparenting an existing ws-B ticket under a ws-A integration point is refused."""
    ws_a, ws_b = _workspaces(db_session)
    ip = _make_ticket(
        db_session,
        external_id="alpha-ip-reparent",
        workspace=ws_a,
        work_item_type=WorkItemType.MILESTONE,
        is_integration_point=True,
    )
    offender = _make_ticket(
        db_session,
        external_id="beta-existing",
        workspace=ws_b,
        work_item_type=WorkItemType.FEATURE,
    )
    offender.parent_ticket_id = ip.id
    db_session.add(offender)

    with pytest.raises(ValueError) as exc_info:
        db_session.flush()

    _assert_guard_error(exc_info.value, integration_point=ip, offender=offender)
    db_session.rollback()
    db_session.refresh(offender)
    assert offender.parent_ticket_id is None


# ---- AC9(c): moving a single descendant's workspace away ----


def test_refuses_moving_single_descendant_workspace_away(db_session: Session):
    """AC9(c): moving one descendant's workspace_id away from its integration point is refused."""
    ws_a, ws_b = _workspaces(db_session)
    ip = _make_ticket(
        db_session,
        external_id="alpha-ip-move-child",
        workspace=ws_a,
        work_item_type=WorkItemType.MILESTONE,
        is_integration_point=True,
    )
    child = _make_ticket(
        db_session,
        external_id="alpha-child-leaving",
        workspace=ws_a,
        work_item_type=WorkItemType.FEATURE,
        parent=ip,
    )
    child.workspace_id = ws_b.id
    db_session.add(child)

    with pytest.raises(ValueError) as exc_info:
        db_session.flush()

    _assert_guard_error(exc_info.value, integration_point=ip, offender=child)
    db_session.rollback()
    db_session.refresh(child)
    assert child.workspace_id == ws_a.id


# ---- AC9(d): flagging an already-spanning tree ----


def test_refuses_flagging_integration_point_on_already_spanning_subtree(db_session: Session):
    """AC9(d): setting is_integration_point=True on a tree that spans workspaces is refused."""
    ws_a, ws_b = _workspaces(db_session)
    root = _make_ticket(
        db_session,
        external_id="alpha-unflagged-root",
        workspace=ws_a,
        work_item_type=WorkItemType.MILESTONE,
        is_integration_point=False,
    )
    offender = _make_ticket(
        db_session,
        external_id="beta-nested-offender",
        workspace=ws_b,
        work_item_type=WorkItemType.FEATURE,
        parent=root,
    )

    root.is_integration_point = True
    db_session.add(root)

    with pytest.raises(ValueError) as exc_info:
        db_session.flush()

    _assert_guard_error(exc_info.value, integration_point=root, offender=offender)
    db_session.rollback()
    db_session.refresh(root)
    assert root.is_integration_point is False


# ---- AC9(e): moving the integration point itself while a descendant stays ----


def test_refuses_moving_integration_point_while_descendant_stays(db_session: Session):
    """AC9(e): changing the integration point's workspace_id while a child stays is refused."""
    ws_a, ws_b = _workspaces(db_session)
    ip = _make_ticket(
        db_session,
        external_id="alpha-ip-leaving",
        workspace=ws_a,
        work_item_type=WorkItemType.MILESTONE,
        is_integration_point=True,
    )
    child = _make_ticket(
        db_session,
        external_id="alpha-child-staying",
        workspace=ws_a,
        work_item_type=WorkItemType.FEATURE,
        parent=ip,
    )

    ip.workspace_id = ws_b.id
    db_session.add(ip)

    with pytest.raises(ValueError) as exc_info:
        db_session.flush()

    _assert_guard_error(exc_info.value, integration_point=ip, offender=child)
    db_session.rollback()
    db_session.refresh(ip)
    assert ip.workspace_id == ws_a.id


# ---- Allowed paths: whole-subtree move, initiatives, non-IP trees, unrelated edits ----


def test_moving_whole_integration_point_subtree_in_one_flush_passes(db_session: Session):
    """AC9: moving an integration point and every descendant together in one flush succeeds."""
    ws_a, ws_b = _workspaces(db_session)
    ip = _make_ticket(
        db_session,
        external_id="alpha-ip-whole",
        workspace=ws_a,
        work_item_type=WorkItemType.MILESTONE,
        is_integration_point=True,
    )
    child = _make_ticket(
        db_session,
        external_id="alpha-child-whole",
        workspace=ws_a,
        work_item_type=WorkItemType.FEATURE,
        parent=ip,
    )
    grandchild = _make_ticket(
        db_session,
        external_id="alpha-grandchild-whole",
        workspace=ws_a,
        work_item_type=WorkItemType.TASK,
        parent=child,
    )

    for node in (ip, child, grandchild):
        node.workspace_id = ws_b.id
        db_session.add(node)
    db_session.commit()

    for node in (ip, child, grandchild):
        db_session.refresh(node)
        assert node.workspace_id == ws_b.id


def test_mcp_move_ticket_workspace_of_integration_point_subtree_passes(db_session: Session):
    """AC9: MCP loregarden_move_ticket_workspace moves a whole integration-point subtree cleanly."""
    ws_a, ws_b = _workspaces(db_session)
    ip = _make_ticket(
        db_session,
        external_id="alpha-ip-mcp-move",
        workspace=ws_a,
        work_item_type=WorkItemType.MILESTONE,
        is_integration_point=True,
    )
    child = _make_ticket(
        db_session,
        external_id="alpha-child-mcp-move",
        workspace=ws_a,
        work_item_type=WorkItemType.FEATURE,
        parent=ip,
    )

    result = json.loads(
        execute_tool(
            db_session,
            "loregarden_move_ticket_workspace",
            normalize_tool_arguments(
                "loregarden_move_ticket_workspace",
                {"ticket_id": ip.external_id, "workspace_slug": ws_b.slug},
            ),
        )
    )
    assert result["workspace_slug"] == ws_b.slug
    db_session.refresh(ip)
    db_session.refresh(child)
    assert (ip.workspace_id, child.workspace_id) == (ws_b.id, ws_b.id)


def test_initiatives_as_parent_or_ancestor_never_trip_guard(db_session: Session):
    """AC9: initiatives (workspace_id NULL) may own integration points in different workspaces."""
    ws_a, ws_b = _workspaces(db_session)
    initiative = _make_ticket(
        db_session,
        external_id="init-cross-ws",
        workspace=None,
        work_item_type=WorkItemType.INITIATIVE,
    )
    ip_a = _make_ticket(
        db_session,
        external_id="alpha-under-init",
        workspace=ws_a,
        work_item_type=WorkItemType.MILESTONE,
        parent=initiative,
        is_integration_point=True,
    )
    ip_b = _make_ticket(
        db_session,
        external_id="beta-under-init",
        workspace=ws_b,
        work_item_type=WorkItemType.MILESTONE,
        parent=initiative,
        is_integration_point=True,
    )
    child_a = _make_ticket(
        db_session,
        external_id="alpha-leaf-under-init",
        workspace=ws_a,
        work_item_type=WorkItemType.FEATURE,
        parent=ip_a,
    )
    child_b = _make_ticket(
        db_session,
        external_id="beta-leaf-under-init",
        workspace=ws_b,
        work_item_type=WorkItemType.FEATURE,
        parent=ip_b,
    )
    assert (child_a.workspace_id, child_b.workspace_id) == (ws_a.id, ws_b.id)


def test_unrelated_edit_does_no_tree_walk_and_survives_already_spanning_tree(db_session: Session):
    """AC9: a flush with no parent/workspace/flag change does no tree walk and is not refused
    even on a ticket inside an already-spanning tree (seeded via raw SQL).
    """
    ws_a, ws_b = _workspaces(db_session)
    ip = _make_ticket(
        db_session,
        external_id="alpha-ip-preexisting",
        workspace=ws_a,
        work_item_type=WorkItemType.MILESTONE,
        is_integration_point=True,
    )
    child = _make_ticket(
        db_session,
        external_id="alpha-child-preexisting",
        workspace=ws_a,
        work_item_type=WorkItemType.FEATURE,
        parent=ip,
    )
    # Bypass ORM via raw SQL to simulate a pre-existing cross-workspace tree
    db_session.execute(
        text("UPDATE tickets SET workspace_id = :ws WHERE id = :id"),
        {"ws": ws_b.id, "id": child.id},
    )
    db_session.commit()
    db_session.refresh(child)

    select_statements: list[str] = []

    def _capture_select(_conn, _cursor, statement: str, *_rest) -> None:
        if statement.lstrip().upper().startswith("SELECT") and "tickets" in statement.lower():
            select_statements.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", _capture_select)
    try:
        child.title = "Unrelated title edit"
        db_session.add(child)
        db_session.flush()
    finally:
        event.remove(engine, "before_cursor_execute", _capture_select)

    db_session.commit()
    db_session.refresh(child)
    assert child.title == "Unrelated title edit"
    assert select_statements == [], (
        f"Unexpected tree-walk SELECTs during unrelated flush: {select_statements}"
    )


# ---- Break-pass edge cases ----


def test_refuses_new_integration_point_and_cross_workspace_child_in_same_flush(db_session: Session):
    """Break pass (AC9): adding an IP and a cross-workspace child in ONE flush must be refused.

    Kills an implementation that only queries DB rows for children/ancestors and ignores
    pending objects in `session.new`.
    """
    ws_a, ws_b = _workspaces(db_session)
    ip = Ticket(
        external_id="alpha-ip-same-flush",
        workspace_id=ws_a.id,
        title="New IP",
        work_item_type=WorkItemType.MILESTONE,
        is_integration_point=True,
    )
    child = Ticket(
        external_id="beta-child-same-flush",
        workspace_id=ws_b.id,
        title="New cross-ws child",
        work_item_type=WorkItemType.FEATURE,
        parent_ticket_id=ip.id,
    )
    db_session.add_all([ip, child])

    with pytest.raises(ValueError) as exc_info:
        db_session.flush()

    _assert_guard_error(exc_info.value, integration_point=ip, offender=child)
    db_session.rollback()


def test_guard_survives_parent_cycle_without_hanging(db_session: Session):
    """Break pass (AC9): a parent cycle in DB must not hang the guard's ancestor/descendant walk."""
    ws_a, _ws_b = _workspaces(db_session)
    a = _make_ticket(db_session, external_id="cyc-1", workspace=ws_a)
    b = _make_ticket(db_session, external_id="cyc-2", workspace=ws_a, parent=a)
    db_session.execute(
        text("UPDATE tickets SET parent_ticket_id = :b WHERE id = :a"),
        {"a": a.id, "b": b.id},
    )
    db_session.commit()
    db_session.refresh(a)

    # Same-workspace flag flip on a cycle must terminate cleanly (no infinite loop)
    a.is_integration_point = True
    db_session.add(a)
    db_session.commit()
    db_session.refresh(a)
    assert a.is_integration_point is True


def test_rest_patch_flagging_spanning_tree_answers_400_and_keeps_revision(
    client: TestClient, db_session: Session
):
    """AC8 + AC9: before_flush ValueError subclass surfaces as HTTP 400 through REST PATCH."""
    ws_a = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    ws_b = Workspace(slug="other-rest-ws", name="Other", repo_path="/tmp/other-rest")
    db_session.add(ws_b)
    db_session.commit()
    db_session.refresh(ws_b)

    root = _make_ticket(
        db_session,
        external_id="lg-rest-spanning-root",
        workspace=ws_a,
        work_item_type=WorkItemType.MILESTONE,
        is_integration_point=False,
    )
    _make_ticket(
        db_session,
        external_id="other-rest-spanning-child",
        workspace=ws_b,
        work_item_type=WorkItemType.FEATURE,
        parent=root,
    )
    rev_before = root.revision

    res = client.patch(f"/api/tickets/{root.id}", json={"is_integration_point": True})

    assert res.status_code == 400, res.text
    assert "loregarden" in res.text
    assert "other-rest-ws" in res.text
    db_session.refresh(root)
    assert root.is_integration_point is False
    assert root.revision == rev_before
