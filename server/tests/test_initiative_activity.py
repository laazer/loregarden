"""The initiatives table's live columns: autopilot, agents running, active ticket.

`GET /initiatives` credits a running orchestration to every initiative that
covers its ticket — as the parent at the top of its chain, or as a member
anywhere along it — and does so in a number of queries that does not grow
with the number of initiatives.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta

from loregarden.models.domain import (
    InitiativeMember,
    InitiativePlan,
    OrchestrationRunStatus,
    Ticket,
    WorkItemType,
    Workspace,
    utcnow,
)
from loregarden.services.initiative_activity import initiative_activity
from loregarden.services.initiative_service import list_initiatives
from loregarden.testing.factories import make_orchestration_run, make_ticket
from sqlalchemy import event
from sqlmodel import Session, select


def _workspace(session: Session) -> Workspace:
    return session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()


def _tree(session: Session, ws: Workspace, name: str) -> tuple[Ticket, Ticket, Ticket]:
    """initiative -> milestone -> feature -> task; returns (initiative, feature, task)."""
    initiative = make_ticket(
        session,
        workspace_id=None,
        external_id=f"init-{name}",
        work_item_type=WorkItemType.INITIATIVE,
    )
    milestone = make_ticket(
        session,
        workspace_id=ws.id,
        external_id=f"{name}-ms",
        work_item_type=WorkItemType.MILESTONE,
        parent_ticket_id=initiative.id,
    )
    feature = make_ticket(
        session,
        workspace_id=ws.id,
        external_id=f"{name}-feat",
        work_item_type=WorkItemType.FEATURE,
        parent_ticket_id=milestone.id,
    )
    task = make_ticket(
        session,
        workspace_id=ws.id,
        external_id=f"{name}-task",
        title=f"{name} task",
        work_item_type=WorkItemType.TASK,
        parent_ticket_id=feature.id,
    )
    return initiative, feature, task


def _run(
    session: Session,
    ticket: Ticket,
    status: OrchestrationRunStatus = OrchestrationRunStatus.RUNNING,
    *,
    started_minutes_ago: int = 0,
):
    run = make_orchestration_run(
        session,
        workspace_id=ticket.workspace_id or "",
        ticket_id=ticket.id,
        run_code=f"R-{ticket.external_id}",
    )
    run.status = status
    run.started_at = utcnow() - timedelta(minutes=started_minutes_ago)
    session.add(run)
    session.commit()
    return run


@contextmanager
def _statements(session: Session) -> Iterator[list[str]]:
    executed: list[str] = []
    engine = session.get_bind()

    def record(_conn, _cursor, statement, *_rest) -> None:
        executed.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield executed
    finally:
        event.remove(engine, "before_cursor_execute", record)


def test_a_run_deep_in_the_tree_is_credited_to_its_initiative_only(db_session: Session):
    ws = _workspace(db_session)
    busy, _feature, task = _tree(db_session, ws, "busy")
    idle, _f, _t = _tree(db_session, ws, "idle")
    _run(db_session, task)

    activity = initiative_activity(db_session, [busy.id, idle.id])

    assert activity[busy.id].agents_running == 1
    assert [ref.external_id for ref in activity[busy.id].active_tickets] == ["busy-task"]
    assert activity[idle.id].agents_running == 0
    assert activity[idle.id].active_tickets == []


def test_only_running_orchestrations_count(db_session: Session):
    ws = _workspace(db_session)
    initiative, feature, task = _tree(db_session, ws, "states")
    for status in (
        OrchestrationRunStatus.QUEUED,
        OrchestrationRunStatus.SUCCEEDED,
        OrchestrationRunStatus.FAILED,
        OrchestrationRunStatus.BLOCKED,
        OrchestrationRunStatus.CANCELLED,
    ):
        _run(db_session, task, status)
    _run(db_session, feature, OrchestrationRunStatus.QUEUED)

    entry = initiative_activity(db_session, [initiative.id])[initiative.id]

    assert (entry.agents_running, entry.active_tickets) == (0, [])


def test_tickets_are_listed_once_longest_running_first(db_session: Session):
    ws = _workspace(db_session)
    initiative, feature, task = _tree(db_session, ws, "order")
    _run(db_session, task, started_minutes_ago=5)
    _run(db_session, feature, started_minutes_ago=30)
    _run(db_session, task, started_minutes_ago=1)

    entry = initiative_activity(db_session, [initiative.id])[initiative.id]

    assert entry.agents_running == 3
    assert [ref.external_id for ref in entry.active_tickets] == ["order-feat", "order-task"]


def test_a_member_subtree_credits_the_tracking_initiative_too(db_session: Session):
    ws = _workspace(db_session)
    owner, feature, task = _tree(db_session, ws, "owner")
    tracker = make_ticket(
        db_session,
        workspace_id=None,
        external_id="init-tracker",
        work_item_type=WorkItemType.INITIATIVE,
    )
    db_session.add(
        InitiativeMember(initiative_id=tracker.id, ticket_id=feature.id, added_by="test")
    )
    db_session.commit()
    _run(db_session, task)

    activity = initiative_activity(db_session, [owner.id, tracker.id])

    assert activity[owner.id].agents_running == 1
    assert activity[tracker.id].agents_running == 1
    assert [ref.id for ref in activity[tracker.id].active_tickets] == [task.id]


def test_autopilot_reads_the_initiatives_own_plan_not_a_milestones(db_session: Session):
    ws = _workspace(db_session)
    on, _f1, _t1 = _tree(db_session, ws, "on")
    off, feature, _t2 = _tree(db_session, ws, "off")
    db_session.add(InitiativePlan(initiative_id=on.id, autopilot=True))
    # A sub-plan's autopilot is not the initiative's.
    db_session.add(InitiativePlan(initiative_id=feature.id, autopilot=True))
    db_session.commit()

    activity = initiative_activity(db_session, [on.id, off.id])

    assert activity[on.id].autopilot is True
    assert activity[off.id].autopilot is False


def test_a_parent_loop_ends_the_climb(db_session: Session):
    ws = _workspace(db_session)
    a = make_ticket(
        db_session, workspace_id=ws.id, external_id="loop-a", work_item_type=WorkItemType.FEATURE
    )
    b = make_ticket(
        db_session,
        workspace_id=ws.id,
        external_id="loop-b",
        work_item_type=WorkItemType.FEATURE,
        parent_ticket_id=a.id,
    )
    a.parent_ticket_id = b.id
    db_session.add(a)
    db_session.commit()
    _run(db_session, b)
    initiative, _f, _t = _tree(db_session, ws, "unrelated")

    entry = initiative_activity(db_session, [initiative.id])[initiative.id]

    assert entry.agents_running == 0


def test_the_list_costs_the_same_queries_for_two_initiatives_or_six(db_session: Session):
    ws = _workspace(db_session)
    for n in range(2):
        _initiative, _feature, task = _tree(db_session, ws, f"few{n}")
        _run(db_session, task)
    with _statements(db_session) as few:
        assert len(list_initiatives(db_session)) == 2

    for n in range(4):
        _initiative, _feature, task = _tree(db_session, ws, f"many{n}")
        _run(db_session, task)
    with _statements(db_session) as many:
        assert len(list_initiatives(db_session)) == 6

    assert len(many) == len(few)


def test_the_endpoint_carries_the_live_columns(client, db_session: Session):
    ws = _workspace(db_session)
    initiative, _feature, task = _tree(db_session, ws, "api")
    db_session.add(InitiativePlan(initiative_id=initiative.id, autopilot=True))
    db_session.commit()
    _run(db_session, task)

    res = client.get("/api/initiatives")

    assert res.status_code == 200, res.text
    (row,) = [r for r in res.json() if r["id"] == initiative.id]
    assert row["autopilot"] is True
    assert row["agents_running"] == 1
    assert row["active_tickets"] == [
        {"id": task.id, "external_id": "api-task", "title": "api task"}
    ]
