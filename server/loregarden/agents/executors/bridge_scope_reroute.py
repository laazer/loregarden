"""The scoped-agent write boundary, and the handoff a cross-scope denial becomes.

A scoped implementer writing outside its declared subtree is refused before
any approval path runs. When a sibling implementer owns that path, the
denial is turned into a handoff: the sibling is pinned for the stage and the
stage re-runs, bounded by one durable reroute budget per ticket.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from loregarden.agents.executors.approval_scope import ApprovalScope
from loregarden.agents.executors.bridge_cards import ApprovalCardsMixin
from loregarden.agents.executors.bridge_state import BridgeResult, LoopState, RunContext
from loregarden.agents.executors.stream_json import build_control_response
from loregarden.models.domain import (
    AgentRun,
    ReworkStopReason,
    RunStatus,
    StageStatus,
    Ticket,
)
from loregarden.services.agent_scope import (
    check_agent_scope,
    extract_target_path,
    owning_scoped_agent,
    relative_to_root,
)
from loregarden.services.rework_feedback import record_reroute_exhausts_budget
from loregarden.services.runs import run_state
from loregarden.services.studio_routing import resolve_scope_reroute_pin
from loregarden.services.workflow_state import set_stage_status
from sqlmodel import Session

if TYPE_CHECKING:
    from loregarden.services.runs.run_stream_sink import RunStreamSink

# Single durable budget for scope-denial handoffs on a ticket. All cross-scope
# reroutes share it (not one per direction) so a ticket that keeps bouncing
# between the frontend and backend implementers halts for a human after a few
# rounds instead of ping-ponging forever. Not a real stage key — only a counter.
_SCOPE_REROUTE_LEDGER_KEY = "scope-reroute"


def _scope_reroute_budget_spent(
    session: Session, ticket: Ticket, *, message: str, run_id: str | None
) -> bool:
    """Record this scope-denial reroute, and report whether to stop bouncing.

    Clears the pin durably when the budget is spent: a prior reroute committed
    one, and leaving it would make a human's later resume dispatch the wrong
    specialist.

    Two details that are easy to get wrong here, which is why this is a function
    rather than a block inside `_try_scope_reroute`.

    The result is COMPARED, not tested for truth. `record_reroute_exhausts_budget`
    returns a `ReworkStopReason`, and every member of a StrEnum is a non-empty
    string, so `if record_reroute_exhausts_budget(...)` is unconditionally true —
    which blocked this reroute before it could hand work to the sibling.

    Convergence is switched OFF. A scope denial repeats its message by
    construction — it is the same denial each round — so identical rounds are
    this path's normal shape rather than evidence of a stuck loop
    (lg-workflow-integrity-455). The count is the right bound here.
    """
    stop = record_reroute_exhausts_budget(
        session,
        ticket,
        target_stage=_SCOPE_REROUTE_LEDGER_KEY,
        from_stage=ticket.workflow_stage_key,
        context=message,
        run_id=run_id,
        check_convergence=False,
    )
    if stop is ReworkStopReason.NONE:
        return False
    ticket.scope_reroute_agent = ""
    session.add(ticket)
    session.commit()
    return True


class ScopeRerouteMixin(ApprovalCardsMixin):
    """Refuses out-of-scope writes, handing them to the owning sibling when one exists."""

    def _scope_denial_result(
        self,
        *,
        ctx: RunContext,
        scope: ApprovalScope,
        run_id: str,
        proc: Any,
        request_id: str,
        permission: dict[str, Any],
        streamer: RunStreamSink | None,
        state: LoopState,
    ) -> BridgeResult | None:
        """Hard technical boundary, checked before auto-approve/allowlist/
        human-approval paths — a scoped agent writing outside its declared
        directory is refused outright, not merely flagged for someone to
        approve around. This is the backstop for role docs like "Modify only
        code within /server/**" that were previously prompt text only (see
        ticket 33 postmortem: a backend_implementer agent implemented
        frontend code because nothing actually stopped it)."""
        # The CLI's stream-json payload is untyped until here.
        tool_input = (
            permission["tool_input"]
            if isinstance(permission["tool_input"], dict)  # py-org: allow-isinstance
            else {}
        )
        scope_denial = check_agent_scope(
            agent_id=ctx.agent_id,
            agent_name=ctx.agent_name,
            tool_name=permission["tool_name"],
            tool_input=tool_input,
            workspace_root=ctx.workspace_root,
        )
        if not scope_denial:
            return None

        self._send_response(
            proc,
            build_control_response(request_id=request_id, approved=False, message=scope_denial),
        )
        rerouted_to = self._try_scope_reroute(
            ctx=ctx, scope=scope, tool_input=tool_input, run_id=run_id, message=scope_denial
        )
        if streamer:
            if rerouted_to:
                streamer.append(
                    "TOOL",
                    f"Out of scope for {ctx.agent_id}; handing this stage off to "
                    f"{rerouted_to}: {scope_denial}",
                    force=True,
                )
            else:
                streamer.append("TOOL", f"Denied (out of scope): {scope_denial}", force=True)
        if not rerouted_to:
            # No sibling can take this path (e.g. infra) or the handoff budget is
            # spent — fall back to halting the ticket for a human.
            self._mark_stage_blocked(scope, scope_denial)
        run = self.session.get(AgentRun, run_id)
        if run:
            run_state.transition(
                run,
                RunStatus.FAILED,
                failure_text=scope_denial,
                caller="bridge_scope_reroute._scope_denial_result",
            )
            self.session.add(run)
            self.session.commit()
        proc.kill()
        return BridgeResult(
            status=RunStatus.FAILED,
            stdout="\n".join(state.stdout_lines),
            stderr=scope_denial,
            session_id=state.session_id,
        )

    def _try_scope_reroute(
        self,
        *,
        ctx: RunContext,
        scope: ApprovalScope,
        tool_input: dict[str, Any],
        run_id: str,
        message: str,
    ) -> str | None:
        """Turn a cross-scope write denial into a handoff to the sibling implementer.

        When a scoped implementer is denied a write onto another scoped
        implementer's subtree, the work isn't a human blocker — it just belongs
        to the other agent. Pin that sibling as the authoritative agent for the
        current stage's next run and reset the stage to re-run, so the
        orchestrator dispatches the sibling instead of blocking the ticket.

        Returns the sibling agent id when the handoff is set up, or None when the
        caller should block instead: the run isn't workflow-tracked, no scoped
        sibling owns the path, or the frontend<->backend handoff budget is spent
        (so a ticket that genuinely needs both never ping-pongs forever).
        """
        ticket = scope.ticket
        if not self.track_workflow_stage or ticket is None:
            return None
        target = extract_target_path(tool_input)
        if not target:
            return None
        relative = relative_to_root(target, ctx.workspace_root)
        if relative is None:
            return None
        sibling = owning_scoped_agent(relative)
        if not sibling or sibling == ctx.agent_id:
            return None

        instance, stages = self.orch._resolve_stages(ticket)
        if not instance or not stages or not ticket.workflow_stage_key:
            return None
        stage = next((s for s in stages if s.key == ticket.workflow_stage_key), None)
        if stage is None:
            return None
        # Reuse the dispatch-time validation: only reroute when this stage can
        # actually run the sibling (a classify route offers it, or it is the
        # stage's static agent). Setting the pin first lets that check see it.
        ticket.scope_reroute_agent = sibling
        if resolve_scope_reroute_pin(ticket, stage) is None:
            ticket.scope_reroute_agent = ""
            return None

        if _scope_reroute_budget_spent(self.session, ticket, message=message, run_id=run_id):
            return None

        set_stage_status(ticket, instance, stages, ticket.workflow_stage_key, StageStatus.PENDING)
        ticket.next_status = "Proceed"
        ticket.blocking_issues = ""
        ticket.revision += 1
        self.session.add(ticket)
        self.session.add(instance)
        self.session.commit()
        return sibling
