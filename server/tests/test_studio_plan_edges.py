"""`studio_plan_edges.find_edge_violations` — every edge violation, all at once.

Covers PLAN-COMMIT-RESUMABLE (a): unknown ref, self-edge, cycle, dependency on an
own ancestor, and a workspace slug outside the session's plan set are each
reported, and reported TOGETHER, in the draft before anything is created.

The function is pure and a sibling of `draft_hierarchy.find_hierarchy_violations`:
it takes the draft items and the plan's workspace slugs, and returns a list of
human-readable violation strings (empty when the draft is clean). Tests assert on
the REFS and the kind of fault named in each string, not on its exact wording, so
copy edits do not break them — but every assertion requires the offending ref to
appear in the message, because a violation nobody can locate is not reportable.
"""

from __future__ import annotations

import pytest
from loregarden.models.domain import TicketStudioDraftItem, WorkItemType
from loregarden.services.tickets.studio_plan_edges import find_edge_violations

PLAN_WORKSPACES = frozenset({"loregarden", "lore-eden", "loremaker", "tinkercg"})


def item(
    ref: str,
    *,
    parent_ref: str | None = None,
    workspace_slug: str = "loregarden",
    depends_on: list[str] | None = None,
    related_to: list[str] | None = None,
    work_item_type: WorkItemType = WorkItemType.FEATURE,
) -> TicketStudioDraftItem:
    return TicketStudioDraftItem(
        ref=ref,
        work_item_type=work_item_type,
        parent_ref=parent_ref,
        title=f"Item {ref}",
        workspace_slug=workspace_slug,
        depends_on=list(depends_on or []),
        related_to=list(related_to or []),
    )


def violations(items, slugs=PLAN_WORKSPACES) -> list[str]:
    return find_edge_violations(items, known_workspace_slugs=slugs)


def mentions(reports: list[str], ref: str) -> list[str]:
    return [report for report in reports if ref in report]


# --- the clean case, so a pass means something -------------------------------


def test_a_clean_cross_workspace_draft_reports_nothing():
    items = [
        item("m-1", workspace_slug="loregarden"),
        item("a", parent_ref="m-1", workspace_slug="loregarden"),
        item("b", parent_ref="m-1", workspace_slug="tinkercg", depends_on=["a"], related_to=["a"]),
        # An external id is not a draft ref and must not be reported as unknown:
        # 33 of the reference's 236 edges point at tickets predating the plan.
        item("c", parent_ref="m-1", workspace_slug="lore-eden", depends_on=["lg-carry-product-1"]),
    ]

    assert violations(items) == []


def test_an_item_with_no_edges_and_the_default_empty_workspace_is_clean():
    # `workspace_slug` defaults to "" — the pre-change draft shape. An empty slug
    # means "the session's own workspace" and is NOT outside the plan set.
    plain = TicketStudioDraftItem(ref="only", work_item_type=WorkItemType.FEATURE, title="Only")

    assert plain.workspace_slug == ""
    assert violations([plain]) == []


def test_an_empty_draft_reports_nothing_rather_than_raising():
    assert violations([]) == []


# --- each violation on its own ------------------------------------------------


def test_a_dependency_on_an_unknown_ref_that_is_not_an_external_id_is_reported():
    # "cap-9" is ref-shaped and names nothing in the draft; it cannot resolve
    # later either, so the draft must say so now rather than at write time.
    items = [item("a", depends_on=["cap-9"])]

    assert mentions(violations(items), "cap-9")


def test_a_relation_to_an_unknown_ref_is_reported_too():
    # Relations are resolved by the same resolver; an implementation that walks
    # only `depends_on` passes every other test in this file.
    items = [item("a", related_to=["cap-9"])]

    assert mentions(violations(items), "cap-9")


def test_a_self_dependency_is_reported():
    assert mentions(violations([item("a", depends_on=["a"])]), "a")


def test_a_self_relation_is_reported():
    assert mentions(violations([item("a", related_to=["a"])]), "a")


def test_a_two_item_dependency_cycle_is_reported():
    items = [item("a", depends_on=["b"]), item("b", depends_on=["a"])]
    reports = violations(items)

    assert mentions(reports, "a")
    assert mentions(reports, "b")


def test_a_three_item_dependency_cycle_is_reported():
    # Kills the "compare each edge against its direct counterpart" shortcut,
    # which catches the two-item cycle above and nothing longer.
    items = [item("a", depends_on=["b"]), item("b", depends_on=["c"]), item("c", depends_on=["a"])]
    reports = violations(items)

    assert {"a", "b", "c"} <= {ref for ref in ("a", "b", "c") if mentions(reports, ref)}


def test_a_relation_cycle_is_NOT_a_violation():
    # Relations carry no ordering, so any shape of them is valid
    # (`ticket_relations.add_relation` does no cycle check). An implementation
    # that runs one cycle walk over both edge kinds fails here.
    items = [item("a", related_to=["b"]), item("b", related_to=["a"])]

    assert violations(items) == []


def test_a_dependency_on_an_own_parent_is_reported():
    items = [item("m-1"), item("a", parent_ref="m-1", depends_on=["m-1"])]

    assert mentions(violations(items), "a")


def test_a_dependency_on_a_grandparent_is_reported():
    # `ancestor`, not `parent`: the one-level check passes the test above and
    # lets this deadlock through.
    items = [
        item("init", work_item_type=WorkItemType.INITIATIVE, workspace_slug=""),
        item("m-1", parent_ref="init"),
        item("a", parent_ref="m-1", depends_on=["init"]),
    ]

    assert mentions(violations(items), "a")


def test_a_dependency_on_a_DESCENDANT_is_not_the_ancestor_violation():
    # Waiting on your own child is legal (a parent is done when its children
    # are). An implementation that tests "related by hierarchy" instead of
    # "is an ancestor" wrongly reports this.
    items = [item("m-1", depends_on=["a"]), item("a", parent_ref="m-1")]
    reports = violations(items)

    assert not [report for report in reports if "ancestor" in report.lower()]


def test_a_workspace_slug_outside_the_plan_set_is_reported():
    items = [item("a", workspace_slug="not-in-the-plan")]
    reports = violations(items)

    assert mentions(reports, "a")
    assert mentions(reports, "not-in-the-plan")


def test_a_known_slug_is_accepted_case_sensitively_without_inventing_one():
    # Slugs are stored lowercase; "Loregarden" is not a workspace. Accepting it
    # would commit items into a workspace nobody chose.
    assert mentions(violations([item("a", workspace_slug="Loregarden")]), "a")


def test_an_initiative_item_carrying_a_workspace_slug_is_reported():
    # An initiative binds to no workspace (PLAN-COMMIT-FIDELITY: "an `initiative`
    # item in none"). A slug on one is a draft the commit cannot honour.
    items = [item("init", work_item_type=WorkItemType.INITIATIVE, workspace_slug="loregarden")]

    assert mentions(violations(items), "init")


def test_an_empty_plan_workspace_set_refuses_every_non_empty_slug():
    # Boundary: a session whose `plan_workspaces_json` was never set. Silently
    # accepting everything here is the defect that makes the whole check moot.
    assert mentions(violations([item("a", workspace_slug="loregarden")], frozenset()), "a")


# --- ALL at once, which is the criterion ---------------------------------------


def test_every_violation_kind_is_reported_in_one_pass():
    """PLAN-COMMIT-RESUMABLE (a): all five kinds, one call, no early return.

    Kills the `return [first]` / `if violations: return violations` implementation
    that each single-violation test above passes.
    """
    items = [
        item("init", work_item_type=WorkItemType.INITIATIVE, workspace_slug=""),
        item("m-1", parent_ref="init"),
        item("unknown-target", parent_ref="m-1", depends_on=["cap-nope"]),
        item("self-dep", parent_ref="m-1", depends_on=["self-dep"]),
        item("cycle-a", parent_ref="m-1", depends_on=["cycle-b"]),
        item("cycle-b", parent_ref="m-1", depends_on=["cycle-a"]),
        item("waits-on-parent", parent_ref="m-1", depends_on=["m-1"]),
        item("bad-slug", parent_ref="m-1", workspace_slug="nowhere"),
    ]

    reports = violations(items)

    for ref in (
        "cap-nope",
        "self-dep",
        "cycle-a",
        "cycle-b",
        "waits-on-parent",
        "bad-slug",
    ):
        assert mentions(reports, ref), f"{ref} was not reported; reports={reports}"


def test_two_items_with_the_same_fault_are_both_reported():
    # Per-kind dedup ("one unknown-ref line") loses the second offender, and the
    # operator fixes one row of two.
    items = [item("a", depends_on=["cap-nope"]), item("b", depends_on=["cap-nope"])]
    reports = violations(items)

    assert mentions(reports, "a")
    assert mentions(reports, "b")


def test_one_item_carrying_two_different_faults_has_both_reported():
    items = [item("a", workspace_slug="nowhere", depends_on=["a"])]
    reports = violations(items)

    assert len(reports) >= 2, reports


# --- determinism and purity ----------------------------------------------------


def test_the_same_draft_reports_the_same_violations_in_the_same_order():
    items = [
        item("a", depends_on=["cap-nope"]),
        item("b", workspace_slug="nowhere"),
        item("c", related_to=["c"]),
    ]

    assert violations(items) == violations(items)
    assert violations(list(reversed(items))) == violations(list(reversed(items)))


def test_the_check_does_not_mutate_the_draft_it_is_given():
    # A validator that normalizes slugs or dedupes edges in place turns a
    # "report and refuse" into a silent rewrite of what the operator approved.
    items = [item("a", workspace_slug="nowhere", depends_on=["a", "a", "cap-nope"])]
    before = [entry.model_dump(mode="json") for entry in items]

    violations(items)

    assert [entry.model_dump(mode="json") for entry in items] == before


@pytest.mark.parametrize("blank", ["", "   "])
def test_a_blank_edge_entry_is_ignored_rather_than_reported_as_unknown(blank):
    # `resolve_prerequisites` skips blanks; reporting them would block a commit
    # on a trailing newline in the picker's free-text field.
    assert violations([item("a", depends_on=[blank])]) == []


# --- the break pass: mutations the tests above leave alive ---------------------


def test_two_items_sharing_one_ref_are_reported():
    """A duplicate ref makes every edge naming it ambiguous.

    Weakness: a `{item.ref: item}` lookup silently keeps the last one, so the
    commit writes one of two items' edges and nobody is told which.
    """
    items = [item("dup", workspace_slug="loregarden"), item("dup", workspace_slug="tinkercg")]

    assert mentions(violations(items), "dup")


def test_an_edge_naming_a_ref_that_exists_only_as_a_DUPLICATE_is_still_reported():
    items = [item("dup"), item("dup"), item("a", depends_on=["dup"])]

    assert violations(items), "a draft with a duplicate ref committed cleanly"


def test_an_item_depending_on_a_ref_that_appears_later_in_the_list_is_fine():
    """Weakness: a single forward pass reports a not-yet-seen ref as unknown.

    The draft is a set, not a stream; `b` may be listed before `a`.
    """
    items = [item("b", depends_on=["a"]), item("a")]

    assert violations(items) == []


def test_a_self_edge_is_reported_even_when_it_is_one_of_several():
    """Weakness: checking only `depends_on[0]` for the self case."""
    items = [item("a"), item("b"), item("c", depends_on=["a", "b", "c"])]

    assert mentions(violations(items), "c")


def test_an_item_whose_only_fault_is_on_a_LATER_item_is_not_blamed():
    """Weakness: appending the violation to the wrong ref sends the operator to
    a row that is fine, and the real one stays broken through every retry."""
    items = [item("fine"), item("broken", depends_on=["cap-nope"])]

    reports = violations(items)

    assert mentions(reports, "broken")
    assert not [report for report in reports if "fine" in report and "broken" not in report]
