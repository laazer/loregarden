"""Inbox cards the permission bridge files, and the stage status around them.

When no fast path answers a permission request, a person is asked: the
bridge files a CLI_QUESTION or CLI_PERMISSION approval, marks the stage
AWAITING, and puts the run in AWAITING_PERMISSION. The same stage-status
writes block the stage when a request is refused.
"""

from __future__ import annotations

from typing import Any

from loregarden.agents.executors.approval_scope import ApprovalScope
from loregarden.agents.executors.bridge_state import BridgeRunnerBase
from loregarden.agents.executors.stream_json import serialize_tool_input
from loregarden.agents.executors.tool_auto_approve import ASK_USER_QUESTION_TOOL
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    RunStatus,
    StageStatus,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.runs import run_state
from loregarden.services.workflow_state import set_stage_status
from sqlmodel import Session


def _file_waiting_card(session: Session, approval: Approval, run_id: str) -> Approval:
    """Commit ``approval`` and mark its run as waiting on it."""
    session.add(approval)
    session.commit()
    session.refresh(approval)
    run = session.get(AgentRun, run_id)
    if run:
        run_state.transition(
            run, RunStatus.AWAITING_PERMISSION, caller="bridge_cards._file_waiting_card"
        )
        session.add(run)
        session.commit()
    return approval


class ApprovalCardsMixin(BridgeRunnerBase):
    """Files the approval a person answers, and moves the stage around it."""

    def _create_question_approval(
        self,
        *,
        run_id: str,
        scope: ApprovalScope,
        request_id: str,
        tool_input: Any,
        cli_adapter: str,
        cli_session_id: str,
    ) -> Approval:
        # The CLI's stream-json payload is untyped until here.
        questions = (
            tool_input.get("questions")
            if isinstance(tool_input, dict)  # py-org: allow-isinstance
            else []
        )
        first_question = ""
        if questions and isinstance(questions[0], dict):  # py-org: allow-isinstance
            first_question = str(questions[0].get("question") or "").strip()
        summary = first_question or "Agent needs input before continuing."
        if len(questions) > 1:
            summary = f"{summary} (+{len(questions) - 1} more)"

        self._set_stage_status(scope, StageStatus.AWAITING)

        approval = Approval(
            ticket_id=scope.ticket_id,
            workspace_id=scope.workspace_id,
            run_id=run_id,
            kind=ApprovalKind.CLI_QUESTION,
            title="Agent questions",
            level="medium",
            stage_key=scope.approval_stage_key(self.track_workflow_stage),
            impact=summary[:2000],
            permission_request_id=request_id,
            tool_name=ASK_USER_QUESTION_TOOL,
            tool_input_json=serialize_tool_input(tool_input),
            cli_adapter=cli_adapter,
            cli_session_id=cli_session_id,
            status=ApprovalStatus.PENDING,
        )
        self._touch_ticket(scope)
        return _file_waiting_card(self.session, approval, run_id)

    def _create_permission_approval(
        self,
        *,
        run_id: str,
        scope: ApprovalScope,
        request_id: str,
        tool_name: str,
        tool_input: Any,
        cli_adapter: str,
        cli_session_id: str,
    ) -> Approval:
        self._set_stage_status(scope, StageStatus.AWAITING)

        ticket = scope.ticket
        if self.track_workflow_stage and ticket:
            impact = f"Agent requested `{tool_name}` during stage `{ticket.workflow_stage_key}`."
        elif ticket:
            impact = f"Agent requested `{tool_name}` during triage."
        else:
            impact = f"Agent requested `{tool_name}` during Home chat."

        approval = Approval(
            ticket_id=scope.ticket_id,
            workspace_id=scope.workspace_id,
            run_id=run_id,
            kind=ApprovalKind.CLI_PERMISSION,
            title=f"Allow {tool_name}?",
            level="high",
            stage_key=scope.approval_stage_key(self.track_workflow_stage),
            impact=impact,
            permission_request_id=request_id,
            tool_name=tool_name,
            tool_input_json=serialize_tool_input(tool_input),
            cli_adapter=cli_adapter,
            cli_session_id=cli_session_id,
            status=ApprovalStatus.PENDING,
        )
        self._touch_ticket(scope)
        return _file_waiting_card(self.session, approval, run_id)

    def _touch_ticket(self, scope: ApprovalScope) -> None:
        """Bump the ticket so watchers see the new approval. No-op without one."""
        ticket = scope.ticket
        if ticket is None:
            return
        ticket.revision += 1
        ticket.last_updated_by = "permission_bridge"
        ticket.updated_at = utcnow()
        self.session.add(ticket)

    def _set_stage_status(self, scope: ApprovalScope, status: StageStatus) -> bool:
        ticket = scope.ticket
        if not self.track_workflow_stage or ticket is None:
            return False
        instance, stages = self.orch._resolve_stages(ticket)
        if not (instance and stages and ticket.workflow_stage_key):
            return False
        set_stage_status(ticket, instance, stages, ticket.workflow_stage_key, status)
        self.session.add(instance)
        return True

    def _mark_stage_blocked(self, scope: ApprovalScope, message: str) -> None:
        ticket = scope.ticket
        if not self.track_workflow_stage or ticket is None:
            return
        self._set_stage_status(scope, StageStatus.BLOCKED)
        ticket.blocking_issues = message[:2000]
        ticket.revision += 1
        self.session.add(ticket)
        self.session.commit()
