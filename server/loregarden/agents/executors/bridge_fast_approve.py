"""Answering a permission request without asking a person.

The chain, in order: a denied CLI tool, an MCP tool orchestrated agents may
not call, a trusted third-party MCP server (rate limited), Loregarden's own
read-only MCP allowlist, the run's auto_approve flag, a persisted workspace
or ticket allowlist rule, and last the workspace's CLI approval policy. A
request none of them answers goes to the inbox (`bridge_cards`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from loregarden.agents.executors.approval_scope import ApprovalScope
from loregarden.agents.executors.bridge_state import BridgeRunnerBase, RunContext
from loregarden.agents.executors.stream_json import build_control_response
from loregarden.agents.executors.tool_auto_approve import (
    approval_policy,
    cli_auto_approve,
    denied_cli_tool_message,
    enrich_mcp_tool_input,
    is_auto_approved_mcp_tool,
    is_orchestrated_agent_denied_mcp_tool,
    orchestrated_denied_mcp_arguments,
)
from loregarden.services.permission_allowlist import (
    is_permission_allowed,
    ticket_allowlist_sanctions,
)
from loregarden.services.rate_limit import rate_limit_denial
from loregarden.services.tool_policy import (
    LOREGARDEN_SERVER,
    server_auto_approves,
    split_mcp_tool,
)
from loregarden.services.tool_telemetry import (
    DECISION_ALLOWLIST,
    DECISION_RATE_LIMITED,
    DECISION_REJECTED,
    DECISION_RUN_AUTO,
    DECISION_TRUSTED_SERVER,
)

if TYPE_CHECKING:
    from loregarden.services.runs.run_stream_sink import RunStreamSink


@dataclass(frozen=True)
class _Ask:
    """One permission request on its way down the chain."""

    ctx: RunContext
    scope: ApprovalScope
    run_id: str
    proc: Any
    request_id: str
    tool_name: str
    tool_input: dict[str, Any]
    bare_mcp: str | None
    streamer: RunStreamSink | None


class FastApproveMixin(BridgeRunnerBase):
    """Settles a permission request on policy, or reports that a person must."""

    def _third_party_auto_approved(self, tool_name: str, bare_mcp: str | None) -> str | None:
        """Server name when a *registered* server is trusted to run unattended.

        Loregarden's own tools are excluded here: they have their own curated
        allowlist, which is finer-grained than a whole-server decision.
        """
        if bare_mcp:
            return None
        split = split_mcp_tool(tool_name)
        if not split:
            return None
        server_name, _ = split
        if server_name == LOREGARDEN_SERVER:
            return None
        return server_name if server_auto_approves(self.session, server_name) else None

    def _deny_orchestrated_tool(
        self,
        *,
        ctx: RunContext,
        scope: ApprovalScope,
        run_id: str,
        proc: Any,
        request_id: str,
        tool_name: str,
        bare_mcp: str,
        streamer: RunStreamSink | None,
    ) -> bool:
        message = (
            f"{bare_mcp} is denied to orchestrated pipeline agents. Do not route "
            "around this through the REST API or the database: say in your stage "
            "report what you needed it for, and a person decides."
        )
        self._send_response(
            proc,
            build_control_response(request_id=request_id, approved=False, message=message),
        )
        self._record(ctx.agent_id, scope, run_id, tool_name, DECISION_REJECTED)
        if streamer:
            streamer.append("TOOL", f"Denied (orchestrated agent policy): {bare_mcp}", force=True)
            streamer.set_live("Agent running…")
        return True

    def _approve_third_party_tool(
        self,
        *,
        ctx: RunContext,
        scope: ApprovalScope,
        run_id: str,
        proc: Any,
        request_id: str,
        tool_name: str,
        server_name: str,
        streamer: RunStreamSink | None,
    ) -> bool:
        # Trust removed the only thing pacing this agent — a human clicking —
        # so the server's own ceiling is what is left to enforce.
        limited = rate_limit_denial(self.session, server_name)
        if limited:
            self._send_response(
                proc,
                build_control_response(request_id=request_id, approved=False, message=limited),
            )
            self._record(ctx.agent_id, scope, run_id, tool_name, DECISION_RATE_LIMITED)
            if streamer:
                streamer.append("TOOL", limited, force=True)
            return True

        # A registered server's tools carry no loregarden enrichment — the
        # ticket ids that enrichment injects mean nothing to them.
        self._send_response(proc, build_control_response(request_id=request_id, approved=True))
        # Recording this was missing: a trusted server's calls are exactly
        # the ones an operator wants to see, since nothing else reports them.
        self._record(ctx.agent_id, scope, run_id, tool_name, DECISION_TRUSTED_SERVER)
        if streamer:
            streamer.append("TOOL", f"Auto-approved {server_name}: {tool_name}", force=True)
            streamer.set_live("Agent running…")
        return True

    def _try_fast_approve(
        self,
        *,
        ctx: RunContext,
        scope: ApprovalScope,
        run_id: str,
        proc: Any,
        request_id: str,
        permission: dict[str, Any],
        bare_mcp: str | None,
        question: bool,
        streamer: RunStreamSink | None,
    ) -> bool:
        """Auto-approve via the read-only-MCP allowlist, the run's
        auto_approve flag, or the persisted permission allowlist. Returns
        True if a response was already written (caller should treat the
        permission as handled and move on to the next line).

        Each step answers the request or passes it on; the order is the policy."""
        # The CLI's stream-json payload is untyped until here.
        tool_input = (
            permission["tool_input"]
            if isinstance(permission["tool_input"], dict)  # py-org: allow-isinstance
            else {}
        )
        tool_name = permission["tool_name"]
        ask = _Ask(
            ctx=ctx,
            scope=scope,
            run_id=run_id,
            proc=proc,
            request_id=request_id,
            tool_name=tool_name,
            tool_input=tool_input,
            bare_mcp=bare_mcp,
            streamer=streamer,
        )
        if self._deny_listed_cli_tool(ask):
            return True

        if bare_mcp and self._orchestrated_denied(ask):
            # Checked first, ahead of every approval path including the human
            # inbox — a tool an orchestrated stage agent may not call is not
            # one it may call with a click either. See ORCHESTRATED_DENIED_MCP_TOOLS,
            # and ORCHESTRATED_DENIED_MCP_ARGUMENTS for the tools where only one
            # argument is off limits (`start_stage(force=…)` clears the retry
            # budget that stopped the caller). `mcp.tools.execute_tool` refuses
            # both again server-side; this is the early, attributable denial, not
            # the only one, since a direct `/mcp` POST never comes through here.
            # Interactive contexts (Ticket Studio chat, a human's terminal session)
            # construct PermissionBridgeRunner with track_workflow_stage=False and
            # fall through to the normal approval gate below instead.
            return self._deny_orchestrated_tool(
                ctx=ctx,
                scope=scope,
                run_id=run_id,
                proc=proc,
                request_id=request_id,
                tool_name=tool_name,
                bare_mcp=bare_mcp,
                streamer=streamer,
            )

        third_party = self._third_party_auto_approved(tool_name, bare_mcp)
        if third_party:
            return self._approve_third_party_tool(
                ctx=ctx,
                scope=scope,
                run_id=run_id,
                proc=proc,
                request_id=request_id,
                tool_name=tool_name,
                server_name=third_party,
                streamer=streamer,
            )

        if bare_mcp and (
            is_auto_approved_mcp_tool(tool_name, tool_input)
            # Interactive chat (triage / Home / branch): full Loregarden MCP access.
            # Stage runs keep the narrower AUTO_APPROVED allowlist.
            or not self.track_workflow_stage
        ):
            return self._approve_loregarden_mcp(ask, bare_mcp)

        if ctx.auto_approve and not question:
            return self._approve_for_run_auto(ask)

        if not question and self._approve_from_allowlist(ask):
            return True

        # Last of the auto-approvals deliberately. An explicit workspace or ticket
        # rule is a human decision and returns the enriched input; the workspace
        # policy below generalises over command SHAPE and must not pre-empt it
        # (lg-workflow-integrity-107).
        return self._approve_by_cli_policy(ask, question=question)

    def _deny_listed_cli_tool(self, ask: _Ask) -> bool:
        """Refuse a CLI tool call the denied-tool list names."""
        denied = denied_cli_tool_message(ask.tool_name, ask.tool_input)
        if not denied:
            return False
        self._send_response(
            ask.proc,
            build_control_response(request_id=ask.request_id, approved=False, message=denied),
        )
        self._record(ask.ctx.agent_id, ask.scope, ask.run_id, ask.tool_name, DECISION_REJECTED)
        if ask.streamer:
            ask.streamer.append("TOOL", f"Denied: {denied}", force=True)
        return True

    def _orchestrated_denied(self, ask: _Ask) -> bool:
        """A Loregarden MCP tool, or one argument of it, orchestrated stage agents may not use."""
        if not self.track_workflow_stage:
            return False
        tool_name, tool_input = ask.tool_name, ask.tool_input
        if any(tool_input.get(a) for a in orchestrated_denied_mcp_arguments(tool_name)):
            return True
        if not is_orchestrated_agent_denied_mcp_tool(tool_name):
            return False
        # A rule a person wrote on this ticket naming this exact call is the
        # decision that the denial does not apply here (lg-carry-product-3293).
        ticket = ask.scope.ticket
        return not ticket_allowlist_sanctions(
            self.session,
            ticket_id=ask.scope.ticket_id or "",
            stage_key=ticket.workflow_stage_key if ticket else "",
            tool_name=tool_name,
            tool_input=tool_input,
        )

    def _enriched_input(self, ask: _Ask) -> dict[str, Any]:
        """The input an approval returns: Loregarden's own MCP tools get it enriched."""
        if not ask.bare_mcp:
            return ask.tool_input
        return enrich_mcp_tool_input(
            bare_tool=ask.bare_mcp,
            tool_input=ask.tool_input,
            ticket=ask.scope.ticket,
            workspace_slug=ask.ctx.workspace_slug,
        )

    def _approve_loregarden_mcp(self, ask: _Ask, bare_mcp: str) -> bool:
        self._send_response(
            ask.proc,
            build_control_response(
                request_id=ask.request_id, approved=True, updated_input=self._enriched_input(ask)
            ),
        )
        self._record(ask.ctx.agent_id, ask.scope, ask.run_id, ask.tool_name, DECISION_ALLOWLIST)
        if ask.streamer:
            ask.streamer.append("TOOL", f"Auto-approved Loregarden MCP: {bare_mcp}", force=True)
            ask.streamer.set_live("Agent running…")
        return True

    def _approve_for_run_auto(self, ask: _Ask) -> bool:
        self._send_response(
            ask.proc,
            build_control_response(
                request_id=ask.request_id, approved=True, updated_input=self._enriched_input(ask)
            ),
        )
        self._record(ask.ctx.agent_id, ask.scope, ask.run_id, ask.tool_name, DECISION_RUN_AUTO)
        if ask.streamer:
            ask.streamer.append("TOOL", f"Auto-approved: {ask.tool_name}", force=True)
            ask.streamer.set_live("Agent running…")
        return True

    def _approve_from_allowlist(self, ask: _Ask) -> bool:
        """Approve on a persisted workspace or ticket allowlist rule, when one matches."""
        ticket = ask.scope.ticket
        allow_scope = is_permission_allowed(
            self.session,
            workspace_id=ask.scope.workspace_id,
            ticket_id=ask.scope.ticket_id or "",
            stage_key=ticket.workflow_stage_key if ticket else "",
            tool_name=ask.tool_name,
            tool_input=ask.tool_input,
        )
        if not allow_scope:
            return False
        self._send_response(
            ask.proc,
            build_control_response(
                request_id=ask.request_id, approved=True, updated_input=self._enriched_input(ask)
            ),
        )
        if ask.streamer:
            ask.streamer.append(
                "TOOL",
                f"Auto-approved ({allow_scope} allowlist): {ask.tool_name}",
                force=True,
            )
            ask.streamer.set_live("Agent running…")
        return True

    def _approve_by_cli_policy(self, ask: _Ask, *, question: bool) -> bool:
        """Approve on the workspace's CLI approval policy, when it covers the command."""
        cli_auto = cli_auto_approve(
            ask.tool_name,
            ask.tool_input,
            interactive=not self.track_workflow_stage and not question,
            policy=approval_policy(
                self.session, ask.scope.workspace_id, auto_approving=ask.ctx.auto_approve
            ),
        )
        if not cli_auto:
            return False
        decision, label = cli_auto
        self._send_response(
            ask.proc, build_control_response(request_id=ask.request_id, approved=True)
        )
        self._record(ask.ctx.agent_id, ask.scope, ask.run_id, ask.tool_name, decision)
        if ask.streamer:
            ask.streamer.append("TOOL", f"Auto-approved {label}: {ask.tool_name}", force=True)
            ask.streamer.set_live("Agent running…")
        return True
