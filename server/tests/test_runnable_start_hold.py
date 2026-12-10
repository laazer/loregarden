"""The derived start hold: a conceptual or criteria-less LEAF, and nothing else.

lg-work-model-2853 R1 and R5 (AC1, AC5). Runnable is never stored and nobody
marks it: `runnable_start_hold` derives it on read from two facts on the row
(`is_conceptual`, `acceptance_criteria_json`) plus one fact about the tree
(does it own any children). The hold is a refusal with a named reason and one
named clear action — never a `TicketState.BLOCKED`, never a `BlockKind`, never
a `WaitingOnRef` (description binding decision 4).

The leaf predicate is the load-bearing part of AC5: `hierarchy_service.
child_counts` counts EVERY child, `discovered_work.owned_children` excludes
findings nobody has decided. A ticket whose only child is an undecided finding
is a leaf under the second and not under the first, so the two would disagree
about whether the board shows a hold the dispatcher applies. Every test below
that names `FINDING` exists to keep the four consumers — the hold, the
`TicketSummary` read model, the `TicketDetail` read model and the AC6 landing
census — on the owned-children predicate.

Leaf-ness is owned children and nothing else: operator decision d1dc0dd7
settled that a CHILDLESS MILESTONE is a leaf, so it is held and counted in the
AC6 figure, and the last section below is that answer written as tests.

Break pass (step 2) notes are on the tests that carry them: each names the
smallest wrong implementation that would still pass the test above it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from loregarden.models.domain import (
    WORKFLOW_WORK_ITEM_TYPES,
    AgentRun,
    BlockKind,
    FindingDecision,
    RunStatus,
    StartHold,
    StartHoldClearAction,
    StartHoldCode,
    Ticket,
    TicketDiscovery,
    TicketState,
    WorkItemType,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services import runnable_readiness
from loregarden.services.acceptance_criteria import serialize_criteria
from loregarden.services.runnable_readiness import (
    is_leaf,
    leaf_map,
    no_criteria_census,
    runnable_start_hold,
)
from loregarden.services.seed import seed_database
from loregarden.services.tickets.ticket_dependencies import TicketDependencyService
from loregarden.services.tickets.ticket_detail_view import ticket_detail, ticket_summary
from loregarden.services.tickets.ticket_service import TicketService
from loregarden.services.tickets.ticket_summaries import SummaryFilters, ticket_summaries
from sqlmodel import Session
from tests.factories import make_workspace_ticket

CRITERIA = ["The hold names the condition that failed"]


@pytest.fixture(autouse=True)
def _seeded(db_session: Session) -> None:
    seed_database(db_session)


def _brick(
    session: Session,
    external_id: str,
    *,
    criteria: list[str] | None = None,
    conceptual: bool = False,
    state: TicketState = TicketState.BACKLOG,
    item_type: WorkItemType = WorkItemType.FEATURE,
) -> Ticket:
    """A leaf work item, with or without the two facts the hold reads.

    ``item_type`` changes the type column and nothing else: leaf-ness is owned
    children alone (operator decision d1dc0dd7), so a MILESTONE built here owns
    no children and is as much a leaf as a FEATURE is.
    """
    ticket = make_workspace_ticket(session, external_id, state=state)
    ticket.work_item_type = item_type
    ticket.acceptance_criteria_json = serialize_criteria(criteria)
    ticket.is_conceptual = conceptual
    if conceptual:
        # `refuse_incomplete_piece` already makes a conceptual piece carry these;
        # planting them keeps this fixture a legal row rather than one no writer
        # could have produced.
        ticket.estimate_low_cycles, ticket.estimate_high_cycles = 1, 3
        ticket.risk_cause = ticket.risk_effect = ticket.risk_impact = "unknown"
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def _child(session: Session, parent: Ticket, external_id: str) -> Ticket:
    child = make_workspace_ticket(session, external_id, state=TicketState.BACKLOG)
    child.parent_ticket_id = parent.id
    child.work_item_type = WorkItemType.FEATURE
    session.add(child)
    session.commit()
    session.refresh(child)
    return child


def _finding_child(
    session: Session,
    parent: Ticket,
    external_id: str,
    *,
    decision: FindingDecision | None = None,
) -> Ticket:
    """A child a run filed as a finding against ``parent``, decided or not."""
    child = _child(session, parent, external_id)
    run = AgentRun(
        run_code=f"run-{external_id}",
        ticket_id=parent.id,
        workspace_id=parent.workspace_id,
        agent_id="architecture_reviewer",
        stage_key="review",
        status=RunStatus.RUNNING,
    )
    session.add(run)
    session.commit()
    session.add(
        TicketDiscovery(
            filed_ticket_id=child.id,
            source_ticket_id=parent.id,
            agent_run_id=run.id,
            decision=decision,
        )
    )
    session.commit()
    return child


# ---- the predicate itself (R1) ---------------------------------------------


def test_a_leaf_with_criteria_and_no_conceptual_flag_is_runnable(db_session: Session):
    """AC1: nothing holds a leaf that has criteria and is not conceptual."""
    ticket = _brick(db_session, "rsh-runnable", criteria=CRITERIA)

    assert runnable_start_hold(db_session, ticket) is None


def test_an_empty_dependency_edge_set_counts_as_identified_prerequisites(db_session: Session):
    """Operator answer d1178308: no edges is "identified", not "unknown".

    Kills the implementation that reads "identified prerequisites" as "has at
    least one edge" — which would hold every leaf in the database, since most
    carry none.
    """
    ticket = _brick(db_session, "rsh-no-edges", criteria=CRITERIA)
    assert TicketDependencyService(db_session).prerequisites(ticket.id) == []

    assert runnable_start_hold(db_session, ticket) is None


def test_a_conceptual_leaf_is_held_with_the_conceptual_code_and_its_clear_action(
    db_session: Session,
):
    """AC1/AC9: one code, a reason naming the condition, resolve_conceptual."""
    ticket = _brick(db_session, "rsh-conceptual", criteria=CRITERIA, conceptual=True)

    hold = runnable_start_hold(db_session, ticket)

    assert hold is not None
    assert hold.codes == [StartHoldCode.CONCEPTUAL]
    assert hold.clear_action is StartHoldClearAction.RESOLVE_CONCEPTUAL
    assert "conceptual" in hold.reasons[StartHoldCode.CONCEPTUAL].lower()


def test_a_criteria_less_leaf_is_held_with_the_no_criteria_code_and_add_criteria(
    db_session: Session,
):
    """AC1/AC9: the other code, and the other clear action."""
    ticket = _brick(db_session, "rsh-no-criteria", criteria=[])

    hold = runnable_start_hold(db_session, ticket)

    assert hold is not None
    assert hold.codes == [StartHoldCode.NO_CRITERIA]
    assert hold.clear_action is StartHoldClearAction.ADD_CRITERIA
    assert "criteria" in hold.reasons[StartHoldCode.NO_CRITERIA].lower()


@pytest.mark.parametrize("stored", ["", "[]", "   ", '["   "]'])
def test_every_empty_spelling_of_the_criteria_column_is_no_criteria(
    db_session: Session, stored: str
):
    """AC1: "no success criteria" is judged on the LOADED list, not on the raw column.

    Kills `if not ticket.acceptance_criteria_json:` — true for `""` and false
    for `"[]"` and for a list holding only blanks, all three of which load to
    zero criteria (`services.acceptance_criteria.load_criteria`). 86 of the
    live rows this ticket exists for are `"[]"`, not `""`.
    """
    ticket = _brick(db_session, f"rsh-empty-{abs(hash(stored))}", criteria=[])
    ticket.acceptance_criteria_json = stored
    db_session.add(ticket)
    db_session.commit()

    hold = runnable_start_hold(db_session, ticket)

    assert hold is not None
    assert hold.codes == [StartHoldCode.NO_CRITERIA]


def test_both_conditions_order_conceptual_first_and_keep_one_clear_action(db_session: Session):
    """AC9 + binding decision 3: conceptual first, then no_criteria, ONE clear action.

    Two mutants die here: a set or a dict-ordered `codes` that comes back
    `[no_criteria, conceptual]`, and a `clear_action` computed from the LAST
    code rather than from "is conceptual present", which would send the
    operator to the criteria editor on a piece whose conceptual flag is the
    thing standing in the way.
    """
    ticket = _brick(db_session, "rsh-both", criteria=[], conceptual=True)

    hold = runnable_start_hold(db_session, ticket)

    assert hold is not None
    assert hold.codes == [StartHoldCode.CONCEPTUAL, StartHoldCode.NO_CRITERIA]
    assert hold.clear_action is StartHoldClearAction.RESOLVE_CONCEPTUAL


def test_every_code_carries_its_own_non_empty_reason_and_no_others(db_session: Session):
    """Binding decision 3: one short reason per code — no code without a reason,
    no reason for a code that did not fire.

    Kills the single shared `reason` string that renders the same sentence
    under both of AC9's two rows.
    """
    held = _brick(db_session, "rsh-reasons-both", criteria=[], conceptual=True)
    one = _brick(db_session, "rsh-reasons-one", criteria=CRITERIA, conceptual=True)

    both_hold = runnable_start_hold(db_session, held)
    one_hold = runnable_start_hold(db_session, one)

    assert both_hold is not None and one_hold is not None
    assert set(both_hold.reasons) == set(both_hold.codes)
    assert set(one_hold.reasons) == {StartHoldCode.CONCEPTUAL}
    assert all(text.strip() for text in both_hold.reasons.values())
    assert (
        both_hold.reasons[StartHoldCode.CONCEPTUAL] != both_hold.reasons[StartHoldCode.NO_CRITERIA]
    )


def test_the_same_ticket_derives_the_same_hold_twice(db_session: Session):
    """Determinism: the hold is a read, so two reads of one row agree."""
    ticket = _brick(db_session, "rsh-deterministic", criteria=[], conceptual=True)

    first = runnable_start_hold(db_session, ticket)
    second = runnable_start_hold(db_session, ticket)

    assert first == second


# ---- leaf-ness, and only owned children (R1, AC5) --------------------------


def test_a_parent_with_an_owned_child_is_not_a_leaf_and_is_never_held(db_session: Session):
    """Binding decision 3: a non-leaf gets None — assembly dispatch is out of scope."""
    parent = _brick(db_session, "rsh-assembly", criteria=[], conceptual=True)
    _child(db_session, parent, "rsh-assembly-child")
    db_session.refresh(parent)

    assert is_leaf(db_session, parent) is False
    assert runnable_start_hold(db_session, parent) is None


def test_a_ticket_whose_only_child_is_an_undecided_finding_is_still_a_leaf(db_session: Session):
    """AC5: held-out findings do not count — the ticket the whole criterion is about.

    Kills the `hierarchy_service.child_counts` implementation, which counts
    this child and so answers `None` where every other consumer answers "held".
    """
    ticket = _brick(db_session, "rsh-finding-parent", criteria=[])
    _finding_child(db_session, ticket, "rsh-undecided-finding")
    db_session.refresh(ticket)

    assert is_leaf(db_session, ticket) is True
    hold = runnable_start_hold(db_session, ticket)
    assert hold is not None and hold.codes == [StartHoldCode.NO_CRITERIA]


@pytest.mark.parametrize(
    ("decision", "leaf"),
    [
        (None, True),
        (FindingDecision.DEFER, True),
        (FindingDecision.AMEND, True),
        (FindingDecision.DROP, True),
        (FindingDecision.FOLLOW_UP, False),
    ],
)
def test_only_a_follow_up_finding_makes_its_source_a_non_leaf(
    db_session: Session, decision: FindingDecision | None, leaf: bool
):
    """AC5: exactly `discovered_work.owned_children`'s rule, every decision walked.

    Kills a narrower "undecided findings do not count" predicate, which gets
    the deferred, amended and dropped rows wrong in the same direction.
    """
    ticket = _brick(db_session, f"rsh-decision-{decision or 'none'}", criteria=[])
    _finding_child(db_session, ticket, f"rsh-finding-{decision or 'none'}", decision=decision)
    db_session.refresh(ticket)

    assert is_leaf(db_session, ticket) is leaf
    assert (runnable_start_hold(db_session, ticket) is not None) is leaf


def test_a_precomputed_owned_children_answer_is_used_instead_of_a_query(db_session: Session):
    """R1: the batched list path pays no per-row child query, so the argument
    must actually decide leaf-ness.

    Both directions, because an implementation that accepts `owned_children`
    and ignores it passes a one-directional test by accident.
    """
    childless = _brick(db_session, "rsh-batched-childless", criteria=[])
    parent = _brick(db_session, "rsh-batched-parent", criteria=[])
    _child(db_session, parent, "rsh-batched-child")
    db_session.refresh(parent)

    assert runnable_start_hold(db_session, childless, owned_children=True) is None
    assert runnable_start_hold(db_session, parent, owned_children=False) is not None


def test_leaf_map_answers_a_page_the_way_is_leaf_answers_each_row(db_session: Session):
    """AC5: the batched predicate and the single-row predicate are one rule.

    The page deliberately mixes the three shapes that pull the two candidate
    implementations apart: no children, an undecided finding, a real child.
    """
    plain = _brick(db_session, "rsh-map-plain", criteria=CRITERIA)
    finding_parent = _brick(db_session, "rsh-map-finding", criteria=CRITERIA)
    _finding_child(db_session, finding_parent, "rsh-map-finding-child")
    owner = _brick(db_session, "rsh-map-owner", criteria=CRITERIA)
    _child(db_session, owner, "rsh-map-owned-child")
    tickets = [plain, finding_parent, owner]
    for ticket in tickets:
        db_session.refresh(ticket)

    mapped = leaf_map(db_session, [t.id for t in tickets])

    assert mapped == {t.id: is_leaf(db_session, t) for t in tickets}
    assert mapped == {plain.id: True, finding_parent.id: True, owner.id: False}


# ---- a hold is a refusal, not a block (binding decision 4) ------------------


def test_deriving_a_hold_writes_nothing_and_blocks_nothing(db_session: Session):
    """Binding decision 4: never TicketState.BLOCKED, never a BlockKind.

    Kills the implementation that "records" the hold by blocking the row, which
    would put 90 open tickets into the blocked column and into every
    blocked-work readout on the board.
    """
    ticket = _brick(db_session, "rsh-no-write", criteria=[], conceptual=True)
    before = (ticket.revision, ticket.state, ticket.block_kind, ticket.blocking_issues)

    assert runnable_start_hold(db_session, ticket) is not None

    db_session.refresh(ticket)
    assert (ticket.revision, ticket.state, ticket.block_kind, ticket.blocking_issues) == before
    assert ticket.state is not TicketState.BLOCKED
    assert ticket.block_kind is None


def test_no_hold_code_is_a_block_kind(db_session: Session):
    """Binding decision 4: the codes are their own vocabulary, not BlockKinds.

    A `BlockKind` member spelled `no_criteria` would make the hold reachable
    from `blocked_on`, the blocked filters and the inbox — the silent-block
    outcome the ticket exists to replace.
    """
    kinds = {kind.value for kind in BlockKind}

    assert {code.value for code in StartHoldCode}.isdisjoint(kinds)


def test_runnable_is_never_a_stored_column(db_session: Session):
    """Binding decision 1: derived on read — no column, no cache.

    A `runnable`/`start_hold` column would be a second source of truth that
    goes stale the moment a criterion is added by any writer that forgot it.
    """
    stored = set(Ticket.model_fields)

    assert "runnable" not in stored
    assert "is_runnable" not in stored
    assert "start_hold" not in stored
    assert "start_hold_json" not in stored


# ---- the four consumers agree (AC5) ----------------------------------------


def test_the_hold_both_read_models_and_the_census_agree_on_the_finding_leaf(
    db_session: Session,
):
    """AC5, in one assertion: a ticket whose only child is an undecided finding
    is a leaf to the hold, to TicketSummary, to TicketDetail and to the count.
    """
    ticket = _brick(db_session, "rsh-agree", criteria=[])
    _finding_child(db_session, ticket, "rsh-agree-finding")
    db_session.refresh(ticket)

    derived = runnable_start_hold(db_session, ticket)
    summary = ticket_summary(db_session, ticket)
    detail = ticket_detail(db_session, ticket)
    census = no_criteria_census(db_session)

    assert derived is not None
    assert summary.start_hold == derived
    assert detail.start_hold == derived
    assert census.no_criteria >= 1
    assert ticket.id in census.ticket_ids


def test_the_read_models_carry_no_hold_for_a_runnable_leaf(db_session: Session):
    """AC8/AC9 empty state: `start_hold` is null, so no hint and no attn-row.

    Kills a read model that always builds a `StartHold` with an empty `codes`
    list, which renders an empty hint row on every healthy tile.
    """
    ticket = _brick(db_session, "rsh-agree-clean", criteria=CRITERIA)

    assert ticket_summary(db_session, ticket).start_hold is None
    assert ticket_detail(db_session, ticket).start_hold is None


def test_the_batched_list_path_carries_the_same_hold_as_the_single_row_path(
    db_session: Session,
):
    """AC5/AC7: the board fetch is `ticket_summaries`, which batches leaf-ness;
    it must not answer differently from the per-ticket read.
    """
    held = _brick(db_session, "rsh-list-held", criteria=[])
    _finding_child(db_session, held, "rsh-list-held-finding")
    fine = _brick(db_session, "rsh-list-fine", criteria=CRITERIA)
    assembly = _brick(db_session, "rsh-list-assembly", criteria=[])
    _child(db_session, assembly, "rsh-list-assembly-child")
    for ticket in (held, fine, assembly):
        db_session.refresh(ticket)

    rows = {
        row.id: row.start_hold
        for row in ticket_summaries(db_session, SummaryFilters(workspace="loregarden"))
    }

    assert rows[held.id] == runnable_start_hold(db_session, held)
    assert rows[held.id] is not None
    assert rows[fine.id] is None
    assert rows[assembly.id] is None


def test_the_census_counts_open_leaf_bricks_and_excludes_closed_ones(db_session: Session):
    """AC6: the landing figure is "open bricks that receive the no-criteria hold".

    A closed ticket is not work anyone will start, so counting it would inflate
    the number the PR states; and the census must use the same leaf predicate,
    so an assembly with no criteria is not in it either.
    """
    open_held = _brick(db_session, "rsh-census-open", criteria=[])
    _brick(db_session, "rsh-census-done", criteria=[], state=TicketState.DONE)
    _brick(db_session, "rsh-census-wont", criteria=[], state=TicketState.WONT_DO)
    assembly = _brick(db_session, "rsh-census-assembly", criteria=[])
    _child(db_session, assembly, "rsh-census-assembly-child")

    census = no_criteria_census(db_session, workspace_slug="loregarden")

    assert open_held.id in census.ticket_ids
    assert assembly.id not in census.ticket_ids
    assert census.no_criteria == len(census.ticket_ids)
    assert census.open_leaf_bricks >= census.no_criteria


def test_the_census_is_read_only(db_session: Session):
    """AC6: "measured read-only on the live database at landing" — it writes nothing."""
    ticket = _brick(db_session, "rsh-census-readonly", criteria=[])
    before = ticket.revision

    no_criteria_census(db_session)

    db_session.refresh(ticket)
    assert ticket.revision == before


# ---- a childless assembly is a leaf too (operator decision d1dc0dd7) -------


@pytest.mark.parametrize("item_type", sorted(WORKFLOW_WORK_ITEM_TYPES, key=lambda t: t.value))
def test_leaf_ness_reads_owned_children_and_never_the_type_column(
    db_session: Session, item_type: WorkItemType
):
    """Operator decision d1dc0dd7: "owned-children only — a childless milestone
    IS a leaf, so it is held and counted in the AC6 figure".

    Binding decision 2 states the predicate with no type condition. This walks
    every workflow work-item type to kill the rejected second reading ("owned
    children AND a type that carries its own stages"), which an implementation
    reaches by adding one `work_item_type != MILESTONE` clause; that clause
    passes every other test in this file, because they are all FEATUREs.
    """
    ticket = _brick(db_session, f"rsh-type-{item_type.value}", criteria=[], item_type=item_type)

    assert is_leaf(db_session, ticket) is True
    hold = runnable_start_hold(db_session, ticket)
    assert hold is not None
    assert hold.codes == [StartHoldCode.NO_CRITERIA]
    assert hold.clear_action is StartHoldClearAction.ADD_CRITERIA


def test_a_childless_milestone_with_criteria_is_not_held(db_session: Session):
    """The other direction of the same decision: the type is not the hold either.

    Kills "a milestone is always held", which the test above alone admits, and
    which would refuse every unscoped-but-specified assembly on the board.
    """
    milestone = _brick(
        db_session, "rsh-milestone-fine", criteria=CRITERIA, item_type=WorkItemType.MILESTONE
    )

    assert is_leaf(db_session, milestone) is True
    assert runnable_start_hold(db_session, milestone) is None


def test_a_milestone_stops_being_held_once_it_owns_a_child(db_session: Session):
    """The decision is about the CHILDLESS milestone; scoping one clears the hold.

    Refining an assembly is what resolves this hold (its children then carry
    their own criteria), so the predicate has to follow the child appearing
    rather than the row's type, which never changes.
    """
    milestone = _brick(
        db_session, "rsh-milestone-scoped", criteria=[], item_type=WorkItemType.MILESTONE
    )
    assert runnable_start_hold(db_session, milestone) is not None

    _child(db_session, milestone, "rsh-milestone-scoped-child")
    db_session.refresh(milestone)

    assert is_leaf(db_session, milestone) is False
    assert runnable_start_hold(db_session, milestone) is None


def test_a_milestone_whose_only_child_is_an_undecided_finding_is_still_held(
    db_session: Session,
):
    """The two halves of the predicate compose: owned children only, any type.

    Kills an implementation that answers the decision with a type carve-out on
    top of `child_counts` instead of moving to `owned_children` — it would read
    this milestone as scoped by a finding nobody has decided to act on.
    """
    milestone = _brick(
        db_session, "rsh-milestone-finding", criteria=[], item_type=WorkItemType.MILESTONE
    )
    _finding_child(db_session, milestone, "rsh-milestone-finding-child")
    db_session.refresh(milestone)

    assert is_leaf(db_session, milestone) is True
    hold = runnable_start_hold(db_session, milestone)
    assert hold is not None and hold.codes == [StartHoldCode.NO_CRITERIA]


def test_a_conceptual_childless_milestone_carries_resolve_conceptual(db_session: Session):
    """Both codes behave the same way on an assembly — one clear action, not two."""
    milestone = _brick(
        db_session,
        "rsh-milestone-conceptual",
        criteria=[],
        conceptual=True,
        item_type=WorkItemType.MILESTONE,
    )

    hold = runnable_start_hold(db_session, milestone)
    assert hold is not None
    assert hold.codes == [StartHoldCode.CONCEPTUAL, StartHoldCode.NO_CRITERIA]
    assert hold.clear_action is StartHoldClearAction.RESOLVE_CONCEPTUAL


def test_the_census_counts_a_childless_milestone(db_session: Session):
    """AC6 + d1dc0dd7: the figure the PR states includes the unscoped assemblies.

    This is the half of the decision a passing hold does not prove: the census
    is a separate query, and around 2,000 open milestones carry no criteria, so
    a census that filters them out states a number smaller than the set of
    tickets the dispatcher actually refuses. The feature control keeps it from
    passing on a census that counts everything with no leaf predicate at all.
    """
    milestone = _brick(
        db_session, "rsh-census-milestone", criteria=[], item_type=WorkItemType.MILESTONE
    )
    feature = _brick(db_session, "rsh-census-feature", criteria=[])
    scoped = _brick(
        db_session, "rsh-census-scoped-milestone", criteria=[], item_type=WorkItemType.MILESTONE
    )
    _child(db_session, scoped, "rsh-census-scoped-child")

    census = no_criteria_census(db_session, workspace_slug="loregarden")

    assert milestone.id in census.ticket_ids
    assert feature.id in census.ticket_ids
    assert scoped.id not in census.ticket_ids


def test_the_census_does_not_count_a_childless_initiative(db_session: Session):
    """AC6 counts open BRICKS, and an initiative is not one.

    The decision extended the hold to one assembly type, which is exactly the
    point an implementation drops the type filter altogether — and an
    initiative is never dispatched (`WORKFLOW_WORK_ITEM_TYPES` excludes it,
    `_candidates` skips the plan root), so counting one inflates the figure the
    PR states by a ticket nobody could start. There is one such row on the live
    database today, so the off-by-one is real rather than hypothetical.
    """
    initiative = TicketService(db_session).create_ticket(
        title="rsh-census-initiative", work_item_type=WorkItemType.INITIATIVE
    )

    census = no_criteria_census(db_session)

    assert initiative.id not in census.ticket_ids


def test_the_four_consumers_agree_on_a_childless_milestone(db_session: Session):
    """AC5: one predicate, so the board hint, the ticket page, the dispatcher and
    the landing count cannot disagree about the row type the decision is about.
    """
    milestone = _brick(
        db_session, "rsh-agree-milestone", criteria=[], item_type=WorkItemType.MILESTONE
    )

    derived = runnable_start_hold(db_session, milestone)
    census = no_criteria_census(db_session, workspace_slug="loregarden")

    assert derived is not None
    assert ticket_summary(db_session, milestone).start_hold == derived
    assert ticket_detail(db_session, milestone).start_hold == derived
    assert milestone.id in census.ticket_ids


# ---- the module's own shape -------------------------------------------------


def test_the_hold_value_is_a_schema_the_read_models_can_serialize(db_session: Session):
    """AC7/AC8: the hold reaches the client on TicketSummary with the board fetch,
    so it has to round-trip through JSON with its codes and clear action intact.
    """
    ticket = _brick(db_session, "rsh-serialize", criteria=[], conceptual=True)

    hold = runnable_start_hold(db_session, ticket)
    assert hold is not None
    dumped = hold.model_dump(mode="json")

    assert dumped["codes"] == ["conceptual", "no_criteria"]
    assert dumped["clear_action"] == "resolve_conceptual"
    assert set(dumped["reasons"]) == {"conceptual", "no_criteria"}
    assert StartHold.model_validate(dumped) == hold


def test_the_derivation_lives_in_its_own_module(db_session: Session):
    """Binding decision 11: hold derivation is `services/runnable_readiness.py`.

    Named so the dispatch paths and the read models import one rule rather than
    each re-deriving it; the AC5 agreement test above is only meaningful if
    there is one place it can come from.
    """
    assert runnable_readiness.__name__ == "loregarden.services.runnable_readiness"


def test_the_landing_census_has_exactly_one_answer_and_no_production_caller():
    """ "The PR states how many open bricks receive the no-criteria hold,
    measured read-only on the live database at landing."

    The criterion asks for a figure in a PR body, not a second entry point. A
    CLI subcommand, an endpoint or a scheduled job calling `no_criteria_census`
    would be a second answer to "what is the number", read at a different
    moment against a figure that drifts about 2% a day, and the two would be
    compared. The function therefore has test callers and no production ones;
    this is what says so at the commit that adds one.

    Deleting the function is not a way to pass: the import at the top of this
    module fails first.
    """
    package = Path(runnable_readiness.__file__).resolve().parents[1]
    definition = Path(runnable_readiness.__file__).resolve()

    callers: dict[str, list[int]] = {}
    for path in sorted(package.rglob("*.py")):
        hits = [
            line_no
            for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
            if "no_criteria_census(" in line
            and not (path == definition and line.lstrip().startswith("def "))
        ]
        if hits:
            callers[path.relative_to(package).as_posix()] = hits

    assert not callers, (
        "no_criteria_census is measured by hand at landing, read-only against "
        "the live database, and stated once in the PR body. These production "
        f"sites call it and would become a second, drifting answer: {callers}."
    )


# ---- a terminal piece carries no hold (AC5, second half) -------------------


@pytest.mark.parametrize("state", sorted(CLOSED_TICKET_STATES, key=lambda s: s.value))
def test_a_closed_piece_carries_no_hold_on_either_read_model(
    db_session: Session, state: TicketState
):
    """AC5: "A piece in a terminal state (closed per the predicate the codebase
    already uses, not a new literal set) carries no hold on either read model,
    so a done ticket shows no 'Needs attention' row and no board hint while the
    open population and the AC6 census stay in agreement."

    The census already excludes `CLOSED_TICKET_STATES`, so a
    closed criteria-less brick is outside the AC6 figure while both read models
    still publish a `no_criteria` hold for it — the two populations disagree,
    and the ticket page renders "Needs attention: No criteria" on finished work
    nobody will start. Parametrized over the predicate rather than over `DONE`,
    so a third terminal state inherits the rule.
    """
    closed = _brick(db_session, f"rsh-closed-{state.value}", criteria=[], state=state)

    assert runnable_start_hold(db_session, closed) is None
    assert ticket_summary(db_session, closed).start_hold is None
    assert ticket_detail(db_session, closed).start_hold is None


def test_an_open_piece_is_held_and_closing_it_clears_the_hold(db_session: Session):
    """AC5: "a test covers an open piece, a done piece, and a held piece that is
    then closed."

    The third case is the one a state-blind derivation gets wrong without ever
    looking odd: the hold is correct while the piece is open and must disappear
    the moment it closes, with nothing else about the row changing.
    """
    piece = _brick(db_session, "rsh-open-then-closed", criteria=[])

    assert runnable_start_hold(db_session, piece) is not None
    assert ticket_summary(db_session, piece).start_hold is not None
    assert piece.id in no_criteria_census(db_session, workspace_slug="loregarden").ticket_ids

    piece.state = TicketState.DONE
    db_session.add(piece)
    db_session.commit()
    db_session.refresh(piece)

    assert runnable_start_hold(db_session, piece) is None
    assert ticket_summary(db_session, piece).start_hold is None
    assert ticket_detail(db_session, piece).start_hold is None
    assert piece.id not in no_criteria_census(db_session, workspace_slug="loregarden").ticket_ids


def test_the_held_read_model_population_matches_the_census(db_session: Session):
    """AC5: "the open population and the AC6 census stay in agreement".

    Asserts the two populations rather than one row: every leaf the list read
    model holds for `no_criteria` is in the census, and every ticket the census
    counts is held by the read model. A closed criteria-less brick breaks this
    in the direction a state-blind hold produces — held, uncounted.
    """
    _brick(db_session, "rsh-pop-open", criteria=[])
    _brick(db_session, "rsh-pop-done", criteria=[], state=TicketState.DONE)
    _brick(db_session, "rsh-pop-wont", criteria=[], state=TicketState.WONT_DO)
    _brick(db_session, "rsh-pop-fine", criteria=CRITERIA)

    held_by_read_model = {
        row.id
        for row in ticket_summaries(db_session, SummaryFilters(workspace="loregarden"))
        if row.start_hold is not None and StartHoldCode.NO_CRITERIA in row.start_hold.codes
    }
    census = no_criteria_census(db_session, workspace_slug="loregarden")

    assert held_by_read_model == set(census.ticket_ids)
