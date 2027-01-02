"""A single-pair wait question must not cost the whole database.

C11 (lg-carry-product-3348, scope round). This ticket paid cycle detection once
per *batch* instead of once per edge, and paid for it by inverting the cost of the
single-pair question: `wait_path(session, start, targets)` at
`ticket_dependencies.py:502` now calls `load_wait_graph` on every invocation —
three whole-table reads, 4,149 tickets plus 1,621 edges on the live database —
where it used to run a BFS bounded by the *reachable* set, a handful of small
statements for a task-level ticket. `add_dependency` does the same at :243 when no
`graph=` is passed.

So C3 and C11 are the two directions of one rule over one primitive:

* **C3** — a *batch* must not load per edge. `test_wait_graph_batching.py`.
* **C11** — a *single pair* must not load the whole database, once per pair. Here.

Each site in the spec artifact's `single_pair_census_C11` must take or share one
`WaitGraph` for the whole operation and hand it to `add_dependency`. The count is
per operation, not per pair: five overlapping siblings must cost what one does.

`operations/ticket_links._add_dependency` is excluded **by name** — one edge from
one REST or agent call is one load for one question, the trade this ticket made on
purpose — and is pinned below so the exclusion reads as a decision, not an
omission.

Three things this file deliberately does not do.

1. It does not edit an assertion in `test_sibling_overlap_order.py` or
   `test_sibling_overlap_park.py`. C11 changes how often the question is asked,
   never what a cycle is; a test that had to be edited to accommodate the graph is
   the signal the rule moved, which Out of scope forbids.
2. It does not accept a load count bought by asking fewer questions. Every
   counting test here is paired with a behavioural one, because `return False`
   from `already_ordered` loads nothing at all and passes a count on its own.
3. It does not accept a count met by caching the loader across calls — explicitly
   out of scope, a second source of truth for what a cycle is.
   `test_each_operation_loads_its_own_graph_...` is that test.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from unittest.mock import MagicMock

import pytest
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ArtifactKind,
    Ticket,
    TicketDependency,
    TicketState,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.path_claim_enums import StageParkReason
from loregarden.services.acceptance_criteria import serialize_criteria
from loregarden.services.dependency_hold import link_reported_prerequisites
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.oversized_ticket_split import (
    SPLIT_AT_ACCEPTANCE_CRITERIA,
    split_oversized_ticket,
)
from loregarden.services.sibling_claims_view import sibling_claims_view
from loregarden.services.sibling_overlap_order import (
    ORDER_CREATED_BY,
    already_ordered,
    order_after_overlapping_siblings,
    unordered_overlaps,
)
from loregarden.services.sibling_overlap_resolution import (
    SiblingOverlapPark,
    wait_for_siblings,
)
from loregarden.services.tickets.ticket_dependencies import (
    ANCESTOR_WAIT_REFUSED,
    DependencyCycleError,
    TicketDependencyService,
)
from loregarden.services.tickets.ticket_service import TicketService
from loregarden.testing.factories import DEFAULT_CRITERIA, NO_REPO, make_artifact, make_ticket
from sqlmodel import Session, select

# The counter is `test_wait_graph_batching`'s, imported rather than rewritten: one
# definition of "a load" for both directions of the rule. pytest collects the
# imported factory under its own fixture name, `loader_calls`.
from tests.test_wait_graph_batching import (  # noqa: F401 - collected as a fixture
    loader_calls_fixture,
)

LAND = "server/loregarden/services/land_ticket.py"
#: One over the cap, so the split is the one `split_oversized_ticket` asks for.
SPLIT_CRITERIA = [
    f"AC{n} — criterion number {n}" for n in range(1, SPLIT_AT_ACCEPTANCE_CRITERIA + 2)
]
#: Five is the criterion's own number: enough that per-pair loading reads as a
#: count rather than as noise, and the shape a claims view meets on real data.
SIBLINGS = 5


class Overlap:
    """A ticket with five in-flight siblings, every one of them claiming `LAND`."""

    def __init__(self, ticket: Ticket, siblings: list[Ticket], milestone: Ticket) -> None:
        self.ticket = ticket
        self.siblings = siblings
        self.milestone = milestone


def _plan(session: Session, ticket: Ticket, files: list[str]) -> None:
    """The plan row only. Deliberately NOT through
    `OrchestrationCallbackService.attach_artifact`, which calls `order_on_claim`
    the moment a plan lands: a fixture built through it arrives with every sibling
    already ordered, so the operation under test finds nothing to ask about and
    the count passes by having no pairs."""
    make_artifact(
        session,
        ticket_id=ticket.id,
        kind=ArtifactKind.PLAN,
        title="Plan",
        content={"approach": "x", "modules_touched": files},
    )


def _edges(session: Session) -> set[tuple[str, str]]:
    return {
        (row.ticket_id, row.depends_on_ticket_id)
        for row in session.exec(select(TicketDependency)).all()
    }


@pytest.fixture(name="overlap")
def overlap_fixture(db_session: Session) -> Overlap:
    """One milestone, one ticket, five siblings, all in flight and all planning
    the same file — so every sibling is an unordered overlap of the ticket and the
    per-pair loader is asked `SIBLINGS` times rather than once."""
    seeded = db_session.exec(select(Ticket)).first()
    assert seeded is not None
    milestone = make_ticket(
        db_session,
        workspace_id=seeded.workspace_id,
        external_id="ms-single-pair",
        work_item_type=WorkItemType.MILESTONE,
    )
    siblings = [
        make_ticket(
            db_session,
            workspace_id=seeded.workspace_id,
            external_id=f"sib-single-pair-{n}",
            parent_ticket_id=milestone.id,
            work_item_type=WorkItemType.FEATURE,
            state=TicketState.IN_PROGRESS,
        )
        for n in range(SIBLINGS)
    ]
    ticket = make_ticket(
        db_session,
        workspace_id=seeded.workspace_id,
        external_id="tkt-single-pair",
        parent_ticket_id=milestone.id,
        work_item_type=WorkItemType.FEATURE,
        state=TicketState.IN_PROGRESS,
    )
    for sibling in siblings:
        _plan(db_session, sibling, [LAND])
    _plan(db_session, ticket, [LAND])
    return Overlap(ticket=ticket, siblings=siblings, milestone=milestone)


def _park(session: Session, overlap: Overlap) -> Approval:
    approval = Approval(
        kind=ApprovalKind.STAGE_PARK,
        title="Sibling overlap",
        tool_name=StageParkReason.SIBLING_OVERLAP,
        ticket_id=overlap.ticket.id,
        workspace_id=overlap.ticket.workspace_id,
        tool_input_json=SiblingOverlapPark(
            sibling_ids=[s.id for s in overlap.siblings],
            sibling_external_ids=[s.external_id for s in overlap.siblings],
        ).model_dump_json(),
    )
    session.add(approval)
    session.commit()
    return approval


# --- C11: one load per operation, whatever the operation's pair count -------------
#
# One test over the census rather than one per site, so a site nobody listed is
# counted too — the shape `test_no_site_loads_the_wait_graph_once_per_edge` uses
# for C3. The parametrisation exists so a failure names its site.


def _op_sibling_claims_view(session: Session, overlap: Overlap) -> None:
    """`already_ordered` twice per overlap, once per sibling on the card."""
    view = sibling_claims_view(session, overlap.ticket)
    assert len(view.siblings) == SIBLINGS


def _op_unordered_overlaps(session: Session, overlap: Overlap) -> None:
    read = unordered_overlaps(session, overlap.ticket)
    assert len(read.overlaps) == SIBLINGS, (
        "the fixture no longer produces five unordered overlaps, so this counts "
        f"{len(read.overlaps)} pairs rather than five and proves nothing"
    )


def _op_order_after_overlapping_siblings(session: Session, overlap: Overlap) -> None:
    ordering = order_after_overlapping_siblings(session, overlap.ticket, stage_key="plan")
    assert len(ordering.ordered) == SIBLINGS


def _op_wait_for_siblings(session: Session, overlap: Overlap) -> None:
    wait_for_siblings(session, overlap.ticket, _park(session, overlap))
    assert len(_edges(session)) == SIBLINGS


def _op_link_reported_prerequisites(session: Session, overlap: Overlap) -> None:
    problems = link_reported_prerequisites(
        session, overlap.ticket, [s.external_id for s in overlap.siblings]
    )
    assert problems == []


def _op_create_ticket_with_prerequisites(session: Session, overlap: Overlap) -> None:
    """`create_ticket` asks the question TWICE per prerequisite, not once: the
    `add_dependency` loop the census names at ticket_service.py:281, and
    `refuse_prerequisites_for_new_child`, which runs a module-level `wait_path`
    per prerequisite at ticket_dependencies.py:151 before the row is written.
    C11 counts per *operation*, so one load must cover both."""
    TicketService(session).create_ticket(
        workspace_slug="loregarden",
        title="A new child with five prerequisites",
        work_item_type=WorkItemType.FEATURE,
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=overlap.milestone.id,
        depends_on=overlap.siblings,
    )


SITES: dict[str, Callable[[Session, Overlap], None]] = {
    "sibling_claims_view": _op_sibling_claims_view,
    "unordered_overlaps": _op_unordered_overlaps,
    "order_after_overlapping_siblings": _op_order_after_overlapping_siblings,
    "wait_for_siblings": _op_wait_for_siblings,
    "link_reported_prerequisites": _op_link_reported_prerequisites,
    "create_ticket": _op_create_ticket_with_prerequisites,
}


@pytest.mark.parametrize("site", sorted(SITES), ids=sorted(SITES))
def test_a_single_pair_site_loads_the_wait_graph_once_per_operation(
    db_session: Session, overlap: Overlap, loader_calls: list[str], site: str
):
    """C11. Five pairs, one load.

    `<= 1` rather than `== 1` on purpose: a `LazyWaitGraph` with no question to
    answer should load nothing, the shape the spec's `C11_api_shape` prefers for
    the claims view. What is refused is a count that tracks the pair count.
    """
    loader_calls.clear()

    SITES[site](db_session, overlap)

    assert len(loader_calls) <= 1, (
        f"{site} loaded the wait graph {len(loader_calls)} times over {SIBLINGS} "
        "pairs: the single-pair question is paid per pair, not once per operation. "
        "Each census site takes or shares one WaitGraph and hands it to add_dependency."
    )


# --- the sixth census site, which needs a workflow template of its own -------------

_STAGES = [
    {
        "key": "work",
        "name": "Work",
        "agent_id": "planner",
        "skill_name": "",
        "stage_type": "agent",
        "order": 1,
    },
    {
        "key": "done",
        "name": "Done",
        "agent_id": "",
        "skill_name": "",
        "stage_type": "agent",
        "order": 2,
        "terminal": True,
    },
]


@pytest.fixture(name="oversized")
def oversized_fixture(db_session: Session) -> Ticket:
    """A feature over the criteria cap, ready to split into six children — five
    adjacent pairs, so five `add_dependency` calls in one zip loop."""
    template = WorkflowTemplate(
        slug="single-pair-tpl",
        name="Single pair split template",
        stages_json=json.dumps(_STAGES),
        transitions_json=json.dumps([{"from": "work", "to": "done", "when": "pass"}]),
        version=1,
    )
    db_session.add(template)
    db_session.commit()
    workspace = Workspace(
        slug="single-pair-ws",
        name="single-pair-ws",
        repo_path=NO_REPO,
        workflow_template_id=template.id,
    )
    db_session.add(workspace)
    db_session.commit()
    ticket = make_ticket(
        db_session,
        workspace_id=workspace.id,
        external_id="split-single-pair",
        title="Big feature",
        work_item_type=WorkItemType.FEATURE,
    )
    ticket.acceptance_criteria_json = serialize_criteria(SPLIT_CRITERIA)
    db_session.add(ticket)
    db_session.commit()
    OrchestrationService(db_session).ensure_workflow_instance(ticket, commit=True)
    db_session.refresh(ticket)
    return ticket


def _split_groups(parts: int) -> list[list[str]]:
    """Every criterion exactly once, spread over ``parts`` children — the split
    refuses a reply that drops or duplicates one."""
    groups: list[list[str]] = [[] for _ in range(parts)]
    for index, criterion in enumerate(SPLIT_CRITERIA):
        groups[index % parts].append(criterion)
    return groups


def _split_reply(parts: int) -> str:
    children = [
        {
            "external_id": f"part-{i}",
            "title": f"Part {i}",
            "work_item_type": "capability",
            "description": f"Part {i} of the work.",
            "acceptance_criteria": group,
            "priority": 2,
            "children": [],
        }
        for i, group in enumerate(_split_groups(parts), start=1)
    ]
    return f"```json\n{json.dumps({'children': children})}\n```"


def test_an_oversized_split_loads_the_wait_graph_once_for_the_whole_split(
    db_session: Session, oversized: Ticket, loader_calls: list[str]
):
    """C11's sixth site, `oversized_ticket_split.py:302-303`: one `add_dependency`
    per adjacent child pair inside a zip loop, each loading its own graph today.

    The ceiling is two, not one, and the second is named rather than absorbed: the
    split also calls `ensure_review_child`, whose linking pass is C3's batched call
    and loads one graph of its own. Measured here before the fix: six — five for
    the five-pair chain plus the review pass's one. So two still fails the moment a
    per-pair load comes back, and `== 1` would fail for a reason that is not C11.
    """
    loader_calls.clear()

    split_oversized_ticket(
        db_session, oversized, MagicMock(), generate=lambda _p: _split_reply(SIBLINGS + 1)
    )

    children = [
        row.id
        for row in db_session.exec(
            select(Ticket).where(Ticket.parent_ticket_id == oversized.id)
        ).all()
        if not row.is_integration_review
    ]
    chained = {edge for edge in _edges(db_session) if edge[0] in children and edge[1] in children}
    assert len(chained) == SIBLINGS, (
        f"the split chained {len(chained)} pairs over {len(children)} children, not "
        f"{SIBLINGS}: this counts loads against the wrong number of edges"
    )
    assert len(loader_calls) <= 2, (
        f"the split loaded the wait graph {len(loader_calls)} times while chaining "
        f"{SIBLINGS} adjacent pairs: one graph for the split, passed to each "
        "add_dependency, plus the review pass's own one"
    )


def _created_by(session: Session, edge: tuple[str, str]) -> str:
    row = session.exec(
        select(TicketDependency).where(
            TicketDependency.ticket_id == edge[0],
            TicketDependency.depends_on_ticket_id == edge[1],
        )
    ).one()
    return row.created_by


# --- the exclusion, pinned by name rather than left as an omission -----------------


def test_a_single_rest_edge_still_loads_exactly_one_graph_for_its_one_question(
    db_session: Session, overlap: Overlap, loader_calls: list[str]
):
    """`operations/ticket_links._add_dependency` is out of scope BY NAME: one edge
    from one REST or agent call is one load for one question. Pinned at exactly
    one so neither direction drifts — a second load would be the C11 defect, and
    zero would mean the edge went in without the cycle rule being asked."""
    from loregarden.services.operations.spec import Caller, Transport
    from loregarden.services.operations.ticket_links import DependencyEdge, _add_dependency

    loader_calls.clear()

    _add_dependency(
        db_session,
        DependencyEdge(ticket_id=overlap.ticket.id, depends_on=overlap.siblings[0].id),
        Caller(transport=Transport.REST),
    )

    assert len(loader_calls) == 1, (
        f"one REST edge loaded the graph {len(loader_calls)} times; the census "
        "excludes this site at exactly one load for exactly one question"
    )


# --- the mutations a count alone would let through ---------------------------------


def test_a_view_over_no_overlaps_loads_no_graph_at_all(
    db_session: Session, overlap: Overlap, loader_calls: list[str]
):
    """The empty-input boundary, and the reason `C11_api_shape` prefers
    `LazyWaitGraph` here: a claims view over a ticket nothing collides with should
    pay nothing. A site that loads eagerly passes the `<= 1` count and still reads
    three whole tables on every card render."""
    lonely = make_ticket(
        db_session,
        workspace_id=overlap.ticket.workspace_id,
        external_id="tkt-no-overlap",
        parent_ticket_id=overlap.milestone.id,
        work_item_type=WorkItemType.FEATURE,
        state=TicketState.IN_PROGRESS,
    )
    _plan(db_session, lonely, ["client/src/nowhere.tsx"])
    loader_calls.clear()

    view = sibling_claims_view(db_session, lonely)

    assert view.siblings == []
    assert loader_calls == [], (
        f"a claims view over zero overlaps loaded the graph {len(loader_calls)} "
        "times: there was no pair to ask about"
    )


def test_already_ordered_still_sees_a_pair_ordered_through_a_child(
    db_session: Session, overlap: Overlap
):
    """The cheapest mutation that passes every count in this file: make
    `already_ordered` answer without asking — `return False`, or walk only the
    edge map. It loads nothing, so every `<= 1` holds.

    What it breaks is the lg-milestone-that-1661 shape the module exists for: a
    wait reaching its target only through an owned CHILD. Keeping this behavioural
    assertion beside the counts is what makes the counts worth anything.
    """
    first, second = overlap.siblings[0], overlap.siblings[1]
    child = make_ticket(
        db_session,
        workspace_id=first.workspace_id,
        external_id="child-of-first",
        parent_ticket_id=first.id,
        state=TicketState.IN_PROGRESS,
    )
    TicketDependencyService(db_session).add_dependency(child.id, second.id)

    assert already_ordered(db_session, first.id, second.id), (
        "first waits for second only through its own child, and already_ordered "
        "missed it: the walk no longer follows parent-to-child waits"
    )
    assert already_ordered(db_session, second.id, first.id), (
        "already_ordered is not symmetric in its arguments any more"
    )


def test_each_operation_loads_its_own_graph_rather_than_reusing_the_last_ones(
    db_session: Session, overlap: Overlap, loader_calls: list[str]
):
    """A count met by caching the loader across calls is explicitly out of scope —
    a cache is a second source of truth for what a cycle is. The observable
    consequence of one is an operation answering from a world before an edge
    another writer committed, so this writes an edge BETWEEN two identical reads
    and asserts the second sees it."""
    first, second = overlap.siblings[0], overlap.siblings[1]
    view = sibling_claims_view(db_session, overlap.ticket)
    assert {s.ticket_id for s in view.siblings if s.ordered} == set()

    TicketDependencyService(db_session).add_dependency(overlap.ticket.id, first.id)
    loader_calls.clear()

    again = sibling_claims_view(db_session, overlap.ticket)

    assert {s.ticket_id for s in again.siblings if s.ordered} == {first.id}, (
        "the second claims view did not see an edge written between the two: the "
        "graph is cached across operations, which is a second answer to what a cycle is"
    )
    assert second.id in {s.ticket_id for s in again.siblings}


def test_ordering_skips_a_sibling_that_already_waits_for_this_ticket(
    db_session: Session, overlap: Overlap
):
    """`order_after_overlapping_siblings` writes five edges in one loop and must
    still SKIP — not raise, and not report as `refused` — the one whose edge would
    close a loop. A graph handed in and validated against is the same rule, so the
    other four are still ordered and the caller still gets its ordering back.

    This is the assertion a load count cannot make: an implementation that reaches
    one load by not asking passes every count in this file and orders the sibling
    that already waits for this ticket, which is the strand
    lg-cycles-one-2848/2849 left behind.
    """
    waiting = overlap.siblings[0]
    TicketDependencyService(db_session).add_dependency(waiting.id, overlap.ticket.id)

    ordering = order_after_overlapping_siblings(db_session, overlap.ticket, stage_key="plan")

    assert {o.sibling.id for o in ordering.ordered} == {s.id for s in overlap.siblings[1:]}
    assert ordering.refused == (), (
        "a loop is skipped and logged, not returned as a refused order: "
        f"{[r.reason for r in ordering.refused]}"
    )
    assert (overlap.ticket.id, waiting.id) not in _edges(db_session), (
        "the ticket was ordered after a sibling that already waits for it"
    )


def test_wait_for_siblings_still_lets_the_ticket_go_first_when_a_sibling_waits_for_it(
    db_session: Session, overlap: Overlap
):
    """`wait_for_siblings`' `wait_path` guard at sibling_overlap_resolution.py:58 is
    the cheapest line to delete while reaching one load: with it gone the resolver
    links the reverse edge and `add_dependency` refuses, which is the strand
    lg-cycles-one-2848/2849 left — one ticket blocked, the other waiting on it.

    So: one sibling already waits for the ticket. That sibling must be skipped and
    the other four linked, with no refusal.
    """
    waiting = overlap.siblings[0]
    TicketDependencyService(db_session).add_dependency(waiting.id, overlap.ticket.id)

    wait_for_siblings(db_session, overlap.ticket, _park(db_session, overlap))

    edges = _edges(db_session)
    assert (overlap.ticket.id, waiting.id) not in edges, (
        "the resolver linked a wait on a sibling that already waits for this ticket"
    )
    assert {edge for edge in edges if edge[0] == overlap.ticket.id} == {
        (overlap.ticket.id, sibling.id) for sibling in overlap.siblings[1:]
    }


def test_creating_a_child_under_one_of_its_own_prerequisites_is_still_refused(
    db_session: Session, overlap: Overlap
):
    """`refuse_prerequisites_for_new_child` is the per-prerequisite `wait_path` an
    implementer reaching for one load per `create_ticket` is most likely to drop.
    Dropping it passes the count and lets a child be created under a ticket it
    waits for — the shape lg-milestone-that-2596 was committed first and refused
    after."""
    with pytest.raises(ValueError, match=ANCESTOR_WAIT_REFUSED):
        TicketService(db_session).create_ticket(
            workspace_slug="loregarden",
            title="A child waiting on its own parent",
            work_item_type=WorkItemType.CAPABILITY,
            acceptance_criteria=DEFAULT_CRITERIA,
            parent_ticket_id=overlap.siblings[0].id,
            depends_on=[overlap.siblings[0]],
        )

    assert not db_session.exec(
        select(Ticket).where(Ticket.title == "A child waiting on its own parent")
    ).all(), "the refused create left a row behind"


def test_creating_a_child_under_a_parent_its_prerequisite_already_waits_for_is_refused(
    db_session: Session, overlap: Overlap
):
    """The other arm of the same guard, and the one a graph answers rather than a
    containment check: the prerequisite reaches the new child's ancestor through an
    edge, so a child under it closes the loop."""
    prerequisite = overlap.siblings[0]
    elsewhere = make_ticket(
        db_session,
        workspace_id=prerequisite.workspace_id,
        external_id="feat-elsewhere",
        parent_ticket_id=overlap.milestone.id,
        work_item_type=WorkItemType.FEATURE,
    )
    TicketDependencyService(db_session).add_dependency(prerequisite.id, elsewhere.id)

    with pytest.raises(DependencyCycleError):
        TicketService(db_session).create_ticket(
            workspace_slug="loregarden",
            title="A child under a feature its prerequisite waits for",
            work_item_type=WorkItemType.CAPABILITY,
            acceptance_criteria=DEFAULT_CRITERIA,
            parent_ticket_id=elsewhere.id,
            depends_on=[prerequisite],
        )


def test_link_reported_prerequisites_still_refuses_a_ref_that_closes_a_loop(
    db_session: Session, overlap: Overlap
):
    """One graph for the whole call, folded per accepted edge. A graph loaded once
    and never folded lets two refs of one call close a loop between them; a graph
    that is folded refuses the second and reports it rather than raising."""
    first, second = overlap.siblings[0], overlap.siblings[1]
    TicketDependencyService(db_session).add_dependency(first.id, overlap.ticket.id)

    problems = link_reported_prerequisites(
        db_session, overlap.ticket, [first.external_id, second.external_id]
    )

    assert len(problems) == 1 and first.external_id in problems[0], (
        f"expected the looping ref to be reported and the other linked; got {problems}"
    )
    assert (overlap.ticket.id, second.id) in _edges(db_session)
    assert (overlap.ticket.id, first.id) not in _edges(db_session)


def test_ordering_records_the_same_edges_and_created_by_as_before(
    db_session: Session, overlap: Overlap
):
    """Determinism and the written record: C11 moves no behaviour, so one ordering
    over five siblings writes exactly the five edges it wrote before, under the
    same `created_by`, whatever graph it validated against."""
    ordering = order_after_overlapping_siblings(db_session, overlap.ticket, stage_key="plan")

    assert {o.sibling.id for o in ordering.ordered} == {s.id for s in overlap.siblings}
    assert _edges(db_session) == {(overlap.ticket.id, s.id) for s in overlap.siblings}
    assert {_created_by(db_session, edge) for edge in _edges(db_session)} == {ORDER_CREATED_BY}
