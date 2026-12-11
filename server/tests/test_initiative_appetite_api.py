"""The appetite and cycles over HTTP: two reads, two writes, and one refusal each.

`lg-cycles-one-2852` AC5 (the REST half) and AC2's refusals as status codes.

One payload shape serves the API, MCP and the client, so no surface recomputes a
comparison. The two refusals from AC2 — an appetite below 1, and a post-baseline
write that is not replan-sourced — reach the dialogs as **400 with the reason in
the detail**, because `AppetiteDialog` shows that reason inline through
`describeError`. A 500, or a 400 with no words, is a dialog that says "something
went wrong" over a decision the server has already explained.

Writes are HTTP only (D7): there is deliberately no MCP write tool, plus an
optional `appetite_cycles` passthrough on ticket creation so an agent
establishing an initiative can set one in the same call.
"""

from __future__ import annotations

import pytest
from loregarden.mcp.tools import execute_tool, normalize_tool_arguments
from loregarden.models.domain import Ticket, TicketState, WorkItemType, Workspace
from loregarden.models.domain.appetite_enums import AppetiteSource
from loregarden.models.domain.initiative_tables import (
    GLOBAL_INITIATIVE_POOL_ID,
    InitiativeAppetiteVersion,
    InitiativeNumberPool,
)
from loregarden.services.initiative_appetite import MAX_APPETITE_CYCLES, MIN_APPETITE_CYCLES
from loregarden.services.tickets.ticket_service import TicketService
from sqlmodel import select
from tests.cycle_fixtures import (
    attemptable_stages,
    make_piece,
    make_template,
    one_run_per_stage,
)

NINE = attemptable_stages(9)


@pytest.fixture(name="workspace")
def workspace_fixture(db_session) -> Workspace:
    return db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()


@pytest.fixture(name="template")
def template_fixture(db_session, workspace):
    """A nine-attemptable-stage template, and the seeded workspace pointed at it.

    Pointing the workspace rather than making a new one keeps the pieces inside
    the workspace the API's other reads already know about.
    """
    template = make_template(db_session, slug="cycles-api", stages=NINE)
    workspace.workflow_template_id = template.id
    db_session.add(workspace)
    db_session.commit()
    return template


@pytest.fixture(name="initiative")
def initiative_fixture(db_session):
    return TicketService(db_session).create_ticket(
        title="Cycles over HTTP", work_item_type=WorkItemType.INITIATIVE
    )


def milestone(
    db_session,
    workspace,
    template,
    initiative,
    name: str,
    *,
    low: int | None = None,
    high: int | None = None,
    trips: bool = False,
):
    piece = make_piece(
        db_session,
        workspace,
        template,
        external_id=name,
        stages=NINE,
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.MILESTONE,
        parent_ticket_id=initiative.id,
        estimate_low_cycles=low,
        estimate_high_cycles=high,
    )
    if trips:
        one_run_per_stage(db_session, piece, NINE)
    return piece


def set_appetite_over_http(client, initiative, cycles: int, **extra):
    return client.post(
        f"/api/initiatives/{initiative.id}/appetite",
        json={"cycles": cycles, **extra},
    )


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


def test_get_cycles_returns_spent_for_the_initiative(
    client, db_session, workspace, template, initiative
):
    """AC5. `GET /api/initiatives/{id}/cycles` reads, and writes nothing."""
    milestone(db_session, workspace, template, initiative, "worked", trips=True)
    milestone(db_session, workspace, template, initiative, "waiting")

    res = client.get(f"/api/initiatives/{initiative.id}/cycles")

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["cycles_spent"] == pytest.approx(1.0)
    assert body["piece_count"] == 2
    assert body["unknown_pieces"] == 0


def test_the_plan_carries_appetite_cycles_spent_and_baseline(
    client, db_session, workspace, template, initiative
):
    """AC5. The three fields the Appetite band renders, on the query it already runs.

    The band shares the existing plan query (AC8.1), so these ride on
    `InitiativePlanView` rather than on a second fetch.
    """
    milestone(db_session, workspace, template, initiative, "worked", low=2, high=4, trips=True)
    assert set_appetite_over_http(client, initiative, 10).status_code == 200
    assert client.post(f"/api/initiatives/{initiative.id}/baseline").status_code in (200, 201)

    body = client.get(f"/api/initiatives/{initiative.id}/plan").json()

    assert body["cycles_spent"] == pytest.approx(1.0)
    assert body["appetite"]["cycles"] == 10
    assert body["appetite"]["version"] == 1
    assert body["appetite"]["original_cycles"] == 10
    assert body["appetite"]["frozen_at"] is not None
    assert body["baseline"]["piece_count"] == 1
    assert body["baseline"]["estimate_low_total"] == 2
    assert body["baseline"]["comparable"] is True
    assert body["baseline"]["exceeds_appetite"] is False


def test_the_plan_carries_a_baseline_preview_before_anything_is_accepted(
    client, db_session, workspace, template, initiative
):
    """AC10. What the accept-blueprint dialog states before it writes.

    SPEC GAP closed here: AC10 needs the piece count and the summed range against
    the appetite *before* a baseline exists, and the client is forbidden from
    computing a comparison. `baseline_preview` carries it in the same shape.
    """
    milestone(db_session, workspace, template, initiative, "a", low=3, high=5)
    milestone(db_session, workspace, template, initiative, "b", low=3, high=5)
    set_appetite_over_http(client, initiative, 4)

    body = client.get(f"/api/initiatives/{initiative.id}/plan").json()

    assert body["baseline"] is None
    preview = body["baseline_preview"]
    assert preview["piece_count"] == 2
    assert preview["estimate_low_total"] == 6
    assert preview["comparable"] is True
    assert preview["exceeds_appetite"] is True


def test_the_plan_reports_a_null_appetite_rather_than_a_zero(client, initiative):
    """AC5 / AC8.2. Seven live initiatives have no appetite; the band says so in words.

    `null`, not `{"cycles": 0}` — a zero would render as an appetite nobody set
    and put every initiative instantly over it.
    """
    body = client.get(f"/api/initiatives/{initiative.id}/plan").json()

    assert body["appetite"] is None
    assert body["baseline"] is None
    assert body["baseline_preview"] is None
    assert body["cycles_spent"] == 0.0


# ---------------------------------------------------------------------------
# Writes, and their refusals
# ---------------------------------------------------------------------------


def test_post_appetite_appends_a_version_and_returns_the_plan(client, initiative):
    """AC5. The write answers with the plan, so the dialog needs no second fetch."""
    first = set_appetite_over_http(client, initiative, 20, note="one quarter")
    assert first.status_code == 200, first.text
    assert first.json()["appetite"]["cycles"] == 20
    assert first.json()["appetite"]["note"] == "one quarter"

    second = set_appetite_over_http(client, initiative, 12)

    assert second.status_code == 200, second.text
    body = second.json()
    assert body["appetite"]["cycles"] == 12
    assert body["appetite"]["version"] == 2
    assert body["appetite"]["original_cycles"] == 20, "the original stays readable"
    assert body["appetite"]["original_version"] == 1


@pytest.mark.parametrize("cycles", [0, -3])
def test_post_appetite_below_one_is_four_hundred(client, initiative, cycles):
    """AC5. A refusal the dialog shows inline under the Cycles field.

    400 and not 422: the bound is the service's rule, raised as `ValueError`, and
    the dialog reads one error shape through `describeError`.
    """
    res = set_appetite_over_http(client, initiative, cycles)

    assert res.status_code == 400, res.text
    assert res.json()["detail"], "a refusal with no words is a dialog that cannot explain itself"


def test_post_appetite_after_a_baseline_without_a_replan_source_is_four_hundred_with_the_reason(
    client, db_session, workspace, template, initiative
):
    """AC2 / AC5. The frozen appetite's refusal, in words the operator can read.

    AC7's copy says "Changing it now needs a replan review"; the server's reason
    has to say the same thing, because this is the path an agent or a stale tab
    reaches it by.
    """
    milestone(db_session, workspace, template, initiative, "m1", low=1, high=2)
    set_appetite_over_http(client, initiative, 20)
    assert client.post(f"/api/initiatives/{initiative.id}/baseline").status_code in (200, 201)

    res = set_appetite_over_http(client, initiative, 30)

    assert res.status_code == 400, res.text
    assert "replan" in res.json()["detail"].lower()


def test_post_appetite_with_the_replan_source_is_accepted_after_a_baseline(
    client, db_session, workspace, template, initiative
):
    """AC5. The one source a frozen appetite takes, which `lg-scope-control-2855` passes.

    Without this the refusal above could be satisfied by refusing every
    post-baseline write, and the member this ticket ships would be dead.
    """
    milestone(db_session, workspace, template, initiative, "m1", low=1, high=2)
    set_appetite_over_http(client, initiative, 20)
    client.post(f"/api/initiatives/{initiative.id}/baseline")

    res = set_appetite_over_http(client, initiative, 30, source=AppetiteSource.REPLAN_REVIEW.value)

    assert res.status_code == 200, res.text
    assert res.json()["appetite"]["cycles"] == 30
    assert res.json()["appetite"]["original_cycles"] == 20


def test_post_baseline_returns_the_comparison_with_unknown_totals_when_a_piece_is_unestimated(
    client, db_session, workspace, template, initiative
):
    """AC5. Production's only state: both totals null, the count beside them.

    0 of 3510 live tickets carry `estimate_low_cycles`, so this is what every
    acceptance returns today — and it is still an acceptance.
    """
    milestone(db_session, workspace, template, initiative, "estimated", low=2, high=4)
    milestone(db_session, workspace, template, initiative, "bare")
    set_appetite_over_http(client, initiative, 20)

    res = client.post(f"/api/initiatives/{initiative.id}/baseline")

    assert res.status_code in (200, 201), res.text
    baseline = res.json()["baseline"]
    assert baseline["estimate_low_total"] is None
    assert baseline["estimate_high_total"] is None
    assert baseline["unestimated_pieces"] == 1
    assert baseline["piece_count"] == 2
    assert baseline["comparable"] is False
    assert baseline["exceeds_appetite"] is False


def test_post_baseline_without_an_appetite_is_four_hundred(
    client, db_session, workspace, template, initiative
):
    """AC2 / AC5. The blueprint cannot be accepted before the appetite exists.

    Which is also why the seven existing initiatives need no backfill: they
    honestly have none, and nothing lets them pretend otherwise.
    """
    milestone(db_session, workspace, template, initiative, "m1", low=1, high=2)

    res = client.post(f"/api/initiatives/{initiative.id}/baseline")

    assert res.status_code == 400, res.text
    assert res.json()["detail"]


def test_creating_an_initiative_with_appetite_cycles_writes_version_one(client):
    """AC5 / D7. The one write an agent establishing an initiative can make.

    No MCP write tool is added; this passthrough is how "an initiative carries
    its appetite from the moment it is established" is reachable without one.
    """
    created = client.post(
        "/api/tickets",
        json={
            "title": "Agent-established",
            "work_item_type": WorkItemType.INITIATIVE.value,
            "appetite_cycles": 8,
        },
    )
    assert created.status_code == 201, created.text

    plan = client.get(f"/api/initiatives/{created.json()['id']}/plan").json()

    assert plan["appetite"]["cycles"] == 8
    assert plan["appetite"]["version"] == 1
    assert plan["appetite"]["source"] == AppetiteSource.ESTABLISHED.value


def test_appetite_cycles_on_a_non_initiative_is_four_hundred(client):
    """AC5. Only an initiative has an appetite.

    A milestone that silently swallowed the field would leave the caller
    believing it set one, and nothing would ever contradict it.
    """
    res = client.post(
        "/api/tickets",
        json={
            "workspace_slug": "loregarden",
            "title": "Not an initiative",
            "work_item_type": WorkItemType.MILESTONE.value,
            "appetite_cycles": 8,
        },
    )

    assert res.status_code == 400, res.text
    assert res.json()["detail"]


# ---------------------------------------------------------------------------
# Shapes a wrong endpoint would still satisfy
# ---------------------------------------------------------------------------


def test_the_reads_write_nothing(client, db_session, workspace, template, initiative):
    """Weakness: a read that reconciles on the way past.

    `build_stage_views` used to commit on every GET, moving `updated_at` with no
    event behind it. These two reads are on the plan page's hot path.
    """
    piece = milestone(db_session, workspace, template, initiative, "m1", trips=True)
    before = (piece.updated_at, initiative.updated_at)

    assert client.get(f"/api/initiatives/{initiative.id}/cycles").status_code == 200
    assert client.get(f"/api/initiatives/{initiative.id}/plan").status_code == 200

    db_session.expire_all()
    after = (
        db_session.get(type(piece), piece.id).updated_at,
        db_session.get(type(initiative), initiative.id).updated_at,
    )
    assert after == before


def test_a_second_post_of_the_same_appetite_still_appends_a_version(client, initiative):
    """Weakness: de-duplicating an unchanged value.

    The dialog disables its submit in flight so a second click cannot fire
    (AC9), and that is where double-writes are prevented. The endpoint staying
    append-only is what makes a lost update visible as two versions rather than
    a silent overwrite — the spec names concurrent edits as unguarded for exactly
    this reason.
    """
    set_appetite_over_http(client, initiative, 20)

    second = set_appetite_over_http(client, initiative, 20)

    assert second.status_code == 200, second.text
    assert second.json()["appetite"]["version"] == 2


def test_the_cycles_read_on_a_non_initiative_is_four_hundred_and_four(
    client, db_session, workspace, template, initiative
):
    """Weakness: answering for any ticket id, so a milestone looks like an initiative.

    `GET /api/initiatives/{id}/plan` already 404s for a milestone; the new read
    beside it has to agree, or the client can address the wrong row and get a
    number back.
    """
    piece = milestone(db_session, workspace, template, initiative, "m1")

    assert client.get(f"/api/initiatives/{piece.id}/cycles").status_code == 404


def test_the_plan_refuses_an_unknown_initiative_rather_than_reporting_zero(client):
    """Weakness: a missing initiative reading as one with no appetite and no spend.

    "Nothing is there" and "nothing has been spent" must not collapse into the
    same answer — the same rule the None-vs-zero work on this ticket is about.
    """
    assert client.get("/api/initiatives/does-not-exist/cycles").status_code == 404
    assert client.get("/api/initiatives/does-not-exist/plan").status_code == 404


# ---------------------------------------------------------------------------
# AC8 — an out-of-range appetite_cycles on creation writes nothing
# ---------------------------------------------------------------------------
#
# `refuse_appetite_on_non_initiative` is already checked before the ticket is
# filed, for exactly this reason. The *value* check is not: `set_appetite`
# raises after `create_ticket` has committed, so a refused create leaves an
# initiative behind — and an initiative's number comes out of
# `InitiativeNumberPool`, a global high-water mark, so the refusal also burns a
# number nothing will ever use.
#
# Two ranges reach it. Below `MIN_APPETITE_CYCLES` is a 400 today, raised too
# late. Above what the column can store there is no bound at all: SQLite's
# INTEGER tops out at 2**63-1, and a larger value is an `OverflowError` from the
# driver — an unhandled 500 on a request the server could have refused in words.


def pool_number(db_session) -> int:
    row = db_session.get(InitiativeNumberPool, GLOBAL_INITIATIVE_POOL_ID)
    db_session.expire_all()
    return 0 if row is None else row.last_initiative_number


def create_initiative_over_http(client, title: str, appetite: int):
    return client.post(
        "/api/tickets",
        json={
            "title": title,
            "work_item_type": WorkItemType.INITIATIVE.value,
            "appetite_cycles": appetite,
        },
    )


def titles_on_the_initiative_list(client) -> list[str]:
    listed = client.get("/api/initiatives")
    assert listed.status_code == 200, listed.text
    return [row["title"] for row in listed.json()]


@pytest.mark.parametrize(
    ("label", "appetite"),
    [
        ("under", MIN_APPETITE_CYCLES - 1),
        ("negative", -4),
        ("over", MAX_APPETITE_CYCLES + 1),
    ],
)
def test_an_out_of_range_appetite_on_create_is_four_hundred_and_files_nothing(
    client, db_session, label, appetite
):
    """AC8. The refusal is raised before the first commit, so nothing is left behind.

    Both ends of the range, and the two things a late refusal leaves: the
    ticket row itself, and the `InitiativeNumberPool` number the row consumed.
    The number matters on its own — a pool is a high-water mark, so a burned
    number is a permanent gap no later create reuses.
    """
    title = f"Refused {label}"
    before = pool_number(db_session)

    res = create_initiative_over_http(client, title, appetite)

    assert res.status_code == 400, res.text
    assert res.json()["detail"]
    assert title not in titles_on_the_initiative_list(client)
    assert db_session.exec(select(Ticket).where(Ticket.title == title)).all() == []
    assert pool_number(db_session) == before


def test_an_out_of_range_appetite_on_create_writes_no_appetite_row(client, db_session):
    """AC8. Weakness this kills: clamping the value instead of refusing it.

    A guard that wrote `MIN_APPETITE_CYCLES` when it was handed 0 would satisfy
    "no error, no orphan" and silently give the initiative an appetite nobody
    chose — the number the whole blueprint is then shaped to.
    """
    create_initiative_over_http(client, "Clamped?", 0)

    assert db_session.exec(select(InitiativeAppetiteVersion)).all() == []


def test_a_create_at_the_top_of_the_range_is_accepted(client):
    """AC8's boundary from the other side. Weakness: a bound set too tight.

    `MAX_APPETITE_CYCLES` is storable by definition, so the value AT the bound
    is accepted and reads back unchanged. Without this, "refuse everything
    large" passes every test above.
    """
    created = create_initiative_over_http(client, "At the bound", MAX_APPETITE_CYCLES)

    assert created.status_code == 201, created.text
    plan = client.get(f"/api/initiatives/{created.json()['id']}/plan").json()
    assert plan["appetite"]["cycles"] == MAX_APPETITE_CYCLES


def test_mcp_create_ticket_with_an_out_of_range_appetite_files_nothing(db_session):
    """AC8. `loregarden_create_ticket` is the other caller of the same passthrough.

    It is a separate entry point into `_create`, so a guard added in the REST
    router rather than in the write path would leave the agent-facing one
    unprotected — and an agent establishing an initiative is the caller D7 added
    the passthrough for.
    """
    before = pool_number(db_session)

    # `execute_tool` raises; `mcp/protocol.py` is the layer that words an
    # exception for the agent, uniformly for every refusal, so the refusal is
    # asserted here where it is made rather than where it is phrased.
    with pytest.raises(ValueError, match="cycle or more"):
        execute_tool(
            db_session,
            "loregarden_create_ticket",
            normalize_tool_arguments(
                "loregarden_create_ticket",
                {
                    "workspace_slug": "loregarden",
                    "title": "MCP refused",
                    "work_item_type": WorkItemType.INITIATIVE.value,
                    "appetite_cycles": 0,
                },
            ),
        )
    assert db_session.exec(select(Ticket).where(Ticket.title == "MCP refused")).all() == []
    assert pool_number(db_session) == before


@pytest.mark.parametrize("cycles", [MAX_APPETITE_CYCLES + 1, 10**30])
def test_post_appetite_above_the_column_bound_is_four_hundred_with_the_reason(
    client, initiative, cycles
):
    """AC8. A value the column cannot hold is a refusal in words, never a 500.

    `10**30` is far past any driver's range; `MAX_APPETITE_CYCLES + 1` is one
    step past the bound, which is where an off-by-one lives. The dialog shows
    `detail` through `describeError`, so a 500 — or a 400 with no words — is a
    decision the server made and could not explain.
    """
    res = set_appetite_over_http(client, initiative, cycles)

    assert res.status_code == 400, res.text
    assert res.json()["detail"]


def test_post_appetite_above_the_bound_appends_no_version(client, db_session, initiative):
    """AC8. Weakness this kills: a 400 returned after the row was added.

    The refusal is about the write, not about the response code: a handler that
    caught `OverflowError` on the way out would answer 400 and still leave a
    flushed version behind on a session something else later commits.
    """
    set_appetite_over_http(client, initiative, MAX_APPETITE_CYCLES + 1)

    assert db_session.exec(select(InitiativeAppetiteVersion)).all() == []
    assert client.get(f"/api/initiatives/{initiative.id}/plan").json()["appetite"] is None


def test_post_appetite_at_the_column_bound_is_accepted(client, initiative):
    """The boundary's other side, so the refusals above cannot pass by refusing
    every large number. The stored value reads back exactly, which is what
    "storable" means."""
    res = set_appetite_over_http(client, initiative, MAX_APPETITE_CYCLES)

    assert res.status_code == 200, res.text
    assert res.json()["appetite"]["cycles"] == MAX_APPETITE_CYCLES


def test_the_bound_is_the_largest_value_the_column_can_store():
    """AC8. The constant is not an arbitrary ceiling.

    Weakness this kills: `MAX_APPETITE_CYCLES = 1_000` dressed as a storage
    bound. The criterion says "above the bound the column can store", so the
    constant has to be that bound — SQLite's signed 64-bit INTEGER maximum — and
    a product-policy ceiling, if anyone wants one, is a different constant with
    its own reason.
    """
    assert MAX_APPETITE_CYCLES == 2**63 - 1
    assert MIN_APPETITE_CYCLES < MAX_APPETITE_CYCLES
