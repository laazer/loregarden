"""Draft shapes for the TinkerCG reference plan, shared by every test that commits one.

`tests/test_studio_plan_dogfood_shape.py` measures the committed rows against
PLAN-DOGFOOD's bounds; `tests/test_studio_plan_commit_cost.py` measures what the
commit costs. Both need the same draft, and a test module importing another test
module is how two definitions start drifting apart — so the shape lives here,
beside `factories`, with one definition each.
"""

from __future__ import annotations

from loregarden.models.domain import TicketPlanDraftItem, WorkItemType

#: The four workspaces the reference plan spans. Milestones alternate between them,
#: which is what makes a milestone-to-milestone edge cross a workspace boundary.
PLAN_WORKSPACES = ("loregarden", "lore-eden", "loremaker", "tinkercg")

MILESTONES = 8
FEATURES_PER_MILESTONE = 14


def reference_shaped_draft(milestones: int = MILESTONES) -> list[TicketPlanDraftItem]:
    """A draft of the reference plan's shape: 1 initiative, 8 milestones over the
    four workspaces, 112 features, 167 dependency edges (63 of them crossing a
    workspace boundary) and 40 relations.

    Built arithmetically, not copied from the reference's titles: the criterion
    judges SHAPE, and a fixture of 129 hand-written titles would pin wording the
    plan never promised.
    """
    items = [
        TicketPlanDraftItem(
            ref="init", work_item_type=WorkItemType.INITIATIVE, title="TinkerCG build"
        )
    ]
    for index in range(milestones):
        slug = PLAN_WORKSPACES[index % len(PLAN_WORKSPACES)]
        items.append(
            TicketPlanDraftItem(
                ref=f"m-{index}",
                work_item_type=WorkItemType.MILESTONE,
                parent_ref="init",
                title=f"Milestone {index} ({slug})",
                workspace_slug=slug,
            )
        )
    features: list[TicketPlanDraftItem] = []
    for milestone in range(milestones):
        slug = PLAN_WORKSPACES[milestone % len(PLAN_WORKSPACES)]
        for position in range(FEATURES_PER_MILESTONE):
            features.append(
                TicketPlanDraftItem(
                    ref=f"f-{milestone}-{position}",
                    work_item_type=WorkItemType.FEATURE,
                    parent_ref=f"m-{milestone}",
                    title=f"Feature {milestone}.{position}",
                    acceptance_criteria=[f"Feature {milestone}.{position} works."],
                    workspace_slug=slug,
                )
            )
    by_ref = {item.ref: item for item in features}
    for milestone in range(milestones):
        for position in range(FEATURES_PER_MILESTONE):
            item = by_ref[f"f-{milestone}-{position}"]
            if position > 0:
                # Within the workspace: the ordinary case, 104 edges.
                item.depends_on.append(f"f-{milestone}-{position - 1}")
            if position in (0, 7) and milestone > 0:
                # Across workspaces: milestones alternate slugs, so this always
                # crosses. 14 edges, past the criterion's 10.
                item.depends_on.append(f"f-{milestone - 1}-13")
            if position % 2 == 0 and milestone > 0:
                # Onto a LOWER-numbered milestone, never its own and never a
                # higher one. Two constraints, not one: waiting on an own ancestor
                # is what find_edge_violations refuses, and `add_dependency`'s
                # cycle check walks CHILDREN as well as edges (`wait_path`), so
                # `m-{(milestone + 1) % 8}` wrapping round at 7 closes a real
                # deadlock — m-1 is done only when its features are, and they wait
                # on m-2, and so on back to m-0's features. Strictly decreasing is
                # the shape that cannot loop. 49 edges, every one crossing a
                # workspace, since milestones alternate slugs.
                item.depends_on.append(f"m-{milestone - 1}")
            if position % 3 == 0:
                item.related_to.append(f"f-{(milestone + 1) % milestones}-{position}")
    return [*items, *features]


#: The doubled draft C2 compares against the reference. Sixteen milestones instead of
#: eight is 343 dependency edges against 167 and 241 items against 121 — twice the
#: edges, which is the growth C2 measures.
#:
#: Twice the edges over the SAME items does not measure it: `wait_path`'s per-edge BFS
#: explores the reachable set, and in a 121-item plan that set is already the whole
#: subtree, so its per-edge cost is capped at ~O(items) however many edges there are.
#: Measured 2026-12-19 under the defect: same items + twice the edges costs 1.47x,
#: which passes a 2.5x bar while the defect is fully present; twice the plan, and so
#: twice the edges, costs 3.74x. The quadratic is edges x reachable graph, and a
#: fixture that grows only one of the two factors cannot see it.
DOUBLED_MILESTONES = 2 * MILESTONES
