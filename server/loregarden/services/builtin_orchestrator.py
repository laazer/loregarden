"""Builtin orchestrator driver — top-level run invoking stage sub-agents via CLI."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed

from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.core.driver_presence import driving
from loregarden.core.state_machine import StateMachine
from loregarden.db.session import engine
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    BlockOrigin,
    OrchestrationDriver,
    OrchestrationRun,
    OrchestrationRunStatus,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services import orchestration_capacity, reload_hold
from loregarden.services.agent_group_dispatch import (
    GroupSettlement,
    dispatch_timeout_seconds,
    effective_stage_key,
    group_keys_for_dispatch,
    settle_group,
)
from loregarden.services.block_repair import repair_pinned
from loregarden.services.block_settlement import RepairPolicy
from loregarden.services.child_readiness import (
    ordered_children,
    partition_children,
)
from loregarden.services.child_run_wait import await_child_run
from loregarden.services.criterion_gate import before_next_stage
from loregarden.services.dependency_hold import DependencyHold, refuse_held_dispatch
from loregarden.services.discovered_work import has_owned_children
from loregarden.services.exit_actions import resolve_exit_actions
from loregarden.services.gates.gate_observability import record_gate_evaluation
from loregarden.services.gates.gate_recovery import GateDecision, GateRecovery
from loregarden.services.hold_line import render_hold_line
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.orchestration_finality import driver_outlived
from loregarden.services.orchestration_profile import OrchestrationProfile
from loregarden.services.oversized_ticket_split import split_oversized_ticket
from loregarden.services.owed_gate import owed_gate, unrunnable_owed_gate
from loregarden.services.parallel_stage import (
    ParallelMemberResult,
    latest_member_run,
    member_passed,
    member_result_from_run,
    prepare_tree_for_parallel_stage,
    reconcile_parallel_stage,
)
from loregarden.services.parent_own_work import owes_own_stages
from loregarden.services.preflight_ledger import PreflightLedger
from loregarden.services.reload_yield import (
    RELOAD_YIELD_MESSAGE,
    Continuation,
    queue_continuation,
    yielded_to_reload,
)
from loregarden.services.review_dispatch import members_called_for
from loregarden.services.review_relens import decide_lenses, record_relens_decisions
from loregarden.services.runs.run_boundary import block_at_run_boundary
from loregarden.services.runs.run_cancellation import (
    orchestration_cancel_requested,
    settle_stopped_before_start,
)
from loregarden.services.runs.run_capacity import host_capacity_for_run, run_capacity
from loregarden.services.runs.run_concurrency import OrchestrationAlreadyRunning
from loregarden.services.runs.run_interruption import blocked_by_interruption, interrupted_stage_key
from loregarden.services.runs.run_lease import RunStoppedBeforeStart, supervised
from loregarden.services.runs.run_rule_check_settlement import stage_sent_back
from loregarden.services.stages.stage_retry_budget import (
    enforce_stage_retry_budget,
)
from loregarden.services.stages.stage_timeouts import (  # re-exported: tests read them here
    STAGE_TIMEOUT_BUDGETS as STAGE_TIMEOUT_BUDGETS,
)
from loregarden.services.stages.stage_timeouts import (
    stage_timeout_seconds as stage_timeout_seconds,
)
from loregarden.services.stages.stage_transient_retry import (
    latest_run_for_stage,
    stage_rearmed_for_latest_run,
)
from loregarden.services.studio_routing import (
    is_agentless_stage,
    is_terminal_stage,
    resolve_stage_execution,
)
from loregarden.services.subtree_auto_run import (
    SubtreeBudget,
    finalize_aggregator_ticket,
    resolve_gate_if_permitted,
    ticket_workflow_complete,
)
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.workflow_state import (
    next_executable_stage,
    parse_stage_map,
    set_stage_status,
)
from sqlmodel import Session, select

logger = logging.getLogger(__name__)


def _pending_gate_approval(session: Session, ticket: Ticket) -> Approval | None:
    """This ticket's pending workflow gate, or None.

    None is the answer for the parks that have no gate row at all —
    `loregarden_mark_needs_person`, a block — and those are release cases, which
    is exactly what `release_for_park` does with it.
    """
    return session.exec(
        select(Approval).where(
            Approval.ticket_id == ticket.id,
            Approval.kind == ApprovalKind.WORKFLOW_GATE,
            Approval.status == ApprovalStatus.PENDING,
        )
    ).first()


class BuiltinOrchestrator:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.callbacks = OrchestrationCallbackService(session)
        self.orch = OrchestrationService(session)
        self.gates = GateRecovery(session, self.callbacks, self.orch)
        self.executor = CliAgentExecutor(session)

    def execute(
        self,
        ticket: Ticket,
        profile: OrchestrationProfile,
        *,
        max_stages: int | None = None,
        stop_at_stage_key: str | None = None,
        auto_approve: bool = False,
        approve_design_plans: bool = True,
        auto_repair: bool = True,
        timeout_seconds: int | None = None,
        _subtree_budget: SubtreeBudget | None = None,
    ) -> OrchestrationRun:
        limit = max_stages if max_stages is not None else profile.max_stages_per_run
        # Only the outermost call in a subtree creates the budget; every
        # nested execute() this call makes (via _orchestrate_incomplete_children)
        # receives and shares this same instance, so the cap holds across the
        # whole tree instead of resetting per ticket.
        budget = SubtreeBudget.for_root(_subtree_budget, profile)
        orch_run, agent_timeout = self._begin_run(
            ticket,
            profile,
            auto_approve=auto_approve,
            approve_design_plans=approve_design_plans,
            auto_repair=auto_repair,
            stop_at_stage_key=stop_at_stage_key,
            timeout_seconds=timeout_seconds,
        )

        stages_run = 0
        # The fact every reader of "does this run still have a driver" asks:
        # a thread of this process is inside it. Held across the whole run
        # boundary, the `except` included, so a sweep landing while the block
        # is being written does not read the run as driverless. Here and not at
        # the hand-off that dispatched it, because a nested child never passes
        # through one — `core.driver_presence` holds the whole reasoning.
        with driving(orch_run.id):
            try:
                while True:
                    self._renew_lease(orch_run)
                    if self._should_stop_orchestration(ticket, orch_run):
                        break
                    continuation = Continuation.of(
                        nested=_subtree_budget is not None,
                        max_stages=max_stages,
                        stages_run=stages_run,
                    )

                    settled = self._settle_subtree_before_stages(
                        ticket,
                        profile,
                        orch_run,
                        auto_approve=auto_approve,
                        agent_timeout=agent_timeout,
                        budget=budget,
                        continuation=continuation,
                    )
                    if settled is not None:
                        return settled

                    instance, stages, recovered_stage_key = self._resolve_stages_with_recovery(
                        ticket
                    )
                    if not instance or not stages:
                        break

                    stage_map = parse_stage_map(instance, stages)
                    target_key = next_executable_stage(stages, stage_map)
                    if not target_key:
                        return self._pause_orchestration(orch_run, ticket)

                    stage_def = next(s for s in stages if s.key == target_key)
                    target_is_terminal = is_terminal_stage(stage_def)
                    out_of_budget = self._stop_out_of_budget(
                        ticket,
                        profile,
                        orch_run,
                        stage_def,
                        budget,
                        reached_limit=limit > 0 and stages_run >= limit,
                        stages_run=stages_run,
                    )
                    if out_of_budget is not None:
                        return out_of_budget

                    stage_status = stage_map.get(target_key, ticket.workflow_stage_status)

                    if stage_status == StageStatus.AWAITING:
                        if resolve_gate_if_permitted(
                            self.session, ticket, orch_run, stage_def, auto_approve=auto_approve
                        ):
                            continue
                        return self._pause_orchestration(
                            orch_run, ticket, message="Awaiting human approval", awaiting=True
                        )

                    # Not a stage recovered from an interruption on this pass: what
                    # makes the next pass a resume is the block this one cleared.
                    if not recovered_stage_key:
                        yielded = self._yield_to_reload(orch_run, ticket, continuation)
                        if yielded is not None:
                            return yielded

                    # A pin outranks the stage's own emptiness. The terminal stage
                    # names no agent, so it reads agentless and finalizes — which is
                    # right until a landing conflict arms it with a resolver (801).
                    # `resolve_stage_execution` answers with the pin when there is
                    # one, and with the stage's own (empty) agent when there is not.
                    pinned_agent, _ = resolve_stage_execution(ticket, stage_def)
                    if is_agentless_stage(stage_def) and not pinned_agent:
                        handled = self._handle_agentless_stage(
                            ticket, orch_run, stage_def, target_key, auto_approve=auto_approve
                        )
                        stages_run = self._settle_finished_stage(
                            orch_run, budget, stages_run, terminal=target_is_terminal
                        )
                        if handled is None:
                            continue
                        return handled

                    stopped = self._dispatch_agent_stage(
                        ticket,
                        orch_run,
                        stage_def,
                        target_key,
                        auto_approve=auto_approve,
                        timeout_seconds=dispatch_timeout_seconds(
                            ticket, stages, stage_map, stage_def, agent_timeout
                        ),
                        stop_at_stage_key=stop_at_stage_key,
                        resuming=(target_key == recovered_stage_key),
                    )
                    stages_run = self._settle_finished_stage(
                        orch_run, budget, stages_run, terminal=target_is_terminal
                    )
                    if stopped:
                        self.session.refresh(orch_run)
                        return orch_run

                    if self._stage_wants_another_attempt(ticket, target_key):
                        continue

                    advanced = self._advance_after_stage(
                        ticket, profile, stage_def, orch_run, target_key
                    )
                    if advanced is not None:
                        return advanced

                self._complete_run(orch_run, ticket)
            except Exception as exc:  # noqa: BLE001 - run boundary; the ticket is blocked with this message
                block_at_run_boundary(self.session, self.callbacks, orch_run, ticket, exc)
            finally:
                # The run's standing host lease, handed back at every exit from this
                # method. The park predicate decides which parks hold it; this
                # guarantees the exits no predicate enumerates — a retry-budget
                # block, a stage limit, a dependency hold, an exception at the run
                # boundary. A parent held past here is capacity nobody is using,
                # with this thread gone: no later `finally` runs, and a park waiting
                # on a person leaves no dead pid for the reaper to judge.
                # Idempotent, so a park that already released it credits once.
                orchestration_capacity.release_parent(self.session, orch_run)
        self.session.refresh(orch_run)
        return orch_run

    def _begin_run(
        self,
        ticket: Ticket,
        profile: OrchestrationProfile,
        *,
        auto_approve: bool,
        approve_design_plans: bool,
        auto_repair: bool,
        stop_at_stage_key: str | None,
        timeout_seconds: int | None,
    ) -> tuple[OrchestrationRun, int | None]:
        """Open the run row and resolve the agent timeout it will dispatch with."""
        orch_run = self.callbacks.start_orchestration_run(
            ticket,
            driver=OrchestrationDriver.BUILTIN_AUTOPILOT,
            profile_slug=profile.slug,
            auto_approve=auto_approve,
            approve_design_plans=approve_design_plans,
            auto_repair=auto_repair,
            stop_at_stage_key=stop_at_stage_key or "",
            timeout_override_seconds=timeout_seconds,
        )
        self.session.refresh(ticket)
        # Prefer the claim's stored timeout when this execute was dispatched from
        # a lane that already answered the dialog.
        agent_timeout = (
            orch_run.timeout_override_seconds
            if orch_run.timeout_override_seconds is not None
            else timeout_seconds
        )
        return orch_run, agent_timeout

    def _settle_subtree_before_stages(
        self,
        ticket: Ticket,
        profile: OrchestrationProfile,
        orch_run: OrchestrationRun,
        *,
        auto_approve: bool,
        agent_timeout: int | None,
        budget: SubtreeBudget,
        continuation: Continuation,
    ) -> OrchestrationRun | None:
        """Everything owed before this ticket may run a stage of its own.

        Returns the run to hand back when this pass stops here, or None when the
        loop may go on to the ticket's own stages.
        """
        # At every boundary, not only the first: plan and spec write the
        # criteria that make a ticket oversized. A split makes the ticket
        # an aggregator, and the child pass below runs its parts.
        split_oversized_ticket(self.session, ticket, self.callbacks)

        # The ticket's own prerequisites first: a parent waiting on
        # another ticket holds its whole subtree.
        child_pause = _dependency_hold(self.session, ticket) or (
            _orchestrate_incomplete_children(
                self,
                ticket,
                profile,
                parent_run=orch_run,
                auto_approve=auto_approve,
                timeout_seconds=agent_timeout,
                subtree_budget=budget,
            )
        )
        if child_pause == RELOAD_YIELD_MESSAGE:
            return self._yield_to_reload(orch_run, ticket, continuation, required=True)
        if child_pause:
            return self._pause_orchestration(orch_run, ticket, message=child_pause)

        # A ticket with child tickets is a pure aggregator: its children
        # carry the work and it never runs its own workflow stages. Running
        # them would create an unused ticket branch (ensure_ticket_branch
        # fires per stage agent) and sweep a parent commit onto whatever
        # branch is checked out — the last child's — and decomposition
        # happens in a ticket plan, before orchestration, not in a stage
        # agent. Reaching here means every child is complete
        # (the pause above returns otherwise), so finalize the parent and stop.
        # Unless it ran its own stages through review before they were filed:
        # then its own gate and landing check that work, and run next.
        if self._has_child_tickets(ticket) and not owes_own_stages(self.session, ticket):
            return self._finalize_aggregator_parent(orch_run, ticket)
        # A stage that finished with no driver left to gate it is gated now, before
        # anything below sends the ticket elsewhere or the loop picks the next one.
        gated = self._run_owed_gate(ticket, profile, orch_run)
        if gated is not None:
            return gated
        # Findings filed against it are decided by its spec before it reaches a
        # gate or finishes; a round reopens the spec stage, which the loop then
        # picks like any pending stage (`scope_round`).
        if before_next_stage(self.session, orch_run, ticket):
            self.session.refresh(orch_run)
            return orch_run
        return None

    def _stop_out_of_budget(
        self,
        ticket: Ticket,
        profile: OrchestrationProfile,
        orch_run: OrchestrationRun,
        stage_def: WorkflowStageDef,
        budget: SubtreeBudget,
        *,
        reached_limit: bool,
        stages_run: int,
    ) -> OrchestrationRun | None:
        """The run to hand back when a limit forbids this stage, or None to run it."""
        if reached_limit:
            return self._pause_orchestration(
                orch_run, ticket, message=f"Paused after {stages_run} stage(s)"
            )
        bound_pause = budget.pause_message(terminal=is_terminal_stage(stage_def))
        if bound_pause:
            return self._pause_orchestration(orch_run, ticket, message=bound_pause)
        return enforce_stage_retry_budget(
            self.session, self.callbacks, orch_run, ticket, stage_def.key, profile.retry_budget
        )

    def _yield_to_reload(
        self,
        orch_run: OrchestrationRun,
        ticket: Ticket,
        continuation: Continuation,
        *,
        required: bool = False,
    ) -> OrchestrationRun | None:
        """Stop before this stage if the server waits to reload (`reload_hold`)."""
        with reload_hold.yielding(required=required) as stops:
            if not stops:
                return None
            queue_continuation(self.session, orch_run, ticket, continuation)
            return self._pause_orchestration(orch_run, ticket, message=RELOAD_YIELD_MESSAGE)

    def _settle_finished_stage(
        self,
        orch_run: OrchestrationRun,
        budget: SubtreeBudget,
        stages_run: int,
        *,
        terminal: bool,
    ) -> int:
        """Book a stage whose work has returned, before the gate and the next dispatch.

        The lease renewal is the point: the in-flight-child veto lapses the
        instant a stage's last agent exits, and the gate/handoff that follows is
        the window the sweeper used to reclaim a healthy run in.
        """
        self._renew_lease(orch_run)
        budget.consume(terminal=terminal)
        return stages_run + 1

    def _renew_lease(self, orch_run: OrchestrationRun) -> None:
        """Stamp this run as alive, and commit so the sweeper's session sees it.

        `touch_lease` is otherwise reachable only through the MCP callback
        service and the external harness, which this driver never crosses: it
        advances its own stages in-process. So every builtin_autopilot run kept
        a null `last_seen_at` and was judged on `started_at` alone — permanently
        "expired" 30 minutes in, held up only by the in-flight-child veto, and
        reclaimable in any gap between stages. Renewing here is what makes the
        lease mean what its name says for this driver too.
        """
        self.callbacks.touch_lease(orch_run)
        self.session.commit()

    def _stage_wants_another_attempt(self, ticket: Ticket, target_key: str) -> bool:
        """Whether this pass should re-dispatch the stage it just ran.

        Several things re-arm a stage mid-pass, and they all mean the same thing
        to this loop: the stage is PENDING again and the work it stands for has
        not been judged, so advancing past it — or running its exit gate — would
        decide an outcome nobody produced.

        **A pinned agent** (`run_scope_settlement`, or a reject naming one): the
        stage goes to that agent next, whatever the run that just ended said. A parallel stage never sets the pin, so its
        flow is untouched.

        **A transient retry** (`run_completion`, via `stage_transient_retry`):
        the run died of infrastructure, so the exit gate would judge a stage that
        never attempted its work and could block the ticket on the very failure
        the retry is about to clear. Bounded by
        `retry_budget.max_transient_retries`, so this cannot spin.

        One predicate rather than two adjacent guards because `execute` is at its
        statement cap, and because the answer they compute is one question.

        For a group run every question is asked of the step the run ended on,
        not the one it was dispatched for (`effective_stage_key`).
        """
        target_key = effective_stage_key(self.session, ticket, target_key)
        if ticket.scope_reroute_agent:
            return True
        # **A repair turn** (`block_repair`, 750): the stage blocked, the block
        # was one an agent can clear, and it was re-armed with the repair agent
        # pinned. Same shape as the two above; consumed by the dispatch.
        if repair_pinned(ticket, target_key):
            return True
        # **A landing still owed** (`run_completion._advance_clean_exit`): a run
        # that PASSED on the terminal stage leaves it PENDING on purpose, because
        # the terminal stage's DONE is the landing's to write and the agent that
        # just ran has not landed anything. Without this the loop reads that
        # deliberate PENDING as an exit, `_advance_after_stage` finds no route out
        # of a terminal stage, and the run closes SUCCEEDED over unlanded work —
        # exactly what a landing-conflict resolver's resolution hit
        # (lg-milestone-that-929).
        if _terminal_stage_owes_a_landing(self.session, self.orch, ticket, target_key):
            return True
        # **A check the operator set** (`run_rule_check_settlement`): a parallel
        # stage's lanes passed, one broke a rule, and no agent is pinned.
        if stage_sent_back(
            self.session, ticket, target_key, self.orch.stage_status(ticket, target_key)
        ):
            return True
        return stage_rearmed_for_latest_run(self.session, ticket, target_key)

    def _complete_run(self, orch_run: OrchestrationRun, ticket: Ticket) -> OrchestrationRun:
        """Close an orchestration run, deriving its status from the ticket's own
        state (a BLOCKED ticket yields a BLOCKED run, anything else SUCCEEDED)."""
        cancelled = orchestration_cancel_requested(orch_run.id)
        if cancelled:
            status = OrchestrationRunStatus.CANCELLED
        elif ticket.state == TicketState.BLOCKED:
            status = OrchestrationRunStatus.BLOCKED
        else:
            status = OrchestrationRunStatus.SUCCEEDED
        self.callbacks.complete_orchestration(
            orch_run,
            ticket,
            status=status,
            message=self._completion_message(status, ticket, cancelled=cancelled),
        )
        self.session.refresh(orch_run)
        return orch_run

    @staticmethod
    def _completion_message(
        status: OrchestrationRunStatus, ticket: Ticket, *, cancelled: bool
    ) -> str:
        """Why this run ended, recorded while the answer is still reachable.

        This path derives BLOCKED from the ticket's state and used to pass "",
        so 29 of 74 blocked runs carry no reason at all
        (lg-workflow-integrity-90). The reason usually existed at the time —
        `blocking_issues` holds it — but it is cleared when the ticket resumes,
        so a message not copied here is not recoverable later. That is the whole
        defect: the data was available exactly once and nobody wrote it down.

        A blocked run with nothing on the ticket still gets a sentence naming the
        stage. It is thin, but it distinguishes "we looked and the ticket said
        nothing" from "nobody recorded anything", which an empty string cannot.
        """
        if cancelled:
            return "Cancelled by operator"
        if status is not OrchestrationRunStatus.BLOCKED:
            return ""
        reason = (ticket.blocking_issues or "").strip()
        if reason:
            return reason
        stage = ticket.workflow_stage_key or "unknown stage"
        return (
            f"Run ended blocked at '{stage}' with no reason recorded on the ticket. "
            "See the ticket's Timeline tab for the stage's own output."
        )

    def _advance_after_stage(
        self,
        ticket: Ticket,
        profile: OrchestrationProfile,
        stage_def: WorkflowStageDef,
        orch_run: OrchestrationRun,
        target_key: str,
    ) -> OrchestrationRun | None:
        """Post-stage advance: gate checks and routing after a stage ran.

        Returns the orchestration run to hand back to the caller when this
        pass must stop here (awaiting a human, gate-blocked, or no route
        forward), or None when the main loop should continue.
        """
        self.session.refresh(ticket)
        instance, stages = self.orch._resolve_stages(ticket)
        if instance and stage_def.agent_group:
            return self._settle_group(ticket, profile, stage_def, instance, stages, orch_run)
        stage_map = parse_stage_map(instance, stages) if instance else {}
        status_after = stage_map.get(target_key, ticket.workflow_stage_status)

        if status_after == StageStatus.AWAITING:
            return self._pause_orchestration(
                orch_run, ticket, message="Awaiting human approval", awaiting=True
            )
        if status_after != StageStatus.DONE:
            # A write-path veto left this stage not DONE (PENDING, BLOCKED, …).
            # Do not run transition gates and do not resolve linear next as pass.
            # A terminal stage the ticket still sits on has no route out, and the
            # loop already declined to re-attempt it: continuing would re-dispatch
            # its agent until `max_stages` with nothing landed.
            if is_terminal_stage(stage_def) and ticket.workflow_stage_key == target_key:
                return self._pause_orchestration(orch_run, ticket)
            return None

        next_route = StateMachine.resolve_next_stage_key(
            stages,
            self.orch._resolve_transitions(ticket),
            target_key,
            outcome="pass",
        )
        next_key = next_route.to_key if next_route else None
        if next_key:
            decision = self.gates.run_gates_with_autofix(
                ticket,
                profile,
                stage_def,
                instance,
                stages,
                orch_run,
                from_stage=target_key,
                to_stage=next_key,
            )
            if decision is GateDecision.BLOCKED:
                self.session.refresh(orch_run)
                return orch_run
            if decision is GateDecision.REROUTED:
                # Stage was routed back to itself for an inline retry; the
                # main loop re-runs it this same pass.
                return None
            # GateDecision.PASS falls through to advance normally.

        if not next_key:
            return self._pause_orchestration(orch_run, ticket)
        return None

    def _settle_group(
        self,
        ticket: Ticket,
        profile: OrchestrationProfile,
        stage_def: WorkflowStageDef,
        instance: WorkflowInstance,
        stages: list[WorkflowStageDef],
        orch_run: OrchestrationRun,
    ) -> OrchestrationRun | None:
        """After a grouped step's run: the combined gate once the span is settled.

        None continues the loop: an incomplete span re-picks its first
        incomplete step, a passed gate advances, a failed one re-runs the group.
        """
        settlement = settle_group(
            self.gates,
            ticket,
            profile,
            stage_def,
            instance,
            stages,
            orch_run,
            transitions=self.orch._resolve_transitions(ticket),
        )
        if settlement is GroupSettlement.BLOCKED:
            self.session.refresh(orch_run)
            return orch_run
        if settlement is GroupSettlement.NO_ROUTE:
            return self._pause_orchestration(orch_run, ticket)
        return None

    def _run_owed_gate(
        self, ticket: Ticket, profile: OrchestrationProfile, orch_run: OrchestrationRun
    ) -> OrchestrationRun | None:
        """Gate the last finished stage if no pass has (`services.owed_gate`).

        Returns the run to hand back when the gate blocked the ticket, or None
        to go on: it passed, or it sent the stage back and the loop re-runs it.
        """
        instance, stages = self.orch._resolve_stages(ticket)
        if not instance or not stages:
            return None
        owed = owed_gate(self.session, ticket, stages, parse_stage_map(instance, stages))
        if owed is None:
            return None
        skip = unrunnable_owed_gate(self.session, ticket, owed)
        logger.warning(
            "%s: '%s' finished (%s) without its gate; %s",
            ticket.external_id,
            owed.stage.key,
            owed.run.run_code,
            skip.message if skip else "running it now",
        )
        if skip is None:
            return self._advance_after_stage(ticket, profile, owed.stage, orch_run, owed.stage.key)
        route = StateMachine.resolve_next_stage_key(
            stages, self.orch._resolve_transitions(ticket), owed.stage.key, outcome="pass"
        )
        record_gate_evaluation(
            self.session,
            self.callbacks,
            ticket,
            orch_run,
            skip,
            from_stage=owed.stage.key,
            to_stage=route.to_key if route else "",
        )
        return None

    def _has_child_tickets(self, ticket: Ticket) -> bool:
        # An undecided or deferred finding filed under it is not its work (`discovered_work`).
        return has_owned_children(self.session, ticket.id)

    def _finalize_aggregator_parent(
        self, orch_run: OrchestrationRun, ticket: Ticket
    ) -> OrchestrationRun:
        """Complete a parent ticket without running any of its own stages and close
        the run. Called only once every child is complete; the finalize/mark-done
        decision (including the no-terminal-stage fallback) lives in
        finalize_aggregator_ticket."""
        finalize_aggregator_ticket(self.session, self.orch, ticket)
        self.session.refresh(ticket)
        return self._complete_run(orch_run, ticket)

    def _pause_orchestration(
        self,
        orch_run: OrchestrationRun,
        ticket: Ticket,
        *,
        message: str = "",
        awaiting: bool = False,
    ) -> OrchestrationRun:
        """Mark this orchestration run SUCCEEDED (the run itself didn't fail —
        it's just pausing here: awaiting approval, hit its stage limit, or has
        nothing left to do this pass) and return it for the caller to return.

        `awaiting` says this pause is a gate a person may now owe, which is the
        one case where *why* the run stopped changes what happens to its host
        capacity lease: a park automation will sign keeps it, and a park a person
        owes gives it back as PARK_RELEASED so the re-acquire is legible on the
        ticket. The `finally` in `execute()` still releases it either way — this
        only decides the reason, and whether it is held a moment longer.
        """
        if awaiting:
            orchestration_capacity.release_for_park(
                self.session, orch_run, ticket, _pending_gate_approval(self.session, ticket)
            )
        self.callbacks.complete_orchestration(
            orch_run,
            ticket,
            status=OrchestrationRunStatus.SUCCEEDED,
            message=message,
        )
        self.session.refresh(orch_run)
        return orch_run

    @staticmethod
    def _should_stop_orchestration(ticket: Ticket, orch_run: OrchestrationRun) -> bool:
        if orchestration_cancel_requested(orch_run.id):
            return True
        if ticket.state in CLOSED_TICKET_STATES:
            return True
        return ticket.state == TicketState.BLOCKED and not blocked_by_interruption(ticket)

    def _resolve_stages_with_recovery(
        self, ticket: Ticket
    ) -> tuple[WorkflowInstance | None, list[WorkflowStageDef], str | None]:
        """Resolve the ticket's workflow stages, recovering a stage BLOCKED only
        by a server restart (not a genuine failure) before the caller picks the
        next stage to run. Returns the recovered stage key alongside the
        (possibly re-resolved) instance/stages, so the caller can tell a
        parallel stage it's being resumed rather than started fresh.
        """
        instance, stages = self.orch._resolve_stages(ticket)
        if not instance or not stages:
            return instance, stages, None
        recovered_stage_key = self._recover_interrupted_stage(ticket, instance, stages)
        if recovered_stage_key:
            self.session.refresh(ticket)
            instance, stages = self.orch._resolve_stages(ticket)
        return instance, stages, recovered_stage_key

    def _handle_agentless_stage(
        self,
        ticket: Ticket,
        orch_run: OrchestrationRun,
        stage_def: WorkflowStageDef,
        target_key: str,
        *,
        auto_approve: bool = False,
    ) -> OrchestrationRun | None:
        """Handle a stage with no agent to run (the final `done` stage, or a
        human-approval gate). Returns None if the caller should `continue` the
        loop (workflow just finished, or the gate auto-resolved), else the
        `orch_run` to return now.
        """
        # Every agentless stage, not only the terminal one: landing runs the
        # tree's verify suite, which takes minutes, and a human gate can wait
        # days. Left on the last agent stage, the run read as idle there.
        orch_run.current_stage_key = target_key
        self.session.add(orch_run)
        self.session.commit()
        if is_terminal_stage(stage_def):
            self.orch.finalize_workflow(ticket)
            self.session.refresh(ticket)
            return None
        # Agentless stages with no human-required exit actions are not gates —
        # they complete and advance (AC-5).
        resolution = resolve_exit_actions(stage_def, None)
        if not resolution.human_required_actions:
            instance, stages = self.orch._resolve_stages(ticket)
            if instance and stages:
                set_stage_status(ticket, instance, stages, target_key, StageStatus.DONE)
                self.session.add(ticket)
                self.session.add(instance)
                self.session.commit()
            return None
        self.orch.enter_human_gate(ticket, stage_key=target_key)
        self.session.refresh(ticket)
        if resolve_gate_if_permitted(
            self.session, ticket, orch_run, stage_def, auto_approve=auto_approve
        ):
            return None
        return self._pause_orchestration(
            orch_run, ticket, message="Awaiting human approval", awaiting=True
        )

    def _dispatch_agent_stage(
        self,
        ticket: Ticket,
        orch_run: OrchestrationRun,
        stage_def: WorkflowStageDef,
        target_key: str,
        *,
        auto_approve: bool,
        timeout_seconds: int | None,
        stop_at_stage_key: str | None,
        resuming: bool,
    ) -> bool:
        """Run a parallel or sequential agent stage; True means stop the loop."""
        # A repair-pinned parallel stage runs as ONE sequential run under the
        # repair agent, not as a fan-out. Fanning out would re-dispatch the
        # members and leave the pin unconsumed, which is why 750 excluded
        # parallel stages from the repair turn at all; dispatching sequentially
        # is what lets the pin be honoured (802). `resolve_stage_execution`
        # answers with the pin before it reaches its parallel branch, so the
        # sequential path resolves the repair agent and the dispatch clears it.
        if stage_def.stage_type == "parallel" and not repair_pinned(ticket, target_key):
            return self._run_parallel_stage_or_stop(
                ticket,
                orch_run,
                stage_def,
                target_key,
                auto_approve=auto_approve,
                timeout_seconds=timeout_seconds,
                resuming=resuming,
            )
        return self._run_sequential_stage(
            ticket,
            orch_run,
            target_key,
            auto_approve=auto_approve,
            timeout_seconds=timeout_seconds,
            stop_at_stage_key=stop_at_stage_key,
        )

    def _run_parallel_stage_or_stop(
        self,
        ticket: Ticket,
        orch_run: OrchestrationRun,
        stage_def: WorkflowStageDef,
        target_key: str,
        *,
        auto_approve: bool,
        timeout_seconds: int | None = None,
        resuming: bool,
    ) -> bool:
        """Run a parallel stage. Returns True if the caller should stop and
        return `orch_run` now (the stage failed), False to keep going.
        """
        ok, message = self._execute_parallel_stage(
            ticket,
            orch_run,
            stage_def,
            target_key,
            auto_approve=auto_approve,
            timeout_seconds=timeout_seconds,
            resuming=resuming,
        )
        if ok:
            return False
        if orch_run.status is OrchestrationRunStatus.BLOCKED:
            # The stage's own routing already blocked the ticket and ended this
            # run — a rework pause at the loop cap, or a transient failure with
            # no repair turn left — and filed its own inbox item. Blocking again
            # re-reads the reviewers' joined text as an agent's handover, and a
            # reviewer writing "for a human" files a second, empty HUMAN_ACTION
            # card beside the pause (lg-durable-remote-336).
            return True
        self.callbacks.block_ticket(
            orch_run,
            ticket,
            # The members' own failure text, joined — a reviewer asking for a
            # person is an agent asking, so the handover check still applies.
            origin=BlockOrigin.AGENT,
            repair=RepairPolicy.offer(),
            stage_key=target_key,
            message=message or "Parallel stage failed",
        )
        # Settled here with this orchestration, so the block may have armed its
        # repair turn instead of ending the drive: re-run the stage under it.
        if repair_pinned(ticket, target_key):
            return False
        return True

    def _run_sequential_stage(
        self,
        ticket: Ticket,
        orch_run: OrchestrationRun,
        target_key: str,
        *,
        auto_approve: bool,
        timeout_seconds: int | None = None,
        stop_at_stage_key: str | None,
    ) -> bool:
        """Run a single-agent stage. Returns True if the caller should stop
        and return `orch_run` now (paused at `stop_at_stage_key`, or the
        sub-agent failed), False to keep processing this pass normally.
        """
        covered = group_keys_for_dispatch(self.orch, ticket, target_key)
        completed = execute_stage_run(
            self,
            ticket,
            orch_run,
            target_key,
            covered=covered,
            auto_approve=auto_approve,
            timeout_seconds=timeout_seconds,
        )
        # A group run's step moved with the agent: settle the one it ended on.
        ended_on = completed.stage_key
        # Finished by someone else while the stage ran (the reaper, a cancel):
        # the ticket is no longer this driver's to move (lg-intervention-guards-3116).
        if driver_outlived(self.session, orch_run, attempted=f"result of '{ended_on}'"):
            return True
        self.session.refresh(ticket)

        if completed.status == RunStatus.CANCELLED:
            # A stop is not a failure: completion left the stage PENDING with no
            # block. Falling through to the failure branch below blocked the
            # ticket "Cancelled by operator" on every Pause (orch_c45108,
            # orch_3cccb4, orch_1633cb all ended BLOCKED).
            if orchestration_cancel_requested(orch_run.id):
                self._complete_run(orch_run, ticket)
            else:
                self._pause_orchestration(
                    orch_run, ticket, message=f"Paused: the run on '{target_key}' was stopped"
                )
            return True

        if stop_at_stage_key and stop_at_stage_key in {target_key, *covered}:
            self.callbacks.complete_orchestration(
                orch_run,
                ticket,
                status=OrchestrationRunStatus.SUCCEEDED,
                message=f"Paused at stage {target_key}",
            )
            return True

        if completed.status != RunStatus.SUCCEEDED:
            # An agent is pinned for this stage's next run (`stage_agent_pin`, or a
            # reject naming one): don't block; let this pass continue so the stage
            # re-dispatches to the agent the pin names.
            if ticket.scope_reroute_agent:
                return False
            # The boundary check parked this stage on an approval rather than
            # running it (see services.handoff_boundary). Nothing failed and
            # nothing is wrong with the ticket — a human has been asked whether
            # the tree the stage would run on is the one it should. Pause, so the
            # answer arrives at an inbox item instead of a blocked ticket.
            if ticket.workflow_stage_status == StageStatus.AWAITING:
                self._pause_orchestration(orch_run, ticket, message="Awaiting human approval")
                return True
            # `run_completion` judged this failure transient and re-armed the
            # stage. Blocking here would overwrite a PENDING stage with the
            # stderr of a run that never reached the work — the ticket parked on
            # a server reload, which is what the retry exists to stop. Let the
            # pass continue; the loop re-dispatches.
            if stage_rearmed_for_latest_run(self.session, ticket, ended_on):
                return False
            # `run_completion` classified the failure and, when it could, re-armed
            # the stage for its repair turn (750) — the loop re-runs it inline.
            if repair_pinned(ticket, ended_on):
                return False
            self.callbacks.block_ticket(
                orch_run,
                ticket,
                # The stage sub-agent's own stderr.
                origin=BlockOrigin.AGENT,
                # `run_completion` settled this block with the orchestration in
                # hand and armed no repair, so its recorded reason stands; this is
                # only reached unsettled if completion itself broke.
                repair=RepairPolicy.withheld(
                    f"The run on '{ended_on}' failed and its completion re-armed nothing."
                ),
                stage_key=ended_on,
                message=completed.stderr or "Stage sub-agent failed",
            )
            return True

        return False

    def _execute_parallel_stage(
        self,
        ticket: Ticket,
        orch_run: OrchestrationRun,
        stage_def: WorkflowStageDef,
        stage_key: str,
        *,
        auto_approve: bool = False,
        timeout_seconds: int | None = None,
        resuming: bool = False,
    ) -> tuple[bool, str]:
        specs = stage_def.parallel_agents
        if not specs:
            self.orch.finalize_stage(ticket, stage_key, status=StageStatus.DONE)
            self.session.refresh(ticket)
            return True, ""

        # A fresh start of a stage that ran before is a RE-review, measured at
        # ~300k tokens a round. `decide_lenses` re-runs the rejecting lens, any
        # lens whose reads the rework touched, and anything it cannot be sure of.
        decisions = [] if resuming else decide_lenses(self.session, ticket, stage_def, stage_key)
        pending_specs = (
            self._incomplete_parallel_specs(ticket, stage_def, stage_key, specs)
            if resuming
            else [decision.spec for decision in decisions if decision.rerun]
        )
        if decisions:
            record_relens_decisions(self.session, ticket, stage_def, stage_key, decisions)
        if not pending_specs:
            # Every member already succeeded before a crash (resuming), or every
            # lens passed and the rework touched nothing it read (re-review).
            self.orch.finalize_stage(ticket, stage_key, status=StageStatus.DONE)
            self.session.refresh(ticket)
            return True, ""

        runs = self._start_parallel_stage_runs(
            ticket,
            orch_run,
            stage_def,
            stage_key,
            pending_specs,
            auto_approve=auto_approve,
            timeout_seconds=timeout_seconds,
        )
        # Every member here was opened by the call above, so the pass stamped all
        # of them and a checkout failure may settle all of them.
        tree_error = prepare_tree_for_parallel_stage(
            self.session, ticket, stage_key, runs, stamped=runs
        )
        if tree_error:
            return False, tree_error
        results = _run_and_collect_parallel_results(runs, self.executor.preflight_ledger)
        return reconcile_parallel_stage(self.session, ticket, orch_run, stage_key, results)

    def _incomplete_parallel_specs(
        self, ticket: Ticket, stage_def: WorkflowStageDef, stage_key: str, specs
    ):
        """Filter a parallel stage's members down to those not already done.

        Only meaningful when resuming a stage interrupted mid-run (e.g. a server
        restart) — a member's most recent run for this exact ticket+stage already
        reflects the current attempt, since a genuine reject/rework reroute always
        starts a fresh attempt for every member instead of reusing this path. Reusing
        an already-succeeded member here avoids redoing work a crash didn't touch,
        while whatever remains still runs concurrently via the normal parallel path.
        """
        called_for = members_called_for(self.session, ticket, stage_def, stage_key)
        return [
            spec
            for spec in specs
            if spec in called_for
            and not member_passed(
                latest_member_run(self.session, ticket, stage_def, stage_key, spec)
            )
        ]

    def _start_parallel_stage_runs(
        self,
        ticket: Ticket,
        orch_run: OrchestrationRun,
        stage_def: WorkflowStageDef,
        stage_key: str,
        specs,
        *,
        auto_approve: bool,
        timeout_seconds: int | None = None,
    ) -> list[AgentRun]:
        runs: list[AgentRun] = []
        for spec in specs:
            run = self.orch.start_run(
                ticket,
                stage_key=stage_key,
                orchestration_run_id=orch_run.id,
                agent_id=spec.agent_id,
                skill_name=spec.skill_name or stage_def.skill_name,
                auto_approve=auto_approve,
                timeout_override_seconds=timeout_seconds,
            )
            runs.append(run)
        return runs

    def _recover_interrupted_stage(self, ticket: Ticket, instance, stages) -> str | None:
        """Clear a stage blocked only by a server restart, not a genuine failure.

        Startup reconciliation marks both the stage and ticket BLOCKED. The execute
        loop admits only exact interruption markers so this method can re-arm that
        stage; genuine failures remain stopped. next_executable_stage() otherwise
        refuses every BLOCKED stage, so Continue Run would silently no-op forever.

        Returns the recovered stage key (so callers can tell _execute_parallel_stage
        this is a resume, not a fresh attempt) or None if nothing needed recovering.
        """
        stage_map = parse_stage_map(instance, stages)
        if not blocked_by_interruption(ticket):
            return None
        stage_key = interrupted_stage_key(self.session, ticket, stage_map)
        if not stage_key:
            return None

        set_stage_status(ticket, instance, stages, stage_key, StageStatus.PENDING)
        ticket.blocking_issues = ""
        self.session.add(ticket)
        self.session.add(instance)
        self.session.commit()
        return stage_key


def _terminal_stage_owes_a_landing(
    session: Session, orch: OrchestrationService, ticket: Ticket, target_key: str
) -> bool:
    """Whether a *passing* run left the terminal stage PENDING for the landing.

    Narrow on purpose, because the re-attempt this authorises is what turns a
    finished run into another pass of the loop. All of these must hold, and
    each excludes a state that must NOT re-dispatch:

    * it is this ticket's current stage and PENDING — a stage elsewhere in
      the map is not this question;
    * the stage is TERMINAL — an ordinary stage left PENDING is the loop's
      own business and re-dispatching it would spin;
    * the stage is AGENTLESS — the landing is owed by a terminal *marker*,
      whose next pass finalizes through `_finish_workflow` and lands. A
      terminal stage that names an agent of its own is PENDING after every
      pass it makes, so without this the loop would re-dispatch that agent
      until `max_stages` with nothing landed. No live template has one, but
      `studio_workflow_validation` does not forbid authoring one;
    * its most recent run SUCCEEDED — a cancelled run leaves the terminal
      stage PENDING too, and re-dispatching there restarts work a human
      stopped;
    * that run reported no verdict worse than `pass` — a report of
      `blocked`/`fail` sets the stage BLOCKED rather than PENDING, so an
      agent that resolved the conflict and then reported `blocked` still
      blocks instead of having its work landed over its own word.

    The last is carried by the one before it: the only path that leaves a
    terminal stage PENDING on a SUCCEEDED run is the pass branch in
    `run_completion._advance_clean_exit`. The repair pin is consumed at
    dispatch and asked before this predicate, so a resolver's own turn is
    not the dispatch this clause authorises.
    """
    latest = latest_run_for_stage(session, ticket, target_key)
    if latest is None or latest.status is not RunStatus.SUCCEEDED:
        return False
    # Resolved here rather than taken from the caller so the predicate
    # cannot be told the wrong answer by a second call site.
    stage_def = orch.stage_definition(ticket, target_key)
    if stage_def is None or not is_terminal_stage(stage_def):
        return False
    return is_agentless_stage(stage_def)


def _orchestrate_incomplete_children(
    builtin: BuiltinOrchestrator,
    ticket: Ticket,
    profile: OrchestrationProfile,
    *,
    parent_run: OrchestrationRun,
    auto_approve: bool = False,
    timeout_seconds: int | None = None,
    subtree_budget: SubtreeBudget | None = None,
) -> str | None:
    """Run direct child workflows sequentially before advancing the parent.

    `auto_approve`, `timeout_seconds` and `subtree_budget` propagate into each
    nested execute() call, recursively covering the whole descendant subtree —
    without this, every child run would default back to auto_approve=False and
    the agent's own timeout. Module-level so BuiltinOrchestrator stays under
    its size cap.
    """
    children = ordered_children(builtin.session, ticket)
    workspace = workspace_for_ticket(builtin.session, ticket)
    runnable, parked, waiting = partition_children(builtin.session, workspace, children)
    for child in runnable:
        builtin.orch.ensure_workflow_instance(child, commit=True)
        if ticket_workflow_complete(builtin.orch, child):
            continue
        try:
            child_run = BuiltinOrchestrator(builtin.session).execute(
                child,
                profile,
                max_stages=None,
                auto_approve=auto_approve,
                timeout_seconds=timeout_seconds,
                _subtree_budget=subtree_budget,
            )
        except OrchestrationAlreadyRunning as running:
            # Another dispatcher started this child first; its run is the
            # child's work, so wait it out rather than block the parent on it
            # (`services.child_run_wait`).
            settled = await_child_run(builtin.session, parent_run, running)
            if settled is None:
                return f"Stopped while waiting on {child.title} ({running.run_code})"
            child_run = settled
        builtin.session.refresh(ticket)
        builtin.session.refresh(child)
        stopped = _child_stop_reason(builtin, child, child_run)
        if stopped is not None:
            return stopped
    if waiting:
        # Reported after the loop for the same reason parking is: the rest of the
        # subtree keeps moving, and the parent stays incomplete because the work
        # is still owed. Distinct from parked, which is owed by a person — this
        # is owed by another ticket, and naming it is the whole value.
        # Composing the line is `services.hold_line`'s job, not this driver's:
        # it owns the width the message is stored in, so the line is bounded by
        # its budget rather than by the cut at the storage site (919).
        return render_hold_line(builtin.session, waiting)
    if parked:
        # Every runnable sibling has now had its turn — this is reported after
        # the loop, not on encountering the first parked child, because the
        # point of parking is that the rest of the subtree keeps moving. The
        # parent stays incomplete because the work is still owed.
        return f"Child ticket parked, awaiting a person: {', '.join(parked)}"
    return None


def _child_stop_reason(
    builtin: BuiltinOrchestrator, child: Ticket, child_run: OrchestrationRun
) -> str | None:
    """What its parent reports when ``child`` ended unfinished, or None when it finished."""
    if child.state == TicketState.BLOCKED:
        return f"Child ticket blocked: {child.title}"
    if child_run.status == OrchestrationRunStatus.BLOCKED:
        return f"Child workflow blocked: {child.title}"
    if yielded_to_reload(child_run):
        return RELOAD_YIELD_MESSAGE
    if not ticket_workflow_complete(builtin.orch, child):
        # Chain the child's own pause reason so a block deeper in the
        # subtree stays visible at every level above it — otherwise a
        # grandparent's run reports only "Child workflow paused" and the
        # blocked grandchild two levels down is invisible from the top.
        reason = (child_run.error_message or "").strip()
        suffix = f" — {reason}" if reason else ""
        return f"Child workflow paused: {child.title}{suffix}"
    return None


def _dependency_hold(session: Session, ticket: Ticket) -> str:
    """Why ``ticket`` may not take its next stage yet, or "" when it may."""
    try:
        refuse_held_dispatch(session, ticket, stage_key=ticket.workflow_stage_key)
    except DependencyHold as hold:
        return str(hold)
    return ""


def _run_and_collect_parallel_results(
    runs: list[AgentRun], preflight_ledger: PreflightLedger
) -> list[ParallelMemberResult]:
    """Run parallel stage members and judge each one.

    Module-level so ``BuiltinOrchestrator`` stays under its size cap. Executing
    the members is this driver's job; deciding what each result *means* is
    ``services.parallel_stage``'s, so both drivers agree.
    """
    results: list[ParallelMemberResult] = []

    def _run_agent(run_id: str) -> ParallelMemberResult:
        with Session(engine) as session:
            worker = CliAgentExecutor(session, preflight_ledger=preflight_ledger)
            run = session.get(AgentRun, run_id)
            if not run:
                raise ValueError(f"Agent run not found: {run_id}")
            worker_ticket = session.get(Ticket, run.ticket_id)
            if not worker_ticket:
                raise ValueError(f"Ticket not found for run: {run_id}")
            # Renewed for the same reason the single-agent stage at
            # `_run_sequential_stage` is: without it `last_seen_at` is never
            # stamped, `agent_run_lease_expired` falls back to `started_at`,
            # and the reconciliation sweep reaps a review lens that is still
            # working the moment it outruns AGENT_RUN_LEASE. These runs are
            # supervised here, so AGENT_RUN_LEASE is the lease they are judged
            # by and this thread is the only thing that renews it.
            with supervised(run.id, host_capacity_for_run(session, run)):
                completed = worker.execute(
                    run,
                    worker_ticket,
                    advance_workflow=False,
                    skip_git_branch=True,
                )
            return member_result_from_run(completed)

    from sqlmodel.pool import StaticPool

    if isinstance(engine.pool, StaticPool):  # py-org: allow-isinstance - SQLAlchemy pool class
        for run in runs:
            try:
                results.append(_run_agent(run.id))
            except Exception as exc:  # noqa: BLE001 - member boundary; recorded as a ParallelMemberResult failure
                results.append(
                    ParallelMemberResult(agent_id=run.agent_id, failure=f"{run.agent_id}: {exc}")
                )
    else:
        with ThreadPoolExecutor(max_workers=max(1, len(runs))) as pool:
            future_map = {pool.submit(_run_agent, run.id): run.agent_id for run in runs}
            for future in as_completed(future_map):
                agent_label = future_map[future]
                try:
                    results.append(future.result())
                except Exception as exc:  # noqa: BLE001 - future.result() re-raises the worker's error; recorded below
                    results.append(
                        ParallelMemberResult(agent_id=agent_label, failure=f"{agent_label}: {exc}")
                    )

    return results


def execute_stage_run(
    driver: BuiltinOrchestrator,
    ticket: Ticket,
    orch_run: OrchestrationRun,
    target_key: str,
    *,
    covered: list[str],
    auto_approve: bool,
    timeout_seconds: int | None,
) -> AgentRun:
    """Start ``target_key``'s run under ``orch_run`` and return it settled."""
    agent_run = driver.orch.start_run(
        ticket,
        stage_key=target_key,
        orchestration_run_id=orch_run.id,
        auto_approve=auto_approve,
        timeout_override_seconds=timeout_seconds,
        group_stage_keys=covered,
    )
    try:
        with supervised(agent_run.id, run_capacity(driver.session, agent_run)):
            return driver.executor.execute(agent_run, ticket)
    except RunStoppedBeforeStart:
        return settle_stopped_before_start(driver.session, agent_run)
