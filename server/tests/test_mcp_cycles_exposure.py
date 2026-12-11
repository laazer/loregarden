"""Cycles and appetite over MCP and the ticket detail payload — readable, and never per-ticket.

`lg-cycles-one-2852` AC5 (the MCP half).

Two risks shape this suite:

* **The two ticket projections.** `loregarden_get_ticket` and
  `loregarden_get_ticket_by_external` answer the same question and have already
  drifted once — `acceptance_criteria` went missing from one of them. So every
  assertion here names both, and `test_both_ticket_projections_carry_cycles` is
  parametrized rather than written once against whichever happens to be handy.
* **`get_ticket` is the hottest tool in the system.** The subtree aggregate must
  be one grouped query over ids the response already has, not one query per
  ticket. `test_get_ticket_query_count_does_not_grow_per_subtree_ticket` measures
  it by counting SELECTs over a two-piece and a twelve-piece subtree: the
  difference is the per-ticket growth, and it has to be zero.

  If that test shows growth, the fallback is pre-approved by the spec: keep
  own-cycles on the ticket payload and move the subtree sum to the API and the
  initiative tool only. Say so in the stage report rather than shipping a
  per-ticket query.
"""

from __future__ import annotations

import json
from contextlib import contextmanager

import pytest
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import TicketState, WorkItemType, Workspace
from loregarden.models.domain.appetite_enums import AppetiteSource
from loregarden.services.initiative_appetite import accept_blueprint, set_appetite
from loregarden.services.tickets.ticket_detail_view import ticket_detail
from loregarden.services.tickets.ticket_service import TicketService
from sqlalchemy import event
from sqlmodel import select
from tests.cycle_fixtures import (
    attemptable_stages,
    make_piece,
    make_template,
    one_run_per_stage,
)

NINE = attemptable_stages(9)

PROJECTIONS = ["loregarden_get_ticket", "loregarden_get_ticket_by_external"]


@contextmanager
def _selects(engine):
    seen: list[str] = []

    def record(_conn, _cursor, statement, _params, _context, _many):
        if statement.lstrip().upper().startswith("SELECT"):
            seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


@pytest.fixture(name="workspace")
def workspace_fixture(db_session) -> Workspace:
    return db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()


@pytest.fixture(name="template")
def template_fixture(db_session, workspace):
    template = make_template(db_session, slug="cycles-mcp", stages=NINE)
    workspace.workflow_template_id = template.id
    db_session.add(workspace)
    db_session.commit()
    return template


def piece(
    db_session,
    workspace,
    template,
    name: str,
    *,
    parent_ticket_id: str | None = None,
    work_item_type: WorkItemType = WorkItemType.FEATURE,
    trips: bool = False,
    state: TicketState = TicketState.IN_PROGRESS,
    low: int | None = None,
    high: int | None = None,
):
    made = make_piece(
        db_session,
        workspace,
        template,
        external_id=name,
        stages=NINE,
        state=state,
        work_item_type=work_item_type,
        parent_ticket_id=parent_ticket_id,
        estimate_low_cycles=low,
        estimate_high_cycles=high,
    )
    if trips:
        one_run_per_stage(db_session, made, NINE)
    return made


def read_projection(session, tool: str, ticket) -> dict:
    if tool == "loregarden_get_ticket":
        arguments = {"ticket_id": ticket.id}
    else:
        arguments = {"workspace_slug": "loregarden", "external_id": ticket.external_id}
    return json.loads(execute_tool(session, tool, arguments))


# ---------------------------------------------------------------------------
# AC5 — the reads
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tool", PROJECTIONS)
def test_both_ticket_projections_carry_cycles(db_session, workspace, template, tool):
    """AC5. The same `cycles` block on both projections, named so drift fails here.

    These are two code paths answering one question. The last time they drifted,
    `acceptance_criteria` vanished from one of them and nothing noticed; a test
    that named only the one an author happened to be editing would have passed
    through that too.
    """
    worked = piece(db_session, workspace, template, "lg-mcp-cycles-1", trips=True)

    payload = read_projection(db_session, tool, worked)

    assert "cycles" in payload, f"{tool} does not carry cycles"
    cycles = payload["cycles"]
    assert cycles["cycles"] == pytest.approx(1.0)
    assert cycles["attempts"] == 9
    assert cycles["attemptable_stages"] == 9
    assert cycles["tokens_per_cycle"] is not None


@pytest.mark.parametrize("tool", PROJECTIONS)
def test_an_unstarted_piece_reports_zero_cycles_and_null_tokens_per_cycle(
    db_session, workspace, template, tool
):
    """AC5 / D8. The answer for a piece nobody has run, on both projections.

    `0.0` and `null` are different facts and both are true here: it has really
    made zero trips, and nothing measured what a trip costs it.
    """
    fresh = piece(db_session, workspace, template, "lg-mcp-cycles-2", state=TicketState.BACKLOG)

    cycles = read_projection(db_session, tool, fresh)["cycles"]

    assert cycles["cycles"] == 0.0
    assert cycles["cycles"] is not None
    assert cycles["tokens_per_cycle"] is None


@pytest.mark.parametrize("tool", PROJECTIONS)
def test_a_pieces_projection_carries_its_subtree_as_well_as_its_own(
    db_session, workspace, template, tool
):
    """AC5. A parent's own trips and its subtree's are two different numbers.

    Reporting only the subtree sum hides what the parent itself cost; reporting
    only its own hides the nine child tickets behind it.
    """
    parent = piece(
        db_session,
        workspace,
        template,
        "lg-mcp-cycles-3",
        work_item_type=WorkItemType.MILESTONE,
        trips=True,
    )
    for n in range(2):
        piece(
            db_session,
            workspace,
            template,
            f"lg-mcp-cycles-3-child-{n}",
            parent_ticket_id=parent.id,
            trips=True,
        )

    cycles = read_projection(db_session, tool, parent)["cycles"]

    assert cycles["cycles"] == pytest.approx(1.0)
    assert cycles["subtree_cycles"] == pytest.approx(3.0)
    assert cycles["subtree_piece_count"] == 3


def test_the_ticket_detail_payload_carries_cycles(db_session, workspace, template):
    """AC5. The page's payload too, which is a third builder and not the brief."""
    worked = piece(db_session, workspace, template, "lg-mcp-cycles-4", trips=True)

    detail = ticket_detail(db_session, worked)

    assert detail.cycles is not None
    assert detail.cycles.cycles == pytest.approx(1.0)
    assert detail.cycles.tokens_per_cycle is not None


def test_get_initiative_plan_carries_appetite_original_and_baseline(
    db_session, workspace, template
):
    """AC5. What an agent shaping a blueprint has to be able to read.

    The appetite it must fit, the original it will be judged against, what has
    been spent, and whether the scope it is looking at was baselined.
    """
    initiative = TicketService(db_session).create_ticket(
        title="Readable over MCP", work_item_type=WorkItemType.INITIATIVE
    )
    piece(
        db_session,
        workspace,
        template,
        "lg-mcp-cycles-5",
        work_item_type=WorkItemType.MILESTONE,
        parent_ticket_id=initiative.id,
        trips=True,
        low=2,
        high=4,
    )
    set_appetite(db_session, initiative.id, cycles=20, source=AppetiteSource.ESTABLISHED)
    accept_blueprint(db_session, initiative.id)
    set_appetite(db_session, initiative.id, cycles=30, source=AppetiteSource.REPLAN_REVIEW)

    payload = json.loads(
        execute_tool(db_session, "loregarden_get_initiative_plan", {"initiative_id": initiative.id})
    )

    assert payload["appetite"]["cycles"] == 30
    assert payload["appetite"]["original_cycles"] == 20
    assert payload["cycles_spent"] == pytest.approx(1.0)
    assert payload["baseline"]["piece_count"] == 1
    assert payload["baseline"]["estimate_low_total"] == 2
    assert payload["baseline"]["comparable"] is True


def test_get_initiative_plan_reports_no_appetite_as_null(db_session):
    """AC5 / AC8.2. An initiative with none says so, rather than reading as zero."""
    initiative = TicketService(db_session).create_ticket(
        title="No appetite", work_item_type=WorkItemType.INITIATIVE
    )

    payload = json.loads(
        execute_tool(db_session, "loregarden_get_initiative_plan", {"initiative_id": initiative.id})
    )

    assert payload["appetite"] is None
    assert payload["baseline"] is None
    assert payload["cycles_spent"] == 0.0


def test_get_ticket_query_count_does_not_grow_per_subtree_ticket(
    db_session, isolated_db, workspace, template
):
    """AC5. The subtree aggregate is one grouped query, not one per ticket.

    `get_ticket` is the hottest tool in the system. Two subtrees, one with 2
    pieces and one with 12: the SELECT count must not grow with the ten extra
    tickets. A tolerance of 2 is for the ticket rows themselves, which scale with
    the subtree in queries that already existed.
    """
    small = piece(
        db_session, workspace, template, "lg-mcp-small", work_item_type=WorkItemType.MILESTONE
    )
    for n in range(2):
        piece(
            db_session,
            workspace,
            template,
            f"lg-mcp-small-{n}",
            parent_ticket_id=small.id,
            trips=True,
        )
    big = piece(
        db_session, workspace, template, "lg-mcp-big", work_item_type=WorkItemType.MILESTONE
    )
    for n in range(12):
        piece(
            db_session, workspace, template, f"lg-mcp-big-{n}", parent_ticket_id=big.id, trips=True
        )

    with _selects(isolated_db) as small_reads:
        read_projection(db_session, "loregarden_get_ticket", small)
    with _selects(isolated_db) as big_reads:
        read_projection(db_session, "loregarden_get_ticket", big)

    growth = len(big_reads) - len(small_reads)
    assert growth <= 2, (
        f"{growth} extra SELECTs for 10 extra subtree tickets — the aggregate is "
        f"per-ticket. Small: {len(small_reads)}, big: {len(big_reads)}"
    )


# ---------------------------------------------------------------------------
# Shapes a wrong projection would still satisfy
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tool", PROJECTIONS)
def test_the_projections_agree_field_for_field_on_the_same_ticket(
    db_session, workspace, template, tool
):
    """Weakness: both projections carrying a `cycles` key with different contents.

    "Both have the field" is not "both answer the same". This reads the ticket
    through each tool and compares the whole block, so a projection that
    computed its own number — or rounded it — fails rather than passing a
    presence check.
    """
    worked = piece(db_session, workspace, template, "lg-mcp-agree", trips=True)
    for key in ("s3", "s4"):
        one_run_per_stage(db_session, worked, [stage for stage in NINE if stage["key"] == key])

    through_tool = read_projection(db_session, tool, worked)["cycles"]
    through_other = read_projection(db_session, next(p for p in PROJECTIONS if p != tool), worked)[
        "cycles"
    ]

    assert through_tool == through_other


@pytest.mark.parametrize("tool", PROJECTIONS)
def test_a_piece_with_no_attemptable_stage_reports_null_cycles_with_its_reason(
    db_session, workspace, tool
):
    """Weakness: a projection that flattens None to 0.0 on the way out to JSON.

    The service distinguishes "nobody attempted anything" from "there was nothing
    to attempt"; a payload that serialised both as 0.0 would throw that away at
    the last step, which is where every other null-vs-zero defect on this ticket
    has lived.
    """
    marker_only = [{"key": "done", "name": "Done", "agent_id": "", "order": 1, "terminal": True}]
    marker_template = make_template(db_session, slug="markers-mcp", stages=marker_only)
    stranded = make_piece(
        db_session,
        workspace,
        marker_template,
        external_id="lg-mcp-no-stages",
        stages=marker_only,
        state=TicketState.IN_PROGRESS,
    )

    cycles = read_projection(db_session, tool, stranded)["cycles"]

    assert cycles["cycles"] is None
    assert cycles["reason"] == "no_attemptable_stages"


@pytest.mark.parametrize("tool", PROJECTIONS)
def test_reading_cycles_through_a_projection_writes_nothing(
    db_session, isolated_db, workspace, template, tool
):
    """Weakness: the new block reconciling or caching on a declared read.

    Both projections are reads. Adding a per-read write to the hottest tool in
    the system is how `tickets.updated_at` started moving with no event behind it.
    """
    worked = piece(db_session, workspace, template, "lg-mcp-readonly", trips=True)
    writes: list[str] = []

    def record(_conn, _cursor, statement, _params, _context, _many):
        if statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
            writes.append(statement)

    event.listen(isolated_db, "before_cursor_execute", record)
    try:
        read_projection(db_session, tool, worked)
    finally:
        event.remove(isolated_db, "before_cursor_execute", record)

    assert writes == []
