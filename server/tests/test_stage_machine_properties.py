"""Random sequences of the real workflow events, with the invariants checked after each one.

The stage machine is driven only through production entry points, against a
real database: a dispatch (`start_run`), a run finishing (`complete_run` with a
pass, fail, rework or blocked stage report, or a failed exit), an operator stop
(`request_cancel` then the executor's cancelled completion), an operator answer
(`ApprovalService.resolve`), a requeue (`requeue_stage`), and a crash followed by
the boot sweeps (`fail_interrupted_runs`, `settle_stranded_stages`). Hypothesis
(stateful testing, `RuleBasedStateMachine`) generates the sequences and shrinks
a failing one to the shortest that still fails.

After every step, for the one ticket under test:

- at most one unfinished run per stage;
- the ticket's cached cursor status is its stage map's status for that stage;
- the cursor agrees with what `derive_workflow` would compute;
- a stage read as running has a run in flight, and a run in flight has its
  stage running or awaiting (nothing stranded, nothing orphaned);
- an open ticket has a next action: a run in flight, a stage a driver may
  dispatch, a pending card, or a block that says why;
- no stage was rerouted to more than `MAX_REWORK_REROUTES` times;
- no registered `DEFECT` invariant detects this ticket.

Deterministic for CI: `derandomize=True`, no example database, a bounded number
of examples and steps. The test also asserts every kind of event and every run
outcome actually happened, so a generator whose events were all refused cannot
pass vacuously.
"""

from __future__ import annotations

import json
from collections import Counter

import pytest
from hypothesis import HealthCheck, settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    initialize,
    invariant,
    precondition,
    rule,
    run_state_machine_as_test,
)
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalStatus,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES, UNFINISHED_RUN_STATUSES
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.invariants import InvariantReentry
from loregarden.services.orchestration import ApprovalService, OrchestrationService
from loregarden.services.orchestration_workflow import resolve_ticket_stages
from loregarden.services.requeue import requeue_stage
from loregarden.services.rework_feedback import MAX_REWORK_REROUTES, rework_reroute_count
from loregarden.services.runs.run_cancellation import request_cancel
from loregarden.services.runs.run_service import fail_interrupted_runs, settle_stranded_stages
from loregarden.services.workflow_state import derive_workflow, parse_stage_map
from loregarden.testing.factories import make_runnable, make_task_in_tree
from sqlmodel import Session, col, select

#: What the walks actually did, by kind of step, across every example: a
#: generator whose dispatches were all refused would hold every invariant
#: vacuously, so the test asserts each kind of event really happened.
EVENTS: Counter[str] = Counter()
REFUSALS: Counter[str] = Counter()

DEFECT_DETECTORS = [inv for inv in INVARIANTS if inv.reentry is InvariantReentry.DEFECT]

OUTCOMES = ("exit_failed", "blocked", "fail", "needs_rework", "pass")


def _report(status: str, reroute_to: str | None = None) -> str:
    body = {
        "status": status,
        "confidence": 0.9,
        "reroute_to_stage": reroute_to,
        "reroute_context": "generated",
    }
    if status in ("needs_rework", "fail"):
        body["unmet_criteria"] = ["AC1"]
    return (
        f"Narrative.\n<<<LOREGARDEN_STAGE_REPORT>>>\n{json.dumps(body)}\n<<<END_STAGE_REPORT>>>\n"
    )


class StageMachine(RuleBasedStateMachine):
    """One ticket on the default loregarden workflow, driven by generated events."""

    session: Session

    def __init__(self) -> None:
        super().__init__()
        self.ticket = make_task_in_tree(self.session, "stage machine")
        make_runnable(self.session, self.ticket)
        self.orch = OrchestrationService(self.session)
        _, self.stages = resolve_ticket_stages(self.session, self.ticket)
        self.keys = [stage.key for stage in self.stages]
        self.log: list[str] = []

    # ---- reading the world -------------------------------------------------

    def _ticket(self) -> Ticket:
        self.session.expire_all()
        return self.session.get(Ticket, self.ticket.id)

    def _live_runs(self) -> list[AgentRun]:
        return list(
            self.session.exec(
                select(AgentRun)
                .where(AgentRun.ticket_id == self.ticket.id)
                .where(col(AgentRun.status).in_(UNFINISHED_RUN_STATUSES))
            ).all()
        )

    def _stage_map(self) -> dict[str, StageStatus]:
        instance = self.orch.get_workflow_instance(self.ticket.id)
        return parse_stage_map(instance, self.stages)

    def _pending_cards(self) -> list[Approval]:
        return list(
            self.session.exec(
                select(Approval)
                .where(Approval.ticket_id == self.ticket.id)
                .where(Approval.status == ApprovalStatus.PENDING)
            ).all()
        )

    # ---- the events ----------------------------------------------------------

    def _open(self) -> bool:
        return self._ticket().state not in CLOSED_TICKET_STATES

    def _dispatchable(self) -> bool:
        if self._live_runs() or not self._open():
            return False
        return self.orch.next_executable_stage_key(self._ticket()) is not None

    def _complete(self, run: AgentRun, outcome: str, back: int = 1, verb: str = "finish") -> None:
        if outcome == "exit_failed":
            status, stdout, stderr = RunStatus.FAILED, "", "the agent exited 1: tests failed"
        elif outcome == "needs_rework":
            index = self.keys.index(run.stage_key) if run.stage_key in self.keys else 0
            target = self.keys[max(0, index - back)]
            status, stdout, stderr = RunStatus.SUCCEEDED, _report(outcome, target), ""
        else:
            status, stdout, stderr = RunStatus.SUCCEEDED, _report(outcome), ""
        self.log.append(f"{verb} {run.stage_key} ({run.run_code}) {outcome}")
        self.orch.complete_run(run, status=status, stdout=stdout, stderr=stderr)

    @initialize(skip=st.integers(min_value=0, max_value=10))
    def fast_forward(self, skip: int) -> None:
        """Pass the first ``skip`` stages through the real dispatch and completion."""
        for _ in range(skip):
            if self._live_runs() or not self._open():
                return
            ticket = self._ticket()
            key = self.orch.next_executable_stage_key(ticket)
            if key is None:
                return
            try:
                run = self.orch.start_run(ticket, stage_key=key)
            except ValueError:
                self.session.rollback()
                return
            self.log.append(f"dispatch -> {run.stage_key} ({run.run_code})")
            self._complete(run, "pass", verb="advance")

    @precondition(lambda self: self._dispatchable())
    @rule()
    def dispatch(self) -> None:
        """What every driver does: ask for the next stage, then start it."""
        ticket = self._ticket()
        key = self.orch.next_executable_stage_key(ticket)
        if key is None:
            self.log.append("dispatch refused: nothing to dispatch")
            return
        try:
            run = self.orch.start_run(ticket, stage_key=key)
        except ValueError as refused:
            self.log.append(f"dispatch refused: {refused}")
            self.session.rollback()
            return
        self.log.append(f"dispatch -> {run.stage_key} ({run.run_code})")

    @precondition(lambda self: bool(self._live_runs()))
    @rule(outcome=st.sampled_from(OUTCOMES), back=st.integers(min_value=1, max_value=4))
    def finish(self, outcome: str, back: int) -> None:
        self._complete(self._live_runs()[0], outcome, back)

    @precondition(lambda self: bool(self._live_runs()))
    @rule()
    def stop(self) -> None:
        run = self._live_runs()[0]
        self.log.append(f"stop {run.stage_key} ({run.run_code})")
        try:
            request_cancel(self.session, run)
        except ValueError as refused:
            self.log.append(f"stop refused: {refused}")
            return
        self.session.refresh(run)
        if run.status in UNFINISHED_RUN_STATUSES:
            # The executor polls the flag, kills the CLI, and completes the run.
            self.orch.complete_run(run, status=RunStatus.CANCELLED, stderr="Cancelled by operator")

    @precondition(lambda self: bool(self._pending_cards()))
    @rule(approve=st.booleans())
    def answer(self, approve: bool) -> None:
        card = self._pending_cards()[0]
        self.log.append(f"answer {card.kind.value} {'approve' if approve else 'reject'}")
        ApprovalService(self.session).resolve(card.id, approved=approve, response_text="generated")

    @precondition(lambda self: self._ticket().state is TicketState.BLOCKED)
    @rule()
    def requeue(self) -> None:
        ticket = self._ticket()
        self.log.append(f"requeue {ticket.workflow_stage_key}")
        requeue_stage(
            self.session,
            self.orch,
            ticket,
            stage_key=ticket.workflow_stage_key,
            reason="generated requeue",
            actor="operator",
        )

    @precondition(lambda self: bool(self._live_runs()))
    @rule()
    def crash_and_boot(self) -> None:
        self.log.append("crash + boot")
        fail_interrupted_runs(self.session)
        settle_stranded_stages(self.session)

    # ---- the invariants ------------------------------------------------------

    def teardown(self) -> None:
        REFUSALS.update(e.split(": ", 1)[1][:140] for e in self.log if "refused" in e)
        EVENTS.update(
            entry.split(" ", 1)[0] + (" refused" if "refused" in entry else "")
            for entry in self.log
        )
        for entry in self.log:
            if entry.startswith("finish"):
                EVENTS[f"outcome {entry.rsplit(' ', 1)[-1]}"] += 1

    def _fail(self, message: str) -> None:
        trail = "\n  ".join(self.log)
        raise AssertionError(f"{message}\nsteps:\n  {trail}")

    @invariant()
    def one_run_per_stage(self) -> None:
        counts = Counter(run.stage_key for run in self._live_runs())
        doubled = {key: n for key, n in counts.items() if n > 1}
        if doubled:
            self._fail(f"more than one run in flight on a stage: {doubled}")

    @invariant()
    def cursor_matches_its_stage(self) -> None:
        ticket = self._ticket()
        stage_map = self._stage_map()
        cursor = ticket.workflow_stage_key
        if cursor in stage_map and stage_map[cursor] is not ticket.workflow_stage_status:
            self._fail(
                f"ticket reads {cursor}={ticket.workflow_stage_status.value}, "
                f"its stage map {stage_map[cursor].value}"
            )
        instance = self.orch.get_workflow_instance(ticket.id)
        derived = derive_workflow(ticket, instance, self.stages)
        if (derived.current_key, derived.current_status) != (
            ticket.workflow_stage_key,
            ticket.workflow_stage_status,
        ):
            self._fail(
                f"cursor {ticket.workflow_stage_key}={ticket.workflow_stage_status.value}, "
                f"derived {derived.current_key}={derived.current_status.value}"
            )

    @invariant()
    def nothing_stranded_or_orphaned(self) -> None:
        stage_map = self._stage_map()
        live = {run.stage_key for run in self._live_runs()}
        stranded = [k for k, s in stage_map.items() if s is StageStatus.RUNNING and k not in live]
        if stranded:
            self._fail(f"stage(s) running with no run in flight: {stranded}")
        orphaned = [
            k for k in live if stage_map.get(k) not in (StageStatus.RUNNING, StageStatus.AWAITING)
        ]
        if orphaned:
            self._fail(
                "run(s) in flight on a stage that is not running: "
                f"{ {k: stage_map.get(k) for k in orphaned} }"
            )

    @invariant()
    def an_open_ticket_has_a_next_action(self) -> None:
        ticket = self._ticket()
        if ticket.state in CLOSED_TICKET_STATES:
            return
        if self._live_runs() or self._pending_cards():
            return
        if ticket.state is TicketState.BLOCKED and ticket.blocking_issues.strip():
            return
        if self.orch.next_executable_stage_key(ticket) is not None:
            return
        self._fail(
            f"open ticket ({ticket.state.value}, {ticket.workflow_stage_key}="
            f"{ticket.workflow_stage_status.value}) has no run, card, block or dispatchable stage"
        )

    @invariant()
    def the_reroute_cap_holds(self) -> None:
        """The reroute past the cap is recorded and stops the loop (`rework_feedback`).

        So a stage may show `MAX_REWORK_REROUTES + 1` reroutes, but only while
        nothing runs it: the ticket is blocked or a person holds a card.
        """
        ticket = self._ticket()
        counts = {key: rework_reroute_count(self.session, ticket, key) for key in self.keys}
        past = {key: n for key, n in counts.items() if n > MAX_REWORK_REROUTES + 1}
        if past:
            self._fail(f"rerouted twice past the cap of {MAX_REWORK_REROUTES}: {past}")
        live = {run.stage_key for run in self._live_runs()}
        running_over = [key for key, n in counts.items() if n > MAX_REWORK_REROUTES and key in live]
        if running_over:
            self._fail(f"a stage past the reroute cap is running again: {running_over} {counts}")

    @invariant()
    def no_defect_state(self) -> None:
        found = []
        for inv in DEFECT_DETECTORS:
            for violation in inv.detect(self.session):
                if violation.ticket_id == self.ticket.id:
                    found.append(f"{inv.name}: {violation.detail}")
        self.session.rollback()
        if found:
            self._fail("registered defect state(s) entered:\n    " + "\n    ".join(found))


@pytest.mark.slow(
    reason="20 generated walks of up to 20 real workflow events each: ~60 s measured "
    "2026-12-11; a walk that approves a rework pause runs the builtin driver for real"
)
# Over the suite's 120 s ceiling on purpose: the walks are fixed (derandomized),
# but which of them reach the builtin driver moves with the code under test.
@pytest.mark.timeout(600)
def test_the_stage_machine_holds_its_invariants(db_session: Session) -> None:
    StageMachine.session = db_session
    run_state_machine_as_test(
        StageMachine,
        settings=settings(
            max_examples=20,
            stateful_step_count=20,
            derandomize=True,
            database=None,
            deadline=None,
            suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
        ),
    )
    print(sorted(EVENTS.items()))
    print(REFUSALS.most_common())
    for kind in ("dispatch", "finish", "stop", "answer", "requeue", "crash"):
        assert EVENTS[kind] > 0, f"no walk ever made a {kind}: {sorted(EVENTS.items())}"
    for outcome in OUTCOMES:
        assert EVENTS[f"outcome {outcome}"] > 0, f"no run ever finished {outcome}"


#: Each sequence the generator once shrank a failure to, replayed as written.
#: The derandomized walks move whenever the code under test does, so a found
#: failure is pinned here rather than trusted to be generated again.
FOUND_SEQUENCES = {
    # lg-workflow-integrity-3267: a readiness hold after a resumed rework pause.
    "held_after_a_rework_pause": [
        ("fast_forward", {"skip": 4}),
        ("answer", {"approve": True}),
    ],
    # lg-workflow-integrity-3267 again: the held stage requeued.
    "held_stage_requeued": [
        ("fast_forward", {"skip": 6}),
        ("answer", {"approve": True}),
        ("requeue", {}),
    ],
}


@pytest.mark.slow(reason="replays a found walk, which runs the builtin driver for real")
@pytest.mark.parametrize("name", sorted(FOUND_SEQUENCES))
def test_a_found_sequence_still_holds_its_invariants(db_session: Session, name: str) -> None:
    StageMachine.session = db_session
    machine = StageMachine()
    checks = [
        getattr(machine, attr)
        for attr in dir(StageMachine)
        if hasattr(getattr(StageMachine, attr), "hypothesis_stateful_invariant")
    ]
    assert len(checks) == 6, checks
    for rule_name, arguments in FOUND_SEQUENCES[name]:
        getattr(machine, rule_name)(**arguments)
        for check in checks:
            check()
