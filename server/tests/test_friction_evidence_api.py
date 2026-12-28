"""The per-loop evidence read, and the count it has to agree with.

Ticket `lg-carry-product-828` · spec `b2c65b12` F8 and U1.1 (acceptance
criteria 2, 8, 12).

`GET /api/initiatives/{initiative_id}/friction/loops/{loop_key}/evidence`.

Why it is its own endpoint and not part of the plan: the plan is polled every
30 seconds and the largest initiative's subtree already holds 14,511 artifacts,
so evidence is fetched when a loop is expanded and never embedded.

The test this file exists for is `test_the_endpoint_returns_exactly_the_rows_the_plan_counted`.
Two different joins produce the count on the row and the list on this endpoint
(group by `proposed_owner_workspace`, count by filing ticket inside the plan
graph). If they ever disagree, the number the operator decides against is wrong
and looks right. Nothing else in the ticket catches that.
"""

from __future__ import annotations

from loregarden.models.domain.enums import utcnow
from loregarden.services.friction.record import loop_key_for
from loregarden.services.initiative_plan_service import plan_view
from tests.friction_helpers import (  # noqa: F401 - fixtures by name
    initiative_fixture,
    leaf,
    milestone_fixture,
    other_workspace_fixture,
    outside_ticket_fixture,
    ticket_fixture,
    workspace_fixture,
)
from tests.test_friction_record import file_friction

A_LOOP = "the stage boundary reruns gates the previous stage already passed"
B_LOOP = "the implementer re-pastes the plan into its own first turn"


def evidence_url(initiative_id: str, loop_key: str) -> str:
    return f"/api/initiatives/{initiative_id}/friction/loops/{loop_key}/evidence"


def read_evidence(client, initiative, loop: str):
    return client.get(evidence_url(initiative.id, loop_key_for(loop)))


def counted(session, initiative, loop: str) -> int:
    """That loop's `evidence_count` in the SAME plan payload the panel renders."""
    key = loop_key_for(loop)
    view = plan_view(session, initiative.id, now=utcnow()).friction
    for group in view.groups:
        for row in group.loops:
            if row.loop_key == key:
                return row.evidence_count
    raise AssertionError(f"{loop!r} is not in the roll-up at all")


# =========================================================================== #
# F8.1 — the rows, and their order
# =========================================================================== #


def test_the_endpoint_names_each_filing_s_ticket_and_what_was_manual(
    db_session, client, workspace, initiative, milestone, ticket
):
    """F8.1 / AC12. Each evidence record names its filing ticket as a link target.

    So the response carries the external id and the title, not only the UUID: a
    row rendered from the UUID alone shows the operator a hex string where the
    ticket's own name belongs, and AC9 says the link is to that ticket.
    """
    second = leaf(db_session, workspace, milestone, "lg-friction-t-30", title="The second filing")
    file_friction(db_session, ticket, loop=A_LOOP, run_id="run_first")
    file_friction(
        db_session,
        second,
        loop=A_LOOP,
        run_id="run_second",
        what_was_manual="restarted the stage by hand after the gate reran and passed",
    )

    response = read_evidence(client, initiative, A_LOOP)

    assert response.status_code == 200
    body = response.json()
    assert body["loop_key"] == loop_key_for(A_LOOP)
    assert body["loop"] == A_LOOP
    assert {row["ticket_external_id"] for row in body["evidence"]} == {
        ticket.external_id,
        second.external_id,
    }
    assert {row["ticket_title"] for row in body["evidence"]} == {
        ticket.title,
        second.title,
    }
    assert {row["run_id"] for row in body["evidence"]} == {"run_first", "run_second"}
    assert all(row["what_was_manual"] for row in body["evidence"])
    assert all("created_at" in row for row in body["evidence"])


def test_the_rows_are_newest_first_with_the_ticket_id_as_the_tie_break(
    db_session, client, workspace, initiative, milestone, ticket
):
    """F8.1. Ordered by `created_at` descending, ties by `ticket_external_id` ascending.

    The tie-break is not decoration: three filings of one loop inside the same
    clock tick is the ordinary case for a scripted run, and without it the
    disclosure reshuffles between two expansions of the same row.
    """
    second = leaf(db_session, workspace, milestone, "lg-friction-t-31")
    third = leaf(db_session, workspace, milestone, "lg-friction-t-32")
    for on in (third, ticket, second):
        file_friction(db_session, on, loop=A_LOOP)
    stamped = utcnow()
    from loregarden.models.domain.friction_tables import FrictionEvidence
    from sqlmodel import select

    for row in db_session.exec(select(FrictionEvidence)).all():
        row.created_at = stamped
        db_session.add(row)
    db_session.commit()

    rows = read_evidence(client, initiative, A_LOOP).json()["evidence"]

    assert [row["ticket_external_id"] for row in rows] == sorted(
        [ticket.external_id, second.external_id, third.external_id]
    )


# =========================================================================== #
# F8.2 — the count and the list are the same set
# =========================================================================== #


def test_the_endpoint_returns_exactly_the_rows_the_plan_counted(
    db_session, client, workspace, initiative, milestone, ticket, outside_ticket
):
    """F8.2 / AC12. `len(evidence)` equals that loop's `evidence_count`.

    The most valuable assertion in the ticket. The loop is filed three times:
    twice inside the initiative's plan graph and once on a ticket under no
    initiative at all. Both numbers must read 2 — and they are produced by two
    different joins, so a build can get either one right on its own.

    If this fails, F7.5's scoping and this endpoint's scoping have parted, and
    the panel shows a count over a list that does not match it.
    """
    second = leaf(db_session, workspace, milestone, "lg-friction-t-33")
    file_friction(db_session, ticket, loop=A_LOOP)
    file_friction(db_session, second, loop=A_LOOP)
    file_friction(db_session, outside_ticket, loop=A_LOOP)

    rows = read_evidence(client, initiative, A_LOOP).json()["evidence"]

    assert counted(db_session, initiative, A_LOOP) == 2
    assert len(rows) == 2
    assert outside_ticket.external_id not in {row["ticket_external_id"] for row in rows}


def test_the_count_and_the_list_agree_for_every_loop_at_once(
    db_session, client, workspace, initiative, milestone, ticket
):
    """F8.2 over more than one loop, which is where an off-by-one join shows.

    A `GROUP BY` that counts the whole table rather than per loop gives every
    row the same number, and a one-loop fixture cannot tell that apart from a
    correct count. Two loops with DIFFERENT counts can.
    """
    second = leaf(db_session, workspace, milestone, "lg-friction-t-34")
    file_friction(db_session, ticket, loop=A_LOOP)
    file_friction(db_session, second, loop=A_LOOP)
    file_friction(db_session, ticket, loop=B_LOOP)

    for loop, expected in ((A_LOOP, 2), (B_LOOP, 1)):
        rows = read_evidence(client, initiative, loop).json()["evidence"]
        assert counted(db_session, initiative, loop) == expected, loop
        assert len(rows) == expected, loop


# =========================================================================== #
# F8.3 — 404, not an empty 200
# =========================================================================== #


def test_an_unknown_loop_key_is_a_404(db_session, client, initiative, milestone, ticket):
    """F8.3. Nothing was ever filed under this key."""
    file_friction(db_session, ticket, loop=A_LOOP)

    assert client.get(evidence_url(initiative.id, "no-such-loop-000000000000")).status_code == 404


def test_a_loop_with_no_evidence_under_this_initiative_is_a_404(
    db_session, client, initiative, milestone, ticket, outside_ticket
):
    """F8.3 / AC12. An empty 200 would read as "this loop has no evidence" for a
    loop that is simply not under this initiative — a different answer to a
    different question, rendered as the same empty list.

    The loop exists and has a filing; the filing is on a ticket under no
    initiative. A build that scopes the endpoint globally returns 200 with one
    row, and the panel then shows evidence for a loop the plan never counted.
    """
    file_friction(db_session, outside_ticket, loop=A_LOOP)

    response = read_evidence(client, initiative, A_LOOP)

    assert response.status_code == 404


def test_an_unknown_initiative_is_a_404_rather_than_an_empty_list(
    db_session, client, initiative, milestone, ticket
):
    """The other null input. `GET /plan` beside it already 404s for an unknown
    id, and this read is addressed the same way."""
    file_friction(db_session, ticket, loop=A_LOOP)

    response = client.get(evidence_url("init-no-such-initiative", loop_key_for(A_LOOP)))

    assert response.status_code == 404


def test_a_milestone_id_in_the_initiative_slot_is_a_404(
    db_session, client, initiative, milestone, ticket
):
    """A milestone is a ticket, and its id resolves. It is not an initiative, and
    `GET /plan` refuses it for the same reason: a plan graph is rooted at one."""
    file_friction(db_session, ticket, loop=A_LOOP)

    response = client.get(evidence_url(milestone.id, loop_key_for(A_LOOP)))

    assert response.status_code == 404


# =========================================================================== #
# U1.1 — the scenario the panel is read over
# =========================================================================== #


def test_the_prod_shape_scenario_reaches_the_volume_the_panel_was_designed_for(
    prod_shape_template,
):
    """U1.1 / AC8. The design's measured proportions, built rather than asserted.

    AC8's numbers came from the live database: ~50 loops over 4 workspace
    groups, up to ~45 evidence records on the largest loop. Every decision the
    panel makes — the 12-row per-group cap, the unconditional filter, the
    grouping itself — is only exercised at that volume, and a fixture of three
    loops proves none of them.

    The two single records matter as much as the fifty: without one
    not-actionable record and one `unclassified` loop in the scenario, the
    incomplete line and the seventh role are states no prod-shape read reaches.

    Read off the session-scoped template rather than built in the test body:
    the build is ~15 s, over the 5 s per-test ceiling (merge-queue run on
    e987fdd374e6 failed on exactly that), and it is the same scenario every
    prod-shape test already pays for once per process. Session-scoped setup is
    not charged to a test, and the summary it carries is the build's own.
    """
    from loregarden.testing.prod_shape_friction import FRICTION_CALIBRATION

    summary = prod_shape_template.summary

    assert summary.friction.loops >= 50
    assert summary.friction.workspace_groups == 4
    assert summary.friction.largest_loop_evidence >= 45
    assert summary.friction.largest_group_loops > 12, (
        "no group exceeds the 12-row cap, so the 'Show all' control is unreachable"
    )
    assert summary.friction.not_actionable >= 1
    assert summary.friction.unclassified_loops >= 1
    assert FRICTION_CALIBRATION.measured_on, (
        "a calibrated shape with no measurement date is a fixture again"
    )
