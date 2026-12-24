"""The initiative's roll-up: one field on the plan view, grouped by the workspace that owns the fix.

Ticket `lg-carry-product-828` · spec `b2c65b12` F7 and F4.4 (acceptance
criteria 2, 5, 7). The per-loop evidence read is next door in
`test_friction_evidence_api.py`.

The roll-up answers one sentence from the operator's side (AC7): "which loops
under this initiative keep forcing a person to step in, how often, and which
workspace owns the fix?" Each assertion below is one clause of it — which loops
(the plan-graph scoping), how often (`evidence_count`), which workspace (the
grouping) — plus the orderings, which are what keep the answer the same between
two 30-second polls.

Two different joins meet here, and conflating them is the quiet defect: a loop
belongs to a GROUP by its `proposed_owner_workspace`, and it is counted by the
tickets its evidence was FILED on. F7.5 separates them; F8.2 next door is the
single most valuable test in the ticket because it is the only one that catches
a count that lies.
"""

from __future__ import annotations

import ast
import json

import pytest
from loregarden.mcp.tool_ids import McpTool
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import Ticket, Workspace
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.friction_enums import ALLOWED_EXITS, FrictionRole
from loregarden.models.domain.friction_tables import FrictionLoop
from loregarden.models.domain.initiative_schemas import FrictionRollUp
from loregarden.services.initiative_plan_service import plan_view
from loregarden.testing.factories import make_workspace_with_workflow
from sqlmodel import Session, select
from tests.friction_helpers import (  # noqa: F401 - fixtures by name
    initiative_fixture,
    leaf,
    milestone_fixture,
    other_workspace_fixture,
    outside_ticket_fixture,
    ticket_fixture,
    workspace_fixture,
)
from tests.source_ast import PACKAGE, parse_source
from tests.test_friction_record import file_friction, loops

#: Loop names, one per case. Distinct strings, because the loop IS the identity.
A_LOOP = "the stage boundary reruns gates the previous stage already passed"
B_LOOP = "the implementer re-pastes the plan into its own first turn"
C_LOOP = "the operator starts the follow-up stage by hand"


def rollup(session: Session, initiative: Ticket) -> FrictionRollUp:
    """The roll-up as the plan view carries it — the seam AC2 names, not a private read."""
    return plan_view(session, initiative.id, now=utcnow()).friction


def group_slugs(view: FrictionRollUp) -> list[str]:
    return [group.workspace_slug for group in view.groups]


def loop_names(view: FrictionRollUp, slug: str) -> list[str]:
    [group] = [g for g in view.groups if g.workspace_slug == slug]
    return [row.loop for row in group.loops]


# =========================================================================== #
# F7 — the seam
# =========================================================================== #


def test_the_rollup_rides_the_plan_view_rather_than_a_second_read_tool():
    """AC2. One field on `InitiativePlanView`, the way done_ledger/drive/appetite are.

    A second read tool would be a second answer to "what does this initiative
    look like", and the two would drift. Asserted on the schema so a build that
    adds `loregarden_get_friction` instead goes red here rather than passing
    with the panel reading something the MCP caller cannot see.
    """
    from loregarden.models.domain.initiative_schemas import InitiativePlanView

    assert "friction" in InitiativePlanView.model_fields
    friction_tools = {member.value for member in McpTool if "friction" in member.value}
    assert friction_tools == {McpTool.RECORD_FRICTION.value}, (
        "a second friction tool exists; AC2 says the roll-up rides the plan view, "
        "and AC12 says the per-loop evidence read is REST only"
    )


def test_an_initiative_with_no_friction_reports_an_empty_rollup(db_session, initiative, milestone):
    """The empty state the panel's copy is written for, and the mutant where the
    field is omitted entirely rather than present and empty."""
    view = rollup(db_session, initiative)

    assert view.groups == []
    assert view.incomplete == []
    assert view.total_loops == 0


def test_groups_are_the_owner_workspaces_ordered_by_loop_count_then_slug(
    db_session, workspace, initiative, milestone, ticket, other_workspace
):
    """F7.1 / AC2. The heading is the workspace that owns the FIX, not the filing one.

    Every filing here is on a `loregarden` ticket; two of them name `tinkercg`
    as the owner. A build that groups by the filing ticket's workspace renders
    one group of three and is wrong in the way the operator cannot see.
    """
    file_friction(db_session, ticket, loop=A_LOOP, proposed_owner_workspace=other_workspace.slug)
    file_friction(db_session, ticket, loop=B_LOOP, proposed_owner_workspace=other_workspace.slug)
    file_friction(db_session, ticket, loop=C_LOOP, proposed_owner_workspace=workspace.slug)

    view = rollup(db_session, initiative)

    assert group_slugs(view) == ["tinkercg", "loregarden"], "loop count descending"
    assert [group.loop_count for group in view.groups] == [2, 1]
    assert view.total_loops == 3


def test_groups_with_equal_counts_order_by_slug_ascending(
    db_session, workspace, initiative, milestone, ticket, other_workspace
):
    """F7.1's tie-break, which is the half that stops the panel flickering.

    Without a stated tie-break the two 30-second polls can return the two groups
    in either order, and the operator watches headings swap while reading them.
    `loregarden` before `tinkercg`, by the slug alone.
    """
    file_friction(db_session, ticket, loop=A_LOOP, proposed_owner_workspace=other_workspace.slug)
    file_friction(db_session, ticket, loop=B_LOOP, proposed_owner_workspace=workspace.slug)

    assert group_slugs(rollup(db_session, initiative)) == ["loregarden", "tinkercg"]


def test_a_reached_workspace_owning_no_loops_is_not_a_group(
    db_session, workspace, initiative, milestone, ticket, other_workspace
):
    """F7.2 / AC2. Groups come from the LOOPS, not from the initiative's membership.

    A build that starts from `initiative_service.workspace_slugs` and fills in
    the loops renders an empty `tinkercg` heading with a zero beside it, and
    AC8 says a reached workspace owning no loops is not rendered at all.
    """
    file_friction(db_session, ticket, loop=A_LOOP, proposed_owner_workspace=workspace.slug)

    view = rollup(db_session, initiative)

    assert group_slugs(view) == ["loregarden"]
    assert other_workspace.slug not in group_slugs(view)


def test_an_owner_outside_the_initiative_still_gets_its_own_group(
    db_session, initiative, milestone, ticket
):
    """F7.4 / AC2. The loop whose fix belongs to a workspace this initiative
    does not cover is the most interesting row on the panel, and the easiest to
    drop: an implementation that intersects owners with the initiative's
    workspaces loses exactly it, and loses it silently.
    """
    outsider = make_workspace_with_workflow(db_session, slug="lore-eden")

    file_friction(db_session, ticket, loop=A_LOOP, proposed_owner_workspace=outsider.slug)

    view = rollup(db_session, initiative)
    assert group_slugs(view) == ["lore-eden"]
    assert view.total_loops == 1


# =========================================================================== #
# F7.3 — loop ordering inside a group, with every tie-break
# =========================================================================== #


def test_loops_order_by_evidence_count_descending(
    db_session, workspace, initiative, milestone, ticket
):
    """F7.3 / AC8. "Sorted by Evidence descending by default" is a server answer.

    The client is not allowed a sort of its own here, so if this order is not
    deterministic the panel's default sort is whatever SQLite returned.
    """
    second = leaf(db_session, workspace, milestone, "lg-friction-t-10")
    file_friction(db_session, ticket, loop=A_LOOP)
    file_friction(db_session, ticket, loop=B_LOOP)
    file_friction(db_session, second, loop=B_LOOP)

    assert loop_names(rollup(db_session, initiative), "loregarden") == [B_LOOP, A_LOOP]


def test_equal_counts_break_on_last_seen_then_on_loop_key(
    db_session, workspace, initiative, milestone, ticket
):
    """F7.3's two tie-breaks, exercised one at a time.

    Both are set by hand, because a filing loop that writes `utcnow()` three
    times in one test can produce three equal timestamps or three distinct ones
    depending on the clock's resolution — which is how a determinism test
    becomes a coin flip. Stamping them is what makes this repeatable.
    """
    file_friction(db_session, ticket, loop=A_LOOP)
    file_friction(db_session, ticket, loop=B_LOOP)
    file_friction(db_session, ticket, loop=C_LOOP)
    by_name = {loop.loop: loop for loop in loops(db_session)}

    # One newer than the other two, which stay equal: last_seen_at decides first.
    newest = utcnow()
    older = newest.replace(year=newest.year - 1)
    by_name[A_LOOP].last_seen_at = older
    by_name[B_LOOP].last_seen_at = newest
    by_name[C_LOOP].last_seen_at = older
    for loop in by_name.values():
        db_session.add(loop)
    db_session.commit()

    ordered = loop_names(rollup(db_session, initiative), "loregarden")
    assert ordered[0] == B_LOOP, "last_seen_at descending comes before the key"

    # The remaining pair is equal on both counts and timestamps: the key decides.
    remaining = sorted([A_LOOP, C_LOOP], key=lambda name: by_name[name].loop_key)
    assert ordered[1:] == remaining, "loop_key ascending is the last tie-break"


def test_incomplete_records_are_ordered_and_never_loop_rows(
    db_session, workspace, initiative, milestone, ticket
):
    """F4.4 / AC5 / AC12. A not-actionable record is a line above the groups, not a row.

    Three things at once, because they are one behaviour: the loop is absent
    from `groups`, it is present in `incomplete`, and the entry names WHICH of
    the two answers is missing and the external id of the ticket it was filed on
    — without which the operator cannot go and repair it.
    """
    second = leaf(db_session, workspace, milestone, "lg-friction-t-11")
    file_friction(db_session, ticket, loop=A_LOOP, improvement_metric=None)
    file_friction(db_session, second, loop=B_LOOP, outside_judge=None, improvement_metric=None)
    file_friction(db_session, ticket, loop=C_LOOP)

    view = rollup(db_session, initiative)

    assert loop_names(view, "loregarden") == [C_LOOP], "only the actionable loop is a row"
    assert [row.loop for row in view.incomplete] == [A_LOOP, B_LOOP], (
        "ordered by ticket_external_id then loop"
    )
    assert view.incomplete[0].missing == ["improvement_metric"]
    assert sorted(view.incomplete[1].missing) == ["improvement_metric", "outside_judge"]
    assert view.incomplete[0].ticket_external_id == ticket.external_id
    assert view.incomplete[1].ticket_external_id == second.external_id


def test_total_loops_counts_the_rows_the_panel_renders(
    db_session, workspace, initiative, milestone, ticket
):
    """AC8's filter announces "<n> of <total> loops", so `total_loops` is that total.

    An incomplete record is not a loop row, so it is not in it — otherwise the
    filter's denominator exceeds the rows it can ever show and never reads 1:1.
    """
    file_friction(db_session, ticket, loop=A_LOOP)
    file_friction(db_session, ticket, loop=B_LOOP, improvement_metric=None)

    view = rollup(db_session, initiative)

    assert view.total_loops == 1
    assert sum(group.loop_count for group in view.groups) == view.total_loops


# =========================================================================== #
# F7.5 — the two joins, separated
# =========================================================================== #


def test_evidence_count_counts_only_filings_inside_the_plan_graph(
    db_session, initiative, milestone, ticket, outside_ticket
):
    """F7.5 / AC2. "A loop is under the initiative iff at least one of its
    evidence rows was filed on a ticket in the initiative's own plan graph, and
    `evidence_count` counts only those rows."

    The loop recurs twice; one filing is on a ticket under no initiative. The
    row must read 1. A build that counts every evidence row of the loop reads 2
    and looks right, and the number the operator decides against is wrong — the
    failure the whole shape exists to avoid, and the one F8.2 catches from the
    other side.
    """
    file_friction(db_session, ticket, loop=A_LOOP)
    file_friction(db_session, outside_ticket, loop=A_LOOP)

    view = rollup(db_session, initiative)
    [group] = view.groups
    [row] = group.loops

    assert row.evidence_count == 1


def test_a_loop_filed_only_outside_the_plan_graph_is_not_under_the_initiative(
    db_session, initiative, milestone, outside_ticket
):
    """F7.5's floor. Zero in-graph evidence means the loop is not this
    initiative's at all — not a row with a count of nought."""
    file_friction(db_session, outside_ticket, loop=A_LOOP)

    view = rollup(db_session, initiative)

    assert view.groups == []
    assert view.total_loops == 0


# =========================================================================== #
# F7.6 / F7.7 — one answer, and the ranked chip behind it
# =========================================================================== #


def test_rest_and_mcp_return_the_same_rollup(db_session, client, initiative, milestone, ticket):
    """F7.6 / AC2. One computation, two transports: the criterion's own wording.

    Compared as whole payloads, not field by field: a per-field comparison
    passes a build where one transport drops `incomplete` entirely, which is
    the half the panel needs and the agent does not.
    """
    file_friction(db_session, ticket, loop=A_LOOP)
    file_friction(db_session, ticket, loop=B_LOOP, improvement_metric=None)

    rest = client.get(f"/api/initiatives/{initiative.id}/plan")
    assert rest.status_code == 200
    mcp = json.loads(
        execute_tool(
            db_session, McpTool.GET_INITIATIVE_PLAN.value, {"initiative_id": initiative.id}
        )
    )

    assert rest.json()["friction"] == mcp["friction"]


def test_later_exits_are_the_rest_of_the_role_s_ladder_in_order(
    db_session, initiative, milestone, ticket
):
    """F7.7 / AC9. The row's single signature move is a ranked chip: the cheapest
    exit that could still close the loop, with the later ones muted behind it.

    So `later_exits` is a SLICE of `ALLOWED_EXITS[role]` after the proposed one,
    never the whole enum and never the alphabet. A build that hands the client
    every exit renders four muted chips on a role that allows two.
    """
    allowed = ALLOWED_EXITS[FrictionRole.RETRY]
    file_friction(db_session, ticket, loop=A_LOOP)

    [group] = rollup(db_session, initiative).groups
    [row] = group.loops

    assert row.cheapest_exit == allowed[0]
    assert list(row.later_exits) == list(allowed[1:])


def test_the_last_allowed_exit_has_nothing_muted_behind_it(
    db_session, initiative, milestone, ticket
):
    """F7.7's boundary: `later_exits` is empty, not the whole ladder again.

    The off-by-one that survives the test above is a slice from the proposed
    exit's index rather than after it — which would repeat the chip itself.
    """
    allowed = ALLOWED_EXITS[FrictionRole.RETRY]
    file_friction(
        db_session,
        ticket,
        loop=A_LOOP,
        proposed_exit=allowed[-1].value,
        why_not_earlier="every cheaper exit on this ladder was tried on the last three runs",
    )

    [group] = rollup(db_session, initiative).groups
    [row] = group.loops

    assert row.cheapest_exit == allowed[-1]
    assert list(row.later_exits) == []


# =========================================================================== #
# F7.8 / AC12 — what reads the friction package, and what the plan does not carry
# =========================================================================== #


def test_the_plan_payload_carries_counts_and_no_evidence_records(
    db_session, workspace, initiative, milestone, ticket
):
    """F8.4 / AC12. The plan is polled every 30 seconds and the largest
    initiative's subtree already holds 14,511 artifacts, so a loop's individual
    evidence records are NEVER embedded in it.

    Asserted on the serialized payload rather than on the schema, because a
    build can satisfy the declared type and still attach rows under a key the
    model allows; the panel then stops making its own request and the regression
    is invisible until the payload is measured.
    """
    second = leaf(db_session, workspace, milestone, "lg-friction-t-12")
    file_friction(db_session, ticket, loop=A_LOOP)
    file_friction(db_session, second, loop=A_LOOP)

    payload = json.loads(plan_view(db_session, initiative.id, now=utcnow()).model_dump_json())[
        "friction"
    ]

    assert payload["groups"][0]["loops"][0]["evidence_count"] == 2
    assert second.external_id not in json.dumps(payload), (
        "a filing ticket's id is in the plan payload, so evidence rows rode along"
    )


@pytest.mark.usefixtures("package_trees")
def test_only_the_two_writers_and_the_evidence_endpoint_read_the_friction_package():
    """F7.8. The roll-up has one home, and nothing else grows a read of its own.

    Recorded as a test-design correction to F7.8: the spec names
    `friction_operations.py` and `initiative_plan_service.py`, but F8 puts the
    per-loop evidence endpoint in `api/initiatives.py`, which has to read the
    rows too. Three importers, not two — a fourth is a second answer to one of
    the two questions and goes red here.
    """
    importers: set[str] = set()
    for source in sorted(PACKAGE.rglob("*.py")):
        relative = source.relative_to(PACKAGE).as_posix()
        if relative.startswith("services/friction/"):
            continue
        text = source.read_text(encoding="utf-8")
        if "services.friction" not in text and "services import friction" not in text:
            continue
        for node in ast.walk(parse_source(text)):
            module = getattr(node, "module", "") or ""
            if "services.friction" in module:
                importers.add(relative)

    assert importers == {
        "services/operations/friction_operations.py",
        "services/initiative_plan_service.py",
        # F7.8's own two, restored. Test-design corrected them to three on the
        # reading that `api/initiatives.py` reads the rows itself, but this
        # repository holds every REST route to running an Operation
        # (`test_operations.py::test_every_rest_route_runs_an_operation_or_is_in_the_ledger`,
        # whose ledger is debt, not a home for a new route). So the evidence
        # read is a REST-ONLY operation — MCP and CLI unavailable with reasons,
        # which is what AC12's "no MCP read tool" asks for anyway — and it lives
        # in the writer's module. The spec was right and the correction was not.
        #
        # The third is ui-design's requirement that friction have "a place in
        # loregarden.testing.prod_shape", which cannot write a `friction_loops`
        # row without `loop_key_for`; copying the key derivation instead is the
        # fork AC6 forbids outright. A fixture builder is not a second answer to
        # either question, which is what this census exists to refuse.
        # (implement, run_773202)
        "testing/prod_shape_friction.py",
        # The fourth, added by `lg-carry-product-896`: the OUTCOME roll-up reads
        # `ticket_ids_in_plan_graph` so a wrong result and a friction loop are
        # scoped to one definition of "under this initiative". This census goes
        # red by design when that happens, and the reader is LISTED rather than
        # hidden — a reader this census cannot see is the drift it exists to
        # catch. It reads the scope only: it files nothing into friction's
        # tables and asks neither of friction's two questions, which
        # `test_wrong_result_record.py` holds from the other side by refusing any
        # mention of wrong results inside `services/friction/`.
        "services/wrong_result/rollup.py",
        # The ticket-row walk (every ticket delete, the canary purge's too)
        # deletes evidence with its ticket, so it drops the loops it empties
        # (`services/friction/loop_cleanup.py`); the registry holds the
        # orphans invariant. Deleters, not readers: neither asks either of
        # friction's two questions. (lg-carry-product-828, friction orphans)
        "services/tickets/ticket_rows.py",
        "services/invariant_registry.py",
    }, f"unexpected readers of the friction package: {sorted(importers)}"


def test_the_friction_package_names_the_intervention_ledger_as_its_twin():
    """F7.8 / out of scope. The next hand will ask why there are two of these.

    `services/friction/__init__.py` answers it where that hand is standing:
    the intervention ledger is DERIVED from approvals and blocks on a
    why-did-the-plane-pause axis; friction is an agent's observation on a
    person-role axis carrying an exit ladder, a judge and a metric. Without
    this, the fourth meaning of "finding" gets created by someone being helpful.
    """
    text = (PACKAGE / "services" / "friction" / "__init__.py").read_text(encoding="utf-8")

    assert "intervention" in text


def test_no_new_artifact_kind_was_added_for_friction(db_session):
    """Out of scope, asserted. Storage is two tables, so no kind needs an owner.

    A new `ArtifactKind` member must be registered in
    `services/artifact_kind_owners.py`; this ticket adds neither, and a build
    that quietly files artifacts as well as rows double-counts every loop.
    """
    from loregarden.models.domain import ArtifactKind

    assert not any("friction" in member.value for member in ArtifactKind)


def test_the_loops_a_group_lists_are_the_loops_it_counts(
    db_session, workspace, initiative, milestone, ticket, other_workspace
):
    """The group's own internal consistency, which nothing else here checks.

    `loop_count` is rendered in the heading and `loops` is the table beneath it.
    A build that counts every loop owned by the workspace and lists only those
    under this initiative shows "3" over one row — and both numbers come from
    the same object, so only comparing them catches it.
    """
    file_friction(db_session, ticket, loop=A_LOOP, proposed_owner_workspace=other_workspace.slug)
    file_friction(db_session, ticket, loop=B_LOOP, proposed_owner_workspace=other_workspace.slug)

    for group in rollup(db_session, initiative).groups:
        assert group.loop_count == len(group.loops)


def test_a_loop_outside_this_initiative_is_absent_from_its_rollup(
    db_session, workspace, initiative, milestone, ticket, outside_ticket
):
    """Scoping from the other direction: a SECOND initiative's loops stay there.

    Two initiatives on one database is the live shape (the largest spans 376
    tickets across 4 workspaces). A roll-up computed over every loop row looks
    perfect on a single-initiative fixture.
    """
    from loregarden.models.domain.work_item_types import WorkItemType
    from loregarden.testing.factories import make_ticket

    other_initiative = make_ticket(
        db_session,
        workspace_id=None,
        external_id="init-friction-2",
        title="Another initiative",
        work_item_type=WorkItemType.INITIATIVE,
    )
    other_milestone = make_ticket(
        db_session,
        workspace_id=workspace.id,
        external_id="lg-friction-ms-2",
        title="Another milestone",
        work_item_type=WorkItemType.MILESTONE,
        parent_ticket_id=other_initiative.id,
    )
    elsewhere = leaf(db_session, workspace, other_milestone, "lg-friction-t-20")

    file_friction(db_session, ticket, loop=A_LOOP)
    file_friction(db_session, elsewhere, loop=B_LOOP)

    assert loop_names(rollup(db_session, initiative), "loregarden") == [A_LOOP]
    assert loop_names(rollup(db_session, other_initiative), "loregarden") == [B_LOOP]


def test_two_reads_of_one_initiative_return_the_identical_payload(
    db_session, initiative, milestone, ticket
):
    """Determinism: the same input gives the same answer, twice in a row.

    AC8 polls this payload every 30 seconds. A roll-up built over an unordered
    set — a `dict` iterated in insertion order on one call and a `set` on the
    next — passes every ordering test above on a single read and still flickers.
    """
    for name in (A_LOOP, B_LOOP, C_LOOP):
        file_friction(db_session, ticket, loop=name)

    first = rollup(db_session, initiative)
    second = rollup(db_session, initiative)

    assert first.model_dump(mode="json") == second.model_dump(mode="json")


def test_the_loop_rows_name_the_key_the_evidence_endpoint_is_addressed_by(
    db_session, initiative, milestone, ticket
):
    """AC12's seam: the panel expands a row by calling the endpoint with this key.

    A row that carries only the readable name cannot be expanded at all, and a
    row carrying a key the service cannot look up 404s on every expand.
    """
    file_friction(db_session, ticket, loop=A_LOOP)
    [stored] = loops(db_session)

    [group] = rollup(db_session, initiative).groups
    [row] = group.loops

    assert row.loop_key == stored.loop_key


def test_a_workspace_row_is_never_invented_for_a_loop_whose_owner_was_deleted(
    db_session, workspace, initiative, milestone, ticket
):
    """The null case the grouping has to survive: R7 refuses an unknown slug at
    write time, so the only way a loop's owner can stop existing is a workspace
    removed afterwards. The roll-up still has to answer, because the panel polls
    it every 30 seconds and a crash there takes the whole plan page with it.
    """
    other = make_workspace_with_workflow(db_session, slug="tinkercg")
    file_friction(db_session, ticket, loop=A_LOOP, proposed_owner_workspace=other.slug)
    db_session.delete(db_session.exec(select(Workspace).where(Workspace.slug == "tinkercg")).one())
    db_session.commit()

    view = rollup(db_session, initiative)

    assert group_slugs(view) == ["tinkercg"], (
        "the loop still names its owner; the roll-up groups by the stored slug"
    )
    assert isinstance(db_session.exec(select(FrictionLoop)).one(), FrictionLoop)
