"""Stop on an external-harness run ends it, rather than writing a flag (3507 AC3/AC6).

`request_cancel` records `cancel_requested_at` and signals the run's process.
An external-harness run has no process here and nothing polls the flag, so the
press recorded a request that could never be acknowledged — and the second press
got "Cancel already requested." for a run the first press had not touched. On
run_a4eeaf the flag sat unacknowledged for 24 minutes before a person settled
the row by hand.

The precedent being followed is `request_cancel`'s own QUEUED arm, for the
identical stated reason: nothing will poll the flag for this run, so settle it
here. That makes the press terminal inside its own request, which is what
`RunSteerComposer` needs — it latches "Stopping…" off `cancel_requested_at` and
only takes the control off screen when `isActive` goes false, so a cancel that
returns a still-RUNNING row leaves the operator watching a spinner for a run
nobody is going to stop.

No client file is edited for any of this. The surfaces read correctly because
the rows behind them changed, so what the tests below pin is the rows and the
two API payloads those components read.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from loregarden.models.domain import AgentRun, RunStatus, StageStatus, Ticket
from loregarden.models.domain.process_enums import DetachedStopOutcome
from loregarden.services.runs.run_cancellation import (
    cancel_refusal,
    request_cancel,
    stop_with_orchestration,
)
from loregarden.services.runs.run_lease import EXTERNAL_HARNESS_LEASE
from loregarden.services.runs.run_service import settle_expired_agent_runs
from sqlmodel import Session
from tests.external_lease_fixtures import (  # noqa: F401 - fixtures reach pytest by name
    PLAN_LANES,
    PLAN_STAGE,
    check_out,
    go_quiet,
    parallel_ticket_fixture,
    single_ticket_fixture,
    stage_status,
)

#: The sentence that must never be an external-harness run's answer, in any state.
ALREADY_REQUESTED = "Cancel already requested."
#: D3. The post-reap press reuses the sentence `cancel_refusal` already has,
#: rather than a second one that says the same thing about a reaped run.
ALREADY_FAILED = "Run is failed, so there is nothing to cancel."


@pytest.fixture(name="live_run")
def live_run_fixture(db_session: Session, single_ticket: Ticket) -> AgentRun:
    """A RUNNING external-harness run with nothing supervising it: the incident's shape."""
    _, runs = check_out(db_session, single_ticket)
    run = runs[0]
    assert run.status == RunStatus.RUNNING
    assert run.agent_pid is None, "the fixture has a process, so it is not the shape under test"
    return run


# ---- AC3: the press settles the run -----------------------------------


def test_cancel_settles_a_running_external_harness_run(db_session: Session, live_run: AgentRun):
    """AC3. Terminal inside the request, not terminal eventually."""
    returned = request_cancel(db_session, live_run)

    assert returned.status in {RunStatus.CANCELLED, RunStatus.FAILED}, (
        f"the press left the run {returned.status.value}; nothing polls the flag for an "
        "external-harness run, so the request is the only chance to settle it"
    )
    db_session.refresh(live_run)
    assert live_run.finished_at is not None


def test_no_external_harness_run_is_left_running_behind_the_flag(
    db_session: Session, live_run: AgentRun
):
    """AC3's closing sentence, as the state it forbids.

    The defect is not that the flag was written — it is that the row stayed
    RUNNING behind it with nothing able to acknowledge it. An implementation
    that sets the flag and settles on the *next* sweep passes the test above's
    eventual reading and leaves this one false for up to two hours.
    """
    request_cancel(db_session, live_run)

    db_session.refresh(live_run)
    assert not (
        live_run.status in {RunStatus.RUNNING, RunStatus.AWAITING_PERMISSION}
        and live_run.cancel_requested_at is not None
    ), "the run is in flight behind a cancel request nothing will acknowledge"


def test_cancel_returns_the_stage_to_pending(db_session: Session, live_run: AgentRun):
    """The press has to leave the stage retryable, not just the run terminal.

    A settled run under a stage still reading RUNNING is the stranded state one
    level up, and is what `_resumable_stage_run` would then re-serve.
    """
    ticket = db_session.get(Ticket, live_run.ticket_id)
    assert ticket is not None

    request_cancel(db_session, live_run)

    db_session.refresh(ticket)
    assert stage_status(db_session, ticket, live_run.stage_key) == StageStatus.PENDING


@pytest.mark.slow(
    reason=(
        "checking a parallel stage out renders one stage prompt per member against a "
        "real worktree; both halves of the parallel rule share the one checkout"
    )
)
def test_cancel_on_a_parallel_member_settles_it_without_routing_the_stage(
    db_session: Session, parallel_ticket: Ticket
):
    """AC3's parallel clause. The cancel path's version of the plan's trap 3.

    `complete_run(advance_workflow=True)` here routes the whole stage off one
    member's cancellation and resets its siblings. Routing the press through the
    shared settlement core is what keeps `advance_workflow=not parallel`.

    Both halves together, because either alone is satisfiable by the wrong
    implementation: "did not route the stage" by a press that does nothing, and
    "the member is terminal" by a press that routes everything.
    """
    _, runs = check_out(db_session, parallel_ticket, stage_key=PLAN_STAGE)
    assert len(runs) == len(PLAN_LANES)
    target, sibling = runs

    request_cancel(db_session, target)

    db_session.refresh(target)
    assert target.status not in {RunStatus.RUNNING, RunStatus.AWAITING_PERMISSION}, (
        "the press left the member in flight; nothing polls the flag for it"
    )
    db_session.refresh(sibling)
    assert sibling.status == RunStatus.RUNNING, "a sibling member was settled by the press"
    db_session.refresh(parallel_ticket)
    assert stage_status(db_session, parallel_ticket, PLAN_STAGE) == StageStatus.RUNNING, (
        "cancelling one member routed the stage while its sibling was still working"
    )


# ---- AC2/AC3: the three callers reach the same settlement -------------


def test_the_press_and_the_sweep_settle_a_stage_the_same_way(
    db_session: Session, single_ticket: Ticket
):
    """AC2's "exactly as a hand finish does", as behaviour rather than structure.

    Two runs of the same shape on the same workflow, one ended by the press and
    one by the lapse sweep. What an operator and the workflow can observe must
    not depend on which of the three callers got there: the stage's status, the
    stage the ticket sits on, and whether the run ended at all. A copied branch
    is only wrong later, so this is the assertion that notices when one of them
    drifts.
    """
    outcomes = {}
    orch_run = None
    for label in ("press", "sweep"):
        # One orchestration across both checkouts, because that is the shape a
        # harness has: ending one run does not end the session that asked for
        # it, so the stage comes back to PENDING under the orchestration that
        # still holds it. A second `start_external_orchestration` on the same
        # ticket is refused, which is the behaviour and not this test's subject.
        orch_run, runs = check_out(db_session, single_ticket, orch_run=orch_run)
        run = runs[0]
        if label == "press":
            request_cancel(db_session, run)
        else:
            go_quiet(db_session, run, ago=EXTERNAL_HARNESS_LEASE + timedelta(minutes=30))
            settle_expired_agent_runs(db_session)
        db_session.refresh(run)
        db_session.refresh(single_ticket)
        outcomes[label] = (
            run.status in {RunStatus.RUNNING, RunStatus.AWAITING_PERMISSION},
            stage_status(db_session, single_ticket, run.stage_key),
            single_ticket.workflow_stage_key,
        )

    assert outcomes["press"] == outcomes["sweep"], (
        f"the two settlement callers left the stage in different states: {outcomes}"
    )
    assert outcomes["press"][0] is False, "neither caller ended the run"


# ---- AC6: what the API answers ----------------------------------------


def test_the_api_never_answers_already_requested_for_an_external_run(
    client: TestClient, db_session: Session, live_run: AgentRun
):
    """AC6, "in any state". Two presses, both answered without the forbidden sentence.

    The second press is the one the operator actually made on 2026-12-24, and
    the sentence it got named a request nothing was going to acknowledge.
    """
    first = client.post(f"/api/runs/{live_run.id}/cancel")
    assert first.status_code == 200, first.text
    assert first.json()["status"] != RunStatus.RUNNING.value, first.json()
    assert ALREADY_REQUESTED not in first.text

    second = client.post(f"/api/runs/{live_run.id}/cancel")

    assert ALREADY_REQUESTED not in second.text, (
        "the second press got the sentence AC6 forbids for this kind in every state"
    )
    assert ALREADY_FAILED in second.text or second.status_code == 409, second.text


def test_a_press_after_the_sweep_reaped_it_reuses_the_existing_sentence(
    client: TestClient, db_session: Session, live_run: AgentRun
):
    """D3. No new refusal string is added anywhere; the reaped run already has one."""
    go_quiet(db_session, live_run, ago=EXTERNAL_HARNESS_LEASE + timedelta(minutes=30))
    assert [r.id for r in settle_expired_agent_runs(db_session)] == [live_run.id]

    response = client.post(f"/api/runs/{live_run.id}/cancel")

    assert ALREADY_REQUESTED not in response.text
    assert ALREADY_FAILED in response.text, (
        f"a press after the reap invented a new sentence instead of the one the failed "
        f"state already carries: {response.text}"
    )


def test_the_run_reads_inactive_on_the_next_poll(
    client: TestClient, db_session: Session, live_run: AgentRun
):
    """AC6's client-visible half, read through the endpoint the component polls.

    `RunLogModal` derives `isActive` from the run detail's `status`, and
    `RunSteerComposer` keeps the Stop control mounted while it is true,
    refetching `/messages` every 2s. A cancel that leaves the run active means
    the control stays, latched on "Stopping…", for a run nobody will stop — the
    spinner-with-no-end this ticket is about, reached through the UI.

    Both reads, because they are what the two components actually fetch: the
    detail's status is what unmounts the control, and the messages endpoint's
    `refusal` is what disables the composer behind it.
    """
    client.post(f"/api/runs/{live_run.id}/cancel")

    detail = client.get(f"/api/runs/{live_run.id}")
    messages = client.get(f"/api/runs/{live_run.id}/messages")

    assert detail.status_code == 200, detail.text
    assert detail.json()["status"].lower() not in {"running", "queued", "awaiting_permission"}, (
        f"the run still reports active after the press, so the Stop control never leaves "
        f"the screen: {detail.json()['status']}"
    )
    assert messages.status_code == 200, messages.text
    assert messages.json()["refusal"], (
        "the steer composer is still enabled for a run that has ended"
    )


def test_the_refusal_vocabulary_gains_no_sentence(db_session: Session, live_run: AgentRun):
    """AC5. The only new operator-visible string anywhere is AC7's settlement line.

    "No client file is changed" is a property of a diff, and this repository
    refuses tests that assert one branch's scope
    (`test_no_test_asserts_one_branchs_scope`). What a test CAN pin is the other
    half: that `cancel_refusal` — the function whose sentences reach the
    operator through this path — still answers only from the vocabulary it had.
    """
    allowed = {
        "",
        "Run not found.",
        ALREADY_REQUESTED,
        *(f"Run is {status.value.lower()}, so there is nothing to cancel." for status in RunStatus),
    }

    answers = {cancel_refusal(None), cancel_refusal(live_run)}
    request_cancel(db_session, live_run)
    db_session.refresh(live_run)
    answers.add(cancel_refusal(live_run))

    assert answers <= allowed, (
        f"cancel_refusal gained a sentence: {sorted(answers - allowed)}. AC6 adds no "
        "refusal string, and AC5 adds no operator-visible string but AC7's."
    )


def test_a_builtin_run_still_gets_the_flag_and_keeps_the_sentence(
    db_session: Session, single_ticket: Ticket
):
    """The discriminator. Settling on press is the external kind's answer, not everyone's.

    A supervised run has a loop polling the flag and a process to signal; ending
    it inside the request would take the turn's own cleanup away from it. "Cancel
    already requested." is still the right answer for a second press there.
    """
    from tests.factories import make_agent_run

    run = make_agent_run(
        db_session,
        workspace_id=single_ticket.workspace_id,
        ticket_id=single_ticket.id,
        run_code="run_builtin2",
        stage_key="plan",
        skill_name="",
        status="running",
        command="",
        stdout="",
        stderr="",
    )

    request_cancel(db_session, run)

    db_session.refresh(run)
    assert run.status == RunStatus.RUNNING, "a supervised run was settled out from under its loop"
    assert cancel_refusal(run) == ALREADY_REQUESTED


# ---- AC10: the fourth caller, the one no census can exercise ----------


@pytest.mark.slow(
    reason=(
        "checking a parallel stage out renders one stage prompt per member against a real "
        "worktree, and this drives two stops over that checkout; measured 3.1s of call on a "
        "quiet machine and 4.4s under a loaded one, the same cost as the parallel-member "
        "press above. Both halves share the one checkout rather than paying for two"
    )
)
def test_a_cancelled_orchestration_settles_its_members_without_routing_the_stage(
    db_session: Session, parallel_ticket: Ticket
):
    """The known fourth site, exercised rather than read.

    A source test can be satisfied by moving a call; this is the harm itself,
    and its opposite. One member of a two-member parallel stage is stopped
    because its orchestration was cancelled while its sibling is still working:
    the member must end CANCELLED and the stage must not be routed off that one
    lane, which is exactly what `complete_run`'s default `advance_workflow=True`
    does. Then the sibling is stopped too, and with nothing outstanding the
    stage must reconcile — so "never route the stage from a member" cannot be
    met by never settling a member at all, which strands the stage RUNNING
    behind two terminal rows.
    """
    orch_run, runs = check_out(db_session, parallel_ticket, stage_key=PLAN_STAGE)
    assert len(runs) == len(PLAN_LANES)
    member, sibling = runs
    assert member.agent_pid is None, "a harness row has no pid; that is why ALREADY_GONE"

    outcome = stop_with_orchestration(db_session, member, orch_run_code=orch_run.run_code)

    assert outcome is DetachedStopOutcome.ALREADY_GONE
    db_session.refresh(member)
    db_session.refresh(sibling)
    db_session.refresh(parallel_ticket)
    assert member.status is RunStatus.CANCELLED
    assert sibling.status is RunStatus.RUNNING, "the live sibling was settled with it"
    assert parallel_ticket.workflow_stage_key == PLAN_STAGE, (
        "one cancelled member routed the whole parallel stage; the sibling is still working "
        "and its committed work has been reset"
    )
    assert stage_status(db_session, parallel_ticket, PLAN_STAGE) is StageStatus.RUNNING, (
        "the stage was finalized from one member's cancellation instead of from every "
        "member's report together"
    )

    stop_with_orchestration(db_session, sibling, orch_run_code=orch_run.run_code)

    db_session.refresh(sibling)
    db_session.refresh(parallel_ticket)
    assert sibling.status is RunStatus.CANCELLED, (
        "a member was left in flight behind a cancelled orchestration"
    )
    assert stage_status(db_session, parallel_ticket, PLAN_STAGE) is not StageStatus.RUNNING, (
        "every member is terminal and the stage still reads running, so nothing will ever "
        "reconcile it"
    )
