"""The draft's plan vocabulary, and a session parented to an INITIATIVE.

Covers the first half of PLAN-COMMIT-FIDELITY:

* `TicketStudioDraftItem` gains `workspace_slug: str = ""`, `depends_on: list[str] = []`
  and `related_to: list[str] = []`;
* the session gains a validated `plan_workspaces` set and a document index of
  `{ref, ticket_ref, kind, title, summary}`;
* a draft stored BEFORE this change loads unchanged on those defaults;
* an INITIATIVE parent is legal through `create_session`, `update_session` AND
  `draft_hierarchy.repair_draft_hierarchy` — whose `_missing_ranks` returns
  `None` for an initiative today, so repair rejects every item under one while
  `find_hierarchy_violations` accepts it (R6, the asymmetry that is the trap).

Contract this stage fixes, since the spec names the columns but not the view
fields: the session view exposes `plan_workspaces: list[str]` and
`documents: list[TicketStudioPlanDocument]` ({ref, ticket_ref, kind, title,
summary}), stored in `plan_workspaces_json` and `documents_json`. Recorded as an
assumption on the ticket; if implement picks other names, these tests move with
them and the behaviour they pin does not.
"""

from __future__ import annotations

import json

import pytest
from loregarden.models.domain import (
    TicketStudioDraftItem,
    TicketStudioSession,
    WorkItemType,
)
from loregarden.models.domain.ticket_studio_schemas import (
    TicketStudioSessionCreate,
    TicketStudioSessionUpdate,
)
from loregarden.services.draft_hierarchy import (
    find_hierarchy_violations,
    repair_draft_hierarchy,
)
from loregarden.services.tickets import ticket_studio_service
from loregarden.services.tickets.ticket_studio_service import TicketStudioService
from loregarden.services.tickets.ticket_studio_state import load_documents
from loregarden.testing.factories import make_ticket, make_workspace

# --- the draft item's three new fields ---------------------------------------


def test_the_new_fields_default_to_empty_so_an_old_draft_is_still_valid():
    item = TicketStudioDraftItem(ref="a", work_item_type=WorkItemType.FEATURE, title="A")

    assert item.workspace_slug == ""
    assert item.depends_on == []
    assert item.related_to == []


def test_the_edge_lists_are_not_shared_between_items():
    # `list = []` as a class default makes every draft item share one list, and
    # one row's dependency silently appears on all of them.
    first = TicketStudioDraftItem(ref="a", work_item_type=WorkItemType.FEATURE, title="A")
    second = TicketStudioDraftItem(ref="b", work_item_type=WorkItemType.FEATURE, title="B")

    first.depends_on.append("x")
    first.related_to.append("y")

    assert second.depends_on == []
    assert second.related_to == []


def test_a_draft_json_written_before_this_change_round_trips_unchanged():
    """PLAN-COMMIT-FIDELITY: "a draft stored before this change loads unchanged"."""
    stored = json.dumps(
        [
            {
                "ref": "feature-1",
                "work_item_type": "feature",
                "parent_ref": None,
                "title": "Ticket Studio",
                "description": "Agent-assisted scoping",
                "acceptance_criteria": ["Operator can generate draft tickets"],
                "priority": 2,
                "workflow_template_slug": "",
                "selected": True,
            }
        ]
    )

    [loaded] = [TicketStudioDraftItem(**raw) for raw in json.loads(stored)]

    assert loaded.title == "Ticket Studio"
    assert loaded.acceptance_criteria == ["Operator can generate draft tickets"]
    assert (loaded.workspace_slug, loaded.depends_on, loaded.related_to) == ("", [], [])


def test_the_new_fields_survive_a_dump_and_load_round_trip():
    item = TicketStudioDraftItem(
        ref="a",
        work_item_type=WorkItemType.FEATURE,
        title="A",
        workspace_slug="tinkercg",
        depends_on=["b", "lg-carry-product-1"],
        related_to=["c"],
    )

    again = TicketStudioDraftItem(**json.loads(json.dumps(item.model_dump(mode="json"))))

    assert again.workspace_slug == "tinkercg"
    assert again.depends_on == ["b", "lg-carry-product-1"]
    assert again.related_to == ["c"]


# --- the session's new columns -------------------------------------------------


def test_a_session_row_defaults_the_new_columns_so_existing_rows_load():
    row = TicketStudioSession(workspace_id="ws")

    assert json.loads(row.plan_workspaces_json) == []
    assert json.loads(row.documents_json) == []
    # A ledger before any commit is empty, not absent: the UI reads counts off it.
    assert isinstance(json.loads(row.commit_ledger_json), dict)


def test_plan_workspaces_are_validated_against_real_workspaces(db_session):
    make_workspace(db_session, slug="loregarden")
    make_workspace(db_session, slug="tinkercg")
    service = TicketStudioService(db_session)
    created = service.create_session(
        TicketStudioSessionCreate(workspace_slug="loregarden", title="Plan it")
    )

    updated = service.update_session(
        created.id,
        TicketStudioSessionUpdate(plan_workspaces=["loregarden", "tinkercg"]),
    )

    assert sorted(updated.plan_workspaces) == ["loregarden", "tinkercg"]


def test_a_plan_workspace_that_is_not_a_workspace_is_refused(db_session):
    """ "validated against `workspaces`" — a model-invented slug is a three-line check."""
    make_workspace(db_session, slug="loregarden")
    service = TicketStudioService(db_session)
    created = service.create_session(
        TicketStudioSessionCreate(workspace_slug="loregarden", title="Plan it")
    )

    with pytest.raises(ValueError):
        service.update_session(
            created.id,
            TicketStudioSessionUpdate(plan_workspaces=["loregarden", "not-a-workspace"]),
        )

    # Refused means nothing was written, not "written and then complained about".
    assert service.get_session(created.id).plan_workspaces == []


def test_the_session_own_workspace_is_always_in_the_plan_set(db_session):
    # Otherwise an item with the default empty slug — which means "this session's
    # workspace" — is outside the plan set the edge check validates against.
    make_workspace(db_session, slug="loregarden")
    # tinkercg has to EXIST to be asked for: the sibling test above pins that a
    # slug naming no workspace is refused, and this test is about the home
    # workspace being added, not about validation.
    make_workspace(db_session, slug="tinkercg")
    service = TicketStudioService(db_session)
    created = service.create_session(
        TicketStudioSessionCreate(workspace_slug="loregarden", title="Plan it")
    )

    updated = service.update_session(
        created.id, TicketStudioSessionUpdate(plan_workspaces=["tinkercg"])
    )
    assert "loregarden" in updated.plan_workspaces


def test_the_document_index_carries_exactly_the_five_approved_keys(db_session):
    """Index only — document BODIES are deliberately out of scope."""
    make_workspace(db_session, slug="loregarden")
    service = TicketStudioService(db_session)
    created = service.create_session(
        TicketStudioSessionCreate(workspace_slug="loregarden", title="Plan it")
    )

    updated = service.update_documents(
        created.id,
        [
            {
                "ref": "doc-1",
                "ticket_ref": "feature-1",
                "kind": "plan",
                "title": "Phasing plan",
                "summary": "Ordered phases for the build",
            }
        ],
    )

    [document] = updated.documents
    assert document.model_dump(mode="json") == {
        "ref": "doc-1",
        "ticket_ref": "feature-1",
        "kind": "plan",
        "title": "Phasing plan",
        "summary": "Ordered phases for the build",
    }


def _scope_reply(tickets: list[dict], documents: list[dict] | None = None) -> str:
    payload: dict = {"summary": "A plan", "clarifying_questions": [], "tickets": tickets}
    if documents is not None:
        payload["documents"] = documents
    return f"```json\n{json.dumps(payload)}\n```"


def test_a_scope_turn_stores_the_document_index_the_reply_carried(db_session):
    """The scope prompt asks for the index, so a scope turn has to store it: an
    operator cannot approve a document index the session threw away."""
    make_workspace(db_session, slug="loregarden")
    service = TicketStudioService(db_session)
    created = service.create_session(
        TicketStudioSessionCreate(workspace_slug="loregarden", title="Plan it")
    )
    row = db_session.get(TicketStudioSession, created.id)

    ticket_studio_service._apply_scope_to_session(
        row,
        _scope_reply(
            [{"ref": "m-1", "work_item_type": "milestone", "title": "Milestone"}],
            [{"ref": "doc-1", "ticket_ref": "m-1", "kind": "plan", "title": "Phasing plan"}],
        ),
    )

    assert [doc.title for doc in load_documents(row)] == ["Phasing plan"]


def test_an_expansion_merges_the_index_instead_of_dropping_the_earlier_turns(db_session):
    """Same rule as the draft itself: an expansion reshapes one subtree, so it may
    not take out the documents the turns before it approved."""
    make_workspace(db_session, slug="loregarden")
    service = TicketStudioService(db_session)
    created = service.create_session(
        TicketStudioSessionCreate(workspace_slug="loregarden", title="Plan it")
    )
    row = db_session.get(TicketStudioSession, created.id)
    ticket_studio_service._apply_scope_to_session(
        row,
        _scope_reply(
            [{"ref": "m-1", "work_item_type": "milestone", "title": "Milestone"}],
            [{"ref": "doc-1", "ticket_ref": "m-1", "title": "Phasing plan"}],
        ),
    )

    ticket_studio_service._apply_scope_to_session(
        row,
        _scope_reply(
            [
                {
                    "ref": "f-1",
                    "work_item_type": "feature",
                    "parent_ref": "m-1",
                    "title": "Feature",
                }
            ],
            [{"ref": "doc-2", "ticket_ref": "f-1", "title": "Dependency graph"}],
        ),
        expand_ref="m-1",
    )

    assert sorted(doc.title for doc in load_documents(row)) == [
        "Dependency graph",
        "Phasing plan",
    ]


# --- an INITIATIVE parent, through all three paths -----------------------------


def test_create_session_takes_an_initiative_parent_from_any_workspace(db_session):
    """PLAN-COMMIT-FIDELITY, replacing `test_create_session_takes_a_parent_only_from_its_own_workspace`.

    A workspace-less initiative is a legal parent for a session in any workspace;
    `ticket_service._validated_parent` already allows the matching ticket tree.
    """
    home = make_workspace(db_session, slug="loregarden")
    initiative = make_ticket(
        db_session,
        workspace_id=None,
        title="TinkerCG build",
        work_item_type=WorkItemType.INITIATIVE,
    )
    assert initiative.workspace_id is None
    service = TicketStudioService(db_session)

    created = service.create_session(
        TicketStudioSessionCreate(
            workspace_slug=home.slug, title="Plan it", parent_ticket_id=initiative.id
        )
    )

    assert created.parent_ticket_id == initiative.id


def test_create_session_still_refuses_a_foreign_NON_initiative_parent(db_session):
    """The replaced test's real content: a milestone in another workspace is still wrong.

    Only the initiative case is widened. An implementation that drops the
    workspace check altogether passes the test above and fails here.
    """
    make_workspace(db_session, slug="loregarden")
    other = make_workspace(db_session, slug="elsewhere")
    foreign = make_ticket(db_session, workspace_id=other.id, title="Foreign milestone")
    service = TicketStudioService(db_session)

    for parent_id in (foreign.id, "no-such-ticket"):
        with pytest.raises(ValueError):
            service.create_session(
                TicketStudioSessionCreate(
                    workspace_slug="loregarden", title="Scope it", parent_ticket_id=parent_id
                )
            )


def test_update_session_can_repoint_a_session_at_an_initiative(db_session):
    """ "through `create_session`, `update_session` AND `repair_draft_hierarchy`"."""
    make_workspace(db_session, slug="loregarden")
    initiative = make_ticket(
        db_session,
        workspace_id=None,
        title="TinkerCG build",
        work_item_type=WorkItemType.INITIATIVE,
    )
    service = TicketStudioService(db_session)
    created = service.create_session(
        TicketStudioSessionCreate(workspace_slug="loregarden", title="Plan it")
    )

    updated = service.update_session(
        created.id, TicketStudioSessionUpdate(parent_ticket_id=initiative.id)
    )

    assert updated.parent_ticket_id == initiative.id


def test_repair_accepts_a_milestone_under_an_initiative_parent():
    """R6: `_missing_ranks` returns None for INITIATIVE today, so repair raises.

    `find_hierarchy_violations` already accepts it — the two must agree.
    """
    items = [
        TicketStudioDraftItem(ref="m-1", work_item_type=WorkItemType.MILESTONE, title="Milestone")
    ]

    assert find_hierarchy_violations(items, parent_type=WorkItemType.INITIATIVE) == []

    repaired = repair_draft_hierarchy(
        items, parent_type=WorkItemType.INITIATIVE, root_title="TinkerCG build"
    )

    assert [entry.ref for entry in repaired] == ["m-1"]
    assert repaired[0].parent_ref is None


def test_repair_inserts_the_milestone_a_feature_under_an_initiative_may_skip():
    # VALID_HIERARCHY lets a feature sit directly under an initiative, so repair
    # must NOT wrap it. Pins which of the two readings is correct.
    items = [TicketStudioDraftItem(ref="f-1", work_item_type=WorkItemType.FEATURE, title="Feature")]
    assert find_hierarchy_violations(items, parent_type=WorkItemType.INITIATIVE) == []

    repaired = repair_draft_hierarchy(
        items, parent_type=WorkItemType.INITIATIVE, root_title="TinkerCG build"
    )

    assert [entry.ref for entry in repaired] == ["f-1"]


def test_repair_still_wraps_a_task_under_an_initiative_rather_than_rejecting_it():
    """A task is not a legal child of an initiative, but insertion rescues it.

    Returning `None` (reject) where `[]`/`[ranks]` is right is exactly the R6
    defect; returning `[]` everywhere is the over-correction, and that is what
    this asserts against.
    """
    items = [TicketStudioDraftItem(ref="t-1", work_item_type=WorkItemType.TASK, title="Task")]

    repaired = repair_draft_hierarchy(
        items, parent_type=WorkItemType.INITIATIVE, root_title="TinkerCG build"
    )

    task = next(entry for entry in repaired if entry.ref == "t-1")
    assert task.parent_ref is not None
    chain = {entry.ref: entry for entry in repaired}
    assert chain[task.parent_ref].work_item_type == WorkItemType.CAPABILITY
    # Parents-first, so the inserted chain can be created top down.
    assert [entry.ref for entry in repaired].index("t-1") == len(repaired) - 1


def test_repair_leaves_the_new_edge_fields_on_the_items_it_passes_through():
    # Repair rebuilds items; dropping the edges there would empty every plan
    # draft the scoper produces, silently, with no violation reported anywhere.
    items = [
        TicketStudioDraftItem(
            ref="m-1", work_item_type=WorkItemType.MILESTONE, title="M", workspace_slug="tinkercg"
        ),
        TicketStudioDraftItem(
            ref="f-1",
            work_item_type=WorkItemType.FEATURE,
            parent_ref="m-1",
            title="F",
            workspace_slug="lore-eden",
            depends_on=["m-1"],
            related_to=["lg-carry-product-1"],
        ),
    ]

    repaired = {
        entry.ref: entry
        for entry in repair_draft_hierarchy(items, parent_type=None, root_title="Plan")
    }

    assert repaired["f-1"].workspace_slug == "lore-eden"
    assert repaired["f-1"].depends_on == ["m-1"]
    assert repaired["f-1"].related_to == ["lg-carry-product-1"]
    assert repaired["m-1"].workspace_slug == "tinkercg"
