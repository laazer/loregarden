"""PLAN-DOGFOOD's measurable half: a committed plan of the required SHAPE.

The criterion's subject is one Ticket Studio session driven from the stored
TinkerCG brief by the scoper itself. That run needs a model and a sandbox
database, so it is evidence an implement/verify stage attaches — it cannot be a
deterministic test, and pretending otherwise would be a test that passes or fails
on the model's mood.

What IS deterministic, and what this module pins, is everything downstream of the
model: that a draft of the reference's shape, committed through the real
`commit_session`, produces committed ROWS that satisfy every bound the criterion
measures — and that the measurement is taken from the rows rather than from the
draft. If this fails, the dogfood run cannot pass however good the model's reply
is; if it passes, the only thing left to prove is that the scoper can write such
a draft.

Bounds, quoted from the criterion (measured against the PLANNING-TIME reference
snapshot: 139 keys / 9 milestones / 129 tickets / 236 edges = 201 dependency + 35
relation — NOT the live subtree's 334 items / 604 edges, which UI-REAL-DATA
renders at):

* exactly 1 workspace-less initiative
* 7-11 milestones
* 97-161 items in total
* each of the four workspaces carrying >= 1 milestone and >= 10 items
* >= 160 dependency edges and >= 28 relation edges among the committed items
* >= 10 of the dependency edges crossing workspaces
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from loregarden.models.domain import (
    Ticket,
    TicketDependency,
    TicketRelation,
    WorkItemType,
)
from loregarden.models.domain.ticket_studio_schemas import TicketStudioSessionCreate
from loregarden.services.tickets.ticket_studio_service import TicketStudioService
from loregarden.testing.factories import make_workspace_with_workflow
from loregarden.testing.plan_shapes import PLAN_WORKSPACES, reference_shaped_draft
from sqlmodel import Session, select
from tests.slow_test_ratchet import INHERITED

# The criterion's own numbers, named once so a later edit to one of them is a
# visible edit to the bound rather than to a magic literal in an assertion.
MIN_MILESTONES, MAX_MILESTONES = 7, 11
MIN_ITEMS, MAX_ITEMS = 97, 161
MIN_MILESTONES_PER_WORKSPACE = 1
MIN_ITEMS_PER_WORKSPACE = 10
MIN_DEPENDENCY_EDGES = 160
MIN_RELATION_EDGES = 28
MIN_CROSS_WORKSPACE_DEPENDENCIES = 10

# What the reference actually was, for the comparison artifact the criterion asks
# for. Not re-derived (artifact d783013f-42c6-4250-8f48-4d11e86b7686).
REFERENCE = {
    "keys": 139,
    "milestones": 9,
    "tickets": 129,
    "dependency_edges": 201,
    "relation_edges": 35,
}


@pytest.fixture
def committed_plan(db_session) -> Session:
    for slug in PLAN_WORKSPACES:
        # With a workflow template: a workspace that cannot hold an executable
        # work item cannot hold a plan's tickets either.
        make_workspace_with_workflow(db_session, slug=slug)
    service = TicketStudioService(db_session)
    created = service.create_session(
        TicketStudioSessionCreate(workspace_slug="loregarden", title="TinkerCG plan")
    )
    service.update_plan_workspaces(created.id, list(PLAN_WORKSPACES))
    service.update_draft(created.id, reference_shaped_draft())

    service.commit_session(created.id)

    return db_session


def plan_rows(session: Session) -> list[Ticket]:
    """Every ticket the commit created, found by the one marker the commit leaves:
    the initiative it created and that initiative's whole subtree."""
    initiative = session.exec(
        select(Ticket).where(Ticket.work_item_type == WorkItemType.INITIATIVE)
    ).one()
    rows = list(session.exec(select(Ticket)).all())
    by_parent: dict[str | None, list[Ticket]] = {}
    for row in rows:
        by_parent.setdefault(row.parent_ticket_id, []).append(row)
    subtree = [initiative]
    queue = [initiative.id]
    while queue:
        for child in by_parent.get(queue.pop(), []):
            subtree.append(child)
            queue.append(child.id)
    return subtree


def test_the_fixture_draft_is_itself_of_the_reference_shape():
    """A fixture that does not meet the bounds proves nothing about the commit."""
    draft = reference_shaped_draft()

    assert len([item for item in draft if item.work_item_type == WorkItemType.INITIATIVE]) == 1
    assert (
        MIN_MILESTONES
        <= len([item for item in draft if item.work_item_type == WorkItemType.MILESTONE])
        <= MAX_MILESTONES
    )
    assert MIN_ITEMS <= len(draft) <= MAX_ITEMS
    assert sum(len(item.depends_on) for item in draft) >= MIN_DEPENDENCY_EDGES
    assert sum(len(item.related_to) for item in draft) >= MIN_RELATION_EDGES
    assert len(REFERENCE) == 5  # the snapshot is recorded, not re-derived


@pytest.mark.slow(
    reason="the fixture commits the 121-item / 279-edge reference plan through the real "
    "commit_session, which is the subject under test; that path costs 14.2s and 40,805 SQL "
    "statements measured with cProfile (lg-carry-product-3348), ~12s on a CI runner"
)
def test_exactly_one_workspace_less_initiative_is_committed(committed_plan):
    initiatives = [
        row for row in plan_rows(committed_plan) if row.work_item_type == WorkItemType.INITIATIVE
    ]

    assert len(initiatives) == 1
    assert initiatives[0].workspace_id is None


@pytest.mark.slow(
    reason="the fixture commits the 121-item / 279-edge reference plan through the real "
    "commit_session, which is the subject under test; that path costs 14.2s and 40,805 SQL "
    "statements measured with cProfile (lg-carry-product-3348), ~12s on a CI runner"
)
def test_the_committed_milestone_count_is_inside_the_bound(committed_plan):
    milestones = [
        row for row in plan_rows(committed_plan) if row.work_item_type == WorkItemType.MILESTONE
    ]

    assert MIN_MILESTONES <= len(milestones) <= MAX_MILESTONES


@pytest.mark.slow(
    reason="the fixture commits the 121-item / 279-edge reference plan through the real "
    "commit_session, which is the subject under test; that path costs 14.2s and 40,805 SQL "
    "statements measured with cProfile (lg-carry-product-3348), ~12s on a CI runner"
)
def test_the_committed_item_count_is_inside_the_bound(committed_plan):
    assert MIN_ITEMS <= len(plan_rows(committed_plan)) <= MAX_ITEMS


@pytest.mark.slow(
    reason="the fixture commits the 121-item / 279-edge reference plan through the real "
    "commit_session, which is the subject under test; that path costs 14.2s and 40,805 SQL "
    "statements measured with cProfile (lg-carry-product-3348), ~12s on a CI runner"
)
def test_every_plan_workspace_carries_a_milestone_and_ten_items(committed_plan):
    from loregarden.models.domain import Workspace

    rows = plan_rows(committed_plan)
    slug_by_id = {row.id: row.slug for row in committed_plan.exec(select(Workspace)).all()}
    for slug in PLAN_WORKSPACES:
        here = [row for row in rows if slug_by_id.get(row.workspace_id) == slug]
        milestones = [row for row in here if row.work_item_type == WorkItemType.MILESTONE]
        assert len(milestones) >= MIN_MILESTONES_PER_WORKSPACE, f"{slug} carries no milestone"
        assert len(here) >= MIN_ITEMS_PER_WORKSPACE, f"{slug} carries only {len(here)} items"


@pytest.mark.slow(
    reason="the fixture commits the 121-item / 279-edge reference plan through the real "
    "commit_session, which is the subject under test; that path costs 14.2s and 40,805 SQL "
    "statements measured with cProfile (lg-carry-product-3348), ~12s on a CI runner"
)
def test_the_dependency_and_relation_edge_counts_meet_the_bound(committed_plan):
    ids = {row.id for row in plan_rows(committed_plan)}
    dependencies = [
        edge
        for edge in committed_plan.exec(select(TicketDependency)).all()
        if edge.ticket_id in ids and edge.depends_on_ticket_id in ids
    ]
    relations = [
        edge
        for edge in committed_plan.exec(select(TicketRelation)).all()
        if edge.ticket_id in ids and edge.related_ticket_id in ids
    ]

    assert len(dependencies) >= MIN_DEPENDENCY_EDGES
    assert len(relations) >= MIN_RELATION_EDGES


@pytest.mark.slow(
    reason="the fixture commits the 121-item / 279-edge reference plan through the real "
    "commit_session, which is the subject under test; that path costs 14.2s and 40,805 SQL "
    "statements measured with cProfile (lg-carry-product-3348), ~12s on a CI runner"
)
def test_enough_dependency_edges_cross_a_workspace_boundary(committed_plan):
    """The measure that a four-workspace plan is a PLAN and not four plans."""
    rows = {row.id: row for row in plan_rows(committed_plan)}
    crossing = [
        edge
        for edge in committed_plan.exec(select(TicketDependency)).all()
        if edge.ticket_id in rows
        and edge.depends_on_ticket_id in rows
        and rows[edge.ticket_id].workspace_id != rows[edge.depends_on_ticket_id].workspace_id
        and rows[edge.ticket_id].workspace_id is not None
        and rows[edge.depends_on_ticket_id].workspace_id is not None
    ]

    assert len(crossing) >= MIN_CROSS_WORKSPACE_DEPENDENCIES


@pytest.mark.slow(
    reason="the fixture commits the 121-item / 279-edge reference plan through the real "
    "commit_session, which is the subject under test; that path costs 14.2s and 40,805 SQL "
    "statements measured with cProfile (lg-carry-product-3348), ~12s on a CI runner"
)
def test_no_committed_row_is_counted_twice(committed_plan):
    """Every bound above is a count; a duplicated external id inflates all of them."""
    rows = plan_rows(committed_plan)

    assert len({row.external_id for row in rows}) == len(rows)
    assert len({row.id for row in rows}) == len(rows)


# --- the per-test ceiling (lg-carry-product-3348, C10) -------------------------

#: The seven tests the commit path put over the per-test ceiling. Named, not counted:
#: a test deleted to clear the marker is as much a failure of this criterion as a
#: marker left in place, and only the names catch that.
TESTS_OVER_THE_CEILING = (
    "test_exactly_one_workspace_less_initiative_is_committed",
    "test_the_committed_milestone_count_is_inside_the_bound",
    "test_the_committed_item_count_is_inside_the_bound",
    "test_every_plan_workspace_carries_a_milestone_and_ten_items",
    "test_the_dependency_and_relation_edge_counts_meet_the_bound",
    "test_enough_dependency_edges_cross_a_workspace_boundary",
    "test_no_committed_row_is_counted_twice",
)


def _decorator_names(node: ast.FunctionDef) -> set[str]:
    names: set[str] = set()
    for decorator in node.decorator_list:
        call = (
            decorator.func if isinstance(decorator, ast.Call) else decorator
        )  # py-org: allow-isinstance
        names.add(ast.unparse(call))
    return names


def _module_functions() -> dict[str, ast.FunctionDef]:
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    return {
        node.name: node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)  # py-org: allow-isinstance
    }


def test_the_seven_commit_path_tests_carry_no_slow_marker():
    """C10. They were marked slow with this ticket named, because the commit they
    drive cost 40,802 SQL statements; the marker comes off when the path is fixed.

    Read from this file's own source rather than from the collected markers, so a
    test renamed, deleted or quietly re-marked is as visible as one left alone.
    """
    functions = _module_functions()

    missing = [name for name in TESTS_OVER_THE_CEILING if name not in functions]
    assert not missing, f"the tests this criterion is about are gone: {missing}"
    marked = {
        name
        for name in TESTS_OVER_THE_CEILING
        if any(
            decorator.startswith("pytest.mark.slow")
            for decorator in _decorator_names(functions[name])
        )
    }
    assert not marked, (
        f"{sorted(marked)} still carry @pytest.mark.slow: the commit path they drive "
        "is what lg-carry-product-3348 fixes, and the marker is the debt it pays off"
    )


def test_the_seven_commit_path_tests_gain_no_ratchet_entry():
    """C10's other half. `slow_test_ratchet.py` is the inherited debt, and
    `test_slow_test_ratchet.py` fails a branch that ADDS an entry — so listing these
    there instead of marking them would be a second way to keep the debt."""
    module = f"tests/{Path(__file__).name}"
    listed = sorted(entry for entry in INHERITED if entry.startswith(f"{module}::"))

    assert not listed, (
        f"{listed} are listed in tests/slow_test_ratchet.py: the ratchet is the debt "
        "that predates the ceiling, not a place to move this ticket's tests to"
    )


def test_the_committed_plan_fixture_stays_function_scoped():
    """The shortcut C10 forbids by name.

    `tests/slow_test_ceiling.py` times function-scoped setup plus call by design, so
    rescoping this fixture to module or session passes the ceiling while the commit
    stays exactly as slow — and the seven tests stop being independent of each other
    into the bargain.
    """
    fixture = _module_functions()["committed_plan"]
    decorators = _decorator_names(fixture)

    assert decorators == {"pytest.fixture"}, (
        f"the committed_plan fixture is decorated {sorted(decorators)}: any scope= on it "
        "passes the per-test ceiling without making the commit any faster"
    )
