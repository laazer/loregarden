"""The plan draft item's vocabulary, and a draft parented to an INITIATIVE.

* `TicketPlanDraftItem` carries `workspace_slug: str = ""`, `depends_on: list[str] = []`
  and `related_to: list[str] = []`;
* a draft stored BEFORE those fields existed loads unchanged on their defaults;
* an INITIATIVE parent is legal through `draft_hierarchy.repair_draft_hierarchy`
  as it is through `find_hierarchy_violations` (R6: the two must agree).
"""

from __future__ import annotations

import json

from loregarden.models.domain import TicketPlanDraftItem, WorkItemType
from loregarden.services.draft_hierarchy import (
    find_hierarchy_violations,
    repair_draft_hierarchy,
)

# --- the draft item's three new fields ---------------------------------------


def test_the_new_fields_default_to_empty_so_an_old_draft_is_still_valid():
    item = TicketPlanDraftItem(ref="a", work_item_type=WorkItemType.FEATURE, title="A")

    assert item.workspace_slug == ""
    assert item.depends_on == []
    assert item.related_to == []


def test_the_edge_lists_are_not_shared_between_items():
    # `list = []` as a class default makes every draft item share one list, and
    # one row's dependency silently appears on all of them.
    first = TicketPlanDraftItem(ref="a", work_item_type=WorkItemType.FEATURE, title="A")
    second = TicketPlanDraftItem(ref="b", work_item_type=WorkItemType.FEATURE, title="B")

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

    [loaded] = [TicketPlanDraftItem(**raw) for raw in json.loads(stored)]

    assert loaded.title == "Ticket Studio"
    assert loaded.acceptance_criteria == ["Operator can generate draft tickets"]
    assert (loaded.workspace_slug, loaded.depends_on, loaded.related_to) == ("", [], [])


def test_the_new_fields_survive_a_dump_and_load_round_trip():
    item = TicketPlanDraftItem(
        ref="a",
        work_item_type=WorkItemType.FEATURE,
        title="A",
        workspace_slug="tinkercg",
        depends_on=["b", "lg-carry-product-1"],
        related_to=["c"],
    )

    again = TicketPlanDraftItem(**json.loads(json.dumps(item.model_dump(mode="json"))))

    assert again.workspace_slug == "tinkercg"
    assert again.depends_on == ["b", "lg-carry-product-1"]
    assert again.related_to == ["c"]


# --- an INITIATIVE parent ------------------------------------------------------


def test_repair_accepts_a_milestone_under_an_initiative_parent():
    """R6: `_missing_ranks` returns None for INITIATIVE today, so repair raises.

    `find_hierarchy_violations` already accepts it — the two must agree.
    """
    items = [
        TicketPlanDraftItem(ref="m-1", work_item_type=WorkItemType.MILESTONE, title="Milestone")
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
    items = [TicketPlanDraftItem(ref="f-1", work_item_type=WorkItemType.FEATURE, title="Feature")]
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
    items = [TicketPlanDraftItem(ref="t-1", work_item_type=WorkItemType.TASK, title="Task")]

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
        TicketPlanDraftItem(
            ref="m-1", work_item_type=WorkItemType.MILESTONE, title="M", workspace_slug="tinkercg"
        ),
        TicketPlanDraftItem(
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
