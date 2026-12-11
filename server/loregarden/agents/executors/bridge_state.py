"""The permission bridge's run data and the base its parts share.

`PermissionBridgeRunner` is assembled from mixins (`bridge_fast_approve`,
`bridge_scope_reroute`, `bridge_cards`); this module holds what all of them
read: the result a run returns, the per-run context, the loop state threaded
through the step handlers, and `BridgeRunnerBase` — the session the runner
works in and the two writes every part makes (a control response to the
agent, a tool-call telemetry row).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from loregarden.agents.executors.approval_scope import ApprovalScope
from loregarden.models.domain import Approval, RunStatus
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.tool_telemetry import record_tool_call
from sqlmodel import Session


@dataclass
class BridgeResult:
    status: RunStatus
    stdout: str
    stderr: str
    session_id: str = ""


@dataclass
class RunContext:
    """Static-for-the-run info resolved once up front."""

    workspace_slug: str
    workspace_root: str
    auto_approve: bool
    agent_id: str
    agent_name: str


@dataclass
class LoopState:
    """Everything the permission loop mutates across iterations, bundled so
    it can be threaded through the extracted step handlers below."""

    stdout_lines: list[str]
    session_id: str
    last_persist: float
    pending_approval: Approval | None = None
    pending_request_id: str = ""
    pending_tool_input: dict[str, Any] | None = None
    pending_tool_name: str = ""
    pending_since: float = 0.0
    approval_deadline: float = 0.0
    finished_with_result: bool = False
    result_is_error: bool = False
    result_failure: str = ""
    last_steer_poll: float = 0.0
    last_cancel_poll: float = 0.0
    idle_deadline: float = 0.0
    hard_deadline: float = 0.0


@dataclass
class LoopStep:
    """What the driving while-loop in run() should do after a step handler
    runs: keep looping ("continue"), stop the loop ("break"), or return a
    result immediately ("return", with `result` set)."""

    action: str
    result: BridgeResult | None = None


class BridgeRunnerBase:
    """The session a bridge run works in, and the writes every part makes."""

    def __init__(self, session: Session, *, track_workflow_stage: bool = True) -> None:
        self.session = session
        self.orch = OrchestrationService(session)
        self.track_workflow_stage = track_workflow_stage

    @staticmethod
    def _send_response(proc: Any, response: dict[str, Any]) -> None:
        proc.stdin.write((json.dumps(response) + "\n").encode("utf-8"))
        proc.stdin.flush()

    def _record(
        self,
        agent_id: str,
        scope: ApprovalScope,
        run_id: str,
        tool_name: str,
        decision: str,
        decision_ms: int = 0,
    ) -> None:
        record_tool_call(
            self.session,
            run_id=run_id,
            ticket_id=scope.ticket_id or "",
            agent_id=agent_id,
            tool_name=tool_name,
            decision=decision,
            decision_ms=decision_ms,
        )
