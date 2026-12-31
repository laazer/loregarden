"""The orchestration service: a ticket's workflow, its stages and its agent runs.

`OrchestrationService` is one surface composed of three parts: the workflow
instance (`orchestration_workflow`), the stage cursor's moves
(`orchestration_stage_lifecycle`) and starting a run (`orchestration_run_start`).
Completing a run stays here, beside `ApprovalService`, which it signs gates
through and which in turn drives the service.
"""

import json
import logging
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from loregarden.agents.usage_absent import backstop_unknown_as_not_run
from loregarden.core.event_bus import event_bus
from loregarden.core.state_machine import StateMachine
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    EventType,
    RunStatus,
    Ticket,
    UpdateTicketRequest,
)
from loregarden.services import approval_state
from loregarden.services.approval_answers import record_approval_answer
from loregarden.services.approval_ignore import ignore_approval
from loregarden.services.approval_resolution import (
    apply_gate_resolution,
    apply_park_resolution,
    refuse_rerunning_a_closed_ticket,
)
from loregarden.services.block_classification import resolve_block_decision
from loregarden.services.exit_action_approvals import ExitActionApprovalMixin
from loregarden.services.gates.gate_approvals import (
    gate_would_skip_work,
)
from loregarden.services.integration_branch_health import refuse_closing_conflicted
from loregarden.services.operator_questions import (
    refuse_unappliable_answer,
    resolve_operator_question,
)
from loregarden.services.orchestration_resume import resume_orchestration
from loregarden.services.orchestration_run_start import RunStartMixin
from loregarden.services.orchestration_stage_lifecycle import StageLifecycleMixin
from loregarden.services.rework_feedback import reset_rework_budget
from loregarden.services.rework_pause import rework_pause_target
from loregarden.services.runs import run_state
from loregarden.services.runs.run_completion import (
    complete_run_tail,
    settle_stage_after_failed_completion,
)
from loregarden.services.runs.run_errors import failure_reason
from loregarden.services.runs.run_finality import refuse_late_completion
from loregarden.services.runs.run_slot_release import release_execution_slot
from loregarden.services.stale_stage_cards import (
    refuse_answering_a_stale_stage_card,
)
from loregarden.services.studio_routing import (
    ticket_stage_definition,
)
from loregarden.services.tickets import ticket_manual_edit
from loregarden.services.tree_merge_cards import queue_on_approve
from loregarden.services.tree_publish_scheduler import refuse_closing_unpublished
from loregarden.services.unpublished_work import publish_on_approve
from sqlmodel import Session, select

logger = logging.getLogger(__name__)


class OrchestrationService(StageLifecycleMixin, RunStartMixin):
    """A ticket's workflow, stages and agent runs, on one session."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def update_ticket_manual(
        self, ticket: Ticket, body: UpdateTicketRequest, *, delivered_elsewhere: str = ""
    ) -> Ticket:
        """Apply a human's or an agent's direct edits. See `ticket_manual_edit`.

        A delegate rather than a re-export so every existing caller keeps
        working unchanged; the implementation moved out when this module hit its
        line cap (lg-workflow-integrity-449).
        """
        return ticket_manual_edit.update_ticket_manual(
            self, ticket, body, delivered_elsewhere=delivered_elsewhere
        )

    def complete_run(
        self,
        run: AgentRun,
        *,
        status: RunStatus,
        stdout: str = "",
        stderr: str = "",
        artifacts: list[dict] | None = None,
        advance_workflow: bool = True,
    ) -> AgentRun:
        stored = self.session.get(AgentRun, run.id)
        if not stored:
            return run
        # A group run's step moves under `complete_stage`, possibly in another
        # process (the agent's own MCP call); settle the step it is on now.
        # Without autoflush: a caller's unflushed edit (its status) must reach the
        # completion guard below unwritten, or the guard refuses this completion.
        with self.session.no_autoflush:
            self.session.refresh(stored, attribute_names=["stage_key"])
        run = stored
        if not run_state.claim(self.session, run, status, caller="orchestration.complete_run"):
            return refuse_late_completion(
                self.session, run, status=status, stdout=stdout, stderr=stderr
            )
        run.stdout = stdout
        # A failure with nothing written against it is indistinguishable from a
        # failure nobody looked at. `failure_reason` never returns "", so the
        # stage that blocks on this has something to say — see its docstring for
        # the 19 runs that had nothing.
        if status is RunStatus.FAILED:
            recovered = failure_reason(stderr=stderr, stdout=stdout)
            if recovered != stderr:
                logger.warning(
                    "Run %s failed with an empty stderr; recorded the recovered reason instead",
                    run.run_code,
                )
            run.stderr = recovered
        else:
            run.stderr = stderr
        backstop_unknown_as_not_run(self.session, run, status=status)
        run_state.stamp_claimed(run, failure_text=run.stderr, caller="orchestration.complete_run")
        run.finished_at = datetime.now(timezone.utc)
        self.session.add(run)
        self.session.commit()

        # The run's terminal status is durable as of the commit above; everything
        # below needs the ticket. That split is what stranded a stage once: the run
        # reached FAILED, loading the ticket then raised, and the stage stayed
        # RUNNING with nothing alive behind it — invisible to the reaper, which only
        # looks at in-flight runs. So a failure here is logged and left for
        # `settle_stranded_stages` rather than escaping into the executor. It is not
        # recoverable in-process: a ticket whose row will not load cannot be settled
        # through the ORM at all.
        try:
            return complete_run_tail(
                self,
                run,
                status=status,
                stdout=stdout,
                stderr=stderr,
                artifacts=artifacts,
                advance_workflow=advance_workflow,
            )
        except Exception as exc:
            self.session.rollback()
            logger.exception(
                "Run %s recorded as %s but completing it raised; attempting to settle "
                "its stage directly",
                run.id,
                status.value,
            )
            settle_stage_after_failed_completion(self, run, exc)
            return run
        finally:
            # The run is terminal either way, so the slot it held is free either
            # way. In the tail it was reachable only when nothing above it
            # failed, and every leaked slot took a lane off the board for good.
            release_execution_slot(self, run)

    def sign_off_gate_approval(self, approval: Approval) -> None:
        """Approve a workflow gate on the orchestrator's authority.

        Lives here rather than in ``run_completion`` only because ``ApprovalService``
        is defined in this module; importing it there would close a cycle.
        """
        ApprovalService(self.session).resolve(approval.id, approved=True)


#: Approval kinds whose resolution moves the workflow, and so may name a stage to
#: route to. A rework pause asks the same question a gate does — accept this
#: stage, or send the work back and where to — so it resolves the same way.
#:
#: Human-required exit-action gates and rework pauses are never auto-resolved
#: under ``auto_approve`` (AC-6); design-plan sign-off is the only permitted
#: unattended path, and it lives in ``subtree_auto_run.resolve_gate_if_permitted``.
_ROUTABLE_APPROVAL_KINDS = frozenset({ApprovalKind.WORKFLOW_GATE, ApprovalKind.REWORK_PAUSE})


class ApprovalService(ExitActionApprovalMixin):
    def __init__(self, session: Session) -> None:
        self.session = session
        self.orchestration = OrchestrationService(session)

    def resolve(
        self,
        approval_id: str,
        *,
        approved: bool,
        answers: dict[str, str | list[str]] | None = None,
        response_text: str = "",
        always_allow: bool = False,
        allow_for_ticket: bool = False,
        allow_for_stage: bool = False,
        route_to_stage_key: str = "",
        resolved_by: str = "",
        response_extra: Mapping[str, Any] | None = None,
    ) -> Approval:
        """Approve or reject a pending item.

        ``resolved_by`` names who answered when it was not a person in the inbox,
        and ``response_extra`` is merged into ``response_json`` in the same commit
        as the status, so an answer is never stored without its attribution.
        """
        approval = self.session.get(Approval, approval_id)
        if not approval:
            raise ValueError("Approval not found")
        if approval.status != ApprovalStatus.PENDING:
            raise ValueError("Approval already resolved")
        refuse_rerunning_a_closed_ticket(self.session, approval)
        refuse_answering_a_stale_stage_card(self.session, approval)
        # Approve and reject both close it; neither may lose unpublished work,
        # nor hide a conflict that still stops the tree.
        refuse_closing_unpublished(self.session, approval)
        refuse_closing_conflicted(self.session, approval)

        if approved:
            # Work nobody did is the first refusal; then what the gate's own
            # actions permit (an empty or unreadable gate permits nothing).
            self._refuse_gate_that_skips_work(approval, approved=approved)
            self._reject_unsupported_approve(approval)
        refuse_unappliable_answer(
            self.session, approval, approved=approved, answers=answers, response_text=response_text
        )

        rework_route_key = route_to_stage_key.strip()
        if rework_route_key:
            self._validate_rework_route(approval, rework_route_key)

        if approved:
            queue_on_approve(self.session, approval)
            publish_on_approve(self.session, approval)
            record_approval_answer(
                self.session,
                approval,
                answers=answers,
                response_text=response_text,
                always_allow=always_allow,
                allow_for_ticket=allow_for_ticket,
                allow_for_stage=allow_for_stage,
            )

        answer = ApprovalStatus.APPROVED if approved else ApprovalStatus.REJECTED
        approval_state.transition(approval, answer, caller="ApprovalService.resolve")
        approval.resolved_by = resolved_by
        if response_extra:
            approval.response_json = json.dumps(
                {**json.loads(approval.response_json or "{}"), **response_extra}
            )
        self.session.add(approval)
        self.session.commit()

        ticket = self.session.get(Ticket, approval.ticket_id) if approval.ticket_id else None
        if ticket:
            self._apply_ticket_resolution(
                ticket,
                approval,
                approved=approved,
                rework_route_key=rework_route_key,
                response_text=response_text,
            )

        event_bus.publish(
            self.session,
            EventType.APPROVAL_RESOLVED,
            workspace_id=approval.workspace_id,
            ticket_id=approval.ticket_id,
            payload={"approval_id": approval.id, "approved": approved},
        )
        return approval

    def ignore(self, approval_id: str, *, reason: str) -> Approval:
        """Close a pending approval without deciding it; see `approval_ignore`."""
        approval = self.session.get(Approval, approval_id)
        if approval is not None and approval.status is ApprovalStatus.PENDING:
            # A publish card may be dismissed with its work unpublished: the
            # `unpublished_trees` invariant finds the tree again, publishes it,
            # and files a fresh card if that fails. Approve still may not close it.
            refuse_closing_conflicted(self.session, approval)
        return ignore_approval(
            self.session,
            approval_id,
            reason=reason,
            decline_stage=lambda ticket, approval, text: self._apply_ticket_resolution(
                ticket, approval, approved=False, rework_route_key="", response_text=text
            ),
        )

    def _validate_rework_route(self, approval: Approval, rework_route_key: str) -> None:
        """Validate an explicit stage override up front so a bad target can't
        leave the approval resolved with the ticket never rerouted. Used both
        for approve-with-rework (send a passing gate back for formalization)
        and reject-with-explicit-target (override the template's default
        reject route/previous-stage fallback with an operator's choice)."""
        if approval.kind not in _ROUTABLE_APPROVAL_KINDS:
            raise ValueError(
                "route_to_stage_key only applies to workflow-gate sign-offs and rework pauses"
            )
        gate_ticket = self.session.get(Ticket, approval.ticket_id)
        _, gate_stages = (
            self.orchestration._resolve_stages(gate_ticket) if gate_ticket else (None, [])
        )
        if not gate_stages or rework_route_key not in {s.key for s in gate_stages}:
            raise ValueError(f"Unknown rework stage key: {rework_route_key}")
        if not StateMachine.is_upstream_route(gate_stages, approval.stage_key, rework_route_key):
            raise ValueError(
                f"Rework stage '{rework_route_key}' must come before "
                f"gate stage '{approval.stage_key}'"
            )

    def _settle_rework_pause(self, ticket: Ticket, approval: Approval, *, approved: bool) -> None:
        """Give a resolved rework pause its loop budget back.

        The cap counts reroutes to one target stage and does not forget them, so
        a pause resolved without this buys exactly one more round before the
        identical cap fires again — the operator is asked the same question after
        every round, which is noise rather than a safeguard. Resolving the pause
        *is* the deliberate decision the budget persists to require, on both
        answers: approving says the loop is over, rejecting says it may have one
        more real go.

        A reset marker, not a deletion — the feedback rows are what the re-run
        agent reads (`services.rework_feedback`).
        """
        target_stage = rework_pause_target(approval.tool_input_json)
        if not target_stage:
            return
        verdict = "accepted the stage" if approved else "sent the work back"
        forgiven = reset_rework_budget(
            self.session,
            ticket,
            target_stage=target_stage,
            reason=(
                f"Rework pause on '{approval.stage_key}' resolved by a person who "
                f"{verdict} (approval {approval.id})."
            ),
        )
        # Said out loud because it changes what the cap will do next: the counter
        # a reader might go looking for is now zero on purpose.
        logger.info(
            "Rework pause on %s resolved (%s); '%s' loop budget reset, forgiving %d round(s)",
            ticket.external_id,
            verdict,
            target_stage,
            forgiven,
        )

    def _refuse_gate_that_skips_work(self, approval: Approval, *, approved: bool) -> None:
        """Approving a gate must not stand in for the stage's own agent run."""
        if not (approved and approval.kind is ApprovalKind.WORKFLOW_GATE and approval.ticket_id):
            return
        ticket = self.session.get(Ticket, approval.ticket_id)
        stage = (
            ticket_stage_definition(self.session, ticket, approval.stage_key) if ticket else None
        )
        if ticket is None or stage is None:
            return
        reason = gate_would_skip_work(self.session, ticket, stage)
        if reason:
            raise ValueError(reason)

    def _apply_ticket_resolution(
        self,
        ticket: Ticket,
        approval: Approval,
        *,
        approved: bool,
        rework_route_key: str,
        response_text: str,
    ) -> None:
        """Send a resolved approval to the handler for its kind.

        The routable kinds — a gate, and the rework pause that asks a gate's
        question — accept the stage and may name a stage to route back to. A park
        asks the opposite question, about whether the stage should start at all,
        and answering yes must *run* it rather than complete it. CLI permissions
        and questions reach a waiting agent instead and move no stage here.
        """
        if approval.kind in _ROUTABLE_APPROVAL_KINDS:
            self._apply_gate_resolution(
                ticket,
                approval,
                approved=approved,
                rework_route_key=rework_route_key,
                response_text=response_text,
            )
        elif approval.kind == ApprovalKind.STAGE_PARK:
            self._apply_park_resolution(
                ticket,
                approval,
                approved=approved,
                response_text=response_text,
            )
        elif approval.kind == ApprovalKind.BLOCK_DECISION:
            self._apply_block_decision(
                ticket, approval, approved=approved, response_text=response_text
            )
        elif approval.kind == ApprovalKind.OPERATOR_QUESTION and resolve_operator_question(
            self.session,
            self.orchestration,
            ticket,
            approval,
            approved=approved,
            response_text=response_text,
        ):
            self._resume_orchestration(ticket)

    def _apply_block_decision(
        self, ticket: Ticket, approval: Approval, *, approved: bool, response_text: str
    ) -> None:
        """A person answered a decision block (749): the policy lives beside the
        classifier; this only resumes the run afterwards, as a gate would."""
        if resolve_block_decision(
            self.session,
            self.orchestration,
            ticket,
            approval,
            approved=approved,
            response_text=response_text,
        ):
            self._resume_orchestration(ticket)

    def _apply_park_resolution(
        self,
        ticket: Ticket,
        approval: Approval,
        *,
        approved: bool,
        response_text: str,
    ) -> None:
        if apply_park_resolution(
            self.session,
            self.orchestration,
            ticket,
            approval,
            approved=approved,
            response_text=response_text,
        ):
            self._resume_orchestration(ticket)

    def _apply_gate_resolution(
        self,
        ticket: Ticket,
        approval: Approval,
        *,
        approved: bool,
        rework_route_key: str,
        response_text: str,
        resume: bool = True,
    ) -> None:
        resume_now = apply_gate_resolution(
            self.session,
            self.orchestration,
            ticket,
            approval,
            approved=approved,
            rework_route_key=rework_route_key,
            response_text=response_text,
            settle_rework_pause=lambda t, a: self._settle_rework_pause(t, a, approved=approved),
        )
        if resume_now and resume:
            self._resume_orchestration(ticket)

    def _resume_orchestration(self, ticket: Ticket, *, carry_driver: bool = False) -> None:
        """Carry on after an approval, rather than waiting to be told.

        Approving a gate leaves the ticket pointing at a stage ready to run, so
        asking the operator to then press Run is a second decision carrying no
        information beyond the first. Both approval shapes resume: a plain
        approval and an approve-with-rework reroute.

        A rejection deliberately does not. It means more work is needed, and the
        operator may want to add guidance — or steer the stage once it starts —
        before anything spends tokens on the rework. See `resume_orchestration`
        for what is carried over.
        """
        resume_orchestration(self.session, ticket, carry_driver=carry_driver)

    def list_pending(self) -> list[Approval]:
        return list(
            self.session.exec(
                select(Approval).where(Approval.status == ApprovalStatus.PENDING)
            ).all()
        )
