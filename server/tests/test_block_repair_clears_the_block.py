"""A repair turn that passes clears the block it was armed for (lg-carry-product-3308).

The control plane arms the repair turn itself (`block_repair.offer_repair`), so a
clean pass from that turn is the control plane's own evidence that the block is
gone. Four things should follow and three did not: the stage's dispatch budget
survived the pass, the cards the block raised stayed pending in the inbox, and a
parent held open only by this child waited for the periodic reconcile sweep.

Cases C1-C9 and C11 of artifact 1fd72d91-d050-4682-b177-3271958b9f18. Each test
names the criterion it pins and, where an assertion is one a wrong implementation
could still satisfy, the mutation it exists to kill.

Every observation this suite makes about the repair turn is taken **inside** the
`after` hook, at the moment that run's settlement returns, not at the end of the
drive. Two different readings proved that necessary: the orchestrator's own read
path reconciles ancestors on a state change (so a parent check made at the end
passes either way), and a ticket that reaches `done` has its cards closed by the
closed-ticket closer with `resolved_by = closed-with-ticket` (so a card check
made at the end reads closed for the wrong reason).
"""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.agents.registry import REPAIR_AGENT_ID
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    Artifact,
    ArtifactKind,
    BlockKind,
    OrchestratorDecision,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkItemType,
)
from loregarden.services.block_repair import repair_already_spent
from loregarden.services.builtin_orchestrator import BuiltinOrchestrator
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_profile import OrchestrationProfile
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.repair_brief import arm_repair_turn
from loregarden.services.stages.stage_retry_budget import (
    blocked_on_stage_retry_budget,
    count_stage_dispatches,
    record_stage_retry_block,
)
from loregarden.services.stale_stage_cards import SUPERSEDED_BY
from loregarden.services.tickets.ticket_rollup import BLOCKED_UNDER_NOTE, reconcile_parent
from loregarden.services.workflow_service import (
    resolve_ticket_stages,
    resolve_ticket_transitions,
    workflow_instance_for,
)
from loregarden.services.workflow_state import parse_stage_map
from sqlmodel import Session, select
from tests.history_helpers import decision_kinds
from tests.test_block_repair import (  # noqa: F401 — fixtures used by name
    IMPLEMENT,
    REVIEW,
    REVIEWER,
    WORKER,
    ticket_fixture,
)

BLOCK_TEXT = "the block text"
PROFILE = "repair-clears-test"


def _report(
    status: str,
    *,
    kind: str | None = None,
    options: list[str] | None = None,
    unmet: list[str] | None = None,
    reroute_to_stage: str | None = None,
    context: str = BLOCK_TEXT,
) -> str:
    payload: dict = {"status": status, "confidence": 0.9, "reroute_context": context}
    if kind:
        payload["blocked_kind"] = kind
    if options:
        payload["options"] = options
    if unmet:
        payload["unmet_criteria"] = unmet
    if reroute_to_stage:
        payload["reroute_to_stage"] = reroute_to_stage
    return f"<<<LOREGARDEN_STAGE_REPORT>>>\n{json.dumps(payload)}\n<<<END_STAGE_REPORT>>>\n"


Outcome = tuple[RunStatus, str, str]

#: The worker's `blocked` report that arms the repair turn in every case here.
WORKER_BLOCKS: Outcome = (RunStatus.SUCCEEDED, _report("blocked", kind="work"), "")
#: The repair turn's clean pass: status pass, no unmet criteria, no blocked_kind.
REPAIR_PASSES: Outcome = (RunStatus.SUCCEEDED, _report("pass"), "")


def _script(
    monkeypatch,
    outcomes: dict[str, Outcome | list[Outcome]],
    *,
    after=None,
) -> list[str]:
    """Fake the executor, as `test_block_repair._script` does, plus an `after`
    hook called with each run once the control plane has settled it."""
    dispatched: list[str] = []
    queues: dict[str, list[Outcome]] = {
        agent: list(o) if isinstance(o, list) else [o] for agent, o in outcomes.items()
    }
    queues.setdefault(REVIEWER, [(RunStatus.SUCCEEDED, _report("pass"), "")])

    def fake_execute(self, run: AgentRun, worker_ticket: Ticket, **kwargs):
        dispatched.append(run.agent_id)
        queue = queues[run.agent_id]
        status, stdout, stderr = queue.pop(0) if len(queue) > 1 else queue[0]
        settled = OrchestrationService(self.session).complete_run(
            run, status=status, stdout=stdout, stderr=stderr
        )
        if after is not None:
            after(run)
        return settled

    monkeypatch.setattr(CliAgentExecutor, "execute", fake_execute)
    return dispatched


def _drive(session: Session, ticket: Ticket, *, max_stages: int = 20):
    return BuiltinOrchestrator(session).execute(
        ticket, OrchestrationProfile(slug=PROFILE), max_stages=max_stages
    )


def _stage_status(session: Session, ticket: Ticket, stage_key: str) -> StageStatus | None:
    instance = workflow_instance_for(session, ticket.id)
    assert instance is not None
    _, stages = resolve_ticket_stages(session, ticket)
    return parse_stage_map(instance, stages).get(stage_key)


def _requeue_artifacts(session: Session, ticket: Ticket, stage_key: str) -> list[Artifact]:
    return list(
        session.exec(
            select(Artifact).where(
                Artifact.ticket_id == ticket.id,
                Artifact.kind == ArtifactKind.CONTEXT,
                Artifact.title == f"Requeued — {stage_key}",
            )
        ).all()
    )


# ---------------------------------------------------------------- C1 and C2


def test_a_passing_repair_leaves_the_ticket_carrying_no_block(db_session, ticket, monkeypatch):
    """C1. Every place the block was recorded reads clear, and the stage is not
    handed a second repair turn on the way.

    The last two assertions are the trap: `requeue.requeue_stage` would satisfy
    the first four and *also* write the `Requeued — <stage>` artifact that is
    `repair_already_spent`'s only cutoff, so the stage would get another repair
    turn the next time it blocked.
    """
    dispatched = _script(monkeypatch, {WORKER: WORKER_BLOCKS, REPAIR_AGENT_ID: REPAIR_PASSES})

    _drive(db_session, ticket)

    db_session.refresh(ticket)
    assert dispatched == [WORKER, REPAIR_AGENT_ID, REVIEWER]
    assert ticket.blocking_issues == ""
    assert ticket.block_kind is None
    assert ticket.state is not TicketState.BLOCKED
    assert _stage_status(db_session, ticket, IMPLEMENT) is not StageStatus.BLOCKED
    assert _requeue_artifacts(db_session, ticket, IMPLEMENT) == []
    assert repair_already_spent(db_session, ticket, IMPLEMENT) is True


def test_the_passing_repair_hands_the_stage_its_dispatch_budget_back(
    db_session, ticket, monkeypatch
):
    """C2. The circuit-breaker markers do not survive the pass.

    The breaker's own mark is seeded at the block, because that is the state
    AC1 exists to end: a stage that spent its budget, blocked on the breaker,
    took its repair turn and passed. Without the seed `clear_stage_retry_block`
    has nothing to remove and `blocked_on_stage_retry_budget` already answers
    False, for a reason that has nothing to do with this change.

    Kills the `refund_stage_dispatch_budget` mutation: refunding the one
    dispatch the repair turn itself charged leaves the count at 1, not 0, so
    the stage is a single attempt from the breaker again.
    """
    seen: dict = {}

    def after(run: AgentRun) -> None:
        if run.agent_id == WORKER:
            record_stage_retry_block(db_session, ticket.id, IMPLEMENT)
        if run.agent_id == REPAIR_AGENT_ID:
            db_session.refresh(ticket)
            seen["dispatches"] = count_stage_dispatches(db_session, ticket.id, IMPLEMENT)
            seen["breaker"] = blocked_on_stage_retry_budget(db_session, ticket, IMPLEMENT)
            seen["stage"] = _stage_status(db_session, ticket, IMPLEMENT)

    _script(monkeypatch, {WORKER: WORKER_BLOCKS, REPAIR_AGENT_ID: REPAIR_PASSES}, after=after)

    _drive(db_session, ticket)

    assert seen, "the repair turn never ran, so this test checked nothing"
    assert seen["dispatches"] == 0
    assert seen["breaker"] is False
    # Reached without `requeue.requeue_stage`: it would have left the stage
    # PENDING — re-running the stage that just passed — and written the artifact.
    assert seen["stage"] is StageStatus.DONE
    assert _requeue_artifacts(db_session, ticket, IMPLEMENT) == []


def test_the_budget_refresh_is_keyed_on_the_repair_agent_not_on_every_pass(
    db_session, ticket, monkeypatch
):
    """C11. An ordinary worker's pass is not a repair, and must not re-arm the
    breaker's memory of the attempts the stage has spent.

    Kills the widest mutation of C2: clearing the dispatch markers on every
    clean exit, which passes C1 and C2 and quietly removes the circuit breaker.
    """
    _script(monkeypatch, {WORKER: (RunStatus.SUCCEEDED, _report("pass"), "")})

    _drive(db_session, ticket)

    db_session.refresh(ticket)
    assert ticket.state is not TicketState.BLOCKED
    assert count_stage_dispatches(db_session, ticket.id, IMPLEMENT) == 1


# ------------------------------------------------------------------- C3


NON_PASS_REPORTS: list[tuple[str, Outcome]] = [
    ("fail", (RunStatus.SUCCEEDED, _report("fail", reroute_to_stage=IMPLEMENT), "")),
    (
        "needs_rework",
        (RunStatus.SUCCEEDED, _report("needs_rework", reroute_to_stage=IMPLEMENT), ""),
    ),
    ("blocked_with_a_kind", (RunStatus.SUCCEEDED, _report("blocked", kind="work"), "")),
    ("pass_with_unmet_criteria", (RunStatus.SUCCEEDED, _report("pass", unmet=["AC2"]), "")),
    ("pass_with_a_blocked_kind", (RunStatus.SUCCEEDED, _report("pass", kind="work"), "")),
]


@pytest.mark.parametrize(
    ("shape", "outcome"), NON_PASS_REPORTS, ids=[shape for shape, _ in NON_PASS_REPORTS]
)
def test_a_repair_report_that_is_not_a_clean_pass_settles_no_block(
    db_session, ticket, monkeypatch, shape: str, outcome: Outcome
):
    """C3. One test over the whole class, so a sixth shape of non-pass report
    fails it too — not five tests over the five shapes anyone listed.

    What is asserted is that the repair-pass settlement *did not run*: the
    stage's dispatch budget is still spent, the breaker's mark is still there,
    the card the block raised is still pending, and no `repaired` decision was
    recorded. Those five readings are the four writes C1/C2/C4 ask for, read
    back as absent.

    `blocking_issues` itself is deliberately not read, and the criterion no
    longer asks for it: measured at this commit, the field is not what the block
    left it for any of the five shapes, because every finished run settles. A
    fail/needs_rework reroutes (and `workflow_routing.apply_stage_route` clears
    the field), a `blocked` report replaces the block text with the repair
    agent's own account of why it could not fix it, and both pass shapes reach
    `_advance_clean_exit`, which clears the field at run_completion.py:452
    before `_note_repair_if_it_was_one` is ever consulted — `unmet_criteria` is
    parsed apart from the verdict, and `derive_verdict` drops `blocked_kind` for
    any status that is not BLOCKED. What settles a block is therefore read where
    it is recorded, not in the prose field.

    `pass_with_unmet_criteria` and `pass_with_a_blocked_kind` are the two shapes
    that reach `_note_repair_if_it_was_one` today: its gate reads only the agent
    id and that a report exists, so either one clears `block_kind` and records a
    `repaired` decision over a block nobody repaired.
    """
    seen: dict = {}

    def after(run: AgentRun) -> None:
        if run.agent_id == WORKER and "card" not in seen:
            record_stage_retry_block(db_session, ticket.id, IMPLEMENT)
            seen["card"] = _card(
                db_session,
                ticket,
                kind=ApprovalKind.BLOCK_DECISION,
                stage_key=IMPLEMENT,
                title="Decision needed — implement",
            )
        if run.agent_id == REPAIR_AGENT_ID and "dispatches" not in seen:
            db_session.refresh(ticket)
            db_session.refresh(seen["card"])
            seen["dispatches"] = count_stage_dispatches(db_session, ticket.id, IMPLEMENT)
            seen["breaker"] = blocked_on_stage_retry_budget(db_session, ticket, IMPLEMENT)
            seen["card_status"] = seen["card"].status
            seen["card_resolved_by"] = seen["card"].resolved_by
            seen["decisions"] = decision_kinds(db_session, ticket.id)

    _script(monkeypatch, {WORKER: WORKER_BLOCKS, REPAIR_AGENT_ID: outcome}, after=after)

    _drive(db_session, ticket)

    assert "dispatches" in seen, "the repair turn never ran, so this test checked nothing"
    assert seen["dispatches"] >= 2, "the stage's spent dispatches were handed back"
    assert seen["breaker"] is True, "the breaker's own mark was cleared"
    assert seen["card_status"] is ApprovalStatus.PENDING
    assert seen["card_resolved_by"] != SUPERSEDED_BY
    assert "repaired" not in seen["decisions"]


# ------------------------------------------------------------------- C4


def _card(
    session: Session,
    ticket: Ticket,
    *,
    kind: ApprovalKind,
    stage_key: str,
    title: str,
) -> Approval:
    approval = Approval(
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        kind=kind,
        title=title,
        stage_key=stage_key,
        status=ApprovalStatus.PENDING,
    )
    session.add(approval)
    session.commit()
    session.refresh(approval)
    return approval


def test_the_cards_the_cleared_block_raised_close_in_the_same_turn(db_session, ticket, monkeypatch):
    """C4. The decision card asking about the block, and the pause standing on
    the blocked stage, both close as superseded; a decision on another stage is
    untouched — lg-code-knowledge-1342's exemption.

    `resolved_by` is asserted, not just the status: a card closed as IGNORED
    with some other `resolved_by` reads in the inbox exactly like one a person
    dismissed, which is the reader lg-carry-product-3304 was fixed for. Read in
    the hook because a ticket that goes on to reach `done` has its cards closed
    by the closed-ticket closer with `resolved_by = closed-with-ticket`, which
    would satisfy a status-only assertion made after the drive.
    """
    cards: dict[str, Approval] = {}
    seen: dict = {}

    def after(run: AgentRun) -> None:
        if run.agent_id == WORKER and not cards:
            cards["decision"] = _card(
                db_session,
                ticket,
                kind=ApprovalKind.BLOCK_DECISION,
                stage_key=IMPLEMENT,
                title="Decision needed — implement",
            )
            cards["pause"] = _card(
                db_session,
                ticket,
                kind=ApprovalKind.REWORK_PAUSE,
                stage_key=IMPLEMENT,
                title="Rework paused — implement",
            )
            cards["elsewhere"] = _card(
                db_session,
                ticket,
                kind=ApprovalKind.BLOCK_DECISION,
                stage_key=REVIEW,
                title="Decision needed — review",
            )
        if run.agent_id == REPAIR_AGENT_ID and not seen:
            for name, card in cards.items():
                db_session.refresh(card)
                seen[name] = (card.status, card.resolved_by)

    _script(monkeypatch, {WORKER: WORKER_BLOCKS, REPAIR_AGENT_ID: REPAIR_PASSES}, after=after)

    _drive(db_session, ticket)

    assert seen, "the repair turn never ran, so no card was ever read"
    for name in ("decision", "pause"):
        assert seen[name] == (ApprovalStatus.IGNORED, SUPERSEDED_BY), name
    assert seen["elsewhere"][0] is ApprovalStatus.PENDING


def test_an_ordinary_pass_that_cleared_no_block_closes_nobody_s_card(
    db_session, ticket, monkeypatch
):
    """Break pass, C4's counterpart to C11. Kills the widest mutation of C4:
    calling `close_decided_block_cards` from `_advance_clean_exit` itself rather
    than from the repair arm, which passes C4 and quietly answers a decision
    card on a stage whose block nobody repaired.

    The ticket here never blocks, so no block's cards exist to be the ones a
    clear raised; a card standing on another stage must still be standing when
    the worker's own clean exit settles. Read in the hook at that settlement,
    not after the drive: a ticket that goes on to reach `done` has its cards
    closed by the closed-ticket closer, which would redden this for a reason
    that is not the mutation.
    """
    card = _card(
        db_session,
        ticket,
        kind=ApprovalKind.BLOCK_DECISION,
        stage_key=REVIEW,
        title="Decision needed — review",
    )
    seen: dict = {}

    def after(run: AgentRun) -> None:
        if run.agent_id == WORKER and not seen:
            db_session.refresh(card)
            seen["elsewhere"] = (card.status, card.resolved_by)

    _script(monkeypatch, {WORKER: (RunStatus.SUCCEEDED, _report("pass"), "")}, after=after)

    _drive(db_session, ticket)

    assert seen, "the worker's pass never settled, so the card was never read"
    assert seen["elsewhere"][0] is ApprovalStatus.PENDING
    assert seen["elsewhere"][1] != SUPERSEDED_BY


# --------------------------------------------------------------- C5, C8, C9


@pytest.fixture(name="parent")
def parent_fixture(db_session: Session, ticket: Ticket) -> Ticket:
    """A parent of this ticket, with no state of its own yet."""
    parent = Ticket(
        external_id=f"repair-parent-{uuid4()}",
        workspace_id=ticket.workspace_id,
        title="Holds the child",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.FEATURE,
    )
    db_session.add(parent)
    db_session.commit()
    db_session.refresh(parent)
    ticket.parent_ticket_id = parent.id
    db_session.add(ticket)
    db_session.commit()
    return parent


def _blocked_sibling(db_session: Session, parent: Ticket) -> Ticket:
    sibling = Ticket(
        external_id=f"repair-sibling-{uuid4()}",
        workspace_id=parent.workspace_id,
        title="Still blocked",
        state=TicketState.BLOCKED,
        work_item_type=WorkItemType.TASK,
        block_kind=BlockKind.WORK,
        blocking_issues="the sibling's own block, which no repair turn touched",
    )
    db_session.add(sibling)
    db_session.commit()
    db_session.refresh(sibling)
    sibling.parent_ticket_id = parent.id
    db_session.add(sibling)
    db_session.commit()
    return sibling


def _hold_the_parent_open(db_session: Session, ticket: Ticket, parent: Ticket) -> None:
    """Leave the parent in the state the live rollup leaves it at a block.

    The window is real and narrow: the child is BLOCKED when `settle_block`
    runs, a read path reconciles the parent to BLOCKED with the rollup's own
    `Blocked under it:` note, and then `offer_repair` re-arms the stage — which
    makes the child in_progress again (`_derive_ticket_state` at
    workflow_state.py:217) with nothing reconciling the parent back. So the note
    is written here through `reconcile_parent` itself, against the child
    momentarily restored to the state it was in when the block landed, rather
    than hand-written — a hand-written note would be this test agreeing with
    itself about a format the rollup owns.
    """
    db_session.refresh(ticket)
    was = (ticket.state, ticket.block_kind)
    ticket.state = TicketState.BLOCKED
    ticket.block_kind = BlockKind.WORK
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(parent)
    reconcile_parent(db_session, parent)
    db_session.add(parent)
    db_session.commit()
    ticket.state, ticket.block_kind = was
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(parent)


def test_the_parent_the_cleared_child_held_open_is_cleared_in_the_same_call(
    db_session, ticket, parent, monkeypatch
):
    """C5/C8. The parent is clear by the time the repair run's settlement
    returns — no reconciliation sweep is run anywhere in this test.

    Read inside the hook rather than after the drive, because the orchestrator's
    own read path (`orchestration_workflow.reconcile_ticket`) reconciles
    ancestors on any state change: a check made at the end of the drive passes
    whether or not the repair branch reconciled anything, which is the mutation
    this placement kills.
    """
    seen: dict = {}

    def after(run: AgentRun) -> None:
        if run.agent_id == WORKER and "held" not in seen:
            _hold_the_parent_open(db_session, ticket, parent)
            seen["held"] = (parent.state, parent.blocking_issues, parent.block_kind)
        if run.agent_id == REPAIR_AGENT_ID and "after_repair" not in seen:
            db_session.refresh(parent)
            seen["after_repair"] = (parent.state, parent.blocking_issues)

    _script(monkeypatch, {WORKER: WORKER_BLOCKS, REPAIR_AGENT_ID: REPAIR_PASSES}, after=after)

    _drive(db_session, ticket)

    assert "held" in seen, "the parent was never held open, so nothing was proven"
    held_state, held_note, held_kind = seen["held"]
    assert held_state is TicketState.BLOCKED
    assert held_note.startswith(BLOCKED_UNDER_NOTE)
    assert ticket.external_id in held_note
    assert held_kind is BlockKind.TICKETS
    state, note = seen["after_repair"]
    assert note == ""
    assert state is not TicketState.BLOCKED


def test_a_parent_with_a_second_blocked_child_keeps_its_block_and_names_that_child(
    db_session, ticket, parent, monkeypatch
):
    """C9. The note is rewritten rather than emptied: the parent is still
    blocked, and says which child by name.

    Kills the mutation that empties the parent's note whenever any child is
    repaired — which passes C5 and leaves an operator reading a parent blocked
    for no stated reason, the exact state `_note_deferred_children` exists for.
    """
    sibling = _blocked_sibling(db_session, parent)
    seen: dict = {}

    def after(run: AgentRun) -> None:
        if run.agent_id == WORKER and "held" not in seen:
            _hold_the_parent_open(db_session, ticket, parent)
            seen["held"] = parent.blocking_issues
        if run.agent_id == REPAIR_AGENT_ID and "after_repair" not in seen:
            db_session.refresh(parent)
            seen["after_repair"] = (parent.state, parent.blocking_issues)

    _script(monkeypatch, {WORKER: WORKER_BLOCKS, REPAIR_AGENT_ID: REPAIR_PASSES}, after=after)

    _drive(db_session, ticket)

    assert "held" in seen and sibling.external_id in seen["held"]
    assert ticket.external_id in seen["held"]
    state, note = seen["after_repair"]
    assert state is TicketState.BLOCKED
    assert sibling.external_id in note
    assert ticket.external_id not in note


# ------------------------------------------------------------------ C10


def _arm_a_repair_turn(session: Session, ticket: Ticket, *, brief: str) -> None:
    """Arm `implement` for a repair turn the way an armer does, with no block.

    `arm_repair_turn` is the one way to pin the repair agent, and all three
    armers reach it — `block_repair.offer_repair` behind a classified block,
    `landing._offer_landing_repair` and `ci_autofix_dispatch.dispatch_ci_fix`
    behind none. Arming it here with no block classified first is the landing
    resolver's own shape: the turn is dispatched as an ordinary stage run, so
    its pass reaches `_advance_clean_exit` and the repair arm at the end of it.
    """
    instance = workflow_instance_for(session, ticket.id)
    assert instance is not None
    _, stages = resolve_ticket_stages(session, ticket)
    arm_repair_turn(
        session,
        ticket,
        instance,
        stages,
        resolve_ticket_transitions(session, ticket),
        stage_key=IMPLEMENT,
        brief=brief,
    )
    session.add(ticket)
    session.add(instance)
    session.commit()


def _spend_the_stages_budget(session: Session, ticket: Ticket) -> None:
    session.add(ticket)
    record_stage_retry_block(session, ticket.id, IMPLEMENT)
    session.commit()


def test_a_repair_pass_behind_no_block_settles_nothing(db_session, ticket, monkeypatch):
    """C10. A repair turn armed where no block was classified is not answering
    one, so its clean pass settles nothing: no `repaired` decision, no budget
    refresh, no card closed.

    This is the landing resolver's turn (`landing._offer_landing_repair` arms
    the same pin through the same `arm_repair_turn`, *instead* of blocking) and
    the CI-fix dispatch's. Over the live database 31 of 118 `repaired`
    decisions follow no classified block, which is what the gate reading four
    properties of the answer and none of the condition produces.

    Kills every mutation of the gate that reads the report alone: the report
    here is the same clean pass C1 settles on, from the same agent, and the only
    thing that differs is that no block was ever classified on the stage.
    """
    _arm_a_repair_turn(db_session, ticket, brief="the land refused; fix the fix-coverage record")
    _spend_the_stages_budget(db_session, ticket)
    card = _card(
        db_session,
        ticket,
        kind=ApprovalKind.BLOCK_DECISION,
        stage_key=IMPLEMENT,
        title="Decision needed — implement",
    )
    seen: dict = {}

    def after(run: AgentRun) -> None:
        if run.agent_id == REPAIR_AGENT_ID and not seen:
            db_session.refresh(ticket)
            db_session.refresh(card)
            seen["decisions"] = decision_kinds(db_session, ticket.id)
            seen["dispatches"] = count_stage_dispatches(db_session, ticket.id, IMPLEMENT)
            seen["breaker"] = blocked_on_stage_retry_budget(db_session, ticket, IMPLEMENT)
            seen["card"] = (card.status, card.resolved_by)

    dispatched = _script(monkeypatch, {REPAIR_AGENT_ID: REPAIR_PASSES}, after=after)

    _drive(db_session, ticket)

    assert REPAIR_AGENT_ID in dispatched, "the armed repair turn never ran"
    assert seen, "the repair turn never settled, so this test checked nothing"
    assert "classified_block" not in seen["decisions"], "the fixture blocked the stage after all"
    assert "repaired" not in seen["decisions"], "a pass behind no block recorded a repair"
    assert seen["dispatches"] >= 1, "the stage's dispatch markers were handed back"
    assert seen["breaker"] is True, "the breaker's own mark was cleared"
    assert seen["card"][0] is ApprovalStatus.PENDING
    assert seen["card"][1] != SUPERSEDED_BY


def test_a_block_classified_on_another_stage_does_not_make_this_pass_a_repair(
    db_session, ticket, monkeypatch
):
    """C10. Kills the mutation that drops `stage_key` from the gate's read and
    accepts any classified block anywhere on the ticket: the block here stands
    on `review`, and the repair turn passed on `implement`."""
    record_orchestrator_decision(
        db_session,
        ticket,
        decision=OrchestratorDecision.CLASSIFIED_BLOCK,
        stage_key=REVIEW,
        reason="seeded: a block on the stage the repair turn did not run on",
    )
    db_session.commit()
    _arm_a_repair_turn(db_session, ticket, brief="the land refused on the review stage's work")
    seen: dict = {}

    def after(run: AgentRun) -> None:
        if run.agent_id == REPAIR_AGENT_ID and not seen:
            seen["decisions"] = decision_kinds(db_session, ticket.id)

    _script(monkeypatch, {REPAIR_AGENT_ID: REPAIR_PASSES}, after=after)

    _drive(db_session, ticket)

    assert seen, "the repair turn never settled, so this test checked nothing"
    assert "repaired" not in seen["decisions"]


def test_a_second_repair_pass_after_the_block_was_settled_settles_nothing(
    db_session, ticket, monkeypatch
):
    """C10. The gate reads whether the stage has an *outstanding* classified
    block, not whether it ever carried one.

    The landing resolver spends up to `max_conflict_resolve_attempts` turns, so
    a stage that was blocked, repaired and re-armed is a real sequence. Kills
    the mutation that reads 'a classified_block exists on this stage' — which
    passes C1 and every other case here, and hands a second pass behind nothing
    the budget refresh and the card closing all over again.
    """
    seen: dict = {}

    def after(run: AgentRun) -> None:
        if run.agent_id == WORKER and "blocked" not in seen:
            seen["blocked"] = True
            record_stage_retry_block(db_session, ticket.id, IMPLEMENT)
        if run.agent_id == REPAIR_AGENT_ID and "first" not in seen:
            seen["first"] = decision_kinds(db_session, ticket.id).count("repaired")
            # The resolver's next turn: re-armed with no new block classified.
            _arm_a_repair_turn(db_session, ticket, brief="the land refused again")
            _spend_the_stages_budget(db_session, ticket)
            return
        if run.agent_id == REPAIR_AGENT_ID and "second" not in seen:
            db_session.refresh(ticket)
            seen["second"] = decision_kinds(db_session, ticket.id).count("repaired")
            seen["dispatches"] = count_stage_dispatches(db_session, ticket.id, IMPLEMENT)
            seen["breaker"] = blocked_on_stage_retry_budget(db_session, ticket, IMPLEMENT)

    _script(
        monkeypatch,
        {WORKER: WORKER_BLOCKS, REPAIR_AGENT_ID: [REPAIR_PASSES, REPAIR_PASSES]},
        after=after,
    )

    _drive(db_session, ticket)

    assert seen.get("first") == 1, "the first repair pass settled no block, so nothing was proven"
    assert "second" in seen, "the second repair turn never ran"
    assert seen["second"] == 1, "the second pass recorded a repair of a block already settled"
    assert seen["dispatches"] >= 1, "the second pass handed the dispatch markers back"
    assert seen["breaker"] is True, "the second pass cleared the breaker's own mark"


def test_a_ticket_level_block_the_stage_never_classified_is_not_this_pass_to_settle(
    db_session, ticket, parent, monkeypatch
):
    """Break pass, C10. Kills the nearest wrong gate: capturing `ticket.block_kind`
    at the top of `_advance_clean_exit` and reading *that* as the condition.

    It passes every other case here, because on a real block repair the kind is
    set and on a landing repair it is not — but `block_kind` is a ticket-level
    field and `reconcile_parent` writes it for a reason that is no stage's
    block: a parent held open by a blocked child carries `BlockKind.TICKETS` and
    a `Blocked under it:` note with no `classified_block` on its cursor stage at
    all. A repair turn passing on that ticket has repaired nobody's block.
    """
    _hold_the_parent_open(db_session, ticket, parent)
    db_session.refresh(parent)
    assert parent.block_kind is BlockKind.TICKETS
    assert parent.blocking_issues.startswith(BLOCKED_UNDER_NOTE)
    _arm_a_repair_turn(db_session, ticket, brief="the land refused; retry it")
    db_session.refresh(ticket)
    ticket.block_kind = BlockKind.TICKETS
    ticket.blocking_issues = f"{BLOCKED_UNDER_NOTE} {parent.external_id}"
    db_session.add(ticket)
    db_session.commit()
    seen: dict = {}

    def after(run: AgentRun) -> None:
        if run.agent_id == REPAIR_AGENT_ID and not seen:
            seen["decisions"] = decision_kinds(db_session, ticket.id)

    _script(monkeypatch, {REPAIR_AGENT_ID: REPAIR_PASSES}, after=after)

    _drive(db_session, ticket)

    assert seen, "the repair turn never settled, so this test checked nothing"
    assert "classified_block" not in seen["decisions"], "the fixture classified a block after all"
    assert "repaired" not in seen["decisions"]
