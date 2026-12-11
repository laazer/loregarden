"""Cycles per piece, per assembly and per initiative — the unit everything else inherits.

`lg-cycles-one-2852` AC1. One cycle is one full trip through a piece's workflow:
counted stage attempts divided by the piece's **attemptable** stage count, where
attemptable means the stages of the piece's own resolved `WorkflowInstance`
whose definition names at least one agent.

Two numbers pin the divisor, and they are only simultaneously true for that
reading: a straight-through trip is **1.0**, and a two-stage bounce in a
ten-attemptable-stage workflow adds **0.2**. The agentless terminal marker
produces no run, so counting it would make a clean trip 0.9.

`test_prod_shape_finished_pieces_cluster_at_one` is the unit's own regression
test. If a later rule change moves the unit, that test fails here rather than
every downstream number shifting quietly.
"""

from __future__ import annotations

from collections import Counter

import pytest
from loregarden.models.domain import (
    InitiativeMember,
    Ticket,
    TicketState,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
)
from loregarden.services.cycle_accounting import (
    CyclesUnknown,
    initiative_cycles,
    piece_cycles,
    subtree_cycles,
)
from loregarden.services.initiative_membership import add_member
from loregarden.services.tickets.ticket_service import TicketService
from sqlmodel import Session, select
from tests.cycle_fixtures import (
    DONE_STAGE,
    agent_stage,
    attemptable_stages,
    make_cycles_workspace,
    make_piece,
    make_run,
    make_template,
    one_run_per_stage,
    publish_new_version,
)

#: Nine attemptable stages of ten, which is the live default template's shape:
#: 400 of 624 finished tickets come out at exactly 1.0 under it.
NINE = attemptable_stages(9)

#: Ten attemptable stages, so AC1's "+0.2 for a two-stage bounce" is exact.
TEN = attemptable_stages(10)


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


def world(session, stages, *, slug: str) -> tuple[Workspace, WorkflowTemplate]:
    template = make_template(session, slug=slug, stages=stages)
    return make_cycles_workspace(session, template, slug=slug), template


# ---------------------------------------------------------------------------
# The pinned numbers
# ---------------------------------------------------------------------------


def test_straight_through_is_one_cycle(session):
    """AC1. One attempt on each of nine attemptable stages of a ten-stage workflow."""
    workspace, template = world(session, NINE, slug="nine")
    piece = make_piece(session, workspace, template, external_id="p", stages=NINE)
    one_run_per_stage(session, piece, NINE)

    result = piece_cycles(session, piece.id)

    assert result.attemptable_stages == 9
    assert result.attempts == 9
    assert result.cycles == 1.0
    assert result.reason is None


def test_two_stage_bounce_in_a_ten_stage_workflow_adds_point_two(session):
    """AC1. A review bounce rerunning two stages of a ten-stage workflow is 1.2."""
    workspace, template = world(session, TEN, slug="ten")
    piece = make_piece(session, workspace, template, external_id="p", stages=TEN)
    one_run_per_stage(session, piece, TEN)
    for key in ("s4", "s5"):
        make_run(session, piece, stage_key=key, agent_id=f"{key}_agent", run_code=f"{key}-2")

    result = piece_cycles(session, piece.id)

    assert result.attemptable_stages == 10
    assert result.attempts == 12
    assert result.cycles == 1.2


def test_a_skipped_stage_costs_less_than_one(session):
    """AC1. A `wont_do` stage contributes no attempt and stays in the divisor.

    So a piece that skipped a stage really did cost less than a full trip. The
    temptation is to drop it from the divisor, which would report 1.0 for nine
    stages' work out of ten.
    """
    workspace, template = world(session, TEN, slug="ten")
    piece = make_piece(
        session,
        workspace,
        template,
        external_id="p",
        stages=TEN,
        wont_do_stages=("s7",),
    )
    one_run_per_stage(session, piece, TEN, skip=("s7",))

    result = piece_cycles(session, piece.id)

    assert result.attemptable_stages == 10, "the skipped stage stays in the divisor"
    assert result.attempts == 9
    assert result.cycles == 0.9


def test_a_piece_with_no_runs_is_zero_not_none(session):
    """AC1 / D8. An unstarted piece has really made zero trips.

    Measured: 18 of 624 finished tickets already come out at 0.0 because they
    have no runs at all, so 0.0 is a value the data holds rather than an
    invented one. It is a different fact from "there was nothing to attempt".
    """
    workspace, template = world(session, NINE, slug="nine")
    piece = make_piece(
        session, workspace, template, external_id="p", stages=NINE, state=TicketState.BACKLOG
    )

    result = piece_cycles(session, piece.id)

    assert result.cycles == 0.0
    assert result.cycles is not None
    assert result.attempts == 0
    assert result.attemptable_stages == 9
    assert result.reason is None


def test_no_attemptable_stage_is_none_with_a_reason(session):
    """AC1 / D8. "Nobody attempted anything" and "there is nothing to attempt" differ.

    Collapsing them into 0.0 is the same defect `run_token_usage` was written to
    avoid, and dividing by the count is a ZeroDivisionError. So: None, carrying
    a machine-readable reason.
    """
    marker_only = [DONE_STAGE]
    workspace, template = world(session, marker_only, slug="markers")
    piece = make_piece(session, workspace, template, external_id="p", stages=marker_only)

    result = piece_cycles(session, piece.id)

    assert result.cycles is None
    assert result.attemptable_stages == 0
    assert result.reason is CyclesUnknown.NO_ATTEMPTABLE_STAGES


def test_a_template_version_bump_does_not_move_a_finished_piece(session):
    """AC1. The divisor comes from the instance, never from the current template.

    Editing a template in Studio bumps its version. A finished piece pinned to
    the old version must keep the cycles it actually cost, or every historical
    figure moves whenever anyone edits a workflow.
    """
    workspace, template = world(session, NINE, slug="nine")
    piece = make_piece(
        session, workspace, template, external_id="p", stages=NINE, template_version=1
    )
    one_run_per_stage(session, piece, NINE)
    before = piece_cycles(session, piece.id)
    assert before.cycles == 1.0

    publish_new_version(session, template, attemptable_stages(11))
    session.expire_all()

    after = piece_cycles(session, session.get(Ticket, piece.id).id)

    assert after.attemptable_stages == 9, "still the nine stages the piece ran under"
    assert after.cycles == before.cycles


def test_assembly_cycles_are_own_plus_descendants(session):
    """AC1. An assembly's cycles are the sum over itself and everything under it."""
    workspace, template = world(session, NINE, slug="nine")
    parent = make_piece(
        session,
        workspace,
        template,
        external_id="parent",
        stages=NINE,
        work_item_type=WorkItemType.MILESTONE,
    )
    one_run_per_stage(session, parent, NINE)
    for name in ("child-a", "child-b"):
        child = make_piece(
            session,
            workspace,
            template,
            external_id=name,
            stages=NINE,
            parent_ticket_id=parent.id,
        )
        one_run_per_stage(session, child, NINE)
    grandchild = make_piece(
        session,
        workspace,
        template,
        external_id="grandchild",
        stages=NINE,
        parent_ticket_id=parent.id,
    )
    # A grandchild two levels down: ticket trees nest deeper than one level.
    deep = make_piece(
        session,
        workspace,
        template,
        external_id="deep",
        stages=NINE,
        parent_ticket_id=grandchild.id,
    )
    one_run_per_stage(session, deep, NINE)

    result = subtree_cycles(session, parent.id)

    # parent + two children + deep = 4 full trips; `grandchild` has no runs (0.0).
    assert result.cycles == pytest.approx(4.0)
    assert result.piece_count == 5
    assert result.unknown_pieces == 0


def test_initiative_cycles_cover_members_subtrees(session):
    """AC1. An initiative sums over `initiative_coverage`, members' subtrees included.

    A member keeps its own parent, so a walk down `parent_ticket_id` from the
    initiative would miss it entirely.
    """
    workspace, template = world(session, NINE, slug="nine")
    initiative = TicketService(session).create_ticket(
        title="Ship cycles", work_item_type=WorkItemType.INITIATIVE
    )
    child = make_piece(
        session,
        workspace,
        template,
        external_id="child-milestone",
        stages=NINE,
        work_item_type=WorkItemType.MILESTONE,
        parent_ticket_id=initiative.id,
    )
    one_run_per_stage(session, child, NINE)

    tracked = make_piece(
        session,
        workspace,
        template,
        external_id="tracked-milestone",
        stages=NINE,
        work_item_type=WorkItemType.MILESTONE,
    )
    one_run_per_stage(session, tracked, NINE)
    under_tracked = make_piece(
        session,
        workspace,
        template,
        external_id="under-tracked",
        stages=NINE,
        parent_ticket_id=tracked.id,
    )
    one_run_per_stage(session, under_tracked, NINE)
    add_member(session, initiative_id=initiative.id, ticket_id=tracked.id, actor="test")

    result = initiative_cycles(session, initiative.id)

    assert result.cycles == pytest.approx(3.0)
    assert result.piece_count == 3


def test_prod_shape_finished_pieces_cluster_at_one(prod_shape_session):
    """AC1. The unit's own regression test, over production's proportions.

    Measured on the live database under these rules, 400 of 624 finished tickets
    (64%) come out at exactly 1.0 and the rest fall on 1/9 increments. The
    scenario is calibrated from the same database, so its finished pieces have to
    cluster the same way. A rule change that moves the unit then fails HERE,
    instead of shifting every appetite, estimate and tokens-per-cycle figure
    downstream of it (spec Risk 1).

    MEASURED GAP, for implement: the scenario does not carry that history yet.
    `loregarden.testing.prod_shape` builds 1040 tickets, 366 of them DONE, but
    only **33 agent runs on 1 ticket** and 5 workflow instances, so every
    finished piece currently reports 0.0 (no runs) or None (no instance). Giving
    the scenario attempt history at the live proportions — most finished pieces
    pinned to a workflow instance with one run per attemptable stage, a minority
    with a bounce — is this ticket's work, per CLAUDE.md's "a new kind of data
    gets a place in the scenario". Until it does, this test is red on purpose: a
    scenario that disagrees with production is worse than none.
    """
    session = prod_shape_session
    finished = session.exec(select(Ticket).where(Ticket.state == TicketState.DONE)).all()
    measured = [piece_cycles(session, ticket.id) for ticket in finished]
    with_trips = [r for r in measured if r.cycles]

    assert len(with_trips) >= 50, (
        f"only {len(with_trips)} of {len(finished)} finished pieces in the prod-shape "
        "scenario have any counted attempt — the scenario needs run history at the "
        "live proportions (loregarden/testing/prod_shape.py) before this can cluster"
    )

    values = Counter(round(r.cycles, 3) for r in with_trips)
    modal, modal_count = values.most_common(1)[0]
    assert modal == 1.0, f"the modal finished piece is not one full trip: {values.most_common(5)}"
    assert modal_count / len(with_trips) >= 0.4, (
        "the live database puts 64% of finished pieces at exactly 1.0; the scenario "
        f"puts {modal_count}/{len(with_trips)} there: {values.most_common(5)}"
    )


# ---------------------------------------------------------------------------
# Readings a wrong implementation would still satisfy
# ---------------------------------------------------------------------------


def test_the_agentless_terminal_stage_is_not_in_the_divisor(session):
    """Weakness: dividing by *every* stage of the workflow.

    D1's whole content, as its own assertion. The ten-stage workflow here has
    nine attemptable stages, so counting all ten reports 0.9 for a clean trip —
    which is the literal reading of §4.2 and contradicts AC1's pinned 1.0.
    """
    workspace, template = world(session, NINE, slug="nine")
    piece = make_piece(session, workspace, template, external_id="p", stages=NINE)
    one_run_per_stage(session, piece, NINE)

    result = piece_cycles(session, piece.id)

    assert result.attemptable_stages == 9
    assert result.cycles != pytest.approx(0.9)


def test_a_stage_with_no_agent_in_the_middle_is_not_in_the_divisor(session):
    """Weakness: recognising only the terminal stage as agentless.

    An approval gate sits mid-workflow and names nobody. Keying on `terminal`,
    or on position, rather than on "names an agent" would keep it in the divisor.
    """
    stages = [
        agent_stage("spec", 1),
        {"key": "approval", "name": "Approval", "agent_id": "", "order": 2},
        agent_stage("implement", 3),
        DONE_STAGE,
    ]
    workspace, template = world(session, stages, slug="gated")
    piece = make_piece(session, workspace, template, external_id="p", stages=stages)
    one_run_per_stage(session, piece, stages)

    result = piece_cycles(session, piece.id)

    assert result.attemptable_stages == 2
    assert result.cycles == 1.0


def test_cycles_are_returned_unrounded(session):
    """Weakness: rounding in the service rather than on screen.

    Three attemptable stages with a bounce gives 4/3. Rounded to one decimal at
    source, every sum over an initiative's pieces accumulates the rounding error,
    and the appetite comparison inherits it. Rounding is presentation.
    """
    stages = attemptable_stages(3)
    workspace, template = world(session, stages, slug="three")
    piece = make_piece(session, workspace, template, external_id="p", stages=stages)
    one_run_per_stage(session, piece, stages)
    make_run(session, piece, stage_key="s1", agent_id="s1_agent", run_code="s1-2")

    result = piece_cycles(session, piece.id)

    assert result.cycles == pytest.approx(4 / 3)
    assert result.cycles != pytest.approx(1.3)


def test_a_subtree_reports_unknown_pieces_rather_than_counting_them_as_zero(session):
    """Weakness: folding a None piece into the sum as 0.0.

    A piece with no attemptable stage has no figure. Adding it as zero makes the
    aggregate look complete; reporting it beside the sum says how much of the
    answer is real, which is `run_token_usage`'s rule applied to cycles.
    """
    stages = NINE
    workspace, template = world(session, stages, slug="nine")
    parent = make_piece(
        session,
        workspace,
        template,
        external_id="parent",
        stages=stages,
        work_item_type=WorkItemType.MILESTONE,
    )
    one_run_per_stage(session, parent, stages)
    marker_only = [DONE_STAGE]
    marker_template = make_template(session, slug="markers", stages=marker_only)
    make_piece(
        session,
        workspace,
        marker_template,
        external_id="no-stages",
        stages=marker_only,
        parent_ticket_id=parent.id,
    )

    result = subtree_cycles(session, parent.id)

    assert result.cycles == pytest.approx(1.0)
    assert result.piece_count == 2
    assert result.unknown_pieces == 1


def test_an_initiative_counts_no_ticket_twice(session):
    """Weakness: walking children and members as two independent sums.

    `add_member` refuses a ticket the initiative already covers through a parent,
    so this row is planted directly: the guard post-dates the table, and a
    historical row in that shape still has to read correctly.
    `initiative_coverage` is documented to show no ticket twice — the outer
    root's tree stops at the inner root — and this service must rely on that
    rather than write a second walk, which would double the initiative's spend
    against its appetite.
    """
    workspace, template = world(session, NINE, slug="nine")
    initiative = TicketService(session).create_ticket(
        title="Overlapping", work_item_type=WorkItemType.INITIATIVE
    )
    outer = make_piece(
        session,
        workspace,
        template,
        external_id="outer",
        stages=NINE,
        work_item_type=WorkItemType.MILESTONE,
        parent_ticket_id=initiative.id,
    )
    one_run_per_stage(session, outer, NINE)
    inner = make_piece(
        session,
        workspace,
        template,
        external_id="inner",
        stages=NINE,
        parent_ticket_id=outer.id,
    )
    one_run_per_stage(session, inner, NINE)
    session.add(InitiativeMember(initiative_id=initiative.id, ticket_id=inner.id, added_by="test"))
    session.commit()

    result = initiative_cycles(session, initiative.id)

    assert result.piece_count == 2
    assert result.cycles == pytest.approx(2.0)


def test_an_initiative_is_not_one_of_its_own_pieces(session):
    """Weakness: including the initiative row in the sum it heads.

    An initiative binds to no workspace, so `resolve_ticket_stages` resolves
    nothing for it and `piece_cycles` reports None. Folding it in would add a
    phantom unknown piece to every initiative — a figure an operator would read
    as "one piece could not be measured" when nothing is wrong.
    """
    workspace, template = world(session, NINE, slug="nine")
    initiative = TicketService(session).create_ticket(
        title="Self", work_item_type=WorkItemType.INITIATIVE
    )
    milestone = make_piece(
        session,
        workspace,
        template,
        external_id="m",
        stages=NINE,
        work_item_type=WorkItemType.MILESTONE,
        parent_ticket_id=initiative.id,
    )
    one_run_per_stage(session, milestone, NINE)

    result = initiative_cycles(session, initiative.id)

    assert result.piece_count == 1
    assert result.unknown_pieces == 0
    assert result.cycles == pytest.approx(1.0)


def test_an_initiative_with_no_pieces_is_zero_not_none(session):
    """Weakness: an empty aggregate returning None, or raising.

    `cycles_spent` is a float in the payload contract, and an initiative that
    covers nothing has really spent nothing.
    """
    initiative = TicketService(session).create_ticket(
        title="Empty", work_item_type=WorkItemType.INITIATIVE
    )

    result = initiative_cycles(session, initiative.id)

    assert result.cycles == 0.0
    assert result.piece_count == 0
    assert result.unknown_pieces == 0


def test_a_piece_is_the_same_on_a_second_read(session):
    """Weakness: a cached divisor keyed on something that moves, or a write on read.

    `resolve_ticket_stages` memoises per session, and `build_stage_views` used to
    commit on a read. Two reads must agree and neither may change the ticket.
    """
    workspace, template = world(session, NINE, slug="nine")
    piece = make_piece(session, workspace, template, external_id="p", stages=NINE)
    one_run_per_stage(session, piece, NINE)
    before = session.get(Ticket, piece.id).updated_at

    first = piece_cycles(session, piece.id)
    second = piece_cycles(session, piece.id)

    assert (first.cycles, first.attempts, first.attemptable_stages) == (
        second.cycles,
        second.attempts,
        second.attemptable_stages,
    )
    assert session.get(Ticket, piece.id).updated_at == before
