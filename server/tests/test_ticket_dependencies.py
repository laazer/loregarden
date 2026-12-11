"""Ticket dependency edges and dependency-aware child ordering. Integration-review
behaviour (review runs last; backfill; Studio commit) lives in
test_auto_mode_subtree.py and test_studio_workflow_assignment.py.
"""

import pytest
from loregarden.models.domain import Ticket, TicketDependency, TicketState, WorkItemType, Workspace
from loregarden.services.hierarchy_service import reparent_ticket
from loregarden.services.invariant_registry import (
    NO_TICKET_DEPENDS_ON_AN_ANCESTOR,
    NO_WAIT_LOOP_THROUGH_A_PARENT,
)
from loregarden.services.invariants import run_invariant
from loregarden.services.subtree_auto_run import order_children_for_subtree
from loregarden.services.tickets.ticket_dependencies import (
    DependencyCycleError,
    TicketDependencyService,
)
from loregarden.services.tickets.ticket_state_payload import ticket_state_payload
from sqlmodel import Session, select
from tests.factories import make_ticket


def _ticket(
    tid: str,
    *,
    wtype: WorkItemType = WorkItemType.CAPABILITY,
    review: bool = False,
    priority: int = 3,
) -> Ticket:
    return Ticket(
        id=tid,
        external_id=tid,
        workspace_id="ws",
        title=tid,
        work_item_type=wtype,
        is_integration_review=review,
        priority=priority,
    )


# --- order_children_for_subtree (pure) -------------------------------------


def _rows(session: Session, *ticket_ids: str) -> None:
    """`ticket_dependencies` names a ticket at both ends of every edge."""
    workspace = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    for ticket_id in ticket_ids:
        make_ticket(session, workspace_id=workspace.id, ticket_id=ticket_id)


def test_order_puts_prerequisite_before_dependent():
    a, b, review = _ticket("a"), _ticket("b"), _ticket("zzz-review", review=True)
    # review sorts FIRST by child_sort_key tie-break (nothing here beats it on type),
    # but depends on both, so it must still land last.
    ordered = [t.id for t in order_children_for_subtree([review, a, b], {"zzz-review": {"a", "b"}})]
    assert ordered[-1] == "zzz-review"
    assert set(ordered[:2]) == {"a", "b"}


def test_order_follows_a_dependency_chain():
    a, b, c = _ticket("a"), _ticket("b"), _ticket("c")
    ordered = [t.id for t in order_children_for_subtree([a, b, c], {"a": {"b"}, "b": {"c"}})]
    assert ordered == ["c", "b", "a"]


def test_order_tiebreaks_by_sort_key_without_deps():
    feature = _ticket("f", wtype=WorkItemType.FEATURE)
    cap = _ticket("cap", wtype=WorkItemType.CAPABILITY)
    task = _ticket("t", wtype=WorkItemType.TASK)
    ordered = [t.id for t in order_children_for_subtree([task, cap, feature], {})]
    assert ordered == ["f", "cap", "t"]


def test_order_ignores_prereqs_outside_the_sibling_set():
    a = _ticket("a")
    # prereq "external" is not among the children — must not stall ordering.
    ordered = [t.id for t in order_children_for_subtree([a], {"a": {"external"}})]
    assert ordered == ["a"]


def test_order_degrades_gracefully_on_a_cycle():
    a, b = _ticket("a"), _ticket("b")
    ordered = [t.id for t in order_children_for_subtree([a, b], {"a": {"b"}, "b": {"a"}})]
    assert set(ordered) == {"a", "b"} and len(ordered) == 2


# --- TicketDependencyService -----------------------------------------------


def test_add_dependency_is_idempotent_and_rejects_self(db_session: Session):
    _rows(db_session, "t1", "t2")
    svc = TicketDependencyService(db_session)
    first = svc.add_dependency("t1", "t2")
    again = svc.add_dependency("t1", "t2")
    assert first.id == again.id
    with pytest.raises(ValueError):
        svc.add_dependency("t1", "t1")


def test_add_dependency_rejects_a_parent(db_session: Session):
    """The 1431 shape: a child waits on its parent, which is done only when
    the child is, so the edge deadlocks both. Cycle detection walks dependency
    edges only and cannot see the hierarchy wait."""
    _rows(db_session, "parent", "child")
    child = db_session.get(Ticket, "child")
    assert child is not None
    child.parent_ticket_id = "parent"
    db_session.add(child)
    db_session.commit()

    with pytest.raises(ValueError, match="ancestor"):
        TicketDependencyService(db_session).add_dependency("child", "parent")
    assert TicketDependencyService(db_session).prerequisites("child") == []


def test_add_dependency_rejects_an_ancestor(db_session: Session):
    _rows(db_session, "grand", "parent", "child")
    parent = db_session.get(Ticket, "parent")
    child = db_session.get(Ticket, "child")
    assert parent is not None and child is not None
    parent.parent_ticket_id = "grand"
    child.parent_ticket_id = "parent"
    db_session.add_all([parent, child])
    db_session.commit()

    with pytest.raises(ValueError, match="ancestor"):
        TicketDependencyService(db_session).add_dependency("child", "grand")


def test_add_dependency_still_allows_a_sibling(db_session: Session):
    _rows(db_session, "parent", "a", "b")
    a = db_session.get(Ticket, "a")
    b = db_session.get(Ticket, "b")
    assert a is not None and b is not None
    a.parent_ticket_id = "parent"
    b.parent_ticket_id = "parent"
    db_session.add_all([a, b])
    db_session.commit()

    TicketDependencyService(db_session).add_dependency("a", "b")
    assert TicketDependencyService(db_session).prerequisites("a") == ["b"]


def test_reparent_under_a_prerequisite_is_refused(db_session: Session):
    """The other writer of the conjunction: move a ticket under one it already
    waits on. ``reparent_ticket`` and the workspace-move parent rewrite both
    call ``refuse_reparent_onto_a_prerequisite`` before writing parent_ticket_id."""
    _rows(db_session, "parent", "child")
    parent = db_session.get(Ticket, "parent")
    child = db_session.get(Ticket, "child")
    assert parent is not None and child is not None
    parent.work_item_type = WorkItemType.BUG
    child.work_item_type = WorkItemType.TASK
    db_session.add_all([parent, child])
    db_session.commit()
    TicketDependencyService(db_session).add_dependency("child", "parent")

    with pytest.raises(ValueError, match="already depends"):
        reparent_ticket(db_session, child, "parent")
    assert child.parent_ticket_id is None


def test_reparent_refuses_when_a_descendant_depends_on_the_new_parent(db_session: Session):
    _rows(db_session, "target", "mid", "leaf")
    target = db_session.get(Ticket, "target")
    mid = db_session.get(Ticket, "mid")
    leaf = db_session.get(Ticket, "leaf")
    assert target is not None and mid is not None and leaf is not None
    target.work_item_type = WorkItemType.FEATURE
    mid.work_item_type = WorkItemType.CAPABILITY
    leaf.work_item_type = WorkItemType.TASK
    leaf.parent_ticket_id = "mid"
    db_session.add_all([target, mid, leaf])
    db_session.commit()
    TicketDependencyService(db_session).add_dependency("leaf", "target")

    with pytest.raises(ValueError, match="already depends"):
        reparent_ticket(db_session, mid, "target")
    assert mid.parent_ticket_id is None


def test_an_existing_parent_edge_is_dropped(db_session: Session):
    """Backlog the guard never saw: insert the 1431 row by hand, the invariant
    deletes it, and a second pass finds nothing."""
    _rows(db_session, "parent", "child")
    child = db_session.get(Ticket, "child")
    assert child is not None
    child.parent_ticket_id = "parent"
    db_session.add(child)
    db_session.add(TicketDependency(ticket_id="child", depends_on_ticket_id="parent"))
    db_session.commit()

    check = run_invariant(db_session, NO_TICKET_DEPENDS_ON_AN_ANCESTOR)

    assert (check.found, check.repaired) == (1, 1)
    assert TicketDependencyService(db_session).prerequisites("child") == []
    assert list(NO_TICKET_DEPENDS_ON_AN_ANCESTOR.detect(db_session)) == []


def test_add_dependency_rejects_a_cycle(db_session: Session):
    _rows(db_session, "a", "b", "c")
    svc = TicketDependencyService(db_session)
    svc.add_dependency("a", "b")  # a waits for b
    svc.add_dependency("b", "c")  # b waits for c
    with pytest.raises(DependencyCycleError):
        svc.add_dependency("c", "a")  # c waits for a would close a->b->c->a


def test_prerequisites_map_scopes_to_requested_ids(db_session: Session):
    _rows(db_session, "a", "b", "c")
    svc = TicketDependencyService(db_session)
    svc.add_dependency("a", "b")
    svc.add_dependency("a", "c")
    mapping = svc.prerequisites_map(["a", "b"])
    assert mapping["a"] == {"b", "c"}
    assert mapping["b"] == set()


def test_remove_dependency(db_session: Session):
    _rows(db_session, "a", "b")
    svc = TicketDependencyService(db_session)
    svc.add_dependency("a", "b")
    assert svc.remove_dependency("a", "b") is True
    assert svc.prerequisites("a") == []
    assert svc.remove_dependency("a", "b") is False


# --- review_child_type -----------------------------------------------------


def test_review_child_type_by_parent():
    from loregarden.services.integration_review import review_child_type

    assert review_child_type(WorkItemType.FEATURE) == WorkItemType.CAPABILITY
    assert review_child_type(WorkItemType.MILESTONE) == WorkItemType.FEATURE
    assert review_child_type(WorkItemType.CAPABILITY) is None
    assert review_child_type(WorkItemType.TASK) is None
    assert review_child_type(None) is None


# --- unmet_prerequisites: may this ticket start at all? ---------------------
#
# `order_children_for_subtree` above answers a different question — what order
# should these siblings run in — and drops every edge pointing outside the
# sibling set. That is every cross-workspace edge. Nine of those already existed
# when this was written, rendered in the UI as prerequisites and affecting
# nothing (676).


def _other_workspace(db_session: Session) -> Workspace:
    workspace = Workspace(id="ws-lore-eden", slug="lore-eden", name="lore-eden")
    db_session.add(workspace)
    db_session.commit()
    return workspace


def test_an_unfinished_prerequisite_is_unmet(db_session: Session) -> None:
    _rows(db_session, "waiter", "prereq")
    TicketDependencyService(db_session).add_dependency("waiter", "prereq")

    unmet = TicketDependencyService(db_session).unmet_prerequisites("waiter")

    assert [t.id for t in unmet] == ["prereq"]


@pytest.mark.parametrize("state", [TicketState.DONE, TicketState.WONT_DO])
def test_a_settled_prerequisite_stops_blocking(db_session: Session, state: TicketState) -> None:
    """`wont_do` counts as settled, and that is deliberate.

    Work that will never be done cannot be waited for. Treating it as unmet is
    how a dependency graph deadlocks on a decision somebody already took.
    """
    _rows(db_session, "waiter", "prereq")
    TicketDependencyService(db_session).add_dependency("waiter", "prereq")
    db_session.get(Ticket, "prereq").state = state
    db_session.commit()

    assert TicketDependencyService(db_session).unmet_prerequisites("waiter") == []


def test_a_prerequisite_in_another_workspace_is_unmet_like_any_other(db_session: Session) -> None:
    """The whole point: an edge is two ticket ids, and nothing in this path
    filters by workspace. Cross-workspace support is the absence of a
    restriction, not a feature bolted on beside one."""
    _rows(db_session, "waiter")
    other = _other_workspace(db_session)
    make_ticket(db_session, workspace_id=other.id, ticket_id="lor-extract-lore-35")
    TicketDependencyService(db_session).add_dependency("waiter", "lor-extract-lore-35")

    unmet = TicketDependencyService(db_session).unmet_prerequisites("waiter")

    assert [t.id for t in unmet] == ["lor-extract-lore-35"]
    assert unmet[0].workspace_id == other.id


def test_ordering_still_ignores_the_edge_that_blocking_honours(db_session: Session) -> None:
    """The two consumers must stay different, and this pins the seam.

    A cross-set prerequisite may not reorder siblings — there is nothing in the
    set to run first — but it must still stop the dependent from starting. Fold
    them together and either sibling ordering starts hanging on tickets it
    cannot see, or blocking goes back to ignoring the edges that matter most.
    """
    _rows(db_session, "waiter")
    other = _other_workspace(db_session)
    make_ticket(db_session, workspace_id=other.id, ticket_id="outsider")
    TicketDependencyService(db_session).add_dependency("waiter", "outsider")
    siblings = [_ticket("waiter")]

    prereqs = TicketDependencyService(db_session).prerequisites_map(["waiter"])
    ordered = order_children_for_subtree(siblings, prereqs)

    assert [t.id for t in ordered] == ["waiter"], "ordering must ignore the outside edge"
    assert TicketDependencyService(db_session).unmet_prerequisites("waiter"), "blocking must not"


# --- the MCP surface: what a reader is told about the far end ---------------


def test_an_edge_names_the_workspace_it_points_into(db_session: Session) -> None:
    """676: `depends_on: lor-extract-lore-35` is not actionable on its own.

    The far end of an edge need not be in this workspace — nine such edges
    already existed — and the board the reader is looking at does not show the
    other one. Without the workspace the id sends them to the wrong place, which
    is worse than saying nothing.
    """
    _rows(db_session, "waiter")
    other = _other_workspace(db_session)
    make_ticket(db_session, workspace_id=other.id, ticket_id="lor-extract-lore-35")
    TicketDependencyService(db_session).add_dependency("waiter", "lor-extract-lore-35")

    payload = ticket_state_payload(db_session, "waiter")

    assert [e["workspace"] for e in payload["depends_on"]] == ["lore-eden"]


def test_blocked_by_is_the_subset_actually_holding_the_ticket_up(db_session: Session) -> None:
    """`depends_on` lists edges; `blocked_by` answers the question.

    A reader with only `depends_on` has to fetch each far end and check its
    state — and for a cross-workspace edge they may not be able to. The two
    differ here precisely because one prerequisite is settled and the other is
    not, which is the only case where the distinction earns its place.
    """
    _rows(db_session, "waiter", "finished")
    other = _other_workspace(db_session)
    make_ticket(db_session, workspace_id=other.id, ticket_id="still-open")
    db_session.get(Ticket, "finished").state = TicketState.DONE
    db_session.commit()
    svc = TicketDependencyService(db_session)
    svc.add_dependency("waiter", "finished")
    svc.add_dependency("waiter", "still-open")

    payload = ticket_state_payload(db_session, "waiter")

    assert {e["external_id"] for e in payload["depends_on"]} == {"finished", "still-open"}
    assert [e["external_id"] for e in payload["blocked_by"]] == ["still-open"]


# --- loops that close through a parent's wait for its children (10-30) -------


def _parented(db_session: Session, child: str, parent: str) -> None:
    row = db_session.get(Ticket, child)
    assert row is not None
    row.parent_ticket_id = parent
    db_session.add(row)
    db_session.commit()


@pytest.fixture(name="family_1420")
def family_1420_fixture(db_session: Session):
    """1420 with its child 1431, and 1661 outside, as on 10-30."""
    _rows(db_session, "t1420", "t1431", "t1661")
    _parented(db_session, "t1431", "t1420")
    return db_session


def _add_edge(session: Session, dependent: str, prerequisite: str) -> None:
    TicketDependencyService(session).add_dependency(dependent, prerequisite)


def _reparent(session: Session, ticket: str, parent: str) -> None:
    row = session.get(Ticket, ticket)
    assert row is not None
    reparent_ticket(session, row, parent)


@pytest.mark.parametrize(
    ("first", "closing"),
    [
        # 1661 waits for 1420, then its child 1431 is made to wait for 1661.
        (("t1661", "t1420"), ("t1431", "t1661")),
        # The same two edges, written in the other order.
        (("t1431", "t1661"), ("t1661", "t1420")),
    ],
    ids=["child-edge-last", "parent-edge-last"],
)
def test_no_writer_closes_a_wait_loop_through_a_parent(family_1420, first, closing):
    session = family_1420
    _add_edge(session, *first)

    with pytest.raises(DependencyCycleError) as refused:
        _add_edge(session, *closing)

    assert "child t1431" in str(refused.value), str(refused.value)
    assert TicketDependencyService(session).prerequisites(closing[0]) == []
    assert NO_WAIT_LOOP_THROUGH_A_PARENT.detect(session) == []


def test_a_reparent_that_closes_a_wait_loop_is_refused(db_session: Session):
    """1431 waits for 1661, which waits for 1420; moving 1431 under 1420 closes it."""
    _rows(db_session, "t1420", "t1431", "t1661")
    for tid, wtype in (("t1420", WorkItemType.CAPABILITY), ("t1431", WorkItemType.TASK)):
        row = db_session.get(Ticket, tid)
        assert row is not None
        row.work_item_type = wtype
        db_session.add(row)
    db_session.commit()
    _add_edge(db_session, "t1431", "t1661")
    _add_edge(db_session, "t1661", "t1420")

    with pytest.raises(DependencyCycleError, match="t1661"):
        _reparent(db_session, "t1431", "t1420")
    assert db_session.get(Ticket, "t1431").parent_ticket_id is None


def test_waiting_on_a_cousin_is_not_a_loop(family_1420):
    session = family_1420
    _rows(session, "t1700")
    _add_edge(session, "t1661", "t1431")
    _add_edge(session, "t1700", "t1420")
    _add_edge(session, "t1700", "t1661")

    assert set(TicketDependencyService(session).prerequisites("t1700")) == {"t1420", "t1661"}


def test_the_invariant_reports_a_loop_written_around_the_guard(family_1420):
    session = family_1420
    session.add(TicketDependency(ticket_id="t1661", depends_on_ticket_id="t1420"))
    session.add(TicketDependency(ticket_id="t1431", depends_on_ticket_id="t1661"))
    session.commit()

    violations = NO_WAIT_LOOP_THROUGH_A_PARENT.detect(session)

    assert violations, "a loop must be reported"
    assert all("child t1431" in v.detail for v in violations), [v.detail for v in violations]
