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
from loregarden.models.domain import TicketState, WorkItemType, Workspace
from loregarden.models.domain.appetite_enums import AppetiteSource
from loregarden.services.ticket_service import TicketService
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
