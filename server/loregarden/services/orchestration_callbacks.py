"""Orchestration callback operations — shared by REST API, MCP, and builtin driver."""

from __future__ import annotations

import json
import logging
import secrets
from datetime import datetime, timezone

from loregarden.core.event_bus import event_bus
from loregarden.core.stage_groups import group_members, group_would_be_emptied
from loregarden.mcp.shaped_errors import UnknownWorkspaceSlug
from loregarden.mcp.tool_ids import McpTool
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    Artifact,
    ArtifactKind,
    BlockKind,
    BlockOrigin,
    DispatchSurface,
    EventType,
    ExternalHarness,
    HumanActionTier,
    OrchestrationRun,
    OrchestrationRunStatus,
    StageReportStatus,
    StageStatus,
    StageVerdictChannel,
    Ticket,
    TicketState,
    UnresolvedArtifactKind,
    WorkflowStageDef,
    Workspace,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.agent_group_runs import (
    advance_group_cursor,
    group_run_for_completion,
    judged_stage_def,
)
from loregarden.services.artifact_service import record_blocking_issue
from loregarden.services.artifact_write import write_artifact
from loregarden.services.block_classification import looks_like_human_work
from loregarden.services.block_settlement import BlockSettlement, RepairPolicy, settle_block
from loregarden.services.criterion_settle_check import refuse_pass_with_unsettled
from loregarden.services.dependency_hold import refuse_held_dispatch
from loregarden.services.discovered_work import refuse_undecided
from loregarden.services.finding_bar import refuse_unshown_reject, settle_stage_claim
from loregarden.services.gates.gate_approvals import (
    gate_on_orchestrator_pass,
    request_exit_action_gate,
)
from loregarden.services.gates.gate_dispatch_check import refuse_unchecked_gate
from loregarden.services.hold_line import truncate_for_storage
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_children import (
    fail_in_flight_children,
    stop_children_of_cancelled,
)
from loregarden.services.orchestration_finality import driver_outlived
from loregarden.services.path_claims import validate_plan_files
from loregarden.services.person_gate import refuse_skipping_a_persons_gate
from loregarden.services.plan_premises import validate_plan_premises, validate_survey_scope
from loregarden.services.prepared_action import (
    PreparedAction,
    assess_handover,
)
from loregarden.services.queue_lanes import QueueLaneService
from loregarden.services.requeue import live_stage_run
from loregarden.services.rework_pause import file_rework_pause
from loregarden.services.runs.run_concurrency import (
    OrchestrationAlreadyRunning,
    find_active_orchestration_run,
    find_active_run,
)
from loregarden.services.runs.run_interruption import (
    blocked_by_interruption,
)
from loregarden.services.runs.run_worktree_commit import commit_succeeded_run_worktree
from loregarden.services.sibling_overlap_order import order_on_claim
from loregarden.services.stages.stage_report import Finding
from loregarden.services.stages.stage_retry_budget import (
    DispatchOrigin,
    guard_standalone_stage_dispatch,
)
from loregarden.services.stages.stage_verdict import (
    StageCompletion,
    StageVerdict,
    UnresolvedItem,
    claim_from_tool_outcome,
    collect_signals,
    derive_verdict,
    handoff_expected_for,
    routing_outcome,
)
from loregarden.services.stale_stage_cards import close_stale_stage_cards
from loregarden.services.start_keys import name_run, release_unstarted
from loregarden.services.studio_routing import (
    is_parallel_stage,
    is_prunable_stage,
    prunable_stage_keys,
)
from loregarden.services.tickets.ticket_discovery import looks_like_ticket_uuid
from loregarden.services.tickets.ticket_ids import TicketNotFound, resolve_one
from loregarden.services.tickets.ticket_state_service import STARTABLE_STATES, choose
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.unresolved_ledger import LedgerActor, settle_unresolved
from loregarden.services.workflow_routing import apply_stage_route
from loregarden.services.workflow_state import parse_stage_map, set_stage_status
from loregarden.services.worktree_lifecycle import (
    ReleaseAnswer,
    TicketRelease,
    release_ticket_worktree,
)
from sqlmodel import Session, select

#: The two answers that leave a directory behind. NOT_ATTEMPTED is not one of
#: them: a ticket with no active checkout row has nothing on disk to report.
_CHECKOUT_STAYED = (ReleaseAnswer.REFUSED, ReleaseAnswer.PARKED)


def _report_a_checkout_that_stayed(ticket: Ticket, release: TicketRelease) -> None:
    """Say that a finished ticket's directory is still there, and why.

    Read by its NAMED member, never the answer's truth value: a refusal and a
    parked removal both leave the checkout on disk, and `if
    release_ticket_worktree(...)` counted either as a removal.
    `retire_worktree` already logs the WORKTREE's id; this names the TICKET,
    which is what a person asking "why is this directory still here" has in
    hand, and `loregarden_release_ticket_checkout` is how an agent clears it
    once the work is known to be discarded.
    """
    if release.answer in _CHECKOUT_STAYED:
        logger.warning(
            "%s finished and its checkout stays on disk: %s",
            ticket.external_id,
            release.detail or release.answer.value,
        )


def _orch_code() -> str:
    return f"orch_{secrets.token_hex(3)}"


def _verdict_after_settle(
    verdict: StageVerdict,
    remaining: tuple[UnresolvedItem, ...],
) -> StageVerdict:
    """Keep settle's remaining names; a live PASS with names becomes NEEDS_REWORK."""
    return verdict.after_settle(remaining)


def _refuse_before_writes(
    session: Session,
    ticket: Ticket,
    stage: WorkflowStageDef,
    run: AgentRun | None,
    outcome: str,
    findings: list[Finding] | None,
    advance: bool,
) -> None:
    """Refuse a claim the live agent can still fix in this turn.

    A pass from the stage that settles criteria, with one unsettled
    (`criterion_settle_check`), a reject whose tests do not fail
    (`finding_bar.refuse_unshown_reject`), and an advancing pass whose work the
    orchestrator could not commit (`_commit_before_pass`).
    """
    if claim_from_tool_outcome(outcome) is StageReportStatus.PASS:
        refuse_pass_with_unsettled(session, ticket, stage.key, retry_tool=McpTool.COMPLETE_STAGE)
    refuse_unshown_reject(session, ticket, stage, run, outcome=outcome, findings=findings)
    if advance:
        _commit_before_pass(session, ticket, stage, run, outcome)


def _commit_before_pass(
    session: Session,
    ticket: Ticket,
    stage: WorkflowStageDef,
    run: AgentRun | None,
    outcome: str,
) -> None:
    """Commit the stage's work before a pass is recorded, as a supervised run's end does.

    The orchestrator owns the commit (`workflow_enforcement_v1.md` § GIT / VCS)
    and the handoff no longer refuses work left in the tree for it
    (`run_worktree_commit.orchestrator_commits_stage_end`). A stage finished
    through this tool (a terminal agent, an outside harness) has no run end to
    commit at, so it commits here; without this, a stage that kept the rule
    would hand the next stage a tree with its work uncommitted. A parallel
    stage commits once, in its reconcile, after every member is back.

    Raised before anything is written, so a commit git refuses reaches the agent
    as a tool error with the stage untouched, and it can fix the cause and call
    again.
    """
    if is_parallel_stage(stage) or claim_from_tool_outcome(outcome) is not StageReportStatus.PASS:
        return
    # The commit's hooks take minutes. What is staged by now (`complete_stage`'s
    # lease touch, nothing of the verdict) must not hold the write lock across them.
    session.commit()
    commit = commit_succeeded_run_worktree(session, ticket, run)
    if commit.error:
        raise ValueError(
            "Stage not completed: the orchestrator could not commit this stage's "
            f"work ({commit.error}). Fix what refused the commit, then call "
            f"{McpTool.COMPLETE_STAGE} again."
        )


def _reconcile_and_advance_group(
    session: Session,
    orch: OrchestrationService,
    ticket: Ticket,
    group_run: AgentRun | None,
    *,
    completed_key: str,
    stage_map: dict[str, StageStatus],
) -> Ticket:
    orch.reconcile_ticket(ticket)
    session.refresh(ticket)
    advance_group_cursor(
        session, ticket, group_run, completed_key=completed_key, stage_map=stage_map
    )
    return ticket


class OrchestrationCallbackService:
    def __init__(self, session: Session) -> None:
        self.session = session
        self.orch = OrchestrationService(session)

    def resolve_ticket(
        self,
        *,
        ticket_id: str | None = None,
        external_id: str | None = None,
        workspace_slug: str | None = None,
    ) -> Ticket:
        if ticket_id:
            ticket = self.session.get(Ticket, ticket_id)
            if ticket:
                return ticket
            if looks_like_ticket_uuid(ticket_id):
                raise TicketNotFound(ticket_id)
            external_id = external_id or ticket_id

        if not external_id:
            raise TicketNotFound("")
        if workspace_slug:
            ws = self.session.exec(
                select(Workspace).where(Workspace.slug == workspace_slug)
            ).first()
            if ws:
                try:
                    return resolve_one(self.session, external_id, workspace_id=ws.id)
                except TicketNotFound:
                    # silent-ok: the scoped miss falls through to the unscoped lookup
                    # below, which raises its own TicketNotFound if that misses too
                    pass
        # Unscoped: the workspace prefix in a structured id names the workspace. A
        # bare number or a repeated legacy id does not, and is refused by name.
        return resolve_one(self.session, external_id)

    def get_active_orchestration_run(self, ticket_id: str) -> OrchestrationRun | None:
        """The run in flight for this ticket. Delegates to `run_concurrency`."""
        return find_active_orchestration_run(self.session, ticket_id)

    def claim_orchestration_run(
        self,
        ticket: Ticket,
        *,
        driver=None,
        profile_slug: str = "",
        auto_approve: bool = False,
        approve_design_plans: bool = True,
        auto_repair: bool = True,
        stop_at_stage_key: str = "",
        timeout_override_seconds: int | None = None,
        idempotency_key: str = "",
    ) -> OrchestrationRun:
        """Reserve this ticket's orchestration before anything executes it.

        `schedule_orchestration` hands the work to a background thread, and the
        run row is created *there* — so a caller that dispatches and then reads
        the row back to bind to it is racing that thread, and loses. Two things
        went wrong that way: an admission reservation never bound, leaving a
        slot claimed but naming nothing that any release could find; and a lane
        read no run, concluded its dispatch had been refused, and left its entry
        queued while the orchestration ran outside any lane.

        Claiming here closes the window — the caller has an id before a thread
        exists — and `start_orchestration_run` adopts this row rather than
        opening a second one.

        A keyed claim is one caller's own start, so it never hands back a run it
        did not open: the caller looks that run up by the key instead.
        """
        active = self.get_active_orchestration_run(ticket.id)
        if active and idempotency_key:
            raise OrchestrationAlreadyRunning(active)
        if active:
            return active

        if driver is None or not profile_slug:
            # Resolved here so both callers stay one line; an explicit driver
            # (an API or MCP override) still wins over the workspace default.
            from loregarden.services.orchestration_profile import resolve_orchestration_profile

            workspace = workspace_for_ticket(self.session, ticket)
            if not workspace:
                raise UnknownWorkspaceSlug(ticket.external_id)
            profile = resolve_orchestration_profile(workspace)
            driver = driver or profile.unattended_driver
            profile_slug = profile_slug or profile.slug

        run = OrchestrationRun(
            run_code=_orch_code(),
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            driver=driver,
            profile_slug=profile_slug,
            status=OrchestrationRunStatus.QUEUED,
            current_stage_key=ticket.workflow_stage_key,
            auto_approve=auto_approve,
            approve_design_plans=approve_design_plans,
            auto_repair=auto_repair,
            stop_at_stage_key=stop_at_stage_key or "",
            timeout_override_seconds=timeout_override_seconds,
            idempotency_key=idempotency_key,
        )
        self.session.add(run)
        self.session.commit()
        self.session.refresh(run)
        return run

    def touch_lease(self, run: OrchestrationRun) -> None:
        """Renew a run's lease. Called by every write that names it.

        The lease is what lets `_occupant_is_live` stop trusting `status`, which
        only the run's own owner ever moves — so a harness that walked away held
        its lane permanently rather than until restart. Renewing it here means
        the work itself vouches for the run: a slow-but-live session keeps its
        lane with no human in the loop, and an abandoned one stops being
        indistinguishable from a busy one.
        """
        run.last_seen_at = datetime.now(timezone.utc)
        self.session.add(run)

    def _finish_orchestration_run(
        self,
        run: OrchestrationRun,
        *,
        status: OrchestrationRunStatus,
        message: str = "",
    ) -> None:
        """Put an orchestration run into a terminal status and give its lane back.

        The single exit for every terminal status. A lane is held for the life of
        an orchestration, so reaching a terminal status and releasing the lane are
        one transition, not two things a caller is trusted to remember — and the
        one caller that forgot (`block_ticket`) left the lane entry reading ACTIVE
        for as long as the row existed. Nothing selects a terminal orchestration
        again, so that residue is permanent, and `ticket_activity` reports the
        ticket as running from then on however finished it is.

        Callers mutate the ticket first and let the commit here carry it; the
        run's own terminal fields are set here so no caller can set a status
        without the release. In-flight child agent runs are failed in the same
        turn: leaving them ``RUNNING`` is how a finished ticket kept a Running
        badge on the home board after its lane was already empty.
        """
        run.status = status
        release_unstarted(run)
        run.error_message = truncate_for_storage(message)
        run.finished_at = datetime.now(timezone.utc)
        self.session.add(run)
        self.session.commit()
        stop_children_of_cancelled(self.session, run)
        fail_in_flight_children(self.session, self.orch, run)
        self._release_execution_lane(run)

    def abandon_claim(self, run: OrchestrationRun, *, message: str) -> None:
        """Fail a claim nothing will adopt, so it stops looking live.

        A claim is only a promise that work is about to start. When the dispatch
        it was made for refuses, leaving it QUEUED would block every later start
        of this ticket on an orchestration that never began.
        """
        self._finish_orchestration_run(run, status=OrchestrationRunStatus.FAILED, message=message)

    def start_orchestration_run(
        self,
        ticket: Ticket,
        *,
        driver,
        profile_slug: str,
        auto_approve: bool = False,
        approve_design_plans: bool = True,
        auto_repair: bool = True,
        stop_at_stage_key: str = "",
        timeout_override_seconds: int | None = None,
        external_harness: ExternalHarness | None = None,
        idempotency_key: str = "",
    ) -> OrchestrationRun:
        # Starting work is what earns a ticket its workflow instance. This used
        # to happen on the read path — `GET /api/tickets` created one per row as
        # a side effect of serializing — so a ticket only had a cursor once
        # somebody had looked at it. Removing that write (606) put the
        # initialisation here, where a write belongs.
        # Every dispatcher reaches this, so the one guard here covers them all:
        # a run's finding is not work until its scope is decided (`discovered_work`).
        refuse_undecided(self.session, ticket)
        self.orch.ensure_workflow_instance(ticket, commit=True)

        active = self.get_active_orchestration_run(ticket.id)
        if active and active.status == OrchestrationRunStatus.QUEUED:
            # The claim this execution was dispatched for. Adopt it, so whoever
            # bound a slot to that id follows the work it stands for.
            return self._adopt_claim(
                active,
                ticket,
                driver=driver,
                profile_slug=profile_slug,
                timeout_override_seconds=timeout_override_seconds,
                external_harness=external_harness,
                idempotency_key=idempotency_key,
            )
        if active:
            raise OrchestrationAlreadyRunning(active)

        if ticket.state in CLOSED_TICKET_STATES:
            now = datetime.now(timezone.utc)
            run = OrchestrationRun(
                run_code=_orch_code(),
                ticket_id=ticket.id,
                workspace_id=ticket.workspace_id,
                driver=driver,
                profile_slug=profile_slug,
                status=OrchestrationRunStatus.SUCCEEDED,
                external_harness=external_harness,
                idempotency_key=idempotency_key,
                current_stage_key=ticket.workflow_stage_key,
                error_message="Nothing to orchestrate",
                started_at=now,
                finished_at=now,
            )
            self.session.add(run)
            self.session.commit()
            self.session.refresh(run)
            return run

        if ticket.state in STARTABLE_STATES:
            self.orch.start_ticket(ticket)
            self.session.refresh(ticket)

        run = OrchestrationRun(
            run_code=_orch_code(),
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            driver=driver,
            profile_slug=profile_slug,
            status=OrchestrationRunStatus.RUNNING,
            external_harness=external_harness,
            idempotency_key=idempotency_key,
            current_stage_key=ticket.workflow_stage_key,
            auto_approve=auto_approve,
            approve_design_plans=approve_design_plans,
            auto_repair=auto_repair,
            stop_at_stage_key=stop_at_stage_key or "",
            timeout_override_seconds=timeout_override_seconds,
            started_at=datetime.now(timezone.utc),
        )
        self.session.add(run)
        self.session.commit()
        self.session.refresh(run)

        event_bus.publish(
            self.session,
            EventType.ORCHESTRATION_RUN_STARTED,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            payload={"run_code": run.run_code, "driver": driver.value, "profile": profile_slug},
        )
        return run

    def _adopt_claim(
        self,
        run: OrchestrationRun,
        ticket: Ticket,
        *,
        driver,
        profile_slug: str,
        timeout_override_seconds: int | None = None,
        external_harness: ExternalHarness | None = None,
        idempotency_key: str = "",
    ) -> OrchestrationRun:
        """Turn a claim into the running orchestration it stood for.

        `auto_approve`, `stop_at_stage_key` and the timeout stay the claim's
        when already set: they were answered by whoever queued the ticket.
        """
        if ticket.state in STARTABLE_STATES:
            self.orch.start_ticket(ticket)
            self.session.refresh(ticket)

        if timeout_override_seconds is not None and run.timeout_override_seconds is None:
            run.timeout_override_seconds = timeout_override_seconds
        run.status = OrchestrationRunStatus.RUNNING
        run.driver = driver
        run.profile_slug = profile_slug
        run.external_harness = external_harness
        name_run(self.session, run, idempotency_key)
        run.current_stage_key = ticket.workflow_stage_key
        run.started_at = datetime.now(timezone.utc)
        self.session.add(run)
        self.session.commit()
        self.session.refresh(run)

        event_bus.publish(
            self.session,
            EventType.ORCHESTRATION_RUN_STARTED,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            payload={"run_code": run.run_code, "driver": driver.value, "profile": profile_slug},
        )
        return run

    def start_stage(
        self,
        orch_run: OrchestrationRun,
        ticket: Ticket,
        *,
        stage_key: str,
        agent_id: str = "",
        force: bool = False,
    ) -> Ticket:
        self.touch_lease(orch_run)
        # Same reason as start_orchestration_run: a stage started directly on an
        # untouched ticket is still the moment work begins, and nothing on the
        # read path sets this up any more (606).
        self.orch.ensure_workflow_instance(ticket, commit=True)
        instance, stages = self.orch._resolve_stages(ticket)
        if not instance or not stages:
            raise ValueError("Ticket has no workflow instance")

        # Which channel carried the verdict, observed rather than inferred. The
        # alternative — deducing "the tool was used" from the stage having moved
        # without a sentinel — is the kind of reasoning that produced this
        # milestone's wrong adherence numbers (lg-workflow-integrity-95).
        active = find_active_run(self.session, ticket.id)
        if active is not None and active.stage_key == stage_key:
            active.verdict_channel = StageVerdictChannel.TOOL
            self.session.add(active)

        if stage_key not in parse_stage_map(instance, stages):
            raise ValueError(f"Unknown stage key: {stage_key}")

        stage_map = parse_stage_map(instance, stages)
        if stage_map.get(stage_key) == StageStatus.WONT_DO:
            raise ValueError(f"Stage '{stage_key}' is marked won't do")

        # This path never reaches `start_run` and creates no AgentRun, so it is
        # counted by neither the orchestrator loop nor the run seam: it needs its
        # own check site. Before the first write, or a refusal would leave the
        # stage RUNNING with nothing behind it — and on this path there is no
        # AgentRun to make that visible.
        refuse_held_dispatch(self.session, ticket, stage_key=stage_key)
        refuse_unchecked_gate(
            self.session, ticket, stage_key=stage_key, orchestration_run_id=orch_run.id
        )
        guard_standalone_stage_dispatch(
            self.session,
            ticket,
            stage_key,
            stage_already_running=stage_map.get(stage_key) == StageStatus.RUNNING,
            force=force,
            origin=DispatchOrigin(
                surface=DispatchSurface.MCP,
                orchestration_run_id=orch_run.id,
                agent_id=agent_id,
            ),
        )

        set_stage_status(ticket, instance, stages, stage_key, StageStatus.RUNNING)
        if agent_id:
            ticket.next_agent = agent_id
        ticket.last_updated_by = agent_id or "orchestrator"
        ticket.revision += 1
        orch_run.current_stage_key = stage_key
        self.session.add(ticket)
        self.session.add(instance)
        self.session.add(orch_run)
        self.session.commit()
        close_stale_stage_cards(
            self.session, ticket, stage_key, why="Closed when the stage was dispatched again"
        )

        event_bus.publish(
            self.session,
            EventType.STAGE_STARTED,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            payload={"stage_key": stage_key, "orchestration_run_id": orch_run.id},
        )
        return ticket

    def complete_stage(
        self,
        orch_run: OrchestrationRun,
        ticket: Ticket,
        *,
        stage_key: str,
        next_agent: str = "",
        next_stage_key: str = "",
        outcome: str = "pass",
        blocking_issues: str = "",
        advance: bool = True,
        findings: list[Finding] | None = None,
    ) -> StageCompletion:
        self.touch_lease(orch_run)
        instance, stages = self.orch._resolve_stages(ticket)
        if not instance or not stages:
            raise ValueError("Ticket has no workflow instance")
        stage_def = next(s for s in stages if s.key == stage_key)
        # Before any write: a live group run refuses any step but its current one.
        group_run, run = self._stage_runs(ticket, stage_key)
        agent_id = (run.agent_id if run else "") or stage_def.agent_id
        # Before anything is written: the agent is still live.
        _refuse_before_writes(self.session, ticket, stage_def, run, outcome, findings, advance)

        ticket.revision += 1
        ticket.last_updated_by = "orchestrator"

        short_blocking_issues = record_blocking_issue(
            self.session,
            ticket,
            run_id=None,
            stage_key=stage_key,
            message=blocking_issues,
        )

        report, settled_outcome = settle_stage_claim(
            self.session,
            ticket,
            stage_def,
            run,
            agent_id=agent_id,
            outcome=outcome,
            findings=findings,
        )
        tool_claim = claim_from_tool_outcome(settled_outcome)
        claimed_reject = tool_claim is not StageReportStatus.PASS
        verdict = derive_verdict(
            collect_signals(
                self.session,
                ticket,
                report=report,
                tool_outcome=tool_claim,
                stage_def=judged_stage_def(stages, stage_def, run=run),
                handoff_expected=handoff_expected_for(stage_def),
                agent_id=agent_id,
            )
        )
        remaining = settle_unresolved(
            self.session,
            ticket,
            verdict.unresolved,
            LedgerActor(agent_id=agent_id, stage_key=stage_key),
            waivers=tuple(report.waivers) if report else (),
            current_stage_key=stage_key,
            stage_keys_in_order=[stage.key for stage in stages],
            run_id=run.id if run else "",
        )
        verdict = _verdict_after_settle(verdict, remaining)
        route = routing_outcome(verdict)
        names = "\n".join(item.name for item in verdict.unresolved)
        if names:
            short_blocking_issues = record_blocking_issue(
                self.session,
                ticket,
                run_id=run.id if run else None,
                stage_key=stage_key,
                message=names if not blocking_issues else f"{blocking_issues}\n\n{names}",
            )

        gate = (
            gate_on_orchestrator_pass(self.session, ticket, stage_def)
            if advance and verdict.status is StageReportStatus.PASS
            else None
        )
        if gate is not None:
            # The stage is not the orchestrator's to finish: a person resolves
            # the gate, and approving it advances the stage (AC-6).
            set_stage_status(ticket, instance, stages, stage_key, StageStatus.AWAITING)
            ticket.blocking_issues = short_blocking_issues
        elif verdict.status is StageReportStatus.BLOCKED:
            set_stage_status(ticket, instance, stages, stage_key, StageStatus.BLOCKED)
            ticket.blocking_issues = short_blocking_issues
            settle_block(
                self.session,
                ticket,
                orch_run,
                instance=instance,
                stages=stages,
                stage_key=stage_key,
                message=names or short_blocking_issues,
                failed_agent=agent_id,
                declared=BlockKind.DECISION,
                repairable=False,
            )
        elif advance and (verdict.status is StageReportStatus.PASS or claimed_reject):
            transitions = self.orch._resolve_transitions(ticket)
            apply_stage_route(
                ticket,
                instance,
                stages,
                transitions,
                from_key=stage_key,
                outcome=route,
                next_stage_key=next_stage_key,
                next_agent=next_agent,
                blocking_issues=short_blocking_issues,
                orch_run=orch_run,
                # Live call: the ValueError reaches the agent as a tool error.
                strict=True,
            )
        elif advance:
            # A claimed pass the derivation vetoed: do not mark DONE and do not
            # route. The stage stays running so a later sentinel in the same run
            # settles once (R8). An explicit `outcome="reject"` is the other case
            # and routes above — an agent asking to send the work back named a
            # target, and apply_stage_route's reject arm re-arms the stages
            # upstream rather than marking this one DONE.
            ticket.blocking_issues = short_blocking_issues
        elif verdict.status is StageReportStatus.PASS:
            set_stage_status(ticket, instance, stages, stage_key, StageStatus.DONE)
            # See workflow_routing.apply_stage_route: next_agent is only a
            # trusted override on rework (reject), not a normal-pass hint.
            if next_agent and route == "reject":
                ticket.next_agent = next_agent
                ticket.next_status = "Proceed"
            ticket.blocking_issues = short_blocking_issues
        else:
            ticket.blocking_issues = short_blocking_issues

        self.session.add(ticket)
        self.session.add(instance)
        self.session.add(orch_run)
        self.session.commit()

        if verdict.status is StageReportStatus.PASS or claimed_reject:
            event_bus.publish(
                self.session,
                EventType.STAGE_COMPLETED,
                workspace_id=ticket.workspace_id,
                ticket_id=ticket.id,
                payload={
                    "stage_key": stage_key,
                    "orchestration_run_id": orch_run.id,
                    "outcome": route,
                    "workflow_stage_key": ticket.workflow_stage_key,
                },
            )
        # A passed step moves a group run on to its next step (a vetoed pass,
        # a reject, a block or an opened gate leave it where it is).
        passed = advance and gate is None and verdict.status is StageReportStatus.PASS
        _reconcile_and_advance_group(
            self.session,
            self.orch,
            ticket,
            group_run if passed else None,
            completed_key=stage_key,
            stage_map=parse_stage_map(instance, stages),
        )
        # The caller's claim, before the finding bar turned an unadmitted reject into a pass.
        return StageCompletion(claimed=claim_from_tool_outcome(outcome), verdict=verdict)

    def _stage_runs(
        self, ticket: Ticket, stage_key: str
    ) -> tuple[AgentRun | None, AgentRun | None]:
        """`(live group run, newest run on stage_key since a requeue at or before it)`.

        Raises when a live group run is on another step (`group_run_for_completion`).
        """
        return (
            group_run_for_completion(self.session, ticket.id, stage_key),
            live_stage_run(self.session, ticket, stage_key),
        )

    def skip_stage(
        self,
        orch_run: OrchestrationRun,
        ticket: Ticket,
        *,
        stage_key: str,
        reason: str = "",
    ) -> Ticket:
        """Declare a stage won't-do for this ticket, with the reason on record.

        Only a stage the template marks prunable may be skipped, and only before
        it has run — see `is_prunable_stage` for why the allowance is the
        template's to give. The reason is stored as that stage's note rather
        than on `ticket.blocking_issues`: the latter is read by
        `_derive_ticket_state`, so explaining a skip used to flip the ticket to
        BLOCKED whenever the caller's own stage was still RUNNING.
        """
        self.touch_lease(orch_run)
        instance, stages = self.orch._resolve_stages(ticket)
        if not instance or not stages:
            raise ValueError("Ticket has no workflow instance")

        stage_map = parse_stage_map(instance, stages)
        if stage_key not in stage_map:
            raise ValueError(f"Unknown stage key: {stage_key}")
        stage_def = next(s for s in stages if s.key == stage_key)

        if not is_prunable_stage(stage_def):
            offered = prunable_stage_keys(stages)
            hint = ", ".join(f"'{key}'" for key in offered) if offered else "(none)"
            raise ValueError(
                f"Stage '{stage_key}' is required by this workflow and cannot be skipped. "
                f"Skippable stages: {hint}"
            )

        current = stage_map[stage_key]
        if current == StageStatus.RUNNING:
            raise ValueError(
                f"Stage '{stage_key}' is running — report its outcome with complete_stage "
                "instead of skipping it"
            )
        if current == StageStatus.DONE:
            raise ValueError(f"Stage '{stage_key}' already ran and cannot be skipped")
        refuse_skipping_a_persons_gate(self.session, ticket, stage_key)

        emptied = group_would_be_emptied(stages, stage_map, stage_key)
        if emptied:
            siblings = ", ".join(
                f"'{m.key}'" for m in group_members(stages, emptied) if m.key != stage_key
            )
            raise ValueError(
                f"Stage '{stage_key}' is the last remaining member of alternative group "
                f"'{emptied}' and cannot be skipped — one of {siblings} must run. "
                "Pruning every member would leave the ticket deriving DONE with none of "
                "this group's work performed."
            )

        set_stage_status(
            ticket,
            instance,
            stages,
            stage_key,
            StageStatus.WONT_DO,
            note=reason[:500],
        )
        # A cursor left on the stage just pruned reads as "we are here" in the
        # workflow pane, on a stage nothing will ever run. Move it to the first
        # stage still open; reconcile settles the rest.
        if ticket.workflow_stage_key == stage_key:
            resolved = (StageStatus.DONE, StageStatus.WONT_DO)
            stage_map = parse_stage_map(instance, stages)
            for stage in sorted(stages, key=lambda s: s.order):
                if stage_map.get(stage.key) not in resolved:
                    ticket.workflow_stage_key = stage.key
                    ticket.workflow_stage_status = stage_map[stage.key]
                    break
        ticket.revision += 1
        orch_run.current_stage_key = stage_key
        self.session.add(ticket)
        self.session.add(instance)
        self.session.add(orch_run)
        self.session.commit()
        close_stale_stage_cards(
            self.session, ticket, stage_key, why="Closed when the stage was skipped"
        )

        event_bus.publish(
            self.session,
            EventType.STAGE_SKIPPED,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            payload={
                "stage_key": stage_key,
                "orchestration_run_id": orch_run.id,
                "reason": reason,
            },
        )
        self.orch.reconcile_ticket(ticket)
        self.session.refresh(ticket)
        return ticket

    def block_ticket(
        self,
        orch_run: OrchestrationRun,
        ticket: Ticket,
        *,
        origin: BlockOrigin,
        repair: RepairPolicy,
        stage_key: str = "",
        message: str,
        prepared_action: PreparedAction | None = None,
        settlement: BlockSettlement | None = None,
        declared: BlockKind | None = None,
        options: list[str] | None = None,
    ) -> Ticket:
        """Stop this ticket, recording why.

        ``origin`` says who wrote ``message``, and only an agent's words are
        examined for a handover of human work — see `BlockOrigin`. It is required
        rather than defaulted so a new blocking path cannot inherit the wrong
        answer silently.

        ``settlement`` is the caller's own, when it already classified this block
        and decided about its repair turn (`parallel_stage` does). A block whose
        kind is already recorded was settled by the run's own completion, which
        had this orchestration in hand; settling it again here recorded a second,
        false escalation on top of the true one. Otherwise it is settled here,
        once, with this orchestration and ``repair``: `RepairPolicy.offer()` lets
        the block take its repair turn, and when one is armed the stage is
        re-armed under the repair agent and the orchestration is NOT ended — the
        caller sees `repair_pinned` and carries on. `RepairPolicy.withheld(...)`
        records the caller's own reason. Either way the block leaves with a kind
        and a recorded disposition, so nothing arrives on the board looking
        handled when nothing handled it (802).

        ``options`` are a `decision` block's answers, offered on its approval.

        ``declared`` is the kind when the caller knows it and the message would
        not say: a short pointer to the Timeline reads as no kind at all, and the
        text classifier's fallback for that is WORK (lg-machine-resource-2112).

        Refused, changing nothing, when ``orch_run`` is already finished: the
        ticket is then another orchestration's, or settled (`orchestration_finality`).
        """
        if driver_outlived(self.session, orch_run, attempted=f"block on '{stage_key}'"):
            return ticket
        self.touch_lease(orch_run)
        instance, stages = self.orch._resolve_stages(ticket)
        key = stage_key or ticket.workflow_stage_key
        if instance and stages and key:
            set_stage_status(ticket, instance, stages, key, StageStatus.BLOCKED)
            self.session.add(instance)
        # Chosen, not derived: something decided this ticket cannot proceed.
        choose(self.session, ticket, TicketState.BLOCKED, actor="orchestrator", emit=False)
        ticket.blocking_issues = record_blocking_issue(
            self.session,
            ticket,
            run_id=None,
            stage_key=key or "",
            message=message,
        )
        ticket.next_status = "Blocked"
        if key:
            orch_run.current_stage_key = key
        self.session.add(ticket)
        if settlement is None and ticket.block_kind is None:
            settlement = settle_block(
                self.session,
                ticket,
                orch_run,
                instance=instance,
                stages=stages,
                transitions=self.orch._resolve_transitions(ticket),
                stage_key=key or "",
                message=message,
                declared=declared,
                options=options,
                repairable=repair.may_repair,
                no_repair_reason=repair.withheld_reason,
                repair_brief=repair.brief,
            )
        if settlement is not None and settlement.repair_armed:
            # The stage is re-armed under the repair agent; the drive goes on.
            self.session.commit()
            return ticket
        self._finish_orchestration_run(
            orch_run, status=OrchestrationRunStatus.BLOCKED, message=message
        )
        self.record_human_action(
            ticket,
            stage_key=key or "",
            message=message,
            prepared_action=prepared_action,
            origin=origin,
        )
        return ticket

    def record_human_action(
        self,
        ticket: Ticket,
        *,
        stage_key: str,
        message: str,
        prepared_action: PreparedAction | None,
        origin: BlockOrigin,
    ) -> Approval | None:
        """Put a human-gated block in the inbox as an action, not a paragraph.

        Only for blocks that name human work. A block with no prepared action
        still reaches the inbox — otherwise the ladder would be enforced by
        making badly-described work invisible, which strands it — but it arrives
        carrying `assess_handover`'s findings, so what it failed to prepare is
        stated rather than left for a person to notice
        (lg-workflow-integrity-460).

        The marker scan applies to an agent's words only. When the control plane
        writes the message it is reporting a run it stopped, not handing work
        over: nothing prepared an action because nothing was asked to, and
        `assess_handover`'s findings would be addressed to an agent that never
        existed. A control-plane block that *does* carry a prepared action still
        files one — the action is the evidence that this is a real handover.
        """
        if prepared_action is None and origin is BlockOrigin.CONTROL_PLANE:
            return None
        if prepared_action is None and not looks_like_human_work(message):
            return None

        assessment = assess_handover(message=message, action=prepared_action)
        action = prepared_action or PreparedAction(tier=HumanActionTier.MANUAL)
        approval = Approval(
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            kind=ApprovalKind.HUMAN_ACTION,
            title=f"{HUMAN_ACTION_TITLE_PREFIX}{ticket.title}",
            level="medium",
            stage_key=stage_key,
            impact=message,
            tool_name=action.command,
            tool_input_json=action.model_dump_json(),
            checklist_json=json.dumps(assessment.findings),
            status=ApprovalStatus.PENDING,
        )
        self.session.add(approval)
        self.session.commit()
        event_bus.publish(
            self.session,
            EventType.APPROVAL_REQUESTED,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            payload={"approval_id": approval.id, "stage_key": stage_key},
        )
        return approval

    def pause_for_rework_decision(
        self,
        orch_run: OrchestrationRun,
        ticket: Ticket,
        *,
        stage_key: str,
        target_stage: str,
        message: str,
    ) -> Approval:
        """Stop a rework loop and put the decision in the inbox as a decision.

        The cap and the convergence check both stop a loop that is not getting
        anywhere, which is right — but stopping was all they did. The ticket went
        BLOCKED, the accumulated feedback stayed in artifacts nobody was pointed
        at, and the inbox item this produced was a HUMAN_ACTION handover with
        nothing handed over: an empty `PreparedAction` and `assess_handover`
        findings addressed to an agent that had never been asked to prepare
        anything. Neither of its buttons touched the ticket, because
        `ApprovalService.resolve` only applies a resolution for gate kinds.

        So the pause files a REWORK_PAUSE, which resolves through the same
        routing machinery a workflow gate does. Approve accepts the stage and
        carries on; reject sends the work back, to the template's reject target
        or to a stage the operator names. The rounds that led here are rendered
        into `impact`, so the decision is made against the feedback rather than
        against a pointer to it.

        REWORK_PAUSE and not WORKFLOW_GATE because `resolve_gate_if_permitted`
        would find a pending gate on this stage and auto-approve it: an
        unattended run would sign off its own pause and walk straight through the
        cap that exists to stop it looping.
        """
        self.block_ticket(
            orch_run,
            ticket,
            origin=BlockOrigin.CONTROL_PLANE,
            repair=RepairPolicy.withheld(
                f"'{stage_key}' reached the rework loop cap; a rework-pause decision is "
                "filed for a person, which is what the cap exists for."
            ),
            stage_key=stage_key,
            message=message,
        )
        return file_rework_pause(
            self.session,
            ticket,
            stage_key=stage_key,
            target_stage=target_stage,
            message=message,
        )

    def attach_artifact(
        self,
        ticket: Ticket,
        *,
        kind: str,
        title: str,
        content: dict,
        run_id: str | None = None,
        evidence_kind: str = "",
        commit_sha: str = "",
    ) -> Artifact:
        if kind in {member.value for member in UnresolvedArtifactKind}:
            raise ValueError(
                f"kind {kind!r} is reserved for the unresolved ledger; "
                "attach_artifact cannot mint unresolved_open / unresolved_waiver / "
                "unresolved_clear"
            )
        if kind == ArtifactKind.PLAN:
            # A plan names its files, so a sibling planned beside it can be
            # warned and ordered before either writes (`services.path_claims`).
            validate_plan_files(content)
            # And it checked the ticket it plans, before later stages build on it.
            validate_plan_premises(ticket, content)
            validate_survey_scope(self.session, ticket, content)
        artifact = write_artifact(
            self.session,
            ticket,
            Artifact(
                ticket_id=ticket.id,
                run_id=run_id,
                kind=kind,
                title=title,
                content_json=json.dumps(content),
                evidence_kind=evidence_kind,
                commit_sha=commit_sha,
            ),
        )
        if kind == ArtifactKind.PLAN:
            # Its files are claimed now, so an in-flight sibling claiming the
            # same ones is ordered ahead of it before either writes.
            order_on_claim(self.session, ticket)
        return artifact

    def request_approval(
        self,
        ticket: Ticket,
        *,
        stage_key: str,
        title: str = "",
        impact: str = "",
        level: str = "medium",
        kind: ApprovalKind = ApprovalKind.WORKFLOW_GATE,
    ) -> Approval:
        if kind is ApprovalKind.WORKFLOW_GATE:
            # A workflow gate is the resolver's to shape, whoever asks for it.
            # It publishes APPROVAL_REQUESTED itself when it opens a new gate.
            return request_exit_action_gate(
                self.session, ticket, stage_key, title=title, impact=impact
            )
        approval = Approval(
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            kind=kind,
            title=title or f"Approve {ticket.title}",
            level=level,
            stage_key=stage_key,
            impact=impact or f"Stage '{stage_key}' requires human sign-off.",
            status=ApprovalStatus.PENDING,
        )
        instance, stages = self.orch._resolve_stages(ticket)
        if instance and stages:
            set_stage_status(ticket, instance, stages, stage_key, StageStatus.AWAITING)
            self.session.add(instance)
            self.session.add(ticket)
        self.session.add(approval)
        self.session.commit()
        event_bus.publish(
            self.session,
            EventType.APPROVAL_REQUESTED,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            payload={"approval_id": approval.id, "stage_key": stage_key},
        )
        return approval

    def _release_execution_lane(self, orch_run) -> None:
        _release_execution_lane_impl(self.session, orch_run)

    def complete_orchestration(
        self,
        orch_run: OrchestrationRun,
        ticket: Ticket,
        *,
        status: OrchestrationRunStatus,
        message: str = "",
    ) -> OrchestrationRun:
        if status == OrchestrationRunStatus.SUCCEEDED and ticket.state not in CLOSED_TICKET_STATES:
            instance, stages = self.orch._resolve_stages(ticket)
            if instance and stages:
                self.orch.reconcile_ticket(ticket)
                self.session.refresh(ticket)
        if (
            status == OrchestrationRunStatus.SUCCEEDED
            and ticket.state == TicketState.BLOCKED
            and not blocked_by_interruption(ticket)
        ):
            # A run cannot succeed over a ticket it leaves blocked. Several loop
            # exits ask for SUCCEEDED (a pause, a finished pass) without
            # re-reading the ticket; 782's landing resolver blocked for a person
            # and its run still reported success (lg-milestone-that-929).
            logger.warning(
                "orchestration %s asked to finish succeeded over blocked ticket %s; "
                "recording blocked",
                orch_run.run_code,
                ticket.external_id,
            )
            status = OrchestrationRunStatus.BLOCKED
            message = message or ticket.blocking_issues
        self.session.add(ticket)
        self._finish_orchestration_run(orch_run, status=status, message=message)
        # A finished ticket's tree has nothing left to run in it, and leaving
        # it costs a directory and a branch checkout that blocks the next one.
        # The answer is read by its NAMED member: a refusal records its reason
        # on the row, and a tree still on disk must not be logged as gone.
        _report_a_checkout_that_stayed(ticket, release_ticket_worktree(self.session, ticket))
        event_bus.publish(
            self.session,
            EventType.ORCHESTRATION_RUN_COMPLETED,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            payload={"run_code": orch_run.run_code, "status": status.value},
        )
        return orch_run


logger = logging.getLogger(__name__)

#: The title of the generic human-action card (`record_human_action`).
HUMAN_ACTION_TITLE_PREFIX = "Human action — "


def _release_execution_lane_impl(session, orch_run) -> None:
    """Give the queue lane back once the whole pipeline is done.

    A lane runs a ticket, not a stage, so it is held for the life of this
    orchestration and released here rather than when any single agent run
    finishes. Whatever was queued behind it in that lane starts next.

    Best-effort: the orchestration's terminal status is already committed, and
    a lane that fails to release is recoverable — a lost completion is not.
    """
    try:
        QueueLaneService(session).on_orchestration_complete(orch_run.id)
    except Exception:  # noqa: BLE001 - best-effort lane release; a lost completion is worse
        logger.warning(
            "Failed to release the execution lane for orchestration %s",
            orch_run.id,
            exc_info=True,
        )
