"""The cross-workspace, resumable commit.

Covers the second half of PLAN-COMMIT-FIDELITY (nothing before the commit,
exactly the approved plan after — per-item workspace, every `depends_on` and
`related_to` edge including targets predating the plan, and the document index)
and PLAN-COMMIT-RESUMABLE (b) and (c) (a per-item ledger, nothing created twice,
and the ledger readable from the session read while a commit is in flight).

Written against the public behaviour — `TicketStudioService.commit_session` and
`get_session` — not against `studio_plan_commit`'s internals, so moving code
between the two modules cannot break them. The only mock is a failure injected
into `TicketService.create_ticket` to interrupt a commit mid-flight: there is no
other way to observe a half-landed plan, and everything under it is the real
path (real rows, real edges, real session reads on a second Session).

Ledger contract this stage fixes, since the criteria name the counts but not the
keys: `commit_ledger` on the session read is
`{"items": {ref: external_id}, "edges": [<edge key>], "total_items": int,
"total_edges": int}`. UI-STATE-INFLIGHT's "60 / 129 items, 0 / 236 edges" is
`len(items)`/`total_items` and `len(edges)`/`total_edges`. Recorded as an
assumption on the ticket.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from loregarden.models.domain import (
    Ticket,
    TicketDependency,
    TicketRelation,
    TicketStudioDraftItem,
    TicketStudioSessionStatus,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.ticket_studio_schemas import TicketStudioSessionCreate
from loregarden.services.draft_hierarchy import DraftHierarchyError
from loregarden.services.tickets import studio_plan_commit
from loregarden.services.tickets import ticket_service as ticket_service_module
from loregarden.services.tickets.ticket_documents import MAX_DOCUMENT_CHARS
from loregarden.services.tickets.ticket_studio_service import TicketStudioService
from loregarden.testing.factories import make_ticket, make_workspace_with_workflow
from sqlmodel import Session, select

PLAN_WORKSPACES = ["loregarden", "tinkercg"]


@pytest.fixture
def plan_workspaces(db_session):
    make_workspace_with_workflow(db_session, slug="loregarden")
    make_workspace_with_workflow(db_session, slug="tinkercg")
    return PLAN_WORKSPACES


def draft_item(ref, **kwargs) -> TicketStudioDraftItem:
    kwargs.setdefault("work_item_type", WorkItemType.FEATURE)
    kwargs.setdefault("title", f"Item {ref}")
    return TicketStudioDraftItem(ref=ref, **kwargs)


def make_plan_session(
    db_session,
    items: list[TicketStudioDraftItem],
    *,
    parent_ticket_id: str | None = None,
    documents: list[dict] | None = None,
    plan_workspaces: list[str] | None = None,
):
    """A DRAFT session carrying `items`, its plan workspaces, and its documents."""
    service = TicketStudioService(db_session)
    created = service.create_session(
        TicketStudioSessionCreate(
            workspace_slug="loregarden", title="TinkerCG plan", parent_ticket_id=parent_ticket_id
        )
    )
    service.update_plan_workspaces(created.id, plan_workspaces or PLAN_WORKSPACES)
    service.update_draft(created.id, items)
    if documents:
        service.update_documents(created.id, documents)
    return service, created.id


def tickets_in(session: Session) -> list[Ticket]:
    return list(session.exec(select(Ticket)).all())


def dependency_pairs(session: Session) -> set[tuple[str, str]]:
    """(waiter external_id, prerequisite external_id) for every stored edge."""
    by_id = {row.id: row.external_id for row in tickets_in(session)}
    return {
        (by_id[edge.ticket_id], by_id[edge.depends_on_ticket_id])
        for edge in session.exec(select(TicketDependency)).all()
    }


def relation_pairs(session: Session) -> set[frozenset[str]]:
    by_id = {row.id: row.external_id for row in tickets_in(session)}
    return {
        frozenset({by_id[edge.ticket_id], by_id[edge.related_ticket_id]})
        for edge in session.exec(select(TicketRelation)).all()
    }


# --- nothing before the commit -------------------------------------------------


def test_a_two_workspace_draft_with_edges_and_documents_creates_zero_rows_before_commit(
    db_session, plan_workspaces
):
    """PLAN-COMMIT-FIDELITY: "has created ZERO ticket rows" before `commit_session`."""
    before = len(tickets_in(db_session))
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE, workspace_slug="loregarden"),
        draft_item("a", parent_ref="m-1", workspace_slug="loregarden"),
        draft_item("b", parent_ref="m-1", workspace_slug="tinkercg", depends_on=["a"]),
    ]

    service, session_id = make_plan_session(
        db_session,
        items,
        documents=[
            {
                "ref": "doc-1",
                "ticket_ref": "a",
                "kind": "plan",
                "title": "Phasing plan",
                "summary": "Ordered phases",
            }
        ],
    )

    assert len(tickets_in(db_session)) == before
    assert db_session.exec(select(TicketDependency)).all() == []
    assert service.get_session(session_id).status == TicketStudioSessionStatus.DRAFT


# --- what the commit creates ----------------------------------------------------


def test_each_item_lands_in_the_workspace_its_own_slug_names(db_session, plan_workspaces):
    # One milestone per workspace, which is the plan's own shape (initiative ->
    # per-workspace milestones -> that workspace's tickets). A child in a
    # DIFFERENT workspace from its parent is a separate question, which
    # `ticket_service._validated_parent` refuses for every caller and which no
    # criterion here asks to widen.
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE, workspace_slug="loregarden"),
        draft_item("m-2", work_item_type=WorkItemType.MILESTONE, workspace_slug="tinkercg"),
        draft_item("home", parent_ref="m-1", workspace_slug="loregarden"),
        draft_item("away", parent_ref="m-2", workspace_slug="tinkercg"),
    ]
    service, session_id = make_plan_session(db_session, items)

    service.commit_session(session_id)

    by_title = {row.title: row for row in tickets_in(db_session)}
    home_ws = db_session.get(Ticket, by_title["Item home"].id).workspace_id
    away_ws = db_session.get(Ticket, by_title["Item away"].id).workspace_id
    assert home_ws != away_ws, "both items landed in one workspace — the slug was ignored"


def test_an_item_with_no_slug_lands_in_the_sessions_own_workspace(db_session, plan_workspaces):
    # The pre-change behaviour, which must keep working: `workspace_slug or workspace.slug`.
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        draft_item("a", parent_ref="m-1"),
    ]
    service, session_id = make_plan_session(db_session, items)

    service.commit_session(session_id)

    created = next(row for row in tickets_in(db_session) if row.title == "Item a")
    home = next(row for row in tickets_in(db_session) if row.title == "Item m-1")
    assert created.workspace_id == home.workspace_id


def test_an_initiative_item_lands_in_no_workspace_at_all(db_session, plan_workspaces):
    """ "an `initiative` item in none" — not in the session's workspace as a fallback."""
    items = [
        draft_item("init", work_item_type=WorkItemType.INITIATIVE, title="TinkerCG build"),
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE, parent_ref="init"),
    ]
    service, session_id = make_plan_session(db_session, items)

    service.commit_session(session_id)

    initiative = next(row for row in tickets_in(db_session) if row.title == "TinkerCG build")
    assert initiative.work_item_type == WorkItemType.INITIATIVE
    assert initiative.workspace_id is None


def test_every_item_lands_under_the_sessions_initiative_parent(db_session, plan_workspaces):
    initiative = make_ticket(
        db_session,
        workspace_id=None,
        title="TinkerCG build",
        work_item_type=WorkItemType.INITIATIVE,
    )
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE, workspace_slug="loregarden"),
        draft_item("m-2", work_item_type=WorkItemType.MILESTONE, workspace_slug="tinkercg"),
    ]
    service, session_id = make_plan_session(db_session, items, parent_ticket_id=initiative.id)

    service.commit_session(session_id)

    milestones = [row for row in tickets_in(db_session) if row.title.startswith("Item m-")]
    assert len(milestones) == 2
    assert {row.parent_ticket_id for row in milestones} == {initiative.id}


def test_depends_on_between_draft_refs_becomes_a_real_dependency(db_session, plan_workspaces):
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        draft_item("m-2", work_item_type=WorkItemType.MILESTONE, workspace_slug="tinkercg"),
        draft_item("a", parent_ref="m-1", workspace_slug="loregarden"),
        draft_item("b", parent_ref="m-2", workspace_slug="tinkercg", depends_on=["a"]),
    ]
    service, session_id = make_plan_session(db_session, items)

    service.commit_session(session_id)

    by_title = {row.title: row.external_id for row in tickets_in(db_session)}
    assert (by_title["Item b"], by_title["Item a"]) in dependency_pairs(db_session)


def test_the_dependency_points_the_way_round_the_draft_asked(db_session, plan_workspaces):
    """`depends_on` means "waits for", not "is waited on" — a flipped edge still
    produces one row per draft edge and passes a count-only assertion."""
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        draft_item("a", parent_ref="m-1"),
        draft_item("b", parent_ref="m-1", depends_on=["a"]),
    ]
    service, session_id = make_plan_session(db_session, items)

    service.commit_session(session_id)

    by_title = {row.title: row.external_id for row in tickets_in(db_session)}
    pairs = dependency_pairs(db_session)
    assert (by_title["Item b"], by_title["Item a"]) in pairs
    assert (by_title["Item a"], by_title["Item b"]) not in pairs


def test_related_to_between_draft_refs_becomes_a_real_relation(db_session, plan_workspaces):
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        draft_item("a", parent_ref="m-1"),
        draft_item("b", parent_ref="m-1", related_to=["a"]),
    ]
    service, session_id = make_plan_session(db_session, items)

    service.commit_session(session_id)

    by_title = {row.title: row.external_id for row in tickets_in(db_session)}
    assert frozenset({by_title["Item a"], by_title["Item b"]}) in relation_pairs(db_session)


def test_an_edge_target_that_predates_the_plan_resolves_by_external_id(db_session, plan_workspaces):
    """R3: 33 of the reference's 236 edges point at tickets that already exist.

    A ref-only resolver drops them silently; `resolve_prerequisites` takes a UUID
    or an external id, which is why it is the named resolver.
    """
    existing = make_ticket(
        db_session,
        workspace_id=next(iter(tickets_in(db_session))).workspace_id,
        title="Already here",
        external_id="lg-carry-product-999",
    )
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        draft_item("a", parent_ref="m-1", depends_on=[existing.external_id]),
        draft_item("b", parent_ref="m-1", related_to=[existing.external_id]),
    ]
    service, session_id = make_plan_session(db_session, items)

    service.commit_session(session_id)

    by_title = {row.title: row.external_id for row in tickets_in(db_session)}
    assert (by_title["Item a"], "lg-carry-product-999") in dependency_pairs(db_session)
    assert frozenset({by_title["Item b"], "lg-carry-product-999"}) in relation_pairs(db_session)


def test_an_edge_target_resolved_by_uuid_also_lands(db_session, plan_workspaces):
    existing = make_ticket(
        db_session,
        workspace_id=next(iter(tickets_in(db_session))).workspace_id,
        title="Already here",
    )
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        draft_item("a", parent_ref="m-1", depends_on=[existing.id]),
    ]
    service, session_id = make_plan_session(db_session, items)

    service.commit_session(session_id)

    by_title = {row.title: row.external_id for row in tickets_in(db_session)}
    assert (by_title["Item a"], existing.external_id) in dependency_pairs(db_session)


def test_an_edge_target_is_pre_resolved_before_anything_is_created(db_session, plan_workspaces):
    """Plan step 3: "pre-resolve every edge target before creating anything".

    R3's other half — a resolver that raises at item 60 leaves 59 real tickets.
    An unresolvable EXISTING target must refuse the commit with zero rows written.
    """
    before = len(tickets_in(db_session))
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        draft_item("a", parent_ref="m-1"),
        draft_item("b", parent_ref="m-1", depends_on=["lg-carry-product-does-not-exist"]),
    ]
    service, session_id = make_plan_session(db_session, items)

    with pytest.raises(ValueError):
        service.commit_session(session_id)

    assert len(tickets_in(db_session)) == before
    assert service.get_session(session_id).status == TicketStudioSessionStatus.DRAFT


def test_the_approved_document_index_is_recorded_against_the_committed_tickets(
    db_session, plan_workspaces
):
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        draft_item("a", parent_ref="m-1"),
    ]
    service, session_id = make_plan_session(
        db_session,
        items,
        documents=[
            {
                "ref": "doc-1",
                "ticket_ref": "a",
                "kind": "plan",
                "title": "Phasing plan",
                "summary": "Ordered phases for the build",
            }
        ],
    )

    service.commit_session(session_id)

    created = next(row for row in tickets_in(db_session) if row.title == "Item a")
    from loregarden.services.tickets.ticket_documents import list_artifacts

    listed = list_artifacts(db_session, created, include_ancestors=False)
    matching = [
        entry
        for entry in listed["items"]
        if entry["title"] == "Phasing plan" and entry["kind"] == "plan"
    ]
    assert matching, listed["items"]
    assert matching[0]["summary"] == "Ordered phases for the build"


def test_an_unselected_item_is_not_created_and_neither_are_its_edges(db_session, plan_workspaces):
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        draft_item("a", parent_ref="m-1"),
        draft_item("skipped", parent_ref="m-1", selected=False, depends_on=["a"]),
    ]
    service, session_id = make_plan_session(db_session, items)

    service.commit_session(session_id)

    titles = {row.title for row in tickets_in(db_session)}
    assert "Item skipped" not in titles
    # The only dependency edges are the ones the commit's own integration-review
    # child carries onto its siblings (`integration_review.link_review_to_siblings`,
    # pinned by test_ticket_studio.py:177). None of the DRAFT's edges were written,
    # which is what the unselected item means.
    reviews = {row.external_id for row in tickets_in(db_session) if row.is_integration_review}
    assert {pair for pair in dependency_pairs(db_session) if pair[0] not in reviews} == set()


def test_an_edge_pointing_at_an_UNSELECTED_item_refuses_the_commit(db_session, plan_workspaces):
    # Silently dropping it loses an approved edge; creating the unselected item
    # creates a ticket nobody approved. Refusing is the only honest third option.
    before = len(tickets_in(db_session))
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        draft_item("a", parent_ref="m-1", selected=False),
        draft_item("b", parent_ref="m-1", depends_on=["a"]),
    ]
    service, session_id = make_plan_session(db_session, items)

    with pytest.raises(ValueError):
        service.commit_session(session_id)

    assert len(tickets_in(db_session)) == before


# --- edge violations refuse the commit outright ---------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(
            [draft_item("b", parent_ref="m-1", depends_on=["cap-nope"])], id="unknown-ref"
        ),
        pytest.param([draft_item("b", parent_ref="m-1", depends_on=["b"])], id="self-edge"),
        pytest.param([draft_item("b", parent_ref="m-1", depends_on=["m-1"])], id="own-ancestor"),
        pytest.param(
            [draft_item("b", parent_ref="m-1", workspace_slug="nowhere")], id="slug-off-plan"
        ),
    ],
)
def test_a_draft_carrying_an_edge_violation_commits_zero_tickets_and_stays_draft(
    db_session, plan_workspaces, bad
):
    """PLAN-COMMIT-RESUMABLE (a): "commits ZERO tickets and leaves the session in DRAFT"."""
    before = len(tickets_in(db_session))
    items = [draft_item("m-1", work_item_type=WorkItemType.MILESTONE), *bad]
    service, session_id = make_plan_session(db_session, items)

    with pytest.raises((ValueError, DraftHierarchyError)):
        service.commit_session(session_id)

    assert len(tickets_in(db_session)) == before
    assert service.get_session(session_id).status == TicketStudioSessionStatus.DRAFT
    assert service.get_session(session_id).commit_ledger.get("items", {}) == {}


def test_a_cycle_across_many_edges_is_refused_before_any_row_is_created(
    db_session, plan_workspaces
):
    before = len(tickets_in(db_session))
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        *[
            draft_item(f"n-{i}", parent_ref="m-1", depends_on=[f"n-{(i + 1) % 12}"])
            for i in range(12)
        ],
    ]
    service, session_id = make_plan_session(db_session, items)

    with pytest.raises((ValueError, DraftHierarchyError)):
        service.commit_session(session_id)

    assert len(tickets_in(db_session)) == before


def test_the_refusal_names_every_violation_not_just_the_first(db_session, plan_workspaces):
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        draft_item("bad-ref", parent_ref="m-1", depends_on=["cap-nope"]),
        draft_item("bad-slug", parent_ref="m-1", workspace_slug="nowhere"),
    ]
    service, session_id = make_plan_session(db_session, items)

    with pytest.raises((ValueError, DraftHierarchyError)) as caught:
        service.commit_session(session_id)

    message = str(caught.value)
    assert "cap-nope" in message
    assert "nowhere" in message


# --- the ledger -----------------------------------------------------------------


def test_the_ledger_covers_every_item_and_edge_once_the_commit_finishes(
    db_session, plan_workspaces
):
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        draft_item("m-2", work_item_type=WorkItemType.MILESTONE, workspace_slug="tinkercg"),
        draft_item("a", parent_ref="m-1", workspace_slug="loregarden"),
        draft_item(
            "b", parent_ref="m-2", workspace_slug="tinkercg", depends_on=["a"], related_to=["a"]
        ),
    ]
    service, session_id = make_plan_session(db_session, items)

    service.commit_session(session_id)

    view = service.get_session(session_id)
    ledger = view.commit_ledger
    assert set(ledger["items"]) == {"m-1", "m-2", "a", "b"}
    assert ledger["total_items"] == 4
    assert ledger["total_edges"] == 2
    assert len(ledger["edges"]) == 2
    assert view.status == TicketStudioSessionStatus.COMMITTED
    # ref → created EXTERNAL id, which is what the recovery list reads out.
    created = {row.external_id for row in tickets_in(db_session)}
    assert set(ledger["items"].values()) <= created


def test_the_session_leaves_draft_only_once_the_ledger_covers_every_edge(
    db_session, plan_workspaces, monkeypatch
):
    """PLAN-COMMIT-RESUMABLE (b): "leaves DRAFT only once the ledger covers every
    selected item AND every edge" — a commit that creates all tickets and then
    dies on the edges must NOT read as committed."""
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        draft_item("a", parent_ref="m-1"),
        draft_item("b", parent_ref="m-1", depends_on=["a"]),
    ]
    service, session_id = make_plan_session(db_session, items)

    from loregarden.services.tickets import ticket_dependencies

    def explode(*args, **kwargs):
        raise RuntimeError("edge write failed")

    monkeypatch.setattr(
        ticket_dependencies.TicketDependencyService, "add_dependency", explode, raising=True
    )

    with pytest.raises(RuntimeError):
        service.commit_session(session_id)

    view = service.get_session(session_id)
    assert view.status == TicketStudioSessionStatus.DRAFT
    assert len(view.commit_ledger["items"]) == 3
    assert view.commit_ledger["edges"] == []


def interrupt_after(monkeypatch, stop_after: int) -> None:
    """Make the `stop_after`-th `create_ticket` raise, leaving the earlier ones real."""
    real = ticket_service_module.TicketService.create_ticket
    calls = {"n": 0}

    def counted(self, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] > stop_after:
            raise RuntimeError("commit interrupted")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(ticket_service_module.TicketService, "create_ticket", counted)


def test_a_commit_interrupted_part_way_leaves_the_ledger_at_what_it_created(
    db_session, plan_workspaces, monkeypatch
):
    """R2 at the scale the copy quotes, scaled down: stop at item 3 of 8."""
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        *[draft_item(f"n-{i}", parent_ref="m-1") for i in range(7)],
    ]
    service, session_id = make_plan_session(db_session, items)
    interrupt_after(monkeypatch, 3)

    with pytest.raises(RuntimeError):
        service.commit_session(session_id)

    view = service.get_session(session_id)
    assert len(view.commit_ledger["items"]) == 3
    assert view.commit_ledger["total_items"] == 8
    assert view.status == TicketStudioSessionStatus.DRAFT


def test_re_running_an_interrupted_commit_creates_nothing_twice(
    db_session, plan_workspaces, monkeypatch
):
    """PLAN-COMMIT-RESUMABLE (b): "creates nothing twice, skips what the ledger holds"."""
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        *[draft_item(f"n-{i}", parent_ref="m-1") for i in range(7)],
        draft_item("last", parent_ref="m-1", depends_on=["n-0"]),
    ]
    service, session_id = make_plan_session(db_session, items)
    before = len(tickets_in(db_session))
    interrupt_after(monkeypatch, 3)

    with pytest.raises(RuntimeError):
        service.commit_session(session_id)
    created_first_pass = {row.external_id for row in tickets_in(db_session)}
    assert len(created_first_pass) == before + 3

    monkeypatch.undo()
    result = service.commit_session(session_id)

    after = tickets_in(db_session)
    # 9 draft items, plus the one integration-review child m-1 earns once it has
    # children (existing Ticket Studio commit behaviour, test_ticket_studio.py:177).
    reviews = [row for row in after if row.is_integration_review]
    assert len(reviews) == 1
    assert len(after) == before + 10, "an item was created twice"
    # Every ticket the first pass created is still the SAME row, not a duplicate.
    assert created_first_pass <= {row.external_id for row in after}
    titles = [row.title for row in after]
    assert len(titles) == len(set(titles)), "a duplicate title means a re-created item"
    view = service.get_session(session_id)
    assert view.status == TicketStudioSessionStatus.COMMITTED
    assert len(view.commit_ledger["items"]) == 9
    assert result.created_count >= 9


def test_an_edge_already_in_the_ledger_is_not_written_twice(
    db_session, plan_workspaces, monkeypatch
):
    """Resuming must skip LANDED EDGES too, not only items.

    An implementation that ledgers items and replays all edges passes every
    item-level test above; the second `add_dependency` is idempotent in this
    tree, so the only way to see the defect is on the ledger itself.
    """
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        draft_item("a", parent_ref="m-1"),
        draft_item("b", parent_ref="m-1", depends_on=["a"]),
        draft_item("c", parent_ref="m-1", depends_on=["a"]),
    ]
    service, session_id = make_plan_session(db_session, items)

    from loregarden.services.tickets import ticket_dependencies

    real_add = ticket_dependencies.TicketDependencyService.add_dependency
    calls = {"n": 0}

    def counted(self, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("commit interrupted")
        return real_add(self, *args, **kwargs)

    monkeypatch.setattr(ticket_dependencies.TicketDependencyService, "add_dependency", counted)
    with pytest.raises(RuntimeError):
        service.commit_session(session_id)
    assert len(service.get_session(session_id).commit_ledger["edges"]) == 1

    monkeypatch.undo()
    writes = {"n": 0}
    # The plan's own tickets, captured before the resume: the integration-review
    # child the commit adds at the end also writes dependencies onto its siblings,
    # and those are neither the draft's edges nor anything the ledger holds.
    plan_ticket_ids = {
        row.id for row in db_session.exec(select(Ticket)).all() if row.title.startswith("Item ")
    }

    def tallied(self, *args, **kwargs):
        if args and args[0] in plan_ticket_ids:
            writes["n"] += 1
        return real_add(self, *args, **kwargs)

    monkeypatch.setattr(ticket_dependencies.TicketDependencyService, "add_dependency", tallied)
    service.commit_session(session_id)

    assert writes["n"] == 1, "the resume replayed an edge the ledger already held"
    assert len(service.get_session(session_id).commit_ledger["edges"]) == 2


def test_a_resumed_commit_is_refused_once_the_session_is_committed(db_session, plan_workspaces):
    # `status != DRAFT already refuses` — the stated guard against two concurrent
    # commits of one session. Pinned so a resumable commit does not remove it.
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        draft_item("a", parent_ref="m-1"),
    ]
    service, session_id = make_plan_session(db_session, items)
    service.commit_session(session_id)
    before = len(tickets_in(db_session))

    with pytest.raises(ValueError):
        service.commit_session(session_id)

    assert len(tickets_in(db_session)) == before


def test_the_ledger_is_readable_from_a_separate_session_while_the_commit_runs(
    db_session, isolated_db, plan_workspaces
):
    """PLAN-COMMIT-RESUMABLE (c): "a read taken WHILE a commit is still running
    returns the counts committed so far".

    The read is taken from a DIFFERENT `Session` on the same database, mid-commit,
    which is what `GET /sessions/{id}` is. An implementation that accumulates the
    ledger in memory and writes it once at the end passes every other ledger test
    here and fails this one — and that failure is exactly what empties the item
    number out of UI-STATE-INFLIGHT and UI-STATE-ERROR.
    """
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        *[draft_item(f"n-{i}", parent_ref="m-1") for i in range(5)],
    ]
    service, session_id = make_plan_session(db_session, items)

    seen: list[int] = []
    real = ticket_service_module.TicketService.create_ticket

    def observing(self, *args, **kwargs):
        created = real(self, *args, **kwargs)
        # The integration-review child is created after the plan is complete, by
        # which time the ledger legitimately holds every item; reading there would
        # say nothing about whether the ledger was written as the commit ran.
        if kwargs.get("is_integration_review"):
            return created
        with Session(isolated_db) as reader:
            view = TicketStudioService(reader).get_session(session_id)
            seen.append(len(view.commit_ledger.get("items", {})))
        return created

    ticket_service_module.TicketService.create_ticket = observing
    try:
        service.commit_session(session_id)
    finally:
        ticket_service_module.TicketService.create_ticket = real

    assert seen, "create_ticket was never reached"
    assert max(seen) > 0, "a concurrent read saw an empty ledger for the whole commit"
    assert seen == sorted(seen), f"the ledger counts went backwards mid-commit: {seen}"
    assert max(seen) < 6, "the ledger already held every item before the last one was created"


def test_the_in_flight_read_reports_the_total_so_a_count_can_be_rendered(
    db_session, isolated_db, plan_workspaces
):
    # "60 of 129" needs the denominator while the commit runs, not after it.
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        *[draft_item(f"n-{i}", parent_ref="m-1") for i in range(5)],
    ]
    service, session_id = make_plan_session(db_session, items)

    totals: list[int] = []
    real = ticket_service_module.TicketService.create_ticket

    def observing(self, *args, **kwargs):
        created = real(self, *args, **kwargs)
        if kwargs.get("is_integration_review"):
            return created
        with Session(isolated_db) as reader:
            totals.append(
                TicketStudioService(reader).get_session(session_id).commit_ledger.get("total_items")
            )
        return created

    ticket_service_module.TicketService.create_ticket = observing
    try:
        service.commit_session(session_id)
    finally:
        ticket_service_module.TicketService.create_ticket = real

    assert totals and all(total == 6 for total in totals), totals


# --- the break pass: mutations the tests above leave alive -----------------------


def test_the_ledger_total_counts_only_the_SELECTED_items_edges(db_session, plan_workspaces):
    """Weakness: `total_edges` summed over the whole draft never reaches `len(edges)`,
    so the in-flight copy reads "236 / 300 edges" forever and the session,
    gated on "the ledger covers every edge", never leaves DRAFT."""
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        draft_item("a", parent_ref="m-1"),
        draft_item("b", parent_ref="m-1", depends_on=["a"]),
        draft_item("skipped", parent_ref="m-1", selected=False, related_to=["a"]),
    ]
    service, session_id = make_plan_session(db_session, items)

    service.commit_session(session_id)

    ledger = service.get_session(session_id).commit_ledger
    assert ledger["total_items"] == 3
    assert ledger["total_edges"] == 1
    assert len(ledger["edges"]) == ledger["total_edges"]


def test_a_session_row_with_a_blank_ledger_column_still_reads(db_session, plan_workspaces):
    """Weakness: `json.loads(row.commit_ledger_json)` on a row migrated with ''.

    Every pre-change session row is one of these, and the read is on the panel's
    poll — a raise here takes the whole studio panel down, not one session.
    """
    from loregarden.models.domain import TicketStudioSession

    service, session_id = make_plan_session(
        db_session, [draft_item("m-1", work_item_type=WorkItemType.MILESTONE)]
    )
    row = db_session.get(TicketStudioSession, session_id)
    row.commit_ledger_json = ""
    row.plan_workspaces_json = ""
    row.documents_json = ""
    db_session.add(row)
    db_session.commit()

    view = service.get_session(session_id)

    assert view.commit_ledger.get("items", {}) == {}
    assert view.plan_workspaces == [] or "loregarden" in view.plan_workspaces
    assert view.documents == []


def test_a_resume_after_the_draft_was_edited_does_not_strand_the_ledger(
    db_session, plan_workspaces, monkeypatch
):
    """Weakness: a resume keyed on ref alone re-uses a ledger entry for a row
    whose title the operator changed in between, so the committed ticket carries
    the OLD title and nothing says so.

    The decided behaviour: an item already in the ledger is skipped — it exists —
    and the stale edit is the operator's to resolve on the real ticket. This test
    pins "skipped, not silently re-created", which is the half that matters.
    """
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        draft_item("a", parent_ref="m-1", title="Original title"),
        draft_item("b", parent_ref="m-1"),
    ]
    service, session_id = make_plan_session(db_session, items)
    interrupt_after(monkeypatch, 2)
    with pytest.raises(RuntimeError):
        service.commit_session(session_id)
    monkeypatch.undo()

    edited = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        draft_item("a", parent_ref="m-1", title="Renamed after the failure"),
        draft_item("b", parent_ref="m-1"),
    ]
    service.update_draft(session_id, edited)
    service.commit_session(session_id)

    titles = [row.title for row in tickets_in(db_session)]
    assert titles.count("Original title") == 1
    assert "Renamed after the failure" not in titles


def test_the_commit_creates_parents_before_children_at_plan_depth(db_session, plan_workspaces):
    """Weakness: an off-by-one in the topological walk shows only past two levels.

    A three-level chain in a non-parents-first draft order is the smallest case
    that catches it; `Unresolved parent_ref` is the symptom.
    """
    items = [
        draft_item("t-1", parent_ref="c-1", work_item_type=WorkItemType.TASK),
        draft_item("c-1", parent_ref="f-1", work_item_type=WorkItemType.CAPABILITY),
        draft_item("f-1", parent_ref="m-1", work_item_type=WorkItemType.FEATURE),
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
    ]
    service, session_id = make_plan_session(db_session, items)

    service.commit_session(session_id)

    rows = {row.title: row for row in tickets_in(db_session)}
    assert rows["Item t-1"].parent_ticket_id == rows["Item c-1"].id
    assert rows["Item c-1"].parent_ticket_id == rows["Item f-1"].id
    assert rows["Item f-1"].parent_ticket_id == rows["Item m-1"].id


def test_an_edge_between_two_items_in_different_workspaces_is_not_dropped(
    db_session, plan_workspaces
):
    """Weakness: resolving an edge target within the waiter's own workspace only.

    37 cross-workspace dependency edges live; a per-workspace resolver drops
    every one of them and reports nothing, because the ref IS in the draft.
    """
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE, workspace_slug="loregarden"),
        draft_item("m-2", work_item_type=WorkItemType.MILESTONE, workspace_slug="tinkercg"),
        draft_item("home", parent_ref="m-1", workspace_slug="loregarden"),
        draft_item("away", parent_ref="m-2", workspace_slug="tinkercg", depends_on=["home"]),
    ]
    service, session_id = make_plan_session(db_session, items)

    service.commit_session(session_id)

    by_title = {row.title: row.external_id for row in tickets_in(db_session)}
    assert (by_title["Item away"], by_title["Item home"]) in dependency_pairs(db_session)


def test_a_cross_workspace_PARENT_link_is_refused_before_anything_is_created(
    db_session, plan_workspaces
):
    """`_validated_parent` allows no cross-workspace parent link, so a draft carrying
    one used to die part way through creating the plan (measured on a real run: ten
    rows existed before the refusal). PLAN-COMMIT-RESUMABLE (a) wants it reported with
    every other violation, while nothing has been created."""
    service, session_id = make_plan_session(
        db_session,
        [
            draft_item(
                "m-lore", work_item_type=WorkItemType.MILESTONE, workspace_slug="loregarden"
            ),
            draft_item("f-tinker", parent_ref="m-lore", workspace_slug="tinkercg"),
        ],
    )
    before = len(tickets_in(db_session))

    with pytest.raises(ValueError) as caught:
        service.commit_session(session_id)

    assert "may not cross a workspace" in str(caught.value)
    assert len(tickets_in(db_session)) == before


# --- the document index is model-supplied, and `write_document` refuses some of it ---


@pytest.mark.parametrize("reserved_kind", ["evidence", "land_verification", "handoff"])
def test_a_document_kind_write_document_refuses_is_reported_before_anything_is_created(
    db_session, plan_workspaces, reserved_kind
):
    """`artifact_kind_owners.refuse_if_writer_owned` raises on a writer-owned kind.

    `kind` on a document index entry comes from the scoper's own reply
    (`parse_scope_documents` defaults it to "document" and otherwise passes the
    model's string straight through), and `write_documents` runs AFTER every item
    and every edge has landed. So a reply naming one of these kinds — "evidence"
    is an ordinary word for a planning document — creates the whole plan and then
    raises, leaving the session in DRAFT with no way to finish it.

    PLAN-COMMIT-RESUMABLE (a) wants every refusal reported in the draft while
    nothing has been created; PLAN-COMMIT-FIDELITY wants the index recorded or
    nothing created. Parametrized over the kinds rather than one, so the fix
    cannot land on a single string.
    """
    before = len(tickets_in(db_session))
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        draft_item("a", parent_ref="m-1"),
    ]
    service, session_id = make_plan_session(
        db_session,
        items,
        documents=[
            {
                "ref": "doc-1",
                "ticket_ref": "a",
                "kind": reserved_kind,
                "title": "Phasing plan",
                "summary": "Ordered phases for the build",
            }
        ],
    )

    with pytest.raises(ValueError):
        service.commit_session(session_id)

    assert len(tickets_in(db_session)) == before, (
        "the refusal must be reported in the draft, before any row is created"
    )
    assert service.get_session(session_id).status == TicketStudioSessionStatus.DRAFT


@pytest.mark.parametrize(
    "entry,expected",
    [
        pytest.param(
            {"kind": "evidence", "title": "Phasing plan", "summary": "Ordered phases"},
            "is owned by",
            id="writer-owned-kind",
        ),
        pytest.param(
            {"title": "   ", "summary": "Ordered phases"},
            "a document needs a title",
            id="blank-title",
        ),
        pytest.param(
            {"title": "Phasing plan", "summary": "   "},
            "a document needs a body",
            id="whitespace-only-summary",
        ),
        pytest.param(
            {"title": "Phasing plan", "summary": "x" * (MAX_DOCUMENT_CHARS + 1)},
            "the document limit is",
            id="over-long-body",
        ),
    ],
)
def test_every_refusal_write_document_makes_is_reported_before_anything_is_created(
    db_session, plan_workspaces, entry, expected
):
    """All four of `write_document`'s refusals, mirrored in the draft.

    `write_documents` runs AFTER every item and every edge has landed, so any
    refusal it reaches creates the whole plan and then raises: the session stays
    DRAFT, the ledger covers the items and the edges, and every resume raises at
    the same entry. `_document_violations` is the mirror that exists to stop
    that, and it mirrored three of the four — a summary of `"   "` is truthy, so
    the `summary or title` fallback never applied and `body.strip()` was empty
    at the writer (lg-carry-product-3342).

    Parametrized over all four rather than only the new one: the gap was a
    mirror that covered most of a writer's refusals, and one case per refusal is
    what makes the next omission fail here.
    """
    before = len(tickets_in(db_session))
    items = [
        draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
        draft_item("a", parent_ref="m-1"),
    ]
    service, session_id = make_plan_session(
        db_session,
        items,
        documents=[{"ref": "doc-1", "ticket_ref": "a", **entry}],
    )

    with pytest.raises(ValueError) as refusal:
        service.commit_session(session_id)

    message = str(refusal.value)
    assert expected in message, message
    assert "doc-1" in message, f"the refusal must name the entry: {message}"
    assert len(tickets_in(db_session)) == before, (
        "the refusal must be reported in the draft, before any row is created"
    )
    assert service.get_session(session_id).status == TicketStudioSessionStatus.DRAFT


def test_the_mirror_and_the_writer_read_one_body_expression(db_session, plan_workspaces):
    """The drift this ticket is about, asked of the code rather than a run.

    The mirror refused on `summary or title` written out a second time; the
    writer passed its own copy. Two copies of one expression is how the blank
    body got past the mirror and reached `write_document`. Both now call
    `_document_row_body`, and this fails if either grows its own copy again.
    """
    source = (
        Path(studio_plan_commit.__file__)
        .read_text(encoding="utf-8")
        .replace("return document.summary or document.title", "")
    )
    assert "document.summary or document.title" not in source, (
        "the body expression lives in _document_row_body alone; a second copy is the drift"
    )
    assert source.count("_document_row_body(document)") == 2, (
        "both the mirror and the writer must ask _document_row_body"
    )


def test_a_plan_workspace_deleted_after_it_was_set_is_refused_before_anything_is_created(
    db_session, plan_workspaces
):
    """`plan_workspaces` is validated when it is SET, and `find_edge_violations` only
    checks an item's slug against that stored set — so a workspace removed between the
    two made `create_ticket` raise `UnknownWorkspaceSlug` part way through the item
    pass: the same half-landed state, from the same cause, as the late document
    refusal this change hoisted."""
    service, session_id = make_plan_session(
        db_session,
        [
            draft_item("m-1", work_item_type=WorkItemType.MILESTONE, workspace_slug="tinkercg"),
            draft_item("a", parent_ref="m-1", workspace_slug="tinkercg"),
        ],
    )
    gone = db_session.exec(select(Workspace).where(Workspace.slug == "tinkercg")).one()
    db_session.delete(gone)
    db_session.commit()
    before = len(tickets_in(db_session))

    with pytest.raises(ValueError) as caught:
        service.commit_session(session_id)

    assert "names no workspace in this database" in str(caught.value)
    assert len(tickets_in(db_session)) == before
    assert service.get_session(session_id).status == TicketStudioSessionStatus.DRAFT


def test_a_document_on_a_ticket_outside_the_plan_is_refused_before_anything_is_created(
    db_session, plan_workspaces
):
    """The document pass runs last, so reaching it with no ticket to write on would
    leave the items landed and the session unable to finish."""
    service, session_id = make_plan_session(
        db_session,
        [
            draft_item("m-1", work_item_type=WorkItemType.MILESTONE),
            draft_item("a", parent_ref="m-1"),
        ],
        documents=[
            {"ref": "doc-1", "ticket_ref": "ghost", "title": "Phasing", "summary": "Phases"}
        ],
    )
    before = len(tickets_in(db_session))

    with pytest.raises(ValueError) as refusal:
        service.commit_session(session_id)

    assert "doc-1" in str(refusal.value) and "'ghost'" in str(refusal.value)
    assert len(tickets_in(db_session)) == before
    assert service.get_session(session_id).status == TicketStudioSessionStatus.DRAFT
