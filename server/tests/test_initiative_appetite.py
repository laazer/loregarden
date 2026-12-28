"""The appetite, set before the blueprint, and the baseline taken when it is accepted.

`lg-cycles-one-2852` AC2. Shape Up's "Set Boundaries": estimates start with a
design and end with a number, appetites start with a number and end with a
design. So an initiative carries its appetite from the moment it is established,
before any blueprint exists, and the blueprint is shaped to it.

Two shapes carry the whole criterion:

* **Append-only rows, no mutable current-value column.** Current is
  `max(version)`, original is version 1. "The original appetite stays readable
  after any rebaseline" is then true for free rather than maintained, which is
  the difference between an invariant and a promise.
* **Both estimate bounds are None whenever ANY baselined piece is unestimated.**
  `run_token_usage`'s rule applied to estimates. It makes AC6's forbidden state
  — a 0–0 range rendering as "inside appetite" — *unrepresentable* rather than
  merely forbidden in the component. Measured, 0 of 3510 live tickets carry
  `estimate_low_cycles`, so Unknown is the only state production has.

An uncomparable baseline, and one whose low bound exceeds the appetite, are both
**accepted**: §4.2 says the appetite constrains the blueprint by being visible,
never by being enforced, and refusing would refuse every acceptance today.
"""

from __future__ import annotations

import pytest
from loregarden.models.domain import Ticket, TicketState, WorkItemType, WorkKind
from loregarden.models.domain.appetite_enums import AppetiteSource
from loregarden.models.domain.initiative_tables import (
    InitiativeAppetiteVersion,
    InitiativeBaseline,
)
from loregarden.services.initiative_appetite import (
    accept_blueprint,
    appetite_state,
    current_appetite,
    original_appetite,
    set_appetite,
)
from loregarden.services.initiative_membership import add_member
from loregarden.services.tickets.ticket_service import TicketService
from sqlmodel import Session, col, select
from tests.cycle_fixtures import (
    attemptable_stages,
    make_cycles_workspace,
    make_piece,
    make_template,
    one_run_per_stage,
)

NINE = attemptable_stages(9)


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="world")
def world_fixture(session):
    template = make_template(session, slug="nine", stages=NINE)
    return make_cycles_workspace(session, template), template


@pytest.fixture(name="initiative")
def initiative_fixture(session):
    return TicketService(session).create_ticket(
        title="Initiative planning", work_item_type=WorkItemType.INITIATIVE
    )


def milestone(
    session,
    world,
    initiative,
    name: str,
    *,
    low: int | None = None,
    high: int | None = None,
    trips: bool = False,
    is_conceptual: bool = False,
):
    workspace, template = world
    piece = make_piece(
        session,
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
    if is_conceptual:
        piece.is_conceptual = True
        session.add(piece)
        session.commit()
    if trips:
        one_run_per_stage(session, piece, NINE)
    return piece


def versions(session, initiative) -> list[InitiativeAppetiteVersion]:
    return list(
        session.exec(
            select(InitiativeAppetiteVersion)
            .where(InitiativeAppetiteVersion.initiative_id == initiative.id)
            .order_by(col(InitiativeAppetiteVersion.version))
        ).all()
    )


# ---------------------------------------------------------------------------
# The appetite
# ---------------------------------------------------------------------------


def test_appetite_is_set_before_any_blueprint_exists(session, initiative):
    """AC2. Version 1 is written with no plan, no pieces and no baseline.

    The appetite is the *input* the blueprint is shaped to, so nothing may be
    required to exist first.
    """
    set_appetite(
        session, initiative.id, cycles=20, source=AppetiteSource.ESTABLISHED, created_by="operator"
    )

    appetite = current_appetite(session, initiative.id)

    assert appetite is not None
    assert appetite.appetite_cycles == 20
    assert appetite.version == 1
    assert appetite.source is AppetiteSource.ESTABLISHED
    assert session.exec(select(InitiativeBaseline)).all() == []


def test_three_pre_baseline_edits_give_versions_one_to_three(session, initiative):
    """AC2. Edits are free while no baseline exists, and each one appends."""
    for cycles in (20, 14, 10):
        set_appetite(session, initiative.id, cycles=cycles, source=AppetiteSource.OPERATOR_EDIT)

    rows = versions(session, initiative)

    assert [row.version for row in rows] == [1, 2, 3]
    assert [row.appetite_cycles for row in rows] == [20, 14, 10]
    assert current_appetite(session, initiative.id).appetite_cycles == 10
    assert original_appetite(session, initiative.id).appetite_cycles == 20


def test_a_post_baseline_edit_without_a_replan_source_is_refused(session, world, initiative):
    """AC2 / D6. Once a baseline exists the appetite is frozen.

    The replan review that supplies `REPLAN_REVIEW` is `lg-scope-control-2855`'s;
    this ticket ships the refusal and the enum member it will pass.
    """
    set_appetite(session, initiative.id, cycles=20, source=AppetiteSource.ESTABLISHED)
    milestone(session, world, initiative, "m1", low=2, high=4)
    accept_blueprint(session, initiative.id)

    with pytest.raises(ValueError):
        set_appetite(session, initiative.id, cycles=30, source=AppetiteSource.OPERATOR_EDIT)

    assert [row.version for row in versions(session, initiative)] == [1]


def test_a_replan_sourced_edit_after_a_baseline_is_version_two_and_version_one_is_still_readable(
    session, world, initiative
):
    """AC2. The replan member is the one source a frozen appetite accepts.

    And the original stays readable — which is what the circuit breaker in
    `lg-scope-control-2855` measures against, not the rebaselined number.
    """
    set_appetite(session, initiative.id, cycles=20, source=AppetiteSource.ESTABLISHED)
    milestone(session, world, initiative, "m1", low=2, high=4)
    accept_blueprint(session, initiative.id)

    set_appetite(session, initiative.id, cycles=30, source=AppetiteSource.REPLAN_REVIEW)

    assert [row.version for row in versions(session, initiative)] == [1, 2]
    assert current_appetite(session, initiative.id).appetite_cycles == 30
    assert original_appetite(session, initiative.id).appetite_cycles == 20
    assert original_appetite(session, initiative.id).version == 1


def test_a_rebaseline_leaves_the_original_appetite_readable(session, world, initiative):
    """AC2. Four versions, two baselines, and version 1 still answers."""
    set_appetite(session, initiative.id, cycles=20, source=AppetiteSource.ESTABLISHED)
    set_appetite(session, initiative.id, cycles=25, source=AppetiteSource.OPERATOR_EDIT)
    milestone(session, world, initiative, "m1", low=2, high=4)
    accept_blueprint(session, initiative.id)
    set_appetite(session, initiative.id, cycles=40, source=AppetiteSource.REPLAN_REVIEW)
    milestone(session, world, initiative, "m2", low=3, high=5)

    accept_blueprint(session, initiative.id)

    baselines = session.exec(
        select(InitiativeBaseline).order_by(col(InitiativeBaseline.version))
    ).all()
    assert [b.version for b in baselines] == [1, 2]
    # Baseline 1 froze version 2 (the second pre-baseline edit); baseline 2 froze
    # the replan-sourced version 3. Neither points at version 1, and version 1 is
    # still the original the circuit breaker measures against.
    assert [b.appetite_version for b in baselines] == [2, 3]
    state = appetite_state(session, initiative.id)
    assert state.appetite.cycles == 40
    assert state.appetite.original_cycles == 20
    assert state.appetite.original_version == 1


# ---------------------------------------------------------------------------
# The baseline
# ---------------------------------------------------------------------------


def test_accepting_records_a_baseline_of_every_covered_piece(session, world, initiative):
    """AC2. One `BaselinePiece` per piece `initiative_coverage` covers.

    Members' subtrees included: a member keeps its own parent, so a walk down
    `parent_ticket_id` from the initiative would snapshot a smaller scope than
    the one growth is later measured against.
    """
    workspace, template = world
    set_appetite(session, initiative.id, cycles=20, source=AppetiteSource.ESTABLISHED)
    child = milestone(session, world, initiative, "child", low=2, high=4)
    under_child = make_piece(
        session,
        workspace,
        template,
        external_id="under-child",
        stages=NINE,
        state=TicketState.BACKLOG,
        parent_ticket_id=child.id,
        estimate_low_cycles=1,
        estimate_high_cycles=2,
    )
    tracked = make_piece(
        session,
        workspace,
        template,
        external_id="tracked",
        stages=NINE,
        state=TicketState.BACKLOG,
        work_item_type=WorkItemType.MILESTONE,
        estimate_low_cycles=3,
        estimate_high_cycles=6,
    )
    add_member(session, initiative_id=initiative.id, ticket_id=tracked.id, actor="test")

    view = accept_blueprint(session, initiative.id)

    assert view.piece_count == 3
    row = session.exec(select(InitiativeBaseline)).one()
    assert {piece.ticket_id for piece in row.pieces()} == {child.id, under_child.id, tracked.id}
    snapshot = {piece.ticket_id: piece for piece in row.pieces()}
    assert snapshot[child.id].estimate_low_cycles == 2
    assert snapshot[child.id].estimate_high_cycles == 4
    assert snapshot[child.id].kind is WorkKind.BUILD
    assert snapshot[under_child.id].is_conceptual is False
    assert view.estimate_low_total == 6
    assert view.estimate_high_total == 12
    assert view.unestimated_pieces == 0
    assert view.comparable is True
    assert view.exceeds_appetite is False


def test_a_baseline_with_an_unestimated_piece_reports_unknown_not_a_total(
    session, world, initiative
):
    """AC2. Both bounds are None whenever ANY baselined piece carries no estimate.

    Not "the sum of the ones that have figures". A partial sum passed off as a
    total is the defect `run_token_usage` exists to prevent, and here it would
    read as "inside appetite" for every one of today's seven initiatives.
    """
    set_appetite(session, initiative.id, cycles=20, source=AppetiteSource.ESTABLISHED)
    milestone(session, world, initiative, "estimated", low=2, high=4)
    milestone(session, world, initiative, "unknown")

    view = accept_blueprint(session, initiative.id)

    assert view.estimate_low_total is None
    assert view.estimate_high_total is None
    assert view.unestimated_pieces == 1
    assert view.piece_count == 2
    assert view.comparable is False
    assert view.exceeds_appetite is False


def test_a_fully_estimated_baseline_whose_low_bound_exceeds_the_appetite_is_flagged_and_still_accepted(
    session, world, initiative
):
    """AC2. The flag is raised; the acceptance goes through.

    The appetite constrains the blueprint by being visible. Enforcement at the
    point of acceptance is `lg-scope-control-2855`'s circuit breaker, measured
    against the ORIGINAL appetite, not this.
    """
    set_appetite(session, initiative.id, cycles=5, source=AppetiteSource.ESTABLISHED)
    milestone(session, world, initiative, "big-a", low=4, high=9)
    milestone(session, world, initiative, "big-b", low=4, high=9)

    view = accept_blueprint(session, initiative.id)

    assert view.estimate_low_total == 8
    assert view.comparable is True
    assert view.exceeds_appetite is True
    assert session.exec(select(InitiativeBaseline)).one().version == 1


def test_accepting_without_an_appetite_is_refused(session, world, initiative):
    """AC2. A baseline against no appetite freezes nothing and compares to nothing."""
    milestone(session, world, initiative, "m1", low=2, high=4)

    with pytest.raises(ValueError):
        accept_blueprint(session, initiative.id)

    assert session.exec(select(InitiativeBaseline)).all() == []


def test_accepting_an_empty_initiative_is_refused(session, initiative):
    """The spec's answered question, pinned.

    An empty baseline freezes an appetite against nothing and reads afterwards
    as "no growth" forever, however much work is added.
    """
    set_appetite(session, initiative.id, cycles=20, source=AppetiteSource.ESTABLISHED)

    with pytest.raises(ValueError):
        accept_blueprint(session, initiative.id)

    assert session.exec(select(InitiativeBaseline)).all() == []


def test_cycles_spent_and_pieces_added_since_baseline(session, world, initiative):
    """AC2. Growth is measured against the baseline, spend against the pieces.

    Two baselined pieces, one of which has run a full trip; then a third piece
    appears after acceptance. Spend is cycles to date over current coverage;
    growth is the count of pieces the baseline does not name.
    """
    set_appetite(session, initiative.id, cycles=20, source=AppetiteSource.ESTABLISHED)
    milestone(session, world, initiative, "worked", low=2, high=4, trips=True)
    milestone(session, world, initiative, "waiting", low=1, high=2)
    accept_blueprint(session, initiative.id)

    before = appetite_state(session, initiative.id)
    assert before.cycles_spent == pytest.approx(1.0)
    assert before.baseline.pieces_added_since == 0

    milestone(session, world, initiative, "added-later", low=1, high=1, trips=True)

    after = appetite_state(session, initiative.id)

    assert after.cycles_spent == pytest.approx(2.0)
    assert after.baseline.pieces_added_since == 1
    assert after.baseline.piece_count == 2, "the snapshot does not grow"


# ---------------------------------------------------------------------------
# Shapes a wrong implementation would still satisfy
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("cycles", [0, -1, -100])
def test_an_appetite_below_one_is_refused(session, initiative, cycles):
    """Weakness: accepting 0, which reads on screen as "no appetite set".

    An appetite of zero is indistinguishable from having none, and it makes
    every initiative instantly over appetite. The bound is 1, as `piece_model`
    already establishes for estimate ranges.
    """
    with pytest.raises(ValueError):
        set_appetite(session, initiative.id, cycles=cycles, source=AppetiteSource.ESTABLISHED)

    assert versions(session, initiative) == []


def test_an_edit_appends_rather_than_updating_the_current_row(session, initiative):
    """Weakness: an `appetite_cycles` column updated in place.

    The whole design is append-only. An implementation that keeps the newest row
    and overwrites it passes every "current appetite" assertion above and makes
    "the original stays readable" silently false — which is the one thing the
    circuit breaker needs.
    """
    set_appetite(session, initiative.id, cycles=20, source=AppetiteSource.ESTABLISHED)
    first_id = current_appetite(session, initiative.id).id

    set_appetite(session, initiative.id, cycles=9, source=AppetiteSource.OPERATOR_EDIT)

    rows = versions(session, initiative)
    assert len(rows) == 2
    assert rows[0].id == first_id, "version 1's row is untouched"
    assert rows[0].appetite_cycles == 20
    assert rows[0].source is AppetiteSource.ESTABLISHED


def test_a_zero_zero_range_cannot_exist_beside_unestimated_pieces(session, world, initiative):
    """AC2 / AC6. The state the payload must make unrepresentable.

    Every piece unestimated, which is production's actual state for all seven
    initiatives. If the totals came back as 0 and 0 the band would render
    "0–0 cycles against an appetite of 20" and read as comfortably inside it.
    """
    set_appetite(session, initiative.id, cycles=20, source=AppetiteSource.ESTABLISHED)
    for name in ("a", "b", "c"):
        milestone(session, world, initiative, name)

    view = accept_blueprint(session, initiative.id)

    assert (view.estimate_low_total, view.estimate_high_total) != (0, 0)
    assert view.estimate_low_total is None
    assert view.estimate_high_total is None
    assert view.unestimated_pieces == 3
    assert view.comparable is False
    assert view.exceeds_appetite is False


def test_comparable_is_exactly_whether_no_piece_is_unestimated(session, world, initiative):
    """Weakness: a `comparable` flag computed from something else.

    The contract is `comparable == (unestimated_pieces == 0)`. Anything looser
    gives the client a second answer to "can this be compared", and the client
    is forbidden from computing one of its own.
    """
    set_appetite(session, initiative.id, cycles=20, source=AppetiteSource.ESTABLISHED)
    milestone(session, world, initiative, "estimated", low=1, high=2)

    full = accept_blueprint(session, initiative.id)
    assert full.comparable == (full.unestimated_pieces == 0) is True

    milestone(session, world, initiative, "bare")
    partial = accept_blueprint(session, initiative.id)

    assert partial.comparable == (partial.unestimated_pieces == 0) is False


def test_exceeds_appetite_reads_the_low_bound_not_the_high(session, world, initiative):
    """Weakness: comparing the high bound, or the midpoint, to the appetite.

    A range of 4–40 against an appetite of 10 does not exceed it: the blueprint
    might come in at 4. Only the low bound alone exceeding the appetite means it
    cannot possibly fit.
    """
    set_appetite(session, initiative.id, cycles=10, source=AppetiteSource.ESTABLISHED)
    milestone(session, world, initiative, "wide", low=4, high=40)

    view = accept_blueprint(session, initiative.id)

    assert (view.estimate_low_total, view.estimate_high_total) == (4, 40)
    assert view.exceeds_appetite is False


def test_an_uncomparable_baseline_whose_known_pieces_alone_exceed_the_appetite_is_not_flagged(
    session, world, initiative
):
    """Weakness: flagging on a partial sum that happens to clear the appetite.

    The appetite is 3; one piece is estimated at 5 and one carries no estimate.
    An implementation that summed the pieces it could and compared that would
    report `exceeds_appetite: true` — a confident claim built on a total it does
    not have. `comparable` gates the flag, and the totals are None anyway.
    """
    set_appetite(session, initiative.id, cycles=3, source=AppetiteSource.ESTABLISHED)
    milestone(session, world, initiative, "known", low=5, high=5)
    milestone(session, world, initiative, "bare")

    view = accept_blueprint(session, initiative.id)

    assert view.comparable is False
    assert view.estimate_low_total is None
    assert view.exceeds_appetite is False


def test_a_low_bound_equal_to_the_appetite_does_not_exceed_it(session, world, initiative):
    """Weakness: `>=` where AC2 says "exceeds".

    Spending exactly the appetite is spending the appetite, which is what it was
    for.
    """
    set_appetite(session, initiative.id, cycles=6, source=AppetiteSource.ESTABLISHED)
    milestone(session, world, initiative, "exact-a", low=3, high=3)
    milestone(session, world, initiative, "exact-b", low=3, high=3)

    view = accept_blueprint(session, initiative.id)

    assert view.estimate_low_total == 6
    assert view.exceeds_appetite is False


def test_a_conceptual_piece_with_no_estimate_is_an_unestimated_piece(session, world, initiative):
    """Weakness: exempting conceptual pieces from the unestimated count.

    A conceptual piece legitimately has no estimate — that is why it is
    conceptual — so Unknown is the common case and not an error state. Exempting
    it would quietly turn a partial sum back into a total.
    """
    set_appetite(session, initiative.id, cycles=20, source=AppetiteSource.ESTABLISHED)
    milestone(session, world, initiative, "known", low=2, high=4)
    milestone(session, world, initiative, "region", is_conceptual=True)

    view = accept_blueprint(session, initiative.id)

    assert view.unestimated_pieces == 1
    assert view.estimate_low_total is None
    row = session.exec(select(InitiativeBaseline)).one()
    assert any(piece.is_conceptual for piece in row.pieces())


def test_frozen_at_is_null_until_a_baseline_exists(session, world, initiative):
    """AC2 / AC7. `frozen_at` is what the "Frozen when accepted on <day>" line reads.

    Non-null before acceptance would make the band show the frozen sentence while
    the appetite is still editable, which is the opposite of the truth.
    """
    set_appetite(session, initiative.id, cycles=20, source=AppetiteSource.ESTABLISHED)

    before = appetite_state(session, initiative.id)
    assert before.appetite.frozen_at is None
    assert before.baseline is None

    milestone(session, world, initiative, "m1", low=1, high=2)
    accept_blueprint(session, initiative.id)

    after = appetite_state(session, initiative.id)
    assert after.appetite.frozen_at is not None
    assert after.baseline is not None


def test_an_initiative_with_no_appetite_reports_none_rather_than_a_zero(session, initiative):
    """AC2 / AC8.2. Seven live initiatives are in exactly this state.

    `appetite` is null, not an appetite of 0 — the band's empty state has to be
    reachable, and "no appetite set" is a different sentence from "0 cycles".
    """
    state = appetite_state(session, initiative.id)

    assert state.appetite is None
    assert state.baseline is None
    assert state.cycles_spent == 0.0


def test_growth_is_never_negative_when_a_baselined_piece_disappears(session, world, initiative):
    """Weakness: `len(coverage) - baseline.piece_count` as the growth figure.

    A baselined piece that is removed from the initiative makes that difference
    negative, and "-1 pieces added since you accepted the blueprint" is not an
    answer to any question. Growth counts pieces the baseline does not name.
    """
    set_appetite(session, initiative.id, cycles=20, source=AppetiteSource.ESTABLISHED)
    for name in ("a", "b", "c"):
        milestone(session, world, initiative, name, low=1, high=2)
    accept_blueprint(session, initiative.id)

    dropped = session.exec(select(Ticket).where(Ticket.external_id == "b")).one()
    dropped.parent_ticket_id = None
    session.add(dropped)
    session.commit()

    state = appetite_state(session, initiative.id)

    assert state.baseline.pieces_added_since == 0
    assert state.baseline.piece_count == 3


def test_the_baseline_names_the_appetite_version_it_froze(session, world, initiative):
    """Weakness: recording the newest appetite version instead of the frozen one.

    Three pre-baseline edits then acceptance: the baseline froze version 3. A
    later replan appends version 4, and baseline 1 must still point at 3 or the
    comparison it recorded is against a number nobody accepted.
    """
    for cycles in (20, 15, 12):
        set_appetite(session, initiative.id, cycles=cycles, source=AppetiteSource.OPERATOR_EDIT)
    milestone(session, world, initiative, "m1", low=1, high=2)
    accept_blueprint(session, initiative.id)

    set_appetite(session, initiative.id, cycles=30, source=AppetiteSource.REPLAN_REVIEW)

    row = session.exec(select(InitiativeBaseline)).one()
    assert row.appetite_version == 3
    assert current_appetite(session, initiative.id).version == 4


def test_appetite_state_is_the_same_on_a_second_read(session, world, initiative):
    """Weakness: a read that writes, or an order-dependent snapshot.

    Every read tool and the plan page call this; two calls must agree, and
    neither may append a version or a baseline.
    """
    set_appetite(session, initiative.id, cycles=20, source=AppetiteSource.ESTABLISHED)
    milestone(session, world, initiative, "m1", low=1, high=2, trips=True)
    accept_blueprint(session, initiative.id)

    first = appetite_state(session, initiative.id)
    second = appetite_state(session, initiative.id)

    assert first.model_dump() == second.model_dump()
    assert len(versions(session, initiative)) == 1
    assert len(session.exec(select(InitiativeBaseline)).all()) == 1


def test_the_dialog_can_state_what_it_will_baseline_before_anything_is_written(
    session, world, initiative
):
    """AC10, and a SPEC GAP this stage closed.

    The accept-blueprint dialog must state "how many pieces the baseline will
    snapshot, their summed estimate range against the appetite" *before* a
    baseline exists — and AC6's R6 constraint forbids the client computing a
    comparison of its own. The payload contract names `baseline` (null until
    acceptance) and nothing else, so there was no field for that sentence to
    read. `baseline_preview` is it: the same comparison over the CURRENT
    coverage, in the same shape, so the dialog renders one and the band renders
    the other and neither does arithmetic.
    """
    set_appetite(session, initiative.id, cycles=4, source=AppetiteSource.ESTABLISHED)
    milestone(session, world, initiative, "a", low=3, high=5)
    milestone(session, world, initiative, "b", low=3, high=5)

    preview = appetite_state(session, initiative.id).baseline_preview

    assert preview is not None
    assert preview.piece_count == 2
    assert preview.estimate_low_total == 6
    assert preview.comparable is True
    assert preview.exceeds_appetite is True, "6 low against an appetite of 4"
    assert session.exec(select(InitiativeBaseline)).all() == [], "a preview writes nothing"


def test_the_preview_is_unknown_where_a_piece_carries_no_estimate(session, world, initiative):
    """AC10. The sentence the dialog shows on every live initiative today.

    "N of M pieces carry no estimate, so this baseline cannot be compared to the
    appetite" — and acceptance is still allowed, so the preview must carry the
    counts rather than a refusal.
    """
    set_appetite(session, initiative.id, cycles=20, source=AppetiteSource.ESTABLISHED)
    milestone(session, world, initiative, "known", low=1, high=2)
    milestone(session, world, initiative, "bare")

    preview = appetite_state(session, initiative.id).baseline_preview

    assert preview.estimate_low_total is None
    assert preview.estimate_high_total is None
    assert preview.unestimated_pieces == 1
    assert preview.piece_count == 2
    assert preview.comparable is False
    assert preview.exceeds_appetite is False


def test_there_is_nothing_to_preview_for_an_initiative_with_no_pieces(session, initiative):
    """Weakness: a preview of zero pieces reading as a baseline of 0–0 cycles.

    Acceptance is refused for an empty initiative, so the dialog must not offer
    a sentence about snapshotting nothing.
    """
    set_appetite(session, initiative.id, cycles=20, source=AppetiteSource.ESTABLISHED)

    assert appetite_state(session, initiative.id).baseline_preview is None


def test_every_initiative_at_prod_shape_volume_reports_no_appetite_and_a_real_spend(
    prod_shape_session,
):
    """AC2 / AC5, over production's proportions rather than a fixture.

    Measured on the live database: all 7 initiatives have no appetite, and the
    largest covers 256 pieces. The scenario's largest covers 150. At that volume
    the read must still answer — `appetite` null, `cycles_spent` a float and
    never None, `baseline` null — because that is what the Appetite band's empty
    state renders for every initiative anyone can open today.
    """
    initiatives = prod_shape_session.exec(
        select(Ticket).where(Ticket.work_item_type == WorkItemType.INITIATIVE)
    ).all()
    assert len(initiatives) >= 5, "the scenario has to carry the live count of initiatives"

    states = {i.external_id: appetite_state(prod_shape_session, i.id) for i in initiatives}

    assert all(state.appetite is None for state in states.values())
    assert all(state.baseline is None for state in states.values())
    assert all(state.baseline_preview is None for state in states.values())
    for external_id, state in states.items():
        assert state.cycles_spent is not None, external_id
        assert state.cycles_spent >= 0.0, external_id
