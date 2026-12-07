"""Every work driver refuses a held leaf, and the single-stage start does not.

lg-work-model-2853 R1 (AC1). The hold exists because a piece that will never
be picked currently says nothing: autopilot sorts it into `next_up` forever,
`_dispatch` cuts a lane, and the refusal the board shows reads "refused — see
the autopilot log". So this covers, one test per path:

  * `select_next` / `_candidates`            — never even advertised as the pick
  * `autopilot_view.next_up`                 — the page's copy of that answer
  * `_dispatch` (via `run_autopilot`)        — the refusal and its recorded reason
  * `work_admission.start_orchestration_admitted`
  * `queue_refusals.refused_before_claim`    — the parallel queue, pre-claim
  * `start_ready_work`                       — the board's Start now, structured
  * `loregarden_start_initiative_work`       — the same answer over MCP (AC6)
  * `OrchestrationCallbackService.start_stage` — NOT held (AC1, out_of_scope)
  * `loregarden_start_stage` (`_start_stage`)  — NOT held, at the MCP entry
                                                 point itself (AC9)
  * `begin_external_stage`, and the external arm of `start_orchestration`
                                               — NOT held (AC10)

A childless MILESTONE is a leaf here too (operator decision d1dc0dd7), so
the autopilot section below covers the unscoped assembly as well as the leaf
feature — the two readings pick different tickets.

The last one is what a chokepoint implementation gets wrong: holding every
start makes a criteria-less ticket unrepairable by the very spec stage that
would add the criteria.

`_item` in `tests.test_initiative_graph` gives its work items a criterion by
default for this reason; the held tickets here clear it explicitly, so each
test says which fact it is exercising.

The last section (AC12) is about the two AC10 tests themselves: the one line
that can make either of them read as a refusal is `_aggregator_view` at
`services/external_harness.py:548`, and it needs three facts about the ticket
row that the `plan` fixture never writes. It is reproduced there with no
concurrency, and asserted against in both AC10 tests, so a row this process did
not write fails them by name instead of intermittently.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from loregarden.mcp.tools import execute_tool, normalize_tool_arguments
from loregarden.models.domain import (
    AgentSlot,
    AutopilotEvent,
    AutopilotUpdate,
    ExternalHarness,
    InitiativePlan,
    OrchestrationDriver,
    OrchestrationRun,
    QueuedRun,
    QueueEntryKind,
    StageStatus,
    StartHoldClearAction,
    StartHoldCode,
    StartWorkStatus,
    Ticket,
    TicketState,
    Workspace,
    utcnow,
)
from loregarden.services.acceptance_criteria import serialize_criteria
from loregarden.services.child_readiness import unmet_for
from loregarden.services.discovered_work import has_owned_children
from loregarden.services.external_harness import (
    begin_external_stage,
    start_external_orchestration,
)
from loregarden.services.initiative_autopilot import (
    autopilot_view,
    run_autopilot,
    select_next,
    set_autopilot,
    start_ready_work,
)
from loregarden.services.initiative_graph import build_plan
from loregarden.services.initiative_service import load_plan_root
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.parallel_queue import claim_free_slot
from loregarden.services.queue_admission import QueueAdmissionService
from loregarden.services.queue_lanes import QueueLaneService
from loregarden.services.queue_refusals import refused_before_claim
from loregarden.services.runnable_readiness import StartHeld, refuse_held_start
from loregarden.services.work_admission import OrchestrationStart, start_orchestration_admitted
from sqlmodel import Session, select
from tests.test_initiative_graph import (  # noqa: F401 - fixtures are used by name
    NOW,
    _initiative,
    _item,
    _milestone,
    queue_fixture,
    workspaces_fixture,
)
from tests.worktree_helpers import make_repo


@pytest.fixture(autouse=True)
def _state_only_readiness():
    """No repository on disk here, so a child's prerequisites are judged by state."""
    with patch(
        "loregarden.services.child_readiness.unmet_for",
        side_effect=lambda session, child, _workspace: unmet_for(session, child, None),
    ):
        yield


#: The stage that would add the missing criteria, and therefore the one AC1
#: and AC10 require to stay reachable for a held leaf.
CRITERIA_STAGE_KEY = "spec"

#: The `ExternalStageView.message` the two AC10 tests below came back with, once
#: each, during the review session that filed lg-work-model-3023 (folded into
#: this ticket as AC12). No server source composes this string: `grep` over the
#: checkout finds it only in two docstrings and as a client section label
#: (`client/src/components/TicketAttention.tsx:175`). It reaches a view through
#: exactly one line — `_aggregator_view` in `services/external_harness.py:548`,
#: which returns `ticket.blocking_issues` verbatim — and only when the ticket
#: read there owns a child AND is BLOCKED. `_cross` reproduces that
#: deterministically; `_assert_fixture_row_isolated` proves the AC10 tests never
#: build any of it themselves.
CROSSED_MESSAGE = "Needs attention: No criteria"


def _assert_fixture_row_isolated(session: Session, ticket: Ticket) -> None:
    """AC12(c): the isolation the AC10 tests rely on, read back at the call.

    Each of the three facts below is one the `plan` fixture never writes, and
    together they are the only way `begin_external_stage` answers with
    `ticket.blocking_issues` instead of a run (see `CROSSED_MESSAGE`). Asserted
    immediately before the call, so a row this process did not write fails the
    test by NAME rather than by making the exemption look broken.
    """
    fresh = session.get(Ticket, ticket.id)
    assert fresh is not None, f"the fixture's ticket {ticket.external_id!r} is gone from the row"
    assert fresh.external_id == ticket.external_id, (
        f"ticket id {ticket.id} now holds {fresh.external_id!r}, not "
        f"{ticket.external_id!r}: this is not the row the `plan` fixture created"
    )
    assert fresh.blocking_issues == "", (
        f"{ticket.external_id} carries blocking_issues this test never wrote: "
        f"{fresh.blocking_issues!r}"
    )
    assert fresh.state is not TicketState.BLOCKED, (
        f"{ticket.external_id} is BLOCKED, which this test never set: the "
        "aggregator arm would answer with its blocking_issues"
    )
    assert not has_owned_children(session, fresh.id), (
        f"{ticket.external_id} owns children this test never created, so it is "
        "no longer the held LEAF the hold is about"
    )


def _strip_criteria(session: Session, ticket: Ticket) -> Ticket:
    """The 86 live rows this ticket is about: an open leaf with no criteria."""
    ticket.acceptance_criteria_json = serialize_criteria([])
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def _make_conceptual(session: Session, ticket: Ticket) -> Ticket:
    ticket.is_conceptual = True
    ticket.estimate_low_cycles, ticket.estimate_high_cycles = 1, 3
    ticket.risk_cause = ticket.risk_effect = ticket.risk_impact = "unknown"
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def _on(session: Session, initiative: Ticket, max_parallel: int = 4) -> None:
    set_autopilot(
        session, initiative.id, AutopilotUpdate(enabled=True, max_parallel=max_parallel), actor="t"
    )


def _ctx(session: Session, initiative: Ticket):
    return build_plan(session, load_plan_root(session, initiative.id), now=NOW)


def _details(session: Session, ticket: Ticket) -> list[str]:
    return [
        event.detail
        for event in session.exec(
            select(AutopilotEvent).where(AutopilotEvent.ticket_id == ticket.id)
        ).all()
    ]


@pytest.fixture(name="plan")
def plan_fixture(db_session: Session, workspaces):
    """One milestone with a held leaf and a runnable sibling, autopilot on.

    The sibling is the control every autopilot test here needs: "nothing was
    queued" also passes when the hold broke dispatch altogether.
    """
    here, _ = workspaces
    initiative = _initiative(db_session)
    milestone = _milestone(db_session, here, "M", initiative)
    held = _strip_criteria(db_session, _item(db_session, here, milestone, "held-no-criteria"))
    ready = _item(db_session, here, milestone, "ready-sibling")
    _on(db_session, initiative)
    return initiative, held, ready


# ---- autopilot: never advertised, never dispatched (AC1) -------------------


def test_select_next_drops_a_held_leaf_and_keeps_its_runnable_sibling(db_session, plan, queue):
    """AC1: "_candidates/select_next ... so it is never even advertised as the
    next pick". Plan rev 2 reversed rev 1 here: refusing only in `_dispatch`
    leaves the held leaf sitting in `next_up` forever.

    The sibling assertion is the mutant killer — an implementation that drops
    every candidate also passes "the held one is gone".
    """
    initiative, held, ready = plan

    picked = {node.id for node in select_next(_ctx(db_session, initiative), max_parallel=4)}

    assert held.id not in picked
    assert ready.id in picked


def test_the_page_never_shows_a_held_leaf_as_next_up(db_session, plan, queue):
    """AC1: `next_up` is `select_next`'s answer rendered on the initiative page."""
    initiative, held, ready = plan

    view = autopilot_view(
        db_session, _ctx(db_session, initiative), db_session.get(InitiativePlan, initiative.id)
    )

    assert held.id not in view.next_up
    assert ready.id in view.next_up


def test_a_conceptual_leaf_is_dropped_the_same_way(db_session, workspaces, queue):
    """AC1: both codes hold dispatch, not only the missing criteria.

    0 tickets are conceptual on the live database today, so nothing in
    production would have noticed an implementation that read only
    `acceptance_criteria_json`.
    """
    here, _ = workspaces
    initiative = _initiative(db_session)
    milestone = _milestone(db_session, here, "M", initiative)
    conceptual = _make_conceptual(db_session, _item(db_session, here, milestone, "conceptual-leaf"))
    ready = _item(db_session, here, milestone, "ready-sibling")
    _on(db_session, initiative)

    picked = {node.id for node in select_next(_ctx(db_session, initiative), max_parallel=4)}

    assert conceptual.id not in picked
    assert ready.id in picked


def test_run_autopilot_queues_the_sibling_and_not_the_held_leaf(db_session, plan, queue):
    """AC1: `_dispatch` must refuse too, not only `_candidates` — a named start
    reaches `_dispatch` without passing through the sort.
    """
    initiative, held, ready = plan
    lanes, _ = queue

    run_autopilot(db_session, initiative.id, now=NOW)

    queued = [call.kwargs["ticket_id"] for call in lanes.add_to_lane.call_args_list]
    assert ready.id in queued
    assert held.id not in queued


def test_dispatching_a_held_leaf_by_name_records_the_code_and_the_clear_action(
    db_session, plan, queue
):
    """AC1/AC11: "each path reports a hold naming which condition failed".

    The recorded detail is the only history of the refusal, and AC11's toast is
    built from the same answer, so it has to carry both facts and not the
    "refused — see the autopilot log" that destroys them.
    """
    initiative, held, _ = plan

    outcome = start_ready_work(db_session, initiative.id, [held.id], actor="test")

    recorded = " ".join(_details(db_session, held)).lower()
    assert "criteria" in recorded
    assert StartHoldClearAction.ADD_CRITERIA.value in recorded
    assert outcome[held.id].status is not StartWorkStatus.QUEUED


def test_a_non_leaf_assembly_is_still_dispatched(db_session, workspaces, queue):
    """Binding decision 3 / out_of_scope: the hold is scoped to leaves.

    `subtree_start_hold` already answers for a milestone whose children are all
    held; an implementation that held assemblies too would stop every parent
    run in the installation, and 2,000-odd milestones carry no criteria.
    """
    here, _ = workspaces
    initiative = _initiative(db_session)
    milestone = _milestone(db_session, here, "M", initiative)
    _strip_criteria(db_session, milestone)
    child = _item(db_session, here, milestone, "child-of-assembly")
    _on(db_session, initiative)

    picked = {node.id for node in select_next(_ctx(db_session, initiative), max_parallel=4)}

    assert child.id in picked


def test_a_childless_milestone_is_never_advertised_as_the_next_pick(db_session, workspaces, queue):
    """Operator decision d1dc0dd7: a childless milestone IS a leaf, so AC1 holds it.

    This is the decision's live consequence, and it is the opposite of the test
    above: `_candidates` takes every plan node that is not the initiative, so an
    unscoped milestone is picked TODAY (verified against this suite's fixtures
    before the hold exists). Around 2,000 open milestones carry no criteria, so
    an implementation that reads `work_item_type` to spare them — the reading
    the operator rejected — changes which tickets the autopilot starts and the
    figure AC6 states.

    The child under the scoped sibling is the control: an implementation that
    drops every candidate also passes "the bare milestone is gone".
    """
    here, _ = workspaces
    initiative = _initiative(db_session)
    bare = _milestone(db_session, here, "bare-unscoped-milestone", initiative)
    scoped = _milestone(db_session, here, "scoped-milestone", initiative)
    child = _item(db_session, here, scoped, "child-of-scoped")
    _on(db_session, initiative)

    picked = {node.id for node in select_next(_ctx(db_session, initiative), max_parallel=4)}

    assert bare.id not in picked
    assert child.id in picked


def test_a_childless_milestone_with_criteria_is_still_picked(db_session, workspaces, queue):
    """The same decision's other direction: the hold is the two facts on the row,
    never the type.

    Kills "skip childless milestones", which an implementer can reach from the
    test above alone and which would strand every specified-but-unrefined
    assembly instead of refusing it with a reason.
    """
    here, _ = workspaces
    initiative = _initiative(db_session)
    milestone = _milestone(db_session, here, "specified-milestone", initiative)
    milestone.acceptance_criteria_json = serialize_criteria(["The assembly ships end to end"])
    db_session.add(milestone)
    db_session.commit()
    db_session.refresh(milestone)
    _on(db_session, initiative)

    picked = {node.id for node in select_next(_ctx(db_session, initiative), max_parallel=4)}

    assert milestone.id in picked


def test_starting_a_childless_milestone_by_name_reports_the_hold(db_session, workspaces, queue):
    """AC1/AC11: Start now on an unscoped milestone says why, with its clear action.

    `select_next` dropping it is not enough — the board can name any ticket, and
    the toast AC11 specifies is built from this outcome.
    """
    here, _ = workspaces
    initiative = _initiative(db_session)
    bare = _milestone(db_session, here, "bare-for-start-now", initiative)
    _on(db_session, initiative)

    outcome = start_ready_work(db_session, initiative.id, [bare.id], actor="test")

    assert outcome[bare.id].status is StartWorkStatus.REFUSED
    hold = outcome[bare.id].start_hold
    assert hold is not None
    assert hold.codes == [StartHoldCode.NO_CRITERIA]
    assert hold.clear_action is StartHoldClearAction.ADD_CRITERIA


# ---- start_orchestration (AC1) ---------------------------------------------


def test_start_orchestration_refuses_a_held_leaf_before_taking_a_slot(db_session, plan):
    """AC1: `work_admission.start_orchestration_admitted` is the second driver.

    "Before taking a slot" is the half a reviewer cannot see from the refusal
    alone: refusing after the reservation idles a lane for work that will never
    run, which is the symptom `subtree_start_hold` was written to stop.
    """
    _, held, _ = plan
    svc = MagicMock()
    svc.resolve_ticket.return_value = held
    svc.get_active_orchestration_run.return_value = None

    with (
        patch("loregarden.services.work_admission.QueueAdmissionService") as admission,
        pytest.raises(StartHeld) as error,
    ):
        start_orchestration_admitted(db_session, svc, OrchestrationStart(ticket_id=held.id))

    assert error.value.hold.codes == [StartHoldCode.NO_CRITERIA]
    assert admission.return_value.reserve_orchestration.call_count == 0


def test_the_ticket_pages_run_button_refuses_a_held_leaf(client, db_session, plan):
    """AC1 on the route the ticket page's Run actually posts to.

    `POST /api/tickets/{id}/orchestrate` keeps its own admission and dispatches
    directly when a lane is free, so it never reaches
    `start_orchestration_admitted`: without its own call it started a held leaf
    and claimed a lane for it. The refusal is a 400 carrying the hold sentence,
    because that `detail` is what the page shows.
    """
    _, held, ready = plan

    refused = client.post(f"/api/tickets/{held.id}/orchestrate", json={})

    assert refused.status_code == 400, refused.text
    assert "criteria" in refused.json()["detail"].lower()
    # The control: an implementation that refuses every start also passes
    # "the held one is refused".
    allowed = client.post(f"/api/tickets/{ready.id}/orchestrate", json={})
    assert allowed.status_code != 400, allowed.text


def test_the_mcp_start_orchestration_tool_refuses_a_held_leaf(db_session, plan):
    """AC1 over the transport an agent actually uses: `StartHeld` is a
    `ValueError`, so every surface that already turns a refusal into a 400 or an
    abandoned claim handles this one without a new failure mode.
    """
    _, held, _ = plan

    with pytest.raises(ValueError, match="(?i)criteria"):
        execute_tool(
            db_session,
            "loregarden_start_orchestration",
            normalize_tool_arguments(
                "loregarden_start_orchestration", {"ticket_id": held.external_id}
            ),
        )


# ---- the parallel queue (AC1) ----------------------------------------------


def _claim_read(session: Session, entry: QueuedRun, slot_number: int = 1) -> bool:
    """`refused_before_claim` with the two unrelated standing refusals silenced."""
    with (
        patch("loregarden.services.queue_refusals.refuse_second_lane", return_value=False),
        patch("loregarden.services.queue_refusals.live_external_orchestration", return_value=None),
    ):
        return refused_before_claim(session, entry, slot_number=slot_number)


#: The kinds that ask for work DISPATCH, which is what the start hold refuses.
#: `QueueEntryKind.STAGE` is NOT one of them: it is the queued form of a
#: single-stage start, which AC1 exempts by name so the stage that adds the
#: criteria stays reachable (see
#: `test_a_queued_single_stage_start_is_not_held_by_the_parallel_queue`). Derived
#: from the enum rather than listed, so a third request kind inherits the rule
#: instead of having to remember it.
WORK_DISPATCH_KINDS = [kind for kind in QueueEntryKind if kind is not QueueEntryKind.STAGE]


def _queued_head(
    session: Session, ticket: Ticket, kind: QueueEntryKind = QueueEntryKind.ORCHESTRATION
) -> QueuedRun:
    entry = QueuedRun(
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        slot_number=1,
        position=0,
        entry_kind=kind,
    )
    session.add(entry)
    session.commit()
    session.refresh(entry)
    return entry


def test_the_parallel_queue_refuses_a_held_head_before_claiming_its_lane(db_session, plan):
    """AC1: `queue_refusals.refused_before_claim` is the pre-claim read, so the
    refusal costs no claim-and-release and the board shows the reason.
    """
    _, held, _ = plan
    entry = _queued_head(db_session, held)

    refused = _claim_read(db_session, entry)

    db_session.refresh(entry)
    assert refused is True
    assert "criteria" in entry.failure_reason.lower()
    assert entry.last_failed_at is not None


@pytest.mark.parametrize("kind", WORK_DISPATCH_KINDS)
def test_the_parallel_queue_refuses_a_held_head_for_every_work_dispatch_kind(
    db_session, plan, kind
):
    """AC1: the parallel queue refuses a held leaf whichever kind of WORK the
    entry asks for, not only the enum's default.

    This was parametrized over `list(QueueEntryKind)`, which asserted the
    exemption away: it demanded a refusal for `QueueEntryKind.STAGE` too, and a
    STAGE entry is the queued form of a single-stage start, which AC1's second
    sentence and out_of_scope entry 6 exempt by name. Holding it makes a
    criteria-less leaf unrepairable by the very stage that adds criteria, so the
    AC decides it and the parametrization is now `WORK_DISPATCH_KINDS`.
    `test_a_queued_single_stage_start_is_not_held_by_the_parallel_queue` covers
    the kind this one no longer claims.

    `QueueEntryKind.ORCHESTRATION` is the DEFAULT kind and the one
    `queue_admission` writes for every `start_orchestration` admission
    (`queue_admission.py:178`), so it is the queue's main work-driver entry. The
    hold is reachable on it because a piece becomes held while it waits: AC3
    exists precisely so a cleared piece can be marked conceptual again, and
    nothing refuses that for a ticket already in line. When its lane frees,
    `start_lane_head` takes the claim and `_start_entry_work` calls
    `dispatch_orchestration` on a piece that is not runnable.

    Parametrized over the whole enum rather than naming the kind, so a third
    request kind inherits the rule instead of having to remember it.
    """
    _, held, _ = plan
    entry = _queued_head(db_session, held, kind)

    refused = _claim_read(db_session, entry)

    db_session.refresh(entry)
    assert refused is True
    assert "criteria" in entry.failure_reason.lower()


def test_the_queue_does_not_refuse_a_runnable_head(db_session, plan):
    """The control: no hold, no recorded refusal, so the queue keeps working."""
    _, _, ready = plan
    entry = _queued_head(db_session, ready)

    refused = _claim_read(db_session, entry)

    db_session.refresh(entry)
    assert refused is False
    assert entry.failure_reason == ""


def test_the_queue_records_the_held_reason_once(db_session, plan):
    """`record_refusal` writes only when the reason changes, because the
    reconcile pass retries every idle lane every 30 seconds and every write
    takes SQLite's file lock. A hold re-stamped per pass is 90 writes a tick.
    """
    _, held, _ = plan
    entry = _queued_head(db_session, held)

    _claim_read(db_session, entry)
    db_session.refresh(entry)
    first_at = entry.last_failed_at

    _claim_read(db_session, entry)
    db_session.refresh(entry)

    assert entry.last_failed_at == first_at


# ---- the board's Start now: a structured outcome (AC1, AC11) ----------------


def test_start_ready_work_answers_with_the_hold_rather_than_a_collapsed_string(
    db_session, plan, queue
):
    """AC1/AC11: today's `dict[str, str]` collapses every `_dispatch` refusal to
    "refused — see the autopilot log", which destroys the reason the Start-now
    toast has to list. The outcome carries the code, its reason and its clear
    action, and the runnable sibling in the same call still queues.
    """
    initiative, held, ready = plan

    outcome = start_ready_work(db_session, initiative.id, [held.id, ready.id], actor="test")

    refusal = outcome[held.id]
    assert refusal.status is StartWorkStatus.REFUSED
    assert refusal.start_hold is not None
    assert refusal.start_hold.codes == [StartHoldCode.NO_CRITERIA]
    assert refusal.start_hold.clear_action is StartHoldClearAction.ADD_CRITERIA
    assert "criteria" in refusal.start_hold.reasons[StartHoldCode.NO_CRITERIA].lower()
    assert outcome[ready.id].status is StartWorkStatus.QUEUED
    assert outcome[ready.id].start_hold is None


def test_a_non_hold_refusal_carries_no_start_hold(db_session, plan, queue):
    """AC11 depends on telling the two apart: the board opens a clear action
    only for a `start_hold` outcome, so a "not in this plan" answer must not
    arrive carrying one, and must still say something.
    """
    initiative, _, _ = plan

    outcome = start_ready_work(db_session, initiative.id, ["not-a-ticket"], actor="test")

    assert outcome["not-a-ticket"].status is StartWorkStatus.NOT_IN_PLAN
    assert outcome["not-a-ticket"].start_hold is None
    assert outcome["not-a-ticket"].detail.strip()


def test_the_rest_start_work_response_carries_the_hold(client, db_session, plan, queue):
    """AC1: "with the REST response model ... migrated in the same change".

    A left-behind `response_model=dict[str, str]` stringifies the outcome, so
    the client receives `"status='refused' ..."` and AC11's toast has nothing to
    read. Asserted over HTTP because that coercion only happens there.
    """
    initiative, held, _ = plan

    res = client.post(f"/api/initiatives/{initiative.id}/work", json={"ticket_ids": [held.id]})

    assert res.status_code == 200, res.text
    body = res.json()[held.id]
    assert body["status"] == StartWorkStatus.REFUSED.value
    assert body["start_hold"]["codes"] == [StartHoldCode.NO_CRITERIA.value]
    assert body["start_hold"]["clear_action"] == StartHoldClearAction.ADD_CRITERIA.value
    assert body["start_hold"]["reasons"][StartHoldCode.NO_CRITERIA.value].strip()


# ---- the single-stage start is NOT held (AC1, out_of_scope) ----------------


def test_starting_one_stage_on_a_held_leaf_is_allowed(db_session, plan):
    """AC1: "Starting a single stage ... is NOT held, so the stage that adds the
    criteria stays reachable."

    This is the test a chokepoint implementation fails. Putting the hold where
    every start passes (`orchestration_callbacks.start_stage`, which is where
    `refuse_held_dispatch` sits for prerequisites) locks all 90 criteria-less
    tickets out of the spec stage that would repair them.
    """
    _, held, _ = plan
    callbacks = OrchestrationCallbackService(db_session)
    run = callbacks.start_orchestration_run(
        held, driver=OrchestrationDriver.EXTERNAL_MCP, profile_slug="default"
    )

    callbacks.start_stage(run, held, stage_key=held.workflow_stage_key)

    db_session.refresh(held)
    assert held.workflow_stage_status is StageStatus.RUNNING


def test_refuse_held_start_is_the_one_refusal_and_it_carries_the_hold(db_session, plan):
    """AC1: every path reports the same two facts.

    `StartHeld` carries the `StartHold` itself rather than a formatted
    sentence, so the autopilot event, the queue's `failure_reason`, the REST
    refusal and the Start-now outcome render one answer instead of four
    hand-written strings that drift apart.
    """
    _, held, ready = plan

    refuse_held_start(db_session, ready, driver="autopilot")

    with pytest.raises(StartHeld) as error:
        refuse_held_start(db_session, held, driver="autopilot")

    assert error.value.hold.codes == [StartHoldCode.NO_CRITERIA]
    assert error.value.hold.clear_action is StartHoldClearAction.ADD_CRITERIA
    assert "criteria" in str(error.value).lower()


def test_a_refused_dispatch_leaves_the_ticket_unblocked(db_session, plan, queue):
    """Binding decision 4: a hold is a refusal plus a history record. The 90
    tickets it fires on must not appear in the blocked column, in `blocked_on`
    or in the approval inbox.
    """
    initiative, held, _ = plan
    before = held.state

    start_ready_work(db_session, initiative.id, [held.id], actor="test")

    db_session.refresh(held)
    assert held.state is before
    assert held.state is not TicketState.BLOCKED
    assert held.block_kind is None
    assert held.blocking_issues == ""


def test_the_autopilot_records_the_hold_once_per_standing_reason(db_session, plan, queue):
    """`_record_once` exists because the autopilot retries every idle lane every
    30 seconds: lg-milestone-that-1420 was dispatched once a minute for hours.
    A hold re-stamped each tick is a write per held ticket per tick, saying
    nothing new.
    """
    initiative, held, _ = plan

    run_autopilot(db_session, initiative.id, now=NOW)
    first = _details(db_session, held)
    run_autopilot(db_session, initiative.id, now=utcnow())

    assert _details(db_session, held) == first
    assert len(first) <= 1


def test_a_queued_single_stage_start_is_not_held_by_the_parallel_queue(db_session, plan):
    """AC1: "Starting a single stage (loregarden_start_stage / begin_external_stage)
    is NOT held, so the stage that adds the criteria stays reachable."

    `QueueEntryKind.STAGE` is only ever written by `QueueAdmissionService.
    reserve_stage`, and its only two callers are single-stage starts:
    `work_admission.run_admitted` (which `operations.run_callbacks._start_stage`
    — the MCP `loregarden_start_stage` — goes through) and
    `api.tickets.start_run` (manual=true). When the pool is full `_reserve`
    parks that start as a waiting STAGE entry, so the stage the operator asked
    for reaches `refused_before_claim` on its way to a lane. Refusing it there
    is the chokepoint AC1 forbids: the 90 criteria-less tickets cannot be
    repaired by the spec stage that would add the criteria, because every start
    of that stage made while the pool is busy is refused forever (the entry
    keeps its place, and each reconcile pass re-refuses it).
    """
    _, held, _ = plan

    # The real producer: a single-stage start against a full pool.
    lanes = QueueLaneService(db_session)
    lanes.slots.initialize_slots()
    while claim_free_slot(db_session) is not None:
        pass
    reservation = QueueAdmissionService(db_session).reserve_stage(
        held, stage_key=held.workflow_stage_key
    )
    assert reservation.admitted is False, "pool should be full, so the start waits in a lane"
    entry = db_session.exec(select(QueuedRun).where(QueuedRun.ticket_id == held.id)).first()
    assert entry is not None and entry.entry_kind is QueueEntryKind.STAGE

    # Its lane frees: this is the moment `start_lane_head` asks whether the head
    # may be claimed, and the only moment a waiting entry is ever dispatched.
    lane = db_session.exec(
        select(AgentSlot).where(AgentSlot.slot_number == entry.slot_number)
    ).first()
    lane.is_available = True
    db_session.add(lane)
    db_session.commit()

    refused = _claim_read(db_session, entry, slot_number=entry.slot_number)

    db_session.refresh(entry)
    assert refused is False, (
        "a queued single-stage start must still reach its lane: "
        f"refused with {entry.failure_reason!r}"
    )


# ---- AC6: the MCP reply carries the structured outcome ----------------------


def test_the_mcp_start_initiative_work_reply_carries_the_hold(db_session, plan, queue):
    """AC6: `loregarden_start_initiative_work` is the transport an agent uses for
    the board's Start now, and it is the one surface AC4/AC5 do not cover.

    Weakness this kills: `_start_work`'s annotation could regress to
    `dict[str, str]` — or `operation_tools` could stringify the outcome on its
    way out — and every other test in this file would still pass, because they
    read the Python object (AC4) or the REST response (AC5). So this asserts on
    the tool's JSON TEXT, which is the only place that coercion is observable.

    The runnable sibling in the same call is the mutant killer twice over: a
    reply that carried `start_hold` on every entry, and one that refused every
    ticket, both pass "the held entry carries the hold".
    """
    initiative, held, ready = plan

    reply = json.loads(
        execute_tool(
            db_session,
            "loregarden_start_initiative_work",
            normalize_tool_arguments(
                "loregarden_start_initiative_work",
                {"initiative_id": initiative.external_id, "ticket_ids": [held.id, ready.id]},
            ),
        )
    )

    refusal = reply[held.id]
    assert refusal["status"] == StartWorkStatus.REFUSED.value
    assert refusal["start_hold"]["codes"] == [StartHoldCode.NO_CRITERIA.value]
    assert refusal["start_hold"]["clear_action"] == StartHoldClearAction.ADD_CRITERIA.value
    assert refusal["start_hold"]["reasons"][StartHoldCode.NO_CRITERIA.value].strip()
    # The control: the sibling is queued and carries no hold, so neither
    # "refuse everything" nor "attach a hold to everything" passes.
    assert reply[ready.id]["status"] == StartWorkStatus.QUEUED.value
    assert reply[ready.id]["start_hold"] is None


# ---- AC9: the MCP single-stage entry point is NOT held ----------------------


def test_the_mcp_start_stage_tool_is_not_held_on_a_held_leaf(db_session, plan):
    """AC9: `loregarden_start_stage` -> `operations.run_callbacks._start_stage`.

    Weakness this kills: `test_starting_one_stage_on_a_held_leaf_is_allowed`
    reaches `OrchestrationCallbackService.start_stage`, one layer BELOW the
    named entry point. A `refuse_held_start` added to `_start_stage` (the
    obvious place, since it sits beside `admit_named_start` and `run_admitted`,
    which is where `start_orchestration`'s hold lives) passes that test and
    locks every criteria-less leaf out of the stage that would add criteria.
    Asserted end to end over `execute_tool`, so the refusal has nowhere to hide.
    """
    _, held, _ = plan
    QueueLaneService(db_session).slots.initialize_slots()
    run = OrchestrationCallbackService(db_session).start_orchestration_run(
        held, driver=OrchestrationDriver.EXTERNAL_MCP, profile_slug="default"
    )

    reply = json.loads(
        execute_tool(
            db_session,
            "loregarden_start_stage",
            normalize_tool_arguments(
                "loregarden_start_stage",
                {"run_id": run.id, "stage_key": held.workflow_stage_key},
            ),
        )
    )

    assert reply["ok"] is True
    assert reply["stage_key"] == held.workflow_stage_key
    db_session.refresh(held)
    assert held.workflow_stage_status is StageStatus.RUNNING


# ---- AC10: begin_external_stage is NOT held, and its run can be opened ------


@pytest.fixture(name="external_run")
def external_run_fixture(db_session: Session, plan, tmp_path):
    """The held leaf with a repository on disk and an open external run.

    The repository is the only part of this path that is not about the hold:
    checking a stage out renders its prompt against the ticket's worktree, and
    `workspaces` points at a `/tmp` path that does not exist. Shared by the AC10
    second half and the AC12 reproduction so the two act on identically built
    state and differ only in what AC12 then crosses.
    """
    _, held, _ = plan
    workspace = db_session.get(Workspace, held.workspace_id)
    workspace.repo_path = str(make_repo(tmp_path / "held-leaf-repo", name="held-leaf"))
    db_session.add(workspace)
    db_session.commit()
    run = start_external_orchestration(db_session, held, harness=ExternalHarness.CLAUDE_CODE)
    return held, run


def test_the_external_harness_start_opens_a_run_for_a_held_leaf(db_session, plan):
    """AC10, first half: `_start_orchestration`'s external arm is not refused.

    Weakness this kills: the external arm returns via
    `start_external_orchestration` BEFORE `start_orchestration_admitted`, which
    is where `refuse_held_start` lives. An implementer reading AC2 ("start
    orchestration refuses a held leaf") can close that gap by hoisting the
    refusal above the `external_harness` branch — and no other test in this file
    notices, because they all drive the builtin arm. Hoisting it makes AC1's
    `begin_external_stage` exemption unreachable: that call REQUIRES an
    orchestration run, and this is the only path that opens one for a held
    ticket.
    """
    _, held, _ = plan
    _assert_fixture_row_isolated(db_session, held)

    view = json.loads(
        execute_tool(
            db_session,
            "loregarden_start_orchestration",
            normalize_tool_arguments(
                "loregarden_start_orchestration",
                {"ticket_id": held.external_id, "external_harness": "claude_code"},
            ),
        )
    )

    run = db_session.get(OrchestrationRun, view["id"])
    assert run is not None
    assert run.ticket_id == held.id
    assert run.external_harness is ExternalHarness.CLAUDE_CODE


def test_begin_external_stage_hands_out_the_stage_that_would_add_the_criteria(
    db_session, external_run
):
    """AC10, second half: `external_harness.begin_external_stage` is not held.

    Weakness this kills: a hold placed in `begin_external_stage` (or in
    `_begin_external_stage`, beside the `refuse_held_dispatch` already there for
    prerequisites) is invisible to every other test here — the single-stage
    tests go through `OrchestrationCallbackService.start_stage` and the queue,
    never through the external protocol. The assertion is that the view names
    the asked-for stage and carries a run to execute, not merely that nothing
    raised: `_begin_external_stage` answers a refusal by RETURNING a view whose
    `message` explains it and whose `runs` are empty, so "it did not raise" is
    passed by a hold too.

    The stage is named explicitly because the unnamed arm goes through
    `before_next_stage`, which answers with `ticket.blocking_issues` rather than
    a stage view.
    """
    held, run = external_run
    _assert_fixture_row_isolated(db_session, held)

    view = begin_external_stage(db_session, run, stage_key=CRITERIA_STAGE_KEY)

    assert view.stage_key == CRITERIA_STAGE_KEY
    assert view.runs, f"the harness got no run to execute: {view.message!r}"
    assert "criteria" not in (view.message or "").lower()


# ---- AC12: the crossed row that produced the message, deterministically -----


def _cross(session: Session, held: Ticket, *, child: bool, blocked: bool) -> None:
    """Make the held leaf the row a crossed read would hand back.

    Three facts, each written here and nowhere in the `plan` fixture: a child
    (so `_aggregator_view` does not return None), `BLOCKED` with a stage still
    RUNNING on the stage being asked for (so it takes the held-open arm at
    `external_harness.py:548` instead of being finalized, which clears the note
    on the way past), and UI text in `blocking_issues`, which that arm returns
    verbatim as the view's `message`. A row crossed in mid-run is exactly a row
    whose own stage is RUNNING, and naming the asked-for stage keeps the two
    controls below on the ordinary checkout path rather than on "cannot advance
    past a running stage", which is a different refusal.
    """
    if child:
        _item(
            session,
            session.get(Workspace, held.workspace_id),
            held,
            f"crossed-child-{held.external_id}",
            state=TicketState.DONE,
        )
    if blocked:
        held.state = TicketState.BLOCKED
        held.state_locked = True
        held.workflow_stage_key = CRITERIA_STAGE_KEY
        held.workflow_stage_status = StageStatus.RUNNING
    held.blocking_issues = CROSSED_MESSAGE
    session.add(held)
    session.commit()


def test_a_crossed_row_is_what_makes_the_external_checkout_say_no_criteria(
    db_session, external_run
):
    """AC12(a) and (b): the producer of `CROSSED_MESSAGE`, named and reproduced
    with no concurrency at all.

    `_aggregator_view` (services/external_harness.py:548) is the one line that
    can put arbitrary text in this view's `message`, and the view it builds
    carries no `stage_name`, no `runs` and `parallel=False` — the exact shape
    lg-work-model-3023 captured, `stage_shape` included, because
    `begin_external_stage` stamps that last on any view with a `stage_key`. The
    sibling candidate, the `before_next_stage` arm at :593, is ruled out twice
    over: it needs a falsy `stage_key` these tests never pass, and it returns
    BEFORE `stage_shape` is stamped, so its view could not have carried one.

    Weakness this kills: without it, the only evidence for what produced that
    message is one unreproduced failure under load, and "flaky" is the reading
    every later reader reaches for. With it, the message has exactly one cause
    on record — a ticket row carrying three facts the `plan` fixture never
    writes — which is precisely what `_assert_fixture_row_isolated` now checks
    for in the two AC10 tests. If a later change gives that message a SECOND
    producer, this test still passes and those guards go stale, so the pair is
    read together.
    """
    held, run = external_run
    _cross(db_session, held, child=True, blocked=True)

    view = begin_external_stage(db_session, run, stage_key=CRITERIA_STAGE_KEY)

    assert view.message == CROSSED_MESSAGE
    assert view.runs == [], "the crossed row refuses the checkout the AC10 exemption requires"
    # The whole captured shape, not just the message: a different arm answering
    # with the same text would be a different defect.
    assert view.stage_key == CRITERIA_STAGE_KEY
    assert view.stage_name == ""
    assert view.parallel is False
    assert view.stage_shape.startswith(f"{CRITERIA_STAGE_KEY}:")


def test_the_crossed_text_alone_does_not_refuse_the_checkout(db_session, external_run):
    """AC12(a), control 1: `blocking_issues` is not read on the leaf path.

    Weakness this kills: "the message came from blocking_issues" is only half an
    explanation, and a guard built on that half would assert the wrong fact. A
    held LEAF carrying the same text is still handed its stage, because
    `_aggregator_view` returns None for a ticket with no children — so the
    crossed child is load-bearing, and the AC10 guard has to check for it.
    """
    held, run = external_run
    _cross(db_session, held, child=False, blocked=True)

    view = begin_external_stage(db_session, run, stage_key=CRITERIA_STAGE_KEY)

    assert view.runs, f"the harness got no run to execute: {view.message!r}"
    assert view.message != CROSSED_MESSAGE


def test_a_crossed_child_without_the_block_does_not_carry_the_text(db_session, external_run):
    """AC12(a), control 2: the BLOCKED state is load-bearing too.

    Weakness this kills: an implementer closing AC12 could assert only "a child
    crossed in", and a parent that is NOT blocked takes a different arm of
    `_aggregator_view` entirely — it reports the aggregator rule or its finish,
    never the ticket's own `blocking_issues`. Both facts are needed, so the
    isolation guard asserts both.
    """
    held, run = external_run
    _cross(db_session, held, child=True, blocked=False)

    view = begin_external_stage(db_session, run, stage_key=CRITERIA_STAGE_KEY)

    assert view.message != CROSSED_MESSAGE
