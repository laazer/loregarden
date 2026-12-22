"""The cycle check paid once over a batch of edges must refuse exactly what the
per-edge check refused, and permit exactly what it permitted.

`add_dependency` asked `wait_path` the same question once per edge, and `wait_path`
walked the dependency graph from scratch every time: 34,132 of the 40,802 SQL
statements one Ticket Studio commit ran (lg-carry-product-3348). The fix hands it a
`WaitGraph` loaded once per batch and walked in memory.

What that buys in speed it risks in correctness, and the risk is not symmetric:

* **Under-refusal is the new failure.** Today every edge is committed before the next
  is checked, so a loop closed JOINTLY by two edges of one batch cannot exist. A
  snapshot that is not updated as the batch is accepted makes it exist — and every
  existing cycle test in `test_ticket_dependencies.py` still passes, because none of
  them can construct the shape. `test_two_edges_that_close_a_loop_only_jointly...`
  and `test_a_loop_through_a_node_the_batch_itself_created...` are the two that can.
* **Over-refusal is the other half.** A graph that answers reachability more
  bluntly than `wait_path` did starts refusing a wait on a descendant, a cousin or
  a sibling — all legal, and one of them (`sibling_overlap_order`) is written on
  purpose. `test_the_batched_arm_still_permits_*` pins those.

Nothing here changes what a cycle IS. The refusal messages, the child-step marking
and the path spelling are the ones `test_ticket_dependencies.py` already asserts.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator

import pytest
from loregarden.models.domain import Ticket, Workspace
from loregarden.services.invariant_registry import NO_WAIT_LOOP_THROUGH_A_PARENT
from loregarden.services.tickets import ticket_dependencies as dependencies_module
from loregarden.services.tickets.ticket_dependencies import (
    ANCESTOR_WAIT_REFUSED,
    DependencyCycleError,
    TicketDependencyService,
)
from loregarden.testing.factories import make_ticket
from sqlmodel import Session, select

# --- the API this ticket adds -------------------------------------------------


def wait_graph_api():
    """`ticket_dependencies`' batched primitive, or a readable failure saying it is
    not built yet. Imported through the module rather than at module import, so a
    tree without it fails each test with its own reason instead of collapsing the
    whole module into one collection error."""
    missing = [
        name for name in ("WaitGraph", "load_wait_graph") if not hasattr(dependencies_module, name)
    ]
    assert not missing, (
        f"ticket_dependencies defines no {', '.join(missing)}: the batched cycle check "
        "(lg-carry-product-3348) is not built yet"
    )
    return dependencies_module


def load_graph(session: Session):
    return wait_graph_api().load_wait_graph(session)


def add_batched(session: Session, graph, dependent: str, prerequisite: str):
    """One edge down the BATCHED arm: validated against ``graph``, which
    `add_dependency` must also fold the accepted edge into."""
    return TicketDependencyService(session).add_dependency(dependent, prerequisite, graph=graph)


def add_per_edge(session: Session, dependent: str, prerequisite: str):
    """One edge down the arm that loads its own graph — today's only arm."""
    return TicketDependencyService(session).add_dependency(dependent, prerequisite)


# --- fixtures -----------------------------------------------------------------


def rows(session: Session, *ticket_ids: str) -> None:
    """`ticket_dependencies` names a ticket at both ends of every edge."""
    workspace = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    for ticket_id in ticket_ids:
        make_ticket(session, workspace_id=workspace.id, ticket_id=ticket_id)


def parent(session: Session, child: str, of: str) -> None:
    row = session.get(Ticket, child)
    assert row is not None
    row.parent_ticket_id = of
    session.add(row)
    session.commit()


@pytest.fixture(name="family")
def family_fixture(db_session: Session) -> Session:
    """1420 with its child 1431, and 1661 outside, as on 10-30 — plus a second
    generation (1500 under 1431) for the further-ancestor shape, and a cousin."""
    rows(db_session, "t1420", "t1431", "t1661", "t1500", "t1700")
    parent(db_session, "t1431", "t1420")
    parent(db_session, "t1500", "t1431")
    return db_session


# --- C4: every cycle shape the per-edge check refused ---------------------------


def test_the_batched_arm_refuses_a_self_edge(family: Session):
    """Shape 1. The cheapest refusal, and the one a graph lookup can skip entirely."""
    graph = load_graph(family)

    with pytest.raises(ValueError, match="cannot depend on itself"):
        add_batched(family, graph, "t1661", "t1661")

    assert TicketDependencyService(family).prerequisites("t1661") == []


def test_the_batched_arm_refuses_a_direct_two_cycle(family: Session):
    """Shape 2. One edge stored, the opposite edge offered."""
    add_batched(family, load_graph(family), "t1661", "t1700")
    graph = load_graph(family)

    with pytest.raises(DependencyCycleError) as refused:
        add_batched(family, graph, "t1700", "t1661")

    assert "t1661" in str(refused.value) and "t1700" in str(refused.value)
    assert TicketDependencyService(family).prerequisites("t1700") == []


def test_the_batched_arm_refuses_an_n_cycle(db_session: Session):
    """Shape 3. Three edges, the third closing a loop no pair of them closes."""
    rows(db_session, "a", "b", "c")
    graph = load_graph(db_session)
    add_batched(db_session, graph, "a", "b")
    add_batched(db_session, graph, "b", "c")

    with pytest.raises(DependencyCycleError) as refused:
        add_batched(db_session, graph, "c", "a")

    assert TicketDependencyService(db_session).prerequisites("c") == []
    assert "a" in str(refused.value)


def test_the_batched_arm_refuses_a_wait_on_the_parent(family: Session):
    """Shape 4. Hierarchy, not an edge: a parent is done only when its children are,
    so this edge deadlocks both ends. The refusal names the ancestor rule, which is
    what `test_add_dependency_rejects_a_parent` asserts of the per-edge arm."""
    graph = load_graph(family)

    with pytest.raises(ValueError, match=ANCESTOR_WAIT_REFUSED):
        add_batched(family, graph, "t1431", "t1420")

    assert TicketDependencyService(family).prerequisites("t1431") == []


def test_the_batched_arm_refuses_a_wait_on_a_further_ancestor(family: Session):
    """Shape 5. A grandparent, so the graph's ancestor walk is exercised past one
    level — the bound a seen-set exists for."""
    graph = load_graph(family)

    with pytest.raises(ValueError, match=ANCESTOR_WAIT_REFUSED):
        add_batched(family, graph, "t1500", "t1420")

    assert TicketDependencyService(family).prerequisites("t1500") == []


def test_the_batched_arm_refuses_a_loop_through_a_child(family: Session):
    """Shape 6. The 10-30 shape, and the only one a depends-on-only walk misses:
    no edge path closes it, but 1420 waits for its child 1431. The message must
    still mark the child step, which `test_no_writer_closes_a_wait_loop_through_a_parent`
    asserts of the per-edge arm."""
    graph = load_graph(family)
    add_batched(family, graph, "t1661", "t1420")

    with pytest.raises(DependencyCycleError) as refused:
        add_batched(family, graph, "t1431", "t1661")

    assert "child t1431" in str(refused.value), str(refused.value)
    assert TicketDependencyService(family).prerequisites("t1431") == []
    assert NO_WAIT_LOOP_THROUGH_A_PARENT.detect(family) == []


def test_two_edges_that_close_a_loop_only_jointly_inside_one_batch_are_refused(
    db_session: Session,
):
    """Shape 7 — THE NEW ONE, and the whole reason this module exists.

    `a` waits for `b` and `b` waits for `a`, offered as two edges of one batch.
    Against the graph as LOADED neither closes a loop: there are no edges at all.
    Only the second, read against a graph the first was folded into, closes one.

    Today's per-edge arm cannot construct this shape — every edge is committed
    before the next is checked — so every existing cycle test passes under the
    defect this test exists to catch. A green `test_ticket_dependencies.py` is the
    expected reading under it, not evidence against it.
    """
    rows(db_session, "a", "b")
    graph = load_graph(db_session)
    add_batched(db_session, graph, "a", "b")

    with pytest.raises(DependencyCycleError) as refused:
        add_batched(db_session, graph, "b", "a")

    assert "a" in str(refused.value) and "b" in str(refused.value)
    assert TicketDependencyService(db_session).prerequisites("b") == []
    assert NO_WAIT_LOOP_THROUGH_A_PARENT.detect(db_session) == [], (
        "the second edge was stored: the batch validated against a snapshot its own "
        "first edge was never folded into"
    )


def test_a_loop_through_a_node_the_batch_itself_created_is_refused(db_session: Session):
    """Shape 8, as it is actually constructible.

    The spec artifact names "a batch whose edges close a loop through a review child
    created earlier in the same commit". A review child cannot be *waited on* by
    anything that predates it, so the loop cannot be built from pre-existing rows —
    see the spec-gap note on this ticket. What IS constructible, and is the same
    defect, is a node that did not exist when the graph was loaded: `r` is created
    after the load, the batch writes `r -> s`, and then `s -> r` is offered. A graph
    that folds in neither new nodes nor its own accepted edges permits it.
    """
    rows(db_session, "s")
    graph = load_graph(db_session)
    rows(db_session, "r")
    add_batched(db_session, graph, "r", "s")

    with pytest.raises(DependencyCycleError):
        add_batched(db_session, graph, "s", "r")

    assert TicketDependencyService(db_session).prerequisites("s") == []
    assert NO_WAIT_LOOP_THROUGH_A_PARENT.detect(db_session) == []


# --- C5: the legal shapes a snapshot check could over-refuse ----------------------


def test_the_batched_arm_still_permits_a_wait_on_a_descendant(family: Session):
    """A parent may wait for a prerequisite of its own child's. 1661 waits on 1431,
    a child of 1420: legal, and the edge must be WRITTEN, not merely not raise."""
    graph = load_graph(family)

    add_batched(family, graph, "t1661", "t1431")

    assert TicketDependencyService(family).prerequisites("t1661") == ["t1431"]


def test_the_batched_arm_still_permits_a_wait_on_a_cousin(family: Session):
    """What `test_waiting_on_a_cousin_is_not_a_loop` pins of the per-edge arm."""
    graph = load_graph(family)
    add_batched(family, graph, "t1661", "t1431")
    add_batched(family, graph, "t1700", "t1420")
    add_batched(family, graph, "t1700", "t1661")

    assert set(TicketDependencyService(family).prerequisites("t1700")) == {"t1420", "t1661"}


def test_the_batched_arm_still_permits_a_wait_on_a_sibling(db_session: Session):
    """What `sibling_overlap_order` writes on purpose, a dozen at a time."""
    rows(db_session, "p", "s1", "s2")
    parent(db_session, "s1", "p")
    parent(db_session, "s2", "p")
    graph = load_graph(db_session)

    add_batched(db_session, graph, "s2", "s1")

    assert TicketDependencyService(db_session).prerequisites("s2") == ["s1"]


# --- C6: one writer, one cycle rule -----------------------------------------------


@pytest.mark.parametrize(
    "shape",
    ["two-cycle", "loop-through-a-child", "wait-on-an-ancestor"],
    ids=["two-cycle", "loop-through-a-child", "wait-on-an-ancestor"],
)
def test_both_arms_of_add_dependency_refuse_the_same_shape_the_same_way(
    family: Session, shape: str
):
    """C6. `add_dependency` stays the single writer and the single cycle rule: given
    a graph it validates against that graph, given none it loads its own, and the
    refusal a caller sees is the same sentence either way.

    Driven down both arms over the same pre-state, so a batched path that merely
    refuses *something* does not pass for one that refuses the same thing.
    """
    setup, closing, expected = {
        "two-cycle": ((("t1661", "t1700"),), ("t1700", "t1661"), DependencyCycleError),
        "loop-through-a-child": ((("t1661", "t1420"),), ("t1431", "t1661"), DependencyCycleError),
        "wait-on-an-ancestor": ((), ("t1431", "t1420"), ValueError),
    }[shape]

    for edge in setup:
        add_per_edge(family, *edge)
    with pytest.raises(expected) as per_edge_refusal:
        add_per_edge(family, *closing)

    with pytest.raises(expected) as batched_refusal:
        add_batched(family, load_graph(family), *closing)

    assert str(batched_refusal.value) == str(per_edge_refusal.value), (
        "the two arms refuse the same shape with different words: there are two cycle "
        "rules, not one"
    )


def test_the_batched_arm_folds_an_accepted_edge_into_the_graph_it_was_given(
    db_session: Session,
):
    """C6's other half, stated as behaviour rather than as an implementation detail:
    an edge accepted against a graph is visible to the next question asked of that
    same graph. Shape 7 proves it via a refusal; this proves it via the graph the
    caller still holds, so an implementation that re-reads the database to answer the
    second question (correct, but not batched) is told apart from one that does not
    fold at all.
    """
    rows(db_session, "a", "b", "c")
    graph = load_graph(db_session)
    add_batched(db_session, graph, "a", "b")
    add_batched(db_session, graph, "b", "c")

    assert graph.wait_path("a", {"c"}), (
        "the graph the caller holds does not know 'a' reaches 'c' through the two "
        "edges it just accepted"
    )


# --- C3: no multi-edge path loads the graph per edge --------------------------------


@pytest.fixture(name="loader_calls")
def loader_calls_fixture(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Count every `load_wait_graph` the code under test performs, whichever site
    reaches it. One counter for every site in the census, rather than one test per
    site, so a site nobody listed is counted too.

    Patched on every module that holds the name, not only on `ticket_dependencies`:
    a consumer that did `from ... import load_wait_graph` binds its own reference, and
    a counter that watched only the defining module would report zero for it and the
    test would pass by not looking.
    """
    api = wait_graph_api()
    real = api.load_wait_graph
    calls: list[str] = []

    def counted(session, *args, **kwargs):
        calls.append("load_wait_graph")
        return real(session, *args, **kwargs)

    for module in list(sys.modules.values()):
        if getattr(module, "load_wait_graph", None) is real:
            monkeypatch.setattr(module, "load_wait_graph", counted)
    assert api.load_wait_graph is counted
    yield calls


def _studio_draft(edges_per_feature: int) -> list:
    """A small plan: one initiative, one milestone, six features, each waiting on up
    to ``edges_per_feature`` lower-numbered siblings. Small on purpose — this is a
    count of loader invocations, and the 121-item reference plan is measured for cost
    in `test_studio_plan_commit_cost.py`."""
    from loregarden.models.domain import TicketStudioDraftItem, WorkItemType

    items = [
        TicketStudioDraftItem(ref="init", work_item_type=WorkItemType.INITIATIVE, title="Plan"),
        TicketStudioDraftItem(
            ref="m", work_item_type=WorkItemType.MILESTONE, parent_ref="init", title="Milestone"
        ),
    ]
    for position in range(6):
        item = TicketStudioDraftItem(
            ref=f"f-{position}",
            work_item_type=WorkItemType.FEATURE,
            parent_ref="m",
            title=f"Feature {position}",
        )
        for back in range(1, edges_per_feature + 1):
            if position - back >= 0:
                item.depends_on.append(f"f-{position - back}")
        items.append(item)
    return items


def _commit(session: Session, draft: list) -> None:
    from loregarden.models.domain.ticket_studio_schemas import TicketStudioSessionCreate
    from loregarden.services.tickets.ticket_studio_service import TicketStudioService

    service = TicketStudioService(session)
    created = service.create_session(
        TicketStudioSessionCreate(workspace_slug="loregarden", title="Plan")
    )
    service.update_draft(created.id, draft)
    service.commit_session(created.id)


def test_no_site_loads_the_wait_graph_once_per_edge(db_session: Session, loader_calls: list[str]):
    """C3, as one test over the whole census rather than one test per site.

    A commit of a draft with five times the edges must load the graph exactly as
    many times as a commit of the one-edge-per-feature draft: the count is per
    batched call, not per edge. Counting invocations rather than naming the three
    sites means a fourth site nobody listed is counted too.
    """
    _commit(db_session, _studio_draft(edges_per_feature=1))
    with_few = len(loader_calls)
    loader_calls.clear()

    _commit(db_session, _studio_draft(edges_per_feature=5))
    with_many = len(loader_calls)

    assert with_few > 0, (
        "no site loaded a wait graph at all: the commit is not going through the batched primitive"
    )
    assert with_many == with_few, (
        f"the commit loaded the wait graph {with_few} times over 5 edges and "
        f"{with_many} times over 15: it loads per edge, not per batched call"
    )
    assert with_many <= 4, (
        f"{with_many} loads for one commit: write_edges and the integration-review "
        "pass are two batched calls, and anything past a handful is a site that "
        "reloads inside its own batch"
    )


def test_wait_loops_loads_the_graph_once_for_the_whole_database(
    db_session: Session, loader_calls: list[str]
):
    """The census's third site, and the one that runs under the reconcile timer over
    every stored edge: the same quadratic as the commit path, at a wider scale."""
    rows(db_session, "a", "b", "c", "d", "e")
    graph = load_graph(db_session)
    for dependent, prerequisite in (("a", "b"), ("b", "c"), ("c", "d"), ("d", "e")):
        add_batched(db_session, graph, dependent, prerequisite)
    loader_calls.clear()

    dependencies_module.wait_loops(db_session)

    assert len(loader_calls) <= 1, (
        f"wait_loops loaded the graph {len(loader_calls)} times over 4 edges: once per "
        "edge is the defect, not once per call"
    )


def test_the_integration_review_pass_loads_the_graph_once_for_the_whole_commit(
    db_session: Session, loader_calls: list[str]
):
    """`link_review_to_siblings` adds one edge per sibling; the graph it validates
    against is the batch's, held across the whole linking pass."""
    from loregarden.models.domain import WorkItemType
    from loregarden.services.integration_review import ensure_reviews_for_tickets

    rows(db_session, "feat")
    feature = db_session.get(Ticket, "feat")
    assert feature is not None
    feature.work_item_type = WorkItemType.FEATURE
    db_session.add(feature)
    db_session.commit()
    for index in range(6):
        rows(db_session, f"child-{index}")
        parent(db_session, f"child-{index}", "feat")
    loader_calls.clear()

    ensure_reviews_for_tickets(db_session, ["feat"])

    assert len(loader_calls) <= 1, (
        f"the review pass loaded the graph {len(loader_calls)} times while linking one "
        "review to six siblings: it loads per edge, not per commit"
    )


def test_ancestor_waits_is_left_alone_and_was_already_batched(db_session: Session):
    """It loads its parent map once at ticket_dependencies.py:174 and walks it in
    Python — its docstring says so, and the plan stage listed it as "the same
    quadratic" by mistake. Pinned here so a later pass does not rewrite a function
    that is already right and claim a win for it: its statement count does not grow
    with the edge count, with or without this ticket's WaitGraph.
    """
    from sqlalchemy import event

    rows(db_session, "a", "b", "c", "d", "e", "f")
    engine = db_session.get_bind()

    def statements_for_ancestor_waits() -> int:
        seen: list[int] = []
        db_session.expire_all()

        def record(_conn, _cursor, _statement, params, _context, _many) -> None:
            seen.append(len(params) if params is not None else 0)

        event.listen(engine, "before_cursor_execute", record)
        try:
            dependencies_module.ancestor_waits(db_session)
        finally:
            event.remove(engine, "before_cursor_execute", record)
        return len(seen)

    add_per_edge(db_session, "a", "b")
    with_one = statements_for_ancestor_waits()
    for dependent, prerequisite in (("b", "c"), ("c", "d"), ("d", "e"), ("e", "f")):
        add_per_edge(db_session, dependent, prerequisite)
    with_five = statements_for_ancestor_waits()

    assert with_five == with_one, (
        f"ancestor_waits ran {with_one} statements over one edge and {with_five} over "
        "five: it used to load the parent map once and walk it in Python"
    )


# --- the break pass: implementations these tests would otherwise let through -------


def test_a_graph_loaded_now_sees_an_edge_written_before_it(db_session: Session):
    """Kills the module-level cache.

    `load_wait_graph` memoised on the module passes the ceiling, the growth curve and
    every loader count in this file while answering from a snapshot that may be an
    hour old — and then `add_dependency` permits an edge that closes a loop against
    rows the cache never saw. Each load must read the database.
    """
    rows(db_session, "a", "b")
    load_graph(db_session)  # a first load, which a cache would keep
    add_per_edge(db_session, "a", "b")

    assert load_graph(db_session).wait_path("a", {"b"}), (
        "a graph loaded after the edge was written does not know about it: the loader "
        "is answering from a cache, not from the database"
    )


def test_the_graph_is_not_shared_between_two_sessions_of_the_same_process(
    db_session: Session,
):
    """The same mutation seen from the other side: two callers must not be handed one
    graph object, or one batch's `add_edge` refuses the other batch's legal edge."""
    rows(db_session, "a", "b", "c")
    first = load_graph(db_session)
    second = load_graph(db_session)
    add_batched(db_session, first, "a", "b")

    add_batched(db_session, second, "c", "b")

    assert TicketDependencyService(db_session).prerequisites("c") == ["b"]
    assert first is not second, "two loads handed back one graph object"


def test_an_edge_the_batch_refused_is_not_folded_into_the_graph(db_session: Session):
    """Kills `add_edge` called before the check instead of after it.

    An implementation that folds the edge in and then asks whether the graph has a
    loop refuses correctly — and leaves the refused edge in the graph, so every later
    question in the batch is answered against a world containing an edge nobody
    stored. Here `b -> a` is refused, and `c -> b` is legal and must still be written.
    """
    rows(db_session, "a", "b", "c")
    graph = load_graph(db_session)
    add_batched(db_session, graph, "a", "b")
    with pytest.raises(DependencyCycleError):
        add_batched(db_session, graph, "b", "a")

    add_batched(db_session, graph, "c", "a")

    assert TicketDependencyService(db_session).prerequisites("c") == ["a"]
    assert not graph.wait_path("b", {"a"}), (
        "the graph still carries the edge it refused: the fold happens before the "
        "check, not after it"
    )


def test_the_batched_arm_is_idempotent_on_an_edge_it_already_holds(db_session: Session):
    """`add_dependency` is idempotent, and `write_edges` relies on it. An
    implementation that folds an accepted edge in and then re-offers it must return
    the stored row, not refuse it as a one-edge loop against its own fold."""
    rows(db_session, "a", "b")
    graph = load_graph(db_session)

    first = add_batched(db_session, graph, "a", "b")
    again = add_batched(db_session, graph, "a", "b")

    assert first.id == again.id
    assert TicketDependencyService(db_session).prerequisites("a") == ["b"]


def test_loading_a_graph_over_an_empty_database_answers_rather_than_raises(
    db_session: Session,
):
    """The empty case. `propose_plan` reaches this path on a workspace with no
    tickets at all, and a loader that builds its maps from a first row raises there."""
    graph = load_graph(db_session)

    assert graph.wait_path("nobody", {"nothing"}) == []
    assert graph.ancestors("nobody") == set()


def test_a_graph_walk_terminates_on_a_parent_cycle_already_in_the_database(
    db_session: Session,
):
    """`ancestor_ids` is bounded by a seen-set so "a stored parent cycle cannot hang
    the writer that would report it". The in-memory walk inherits that duty: without
    it, the fix turns a reportable bad state into a hung commit.
    """
    rows(db_session, "x", "y")
    for child, of in (("x", "y"), ("y", "x")):
        row = db_session.get(Ticket, child)
        assert row is not None
        row.parent_ticket_id = of
        db_session.add(row)
    db_session.commit()

    graph = load_graph(db_session)

    assert "y" in graph.ancestors("x")
    assert graph.wait_path("x", {"nothing-reachable"}) == []
