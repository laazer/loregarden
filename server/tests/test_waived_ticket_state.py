"""A ticket closed won't-do derives won't-do, not done (lg-carry-product-3275).

`_stage_resolved` counts DONE and WONT_DO as equally resolved, so
`_derive_ticket_state` returned DONE the moment every required stage resolved
without ever checking that one of them resolved as DONE. A ticket closed
WONT_DO has every open stage rewritten to WONT_DO by
`db.closed_workflow_guard.close_stage_rows`, so a waived ticket's stage map
derived DONE — and an initiative whose waived leaf read `done` with no landing
could never read FINISHED.

The derivation is the whole fix, and it is one clause, so the tests here are
mostly about what the clause must NOT do:

- a ticket that did real work and waived one stage still derives DONE
  (`all required resolved and none DONE` is the predicate, not `any WONT_DO`);
- a ticket already DONE is never flipped, which is `sticky_done`'s job and is
  pinned by its own test rather than inferred from the clause (449 live rows);
- the writer that prunes stages on a still-open ticket
  (`subtree_auto_run.mark_aggregator_done`) still closes its parent, instead of
  deriving WONT_DO mid-prune and raising `InvalidTicketTransition` on the
  `choose(DONE)` that follows;
- the re-entry invariant keys on the guard's own close note, never on the stage
  map's shape: `all required resolved and none DONE` matches 584 live rows, 139
  with work on main, and a repair over that shape would waive delivered work.

The re-entry invariant's own tests live in `test_waived_ticket_invariant.py`:
they import a constant that does not exist yet, and a collection error there
would hide whether the tests in this file fail on their own assertions.
"""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from loregarden.db.closed_workflow_guard import CLOSED_WITH_TICKET, reopen_stage_rows
from loregarden.models.domain import (
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
)
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.subtree_auto_run import mark_aggregator_done
from loregarden.services.tickets.ticket_state_service import choose, derive
from loregarden.services.workflow_service import resolve_ticket_stages
from loregarden.services.workflow_state import (
    CALLER_WROTE_IT,
    derive_workflow,
    initial_stages_json,
    parse_stage_map,
    parse_stage_notes,
    reconcile_workflow_state,
    set_stage_status,
)
from loregarden.testing.factories import (
    DEFAULT_CRITERIA,
    make_task_in_tree,
    make_ticket,
    serialize_criteria,
)
from sqlmodel import Session, select

# ---- AC1: the pure derivation ----------------------------------------------
#
# No session, no writer: `derive_workflow` is pure, so the clause is asserted
# where it lives. A test that could only reach it through `reconcile` would
# pass against a fix applied in the writer instead of the derivation, and the
# other two consumers of `derive_workflow` would keep reading DONE.

_DONE = StageStatus.DONE
_WONT = StageStatus.WONT_DO
_PENDING = StageStatus.PENDING
_BLOCKED = StageStatus.BLOCKED


def _derived_state(
    rows: list[tuple[str, StageStatus]],
    *,
    optional: tuple[str, ...] = (),
    blocking_issues: str = "",
) -> TicketState:
    """`derive_workflow(...).ticket_state` over a stage map, nothing persisted."""
    stages = [
        WorkflowStageDef(key=key, name=key.title(), order=i + 1, optional=key in optional)
        for i, (key, _status) in enumerate(rows)
    ]
    instance = WorkflowInstance(
        ticket_id="t-probe",
        template_id="tpl-probe",
        stages_json=json.dumps([{"key": key, "status": status.value} for key, status in rows]),
    )
    ticket = Ticket(
        external_id="lg-probe-1",
        workspace_id="ws-probe",
        title="probe",
        blocking_issues=blocking_issues,
        workflow_stage_key=rows[-1][0] if rows else "",
    )
    return derive_workflow(ticket, instance, stages).ticket_state


def test_every_required_stage_waived_with_none_done_derives_wont_do():
    """AC1. The defect: all resolved, so the old clause returned DONE at once."""
    rows = [("plan", _WONT), ("implement", _WONT), ("verify", _WONT)]

    assert _derived_state(rows) == TicketState.WONT_DO


def test_a_required_stage_that_was_done_beside_waived_ones_still_derives_done():
    """AC3. Kills `any(WONT_DO) -> WONT_DO`: waiving the tail of a ticket that
    did real work is the ordinary way a ticket finishes, and 139 live rows with
    work on main are in exactly this shape."""
    rows = [("plan", _DONE), ("implement", _WONT), ("verify", _WONT)]

    assert _derived_state(rows) == TicketState.DONE


def test_only_the_last_required_stage_needs_to_have_been_done():
    """AC3, at the other end: the DONE stage is not first, so a clause reading
    only `rows[0]` or `the cursor's stage` still fails this."""
    rows = [("plan", _WONT), ("implement", _WONT), ("verify", _DONE)]

    assert _derived_state(rows) == TicketState.DONE


def test_an_optional_stage_waived_beside_done_required_stages_derives_done():
    """AC3. Kills a clause that counts optional stages: an optional stage is
    prunable by design, and `required` is what the branch above it filters on."""
    rows = [("plan", _DONE), ("implement", _DONE), ("review", _WONT)]

    assert _derived_state(rows, optional=("review",)) == TicketState.DONE


def test_an_optional_stage_done_does_not_rescue_waived_required_stages():
    """The mirror, and the mutation the test above invites: if the clause looks
    for a DONE stage anywhere rather than among the REQUIRED stages, a ticket
    whose every required stage was waived reads DONE on the strength of one
    optional stage. Nothing required was delivered, so it is WONT_DO."""
    rows = [("triage", _DONE), ("implement", _WONT), ("verify", _WONT)]

    assert _derived_state(rows, optional=("triage",)) == TicketState.WONT_DO


def test_a_workflow_whose_stages_are_all_optional_is_unchanged():
    """Boundary: `required` is empty, so the all-resolved branch never runs and
    the new clause must not fire from inside it either. An empty `required`
    read DONE would make every stage-less workflow finished."""
    rows = [("review", _WONT), ("ship", _WONT)]

    assert _derived_state(rows, optional=("review", "ship")) == TicketState.IN_PROGRESS


def test_one_waived_stage_among_unresolved_ones_is_still_in_progress():
    """Kills the clause written without its all-resolved guard: a single pruned
    stage early in a live ticket's workflow is not a waived ticket."""
    rows = [("plan", _WONT), ("implement", _PENDING), ("verify", _PENDING)]

    assert _derived_state(rows) == TicketState.IN_PROGRESS


def test_a_blocked_stage_outranks_a_map_of_waived_stages():
    """Precedence: BLOCKED is decided before the all-resolved branch, and a
    clause inserted above it would report a blocked ticket as waived."""
    rows = [("plan", _WONT), ("implement", _BLOCKED), ("verify", _WONT)]

    assert _derived_state(rows) == TicketState.BLOCKED


def test_an_untouched_workflow_still_derives_backlog():
    """The other end of the same clause: nothing resolved is not nothing done."""
    rows = [("plan", _PENDING), ("implement", _PENDING)]

    assert _derived_state(rows) == TicketState.BACKLOG


# ---- AC2: through the real guard --------------------------------------------


@pytest.fixture(name="unstarted")
def unstarted_fixture(db_session: Session) -> Ticket:
    """A real ticket with a real workflow instance and no stage ever finished.

    `make_task_in_tree` builds it through `TicketService`, so the stage map is
    the one a real ticket carries. Nothing is DONE, which is the shape a waived
    ticket is in: the test must not hand-build that map, because a hand-built
    map never runs `close_stage_rows` and so proves nothing about the path that
    produces the state.
    """
    ticket = make_task_in_tree(db_session, "waived ticket derivation")
    _, stages = resolve_ticket_stages(db_session, ticket)
    assert stages, "fixture has no stages"
    instance = _instance(db_session, ticket)
    assert StageStatus.DONE not in parse_stage_map(instance, stages).values()
    return ticket


def _instance(session: Session, ticket: Ticket) -> WorkflowInstance:
    instance = session.exec(
        select(WorkflowInstance).where(WorkflowInstance.ticket_id == ticket.id)
    ).one()
    session.refresh(instance)
    return instance


def _derive(session: Session, ticket: Ticket) -> TicketState:
    _, stages = resolve_ticket_stages(session, ticket)
    return derive_workflow(ticket, _instance(session, ticket), stages).ticket_state


def _supersede(session: Session, ticket: Ticket) -> None:
    ticket.blocking_issues = "Superseded by lg-probe-2"
    choose(session, ticket, TicketState.WONT_DO, actor="agent")
    session.add(ticket)
    session.commit()


def test_a_ticket_the_guard_closed_wont_do_derives_wont_do(db_session: Session, unstarted: Ticket):
    """AC2. The real guard rewrites the stage rows at flush; the next
    derivation reads what it wrote."""
    _supersede(db_session, unstarted)
    db_session.refresh(unstarted)

    notes = [
        row.get("note", "") for row in json.loads(_instance(db_session, unstarted).stages_json)
    ]
    assert any(note.startswith(f"{CLOSED_WITH_TICKET} (wont_do)") for note in notes), (
        "the guard did not close the stages, so this asserts nothing"
    )
    assert _derive(db_session, unstarted) == TicketState.WONT_DO


def test_a_waived_ticket_that_had_finished_a_stage_still_derives_done(
    db_session: Session, unstarted: Ticket
):
    """AC3 through the same real path: the guard's note is on the stages it
    closed, and a stage that was already DONE keeps its status. A detector or a
    clause keyed on the note rather than on 'none required is DONE' reads this
    ticket as waived even though it delivered."""
    _, stages = resolve_ticket_stages(db_session, unstarted)
    first = min(stages, key=lambda s: s.order).key
    instance = _instance(db_session, unstarted)
    set_stage_status(unstarted, instance, stages, first, StageStatus.DONE)
    db_session.add_all([unstarted, instance])
    db_session.commit()

    _supersede(db_session, unstarted)
    db_session.refresh(unstarted)

    assert _derive(db_session, unstarted) == TicketState.DONE


# ---- AC4: a done ticket is never flipped ------------------------------------


def test_reconcile_does_not_flip_a_done_ticket_whose_stages_are_all_waived(
    db_session: Session, unstarted: Ticket
):
    """AC4. `sticky_done` is what protects the 449 live rows that read done with
    every stage pruned, and the 2026-12-12 finding reverted this whole fix for
    fear of them. It is pinned here rather than left to be inferred: a clause
    that bypassed `sticky_done` (writing `ticket.state` itself, or calling
    `derive` before the guard) would waive every one of them on the next pass.
    """
    _, stages = resolve_ticket_stages(db_session, unstarted)
    instance = _instance(db_session, unstarted)
    for stage in stages:
        set_stage_status(unstarted, instance, stages, stage.key, StageStatus.WONT_DO)
    unstarted.state = TicketState.DONE
    db_session.add_all([unstarted, instance])
    db_session.commit()
    db_session.refresh(unstarted)
    assert unstarted.state == TicketState.DONE, "fixture is not in the shape under test"

    reconcile_workflow_state(unstarted, _instance(db_session, unstarted), stages)
    db_session.commit()
    db_session.refresh(unstarted)

    assert unstarted.state == TicketState.DONE
    # And the derivation itself does say WONT_DO: the row survives because of
    # the sticky guard, not because the clause failed to fire. Without this the
    # test passes against a clause that was never reached.
    assert _derive(db_session, unstarted) == TicketState.WONT_DO


# ---- AC5: the writer that prunes stages while the ticket is still open -------


@pytest.fixture(name="aggregator")
def aggregator_fixture(db_session: Session) -> Ticket:
    """A parent whose workflow has NO terminal stage, with every stage open.

    This is the shape that makes the new clause fire mid-prune:
    `mark_aggregator_done` walks the stages through `set_stage_status`, which
    reconciles on every pass, while the ticket is still open. On the last pass
    every required stage is resolved with none DONE.
    """
    ws = Workspace(
        slug=f"aggregator-{uuid4()}", name="Aggregator", repo_path="/nonexistent/aggregator"
    )
    db_session.add(ws)
    db_session.commit()
    db_session.refresh(ws)
    stages = [
        WorkflowStageDef(key="plan", name="Plan", order=1, agent_id="planner"),
        WorkflowStageDef(key="implement", name="Implement", order=2, agent_id="backend"),
    ]
    assert not any(s.terminal or s.key == "done" for s in stages), "fixture has a terminal stage"
    template = WorkflowTemplate(
        slug=f"aggregator-tpl-{uuid4()}",
        name="Aggregator",
        stages_json=json.dumps([s.model_dump(mode="json") for s in stages]),
        transitions_json=json.dumps([{"from": "plan", "to": "implement", "when": "pass"}]),
    )
    db_session.add(template)
    db_session.commit()
    db_session.refresh(template)
    parent = Ticket(
        external_id=f"aggregator-{uuid4()}",
        workspace_id=ws.id,
        title="Aggregator parent",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.CAPABILITY,
        workflow_stage_key="plan",
        acceptance_criteria_json=serialize_criteria(DEFAULT_CRITERIA),
    )
    db_session.add(parent)
    db_session.commit()
    db_session.refresh(parent)
    db_session.add(
        WorkflowInstance(
            ticket_id=parent.id,
            template_id=template.id,
            template_version=template.version,
            current_stage_key="plan",
            stages_json=initial_stages_json(stages),
        )
    )
    make_ticket(
        db_session,
        workspace_id=ws.id,
        external_id=f"aggregator-child-{uuid4()}",
        state=TicketState.DONE,
        parent_ticket_id=parent.id,
    )
    db_session.commit()
    return parent


def test_mark_aggregator_done_still_closes_a_parent_with_no_terminal_stage(
    db_session: Session, aggregator: Ticket
):
    """AC5. Trap 1. Pruning the last open stage makes the derivation WONT_DO on
    a ticket that is NOT yet DONE, so `sticky_done` does not cover it, `derive`
    writes WONT_DO, and the `choose(DONE)` on the next line raises
    `InvalidTicketTransition` (`_CHOSEN_TRANSITIONS[WONT_DO]` is
    `{BACKLOG, IN_PROGRESS}`). The state must be set before the prune.

    No `pytest.raises` anywhere: the assertion is that the call returns and the
    parent is closed. A test that only asserted "the stages are all wont_do"
    would pass against a `mark_aggregator_done` that swallowed the raise and
    left the parent open.
    """
    mark_aggregator_done(db_session, OrchestrationService(db_session), aggregator)
    db_session.refresh(aggregator)

    assert aggregator.state == TicketState.DONE
    assert aggregator.state_locked is True
    assert aggregator.blocking_issues == ""
    _, stages = resolve_ticket_stages(db_session, aggregator)
    assert set(parse_stage_map(_instance(db_session, aggregator), stages).values()) == {
        StageStatus.WONT_DO
    }


# ---- the note the guard's readers key on is the guard's alone ---------------


def test_a_caller_supplied_note_cannot_claim_the_guards_reserved_prefix(
    db_session: Session, unstarted: Ticket
):
    """`CLOSED_WITH_TICKET` is proof of authorship to two readers, and
    `set_stage_status` is the only writer of a caller-supplied note — so a
    `skip_stage` reason opening with it is stored attributed, not verbatim.
    Without this an agent's reason plants the marker on an OPEN ticket and the
    invariant's DEFECT repair waives live work on the reconcile timer.
    """
    _, stages = resolve_ticket_stages(db_session, unstarted)
    first = min(stages, key=lambda s: s.order).key
    instance = _instance(db_session, unstarted)
    forged = f"{CLOSED_WITH_TICKET} (wont_do) while pending — upstream dropped it"

    set_stage_status(unstarted, instance, stages, first, StageStatus.WONT_DO, note=forged)
    db_session.add_all([unstarted, instance])
    db_session.commit()

    stored = parse_stage_notes(_instance(db_session, unstarted))[first]
    assert not stored.startswith(CLOSED_WITH_TICKET), "the marker was claimed by its caller"
    assert stored == f"{CALLER_WROTE_IT} {forged}", "the words themselves must survive"


def test_an_ordinary_note_is_stored_verbatim(db_session: Session, unstarted: Ticket):
    """The mirror, and the mutation the test above invites: a guard that
    attributed every note would relabel the ordinary ones too."""
    _, stages = resolve_ticket_stages(db_session, unstarted)
    first = min(stages, key=lambda s: s.order).key
    instance = _instance(db_session, unstarted)

    set_stage_status(unstarted, instance, stages, first, StageStatus.WONT_DO, note="not needed")
    db_session.add_all([unstarted, instance])
    db_session.commit()

    assert parse_stage_notes(_instance(db_session, unstarted))[first] == "not needed"


def test_reopening_does_not_restore_a_stage_a_caller_pruned(db_session: Session, unstarted: Ticket):
    """The second reader of the same prefix. `reopen_stage_rows` restores
    exactly the stages the guard closed, so a caller's note claiming the prefix
    would have a reopen un-prune a stage an agent deliberately skipped."""
    _, stages = resolve_ticket_stages(db_session, unstarted)
    first = min(stages, key=lambda s: s.order).key
    instance = _instance(db_session, unstarted)
    set_stage_status(
        unstarted,
        instance,
        stages,
        first,
        StageStatus.WONT_DO,
        note=f"{CLOSED_WITH_TICKET} (wont_do) while pending",
    )
    db_session.add_all([unstarted, instance])
    db_session.commit()
    stored = _instance(db_session, unstarted)
    assert parse_stage_notes(stored)[first], "the fixture stored no note, so this asserts nothing"

    reopened = reopen_stage_rows(stored.stages_json)

    assert first not in reopened.keys


# ---- AC11: the write-side guard, at the one place the write happens ---------
#
# Widening the derivation made WONT_DO reachable from a *tally*, and nothing
# guarded writing it onto an OPEN ticket: `sticky_done` covers only the
# already-DONE direction, and `derive` refuses to LEAVE `wont_do`, `parked` or
# `state_locked` — not to ENTER `wont_do`. On an open ticket neither fires, the
# write lands, and it is one-way: afterwards `derive` refuses every
# recomputation that would put the ticket back, and `WAIVED_TICKETS_READ_WONT_DO`
# cannot see it either, because stages pruned by an ordinary writer carry no
# `Closed with the ticket (wont_do)` note. A silently abandoned ticket that no
# detector reports and no recomputation repairs (lg-carry-product-3366).

_OPEN_STATES = (
    TicketState.BACKLOG,
    TicketState.IN_PROGRESS,
    TicketState.BLOCKED,
    TicketState.PARKED,
)


def _force_state(session: Session, ticket: Ticket, state: TicketState) -> None:
    """Put the ticket in `state` without going through `choose`.

    Deliberately not `choose`: the shape under test is the row as a writer that
    prunes stages mid-run leaves it, and the test must be able to reach states
    `choose` would refuse from here. `blocking_issues` stays empty so the
    derivation is the waived-stage branch and not the blocked one — a BLOCKED
    row with a reason derives BLOCKED and would assert nothing about the guard.
    """
    ticket.state = state
    ticket.blocking_issues = ""
    session.add(ticket)
    session.commit()
    session.refresh(ticket)


def _waive_every_stage(session: Session, ticket: Ticket) -> list[WorkflowStageDef]:
    _, stages = resolve_ticket_stages(session, ticket)
    instance = _instance(session, ticket)
    for stage in stages:
        set_stage_status(ticket, instance, stages, stage.key, StageStatus.WONT_DO)
    session.add_all([ticket, instance])
    session.commit()
    return stages


@pytest.mark.parametrize("open_state", _OPEN_STATES, ids=[s.value for s in _OPEN_STATES])
def test_reconcile_does_not_write_a_derived_wont_do_onto_an_open_ticket(
    db_session: Session, unstarted: Ticket, open_state: TicketState
):
    """AC11. Abandoning is a statement about the ticket, not a tally of its
    parts — the same reason `derive` refuses to leave `wont_do` says it must not
    enter it from a tally.

    Parametrized over all four open states rather than asserted on
    `in_progress` alone: a guard written as `state != IN_PROGRESS`, or one that
    leans on `derive`'s existing `parked` refusal, passes a single-state test
    and still abandons a backlog or blocked ticket. `parked` is expected to pass
    before the guard lands (`derive` refuses it already) and is kept as the
    mirror that shows the parametrization is not what makes the others pass.
    """
    stages = _waive_every_stage(db_session, unstarted)
    _force_state(db_session, unstarted, open_state)
    # The clause really does fire here: without this the test would pass against
    # a derivation that still answered DONE and never reached the guard at all.
    assert _derive(db_session, unstarted) == TicketState.WONT_DO

    reconcile_workflow_state(unstarted, _instance(db_session, unstarted), stages)
    db_session.commit()
    db_session.refresh(unstarted)

    assert unstarted.state == open_state


def test_the_guard_refuses_the_state_write_without_skipping_the_stage_bookkeeping(
    db_session: Session, unstarted: Ticket
):
    """AC11. Kills the cheapest implementation: an early `return` ahead of the
    state write. `reconcile_workflow_state` also rewrites `stages_json` and the
    ticket's cursor fields, and a guard that bailed out of the whole function
    would leave the instance unreconciled while reporting nothing.
    """
    _, stages = resolve_ticket_stages(db_session, unstarted)
    instance = _instance(db_session, unstarted)
    for stage in stages:
        set_stage_status(unstarted, instance, stages, stage.key, StageStatus.WONT_DO)
    db_session.add_all([unstarted, instance])
    db_session.commit()
    _force_state(db_session, unstarted, TicketState.IN_PROGRESS)
    instance = _instance(db_session, unstarted)
    instance.current_stage_key = "a key no stage has"
    db_session.add(instance)
    db_session.commit()

    stage_map = reconcile_workflow_state(unstarted, _instance(db_session, unstarted), stages)
    db_session.commit()
    db_session.refresh(unstarted)

    assert unstarted.state == TicketState.IN_PROGRESS
    assert set(stage_map.values()) == {StageStatus.WONT_DO}
    # The bogus key was rewritten, which is what this test is for. It is NOT
    # rewritten to the last stage: `_cursor_stage` honours the ticket's own
    # cursor whenever it names a real stage, and only falls through to the last
    # key when it does not — behaviour that predates this ticket and that AC11
    # does not touch. This assertion read `== max(stages, key=order).key` as
    # written, which the derivation has never answered for a ticket carrying a
    # valid cursor; it was unreachable while the state assertion above was red
    # (lg-carry-product-3275, implement).
    assert _instance(db_session, unstarted).current_stage_key == unstarted.workflow_stage_key
    assert _instance(db_session, unstarted).current_stage_key in {s.key for s in stages}
    assert unstarted.workflow_stage_status == StageStatus.WONT_DO


def test_the_guard_still_writes_a_derived_done_onto_an_open_ticket(
    db_session: Session, unstarted: Ticket
):
    """AC11, the mirror. A guard reading "refuse a derived close on an open
    ticket" rather than "refuse a derived WONT_DO" would stop every ticket in
    the tree from ever finishing — and every other test in this file would stay
    green, because none of them reconciles an open ticket that derives DONE.
    """
    _, stages = resolve_ticket_stages(db_session, unstarted)
    instance = _instance(db_session, unstarted)
    first = min(stages, key=lambda s: s.order).key
    for stage in stages:
        status = StageStatus.DONE if stage.key == first else StageStatus.WONT_DO
        set_stage_status(unstarted, instance, stages, stage.key, status)
    db_session.add_all([unstarted, instance])
    db_session.commit()
    _force_state(db_session, unstarted, TicketState.IN_PROGRESS)
    assert _derive(db_session, unstarted) == TicketState.DONE

    reconcile_workflow_state(unstarted, _instance(db_session, unstarted), stages)
    db_session.commit()
    db_session.refresh(unstarted)

    assert unstarted.state == TicketState.DONE


def test_the_guard_still_writes_a_derived_in_progress_onto_a_backlog_ticket(
    db_session: Session, unstarted: Ticket
):
    """AC11, the second mirror. A WONT_DO stage is present here too, so a guard
    keyed on "any stage is waived" instead of on the derived state would freeze
    this ticket in `backlog` while work ran on it.
    """
    _, stages = resolve_ticket_stages(db_session, unstarted)
    instance = _instance(db_session, unstarted)
    first = min(stages, key=lambda s: s.order).key
    set_stage_status(unstarted, instance, stages, first, StageStatus.WONT_DO)
    db_session.add_all([unstarted, instance])
    db_session.commit()
    _force_state(db_session, unstarted, TicketState.BACKLOG)
    assert _derive(db_session, unstarted) == TicketState.IN_PROGRESS

    reconcile_workflow_state(unstarted, _instance(db_session, unstarted), stages)
    db_session.commit()
    db_session.refresh(unstarted)

    assert unstarted.state == TicketState.IN_PROGRESS


def test_the_guard_is_in_reconcile_and_not_in_derive(db_session: Session, unstarted: Ticket):
    """AC11. Where the guard lives is part of the criterion: it goes at the one
    place the derived state is written, NOT inside `ticket_state_service.derive`.

    `derive` is shared with the parent rollup (`ticket_rollup.derive_parent_state`),
    whose identical predicate is out of scope on a measured ground — 46
    aggregator parents read DONE with every stage pruned today and are correctly
    DONE. A guard pushed down into `derive` would pass every other test in this
    file and silently change the rollup too. So the low-level write is asserted
    to still go through: `derive` answers True and the row moves.
    """
    _waive_every_stage(db_session, unstarted)
    _force_state(db_session, unstarted, TicketState.IN_PROGRESS)

    moved = derive(unstarted, TicketState.WONT_DO, actor="test")

    assert moved is True, "the guard was pushed down into `derive`, which the rollup shares"
    assert unstarted.state == TicketState.WONT_DO
    db_session.rollback()


# ---- AC12: the ordering inside the writer stops being load-bearing ----------


def test_an_aggregator_parent_closes_with_the_prune_ahead_of_the_choose(
    db_session: Session, aggregator: Ticket
):
    """AC12. `mark_aggregator_done`'s own remedy for AC5 was to ORDER its
    statements, and nothing enforced that order — a comment claiming one is the
    defect lg-carry-product-3366 filed. So this drives the close in the WRONG
    order, which is what the writer did before AC5 and what the other three
    writers that prune stages on an open ticket still do: prune every stage
    first, then `choose(DONE)`.

    With AC11's guard in place the prune's reconciles leave the parent
    IN_PROGRESS, so `_CHOSEN_TRANSITIONS[IN_PROGRESS]` admits DONE and the close
    lands. Without it the last prune pass writes WONT_DO and `choose` raises
    `InvalidTicketTransition`. No `pytest.raises`: the assertion is that the
    call returns and the parent is closed, so a writer that swallowed the raise
    and left the parent open still fails here.
    """
    orch = OrchestrationService(db_session)
    instance, stages = orch._resolve_stages(aggregator)
    assert instance and stages, "fixture has no stages"
    stage_map = parse_stage_map(instance, stages)

    for stage in stages:
        if stage_map.get(stage.key) not in (StageStatus.DONE, StageStatus.WONT_DO):
            set_stage_status(aggregator, instance, stages, stage.key, StageStatus.WONT_DO)
    db_session.add_all([aggregator, instance])
    db_session.commit()
    db_session.refresh(aggregator)
    # The prune is what used to poison the row; assert it did not, before the
    # `choose` that would otherwise fail for a reason this test cannot see.
    assert aggregator.state != TicketState.WONT_DO, (
        "the prune abandoned the parent, so AC11's guard is not holding"
    )

    choose(db_session, aggregator, TicketState.DONE, actor="orchestrator", emit=False)
    db_session.add(aggregator)
    db_session.commit()
    db_session.refresh(aggregator)

    assert aggregator.state == TicketState.DONE
    assert set(parse_stage_map(_instance(db_session, aggregator), stages).values()) == {
        StageStatus.WONT_DO
    }


def test_mark_aggregator_done_no_longer_claims_an_order_nothing_checks():
    """AC12. The docstring's "the order is load-bearing (lg-carry-product-3275)"
    paragraph is replaced with what enforces it instead. A comment asserting a
    rule nothing checks is exactly the defect that was filed, so it is pinned
    here rather than left to a reader's goodwill.
    """
    doc = mark_aggregator_done.__doc__ or ""

    assert "load-bearing" not in doc, (
        "the docstring still claims an order no check enforces; AC11's guard is what holds"
    )
    assert "reconcile_workflow_state" in doc, (
        "the docstring must name what enforces the close instead of the order"
    )
