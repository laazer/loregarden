"""Shared agent-turn execution for Home chat, triage, and related surfaces.

Adapters differ in protocol (Claude stream-json bridge vs Codex/Cursor/LM Studio
oneshot), but every surface should pick a strategy the same way:

* resolve the effective adapter
* decide intent (advisory vs execute)
* run through this module

That keeps switching providers a runtime choice instead of a per-surface fork.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from loregarden.agents.cli_adapters import permission_bypass_enabled
from loregarden.agents.cli_claude import build_interactive_invocation
from loregarden.agents.cli_invocation import CliInvocation
from loregarden.agents.executors.permission_bridge import PermissionBridgeRunner
from loregarden.agents.tool_grants import agent_tool_grants
from loregarden.agents.usage_absent import ensure_terminal_usage_status
from loregarden.agents.usage_record import record_usage
from loregarden.models.domain import (
    AgentRun,
    BaxterChatMessage,
    BaxterChatSession,
    ChatSurface,
    RunStatus,
    Ticket,
    Workspace,
)
from loregarden.services.agent_rules.checks import checks_on, command_check_env
from loregarden.services.chat_thinking import ChatTurnThinkingSink
from loregarden.services.chat_worktree import (
    resolve_chat_execution_root,
    resolve_chat_thread_root,
)
from loregarden.services.cli_agent_runner import (
    CliAgentProfile,
    cap_reply,
    resolve_agent_timeout,
    run_cli_agent_turn,
)
from loregarden.services.cli_output import extract_triage_reply
from loregarden.services.cli_settings import (
    DEFAULT_CHAT_CLAUDE_MODEL,
    resolve_effective_adapter,
    resolve_effort_for_adapter,
    resolve_model_for_adapter,
)
from loregarden.services.primary_checkout import DirtyPrimaryCheckoutError
from loregarden.services.runs import run_state
from loregarden.services.runs.run_concurrency import (
    find_active_chat_thread_run,
    find_active_workspace_chat_run,
    find_blocking_chat_run,
    new_run_code,
)
from loregarden.services.runs.run_lease import lease_renewal
from loregarden.services.tickets.ticket_worktree import resolve_execution_root, resolve_ticket_root
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session

logger = logging.getLogger(__name__)

TurnIntent = Literal["advisory", "execute"]
TurnStrategy = Literal["permission_bridge", "writable_oneshot", "advisory_oneshot"]


def _record_owner_usage(
    session: Session, run: AgentRun, *, stdout: str, invocation: CliInvocation
) -> None:
    """Write usage onto the run being settled; never become the turn's outcome.

    A shared Session must stay usable after a recorder failure — rollback here
    so the settle that follows can still commit the turn's real status
    (lg-cycles-one-2849).
    """
    try:
        record_usage(session, run, stdout=stdout, invocation=invocation)
    except Exception:  # noqa: BLE001 — recorder must not become the turn's outcome
        session.rollback()
        logger.warning(
            "Failed to record usage for chat run %s; turn continues without figures",
            run.id,
            exc_info=True,
        )


@dataclass(frozen=True)
class AdapterCapabilities:
    """What the operator can expect after switching the runtime picker."""

    adapter: str
    permission_bridge: bool
    inbox_approvals: bool
    plan_execute: bool
    stream_thinking: bool
    steer: bool
    #: True when this adapter *has* a write path but only reaches it with
    #: permission bypass on. Lets a caller tell "cannot write at all" from
    #: "could write, but is not permitted to" without checking adapter names —
    #: two states that read identically as `plan_execute=False`.
    requires_permission_bypass: bool = False

    def as_dict(self) -> dict[str, object]:
        return {
            "adapter": self.adapter,
            "permission_bridge": self.permission_bridge,
            "inbox_approvals": self.inbox_approvals,
            "plan_execute": self.plan_execute,
            "requires_permission_bypass": self.requires_permission_bypass,
            "stream_thinking": self.stream_thinking,
            "steer": self.steer,
        }


def adapter_capabilities(adapter: str) -> AdapterCapabilities:
    """Capability matrix for the resolved CLI adapter id."""
    selected = (adapter or "claude").strip() or "claude"
    if selected == "claude":
        return AdapterCapabilities(
            adapter=selected,
            permission_bridge=True,
            inbox_approvals=True,
            plan_execute=True,
            stream_thinking=True,
            steer=True,
        )
    if selected == "cursor":
        return AdapterCapabilities(
            adapter=selected,
            permission_bridge=False,
            inbox_approvals=False,
            plan_execute=True,
            stream_thinking=True,
            steer=False,
        )
    if selected == "opencode":
        # opencode writes during stage runs, so it is not incapable — but its
        # permission prompts have no headless surface, so a write only lands
        # when `--auto` is passed, which is gated on permission bypass. Saying
        # plan_execute=True with bypass off would promise a turn that then has
        # every edit denied inside itself.
        return AdapterCapabilities(
            adapter=selected,
            permission_bridge=False,
            inbox_approvals=False,
            plan_execute=permission_bypass_enabled(),
            # Its `--format json` events are parsed for the run log, but the
            # thinking sink has no opencode reader — claimed only when proven.
            stream_thinking=False,
            steer=False,
            requires_permission_bypass=True,
        )
    if selected in {"codex", "lmstudio"}:
        return AdapterCapabilities(
            adapter=selected,
            permission_bridge=False,
            inbox_approvals=False,
            plan_execute=True,
            stream_thinking=False,
            steer=False,
        )
    return AdapterCapabilities(
        adapter=selected,
        permission_bridge=False,
        inbox_approvals=False,
        plan_execute=False,
        stream_thinking=False,
        steer=False,
    )


def capabilities_for_workspace(workspace: Workspace) -> AdapterCapabilities:
    selected = resolve_effective_adapter(workspace=workspace)
    return adapter_capabilities(selected)


def resolve_turn_strategy(adapter: str, intent: TurnIntent) -> TurnStrategy:
    """Pick the execution strategy for this adapter + intent.

    Same map everywhere: Claude execute → permission bridge; other execute-capable
    adapters → writable oneshot; otherwise advisory oneshot.
    """
    caps = adapter_capabilities(adapter)
    if intent == "execute" and caps.permission_bridge:
        return "permission_bridge"
    if intent == "execute" and caps.plan_execute:
        return "writable_oneshot"
    return "advisory_oneshot"


def resolve_chat_intent(
    adapter: str,
    *,
    wants_execute: bool = False,
    require_operator_run: bool = False,
) -> TurnIntent:
    """Decide advisory vs execute from adapter capabilities — never by adapter name.

    Ticket-scoped surfaces and Home / chat-page Baxter leave
    ``require_operator_run=False`` so any execute-capable adapter (bridge or
    writable oneshot) acts. Pass True only when a surface must stay advisory
    until the operator presses Run (no inbox path *and* writes not wanted).
    """
    caps = adapter_capabilities(adapter)
    if not (caps.permission_bridge or caps.plan_execute):
        return "advisory"
    if caps.permission_bridge or caps.inbox_approvals:
        return "execute"
    if require_operator_run and not wants_execute:
        return "advisory"
    return "execute"


def chat_advisory_reason(adapter: str) -> str:
    """Why this adapter cannot act, in the operator's terms, or "" when it can.

    Both the prompt and the panel say the same sentence, from one place: an
    operator told "I can't do that" without a cause has no way to tell a
    misconfigured adapter from a refusal.

    Derived from the same two capability flags ``resolve_chat_intent`` reads, so
    the explanation cannot drift from the decision it explains.
    """
    caps = adapter_capabilities(adapter)
    if caps.permission_bridge or caps.plan_execute:
        return ""
    return (
        f"The selected {adapter} adapter cannot execute turns "
        "(no permission bridge or writable oneshot path)."
    )


@dataclass
class AgentTurnRequest:
    session: Session
    workspace: Workspace
    prompt: str
    profile: CliAgentProfile
    agent: dict
    intent: TurnIntent
    user_prompt: str | None = None
    turn_id: str = ""
    stage_key: str = ""
    agent_id: str = ""
    run_id: str = ""
    manage_run: bool = False
    ticket: Ticket | None = None
    chat_session_id: str = ""
    """The Home chat thread this turn belongs to, when it has one. Its acting
    turns share one worktree the way a ticket's stages do; see
    `services.chat_worktree`."""
    workspace_root: Path | None = None
    """An explicit checkout, overriding the owner-derived one. Branch triage
    resolves its own and must keep it."""
    workspace_stage_key: str = ""
    claude_model_env: str = ""
    conflict_error: Callable[[str], Exception] | None = None
    track_workflow_stage: bool = False
    adapter: str = ""
    """Pre-resolved adapter. When set, the runner does not re-resolve."""
    surface: ChatSurface = ChatSurface.HOME
    """Which operator rail this turn is for — selects the shared prompt blocks
    and labels the tool-grant log line."""
    extra_dirs: tuple[Path, ...] = ()
    """Directories outside the checkout the agent may read — a chat turn's
    attachments. Only claude honours the grant; callers check the adapter."""


@dataclass
class AgentTurnResult:
    reply: str
    strategy: TurnStrategy
    adapter: str
    run_id: str = ""


def run_agent_turn(request: AgentTurnRequest) -> AgentTurnResult:
    """Execute one turn with the shared adapter strategy map."""
    selected = (request.adapter or "").strip() or resolve_effective_adapter(
        workspace=request.workspace,
    )
    strategy = resolve_turn_strategy(selected, request.intent)
    if strategy == "permission_bridge":
        reply, run_id = _run_permission_bridge(request)
    elif strategy == "writable_oneshot":
        reply, run_id = _run_oneshot(request, read_only=False, adapter=selected)
    else:
        reply, run_id = _run_oneshot(request, read_only=True, adapter=selected)
    return AgentTurnResult(reply=reply, strategy=strategy, adapter=selected, run_id=run_id)


def _start_run(request: AgentTurnRequest) -> AgentRun:
    if request.run_id:
        run = request.session.get(AgentRun, request.run_id)
        if not run:
            raise ValueError(f"Agent run not found: {request.run_id}")
        return run

    stage_key = request.stage_key
    if not stage_key:
        raise ValueError("stage_key is required when creating a run")

    message = _conflict_message(request, stage_key)
    if message:
        if request.conflict_error:
            raise request.conflict_error(message)
        raise RuntimeError(message)

    run = AgentRun(
        run_code=new_run_code(),
        ticket_id=request.ticket.id if request.ticket else None,
        workspace_id=request.workspace.id,
        agent_id=request.agent_id or "triage",
        stage_key=stage_key,
        status=RunStatus.RUNNING,
        started_at=datetime.now(timezone.utc),
    )
    request.session.add(run)
    request.session.commit()
    request.session.refresh(run)
    _bind_home_turn_run(request, run)
    return run


def _conflict_message(request: AgentTurnRequest, stage_key: str) -> str:
    """Why this turn cannot start now, or "" when it can."""
    if not request.chat_session_id:
        if find_active_workspace_chat_run(
            request.session, request.workspace.id, stage_key=stage_key
        ):
            return "An agent turn is already running — wait for it to finish."
        return ""
    blocking = find_blocking_chat_run(
        request.session,
        request.workspace.id,
        stage_key=stage_key,
        chat_session_id=request.chat_session_id,
    )
    if blocking is None:
        return ""
    own = find_active_chat_thread_run(request.session, request.chat_session_id)
    if own is not None and own.id == blocking.id:
        return "This thread is still working on the previous message — wait for it to finish."
    return (
        "Another thread's turn is using the workspace's shared checkout — wait for it "
        "to finish, or stop it from that thread."
    )


def _bind_home_turn_run(request: AgentTurnRequest, run: AgentRun) -> None:
    """Stamp the pending Home assistant with this run before the CLI can register."""
    if not request.turn_id:
        return
    message = request.session.get(BaxterChatMessage, request.turn_id)
    if message is None or message.run_id:
        return
    message.run_id = run.id
    request.session.add(message)
    request.session.commit()


def _resolve_turn_root(request: AgentTurnRequest, run: AgentRun | None) -> Path:
    """The checkout this turn executes in.

    An explicit ``workspace_root`` wins: branch triage resolves its own and must
    keep it. Otherwise a turn that belongs to a ticket or to a chat thread runs
    in that owner's worktree — reused whenever one already exists, and cut on an
    acting turn, which is the only kind with a run to attribute the tree to.
    Everything else answers from the shared workspace checkout, which is what
    every turn used to do unconditionally.
    """
    if request.workspace_root:
        return request.workspace_root

    if request.ticket is not None:
        if run is None:
            return resolve_ticket_root(request.session, request.ticket, request.workspace)
        # Every turn through here is a chat turn (stage runs go through the CLI
        # executor), so a stale integration branch is no reason to refuse it.
        return resolve_execution_root(
            request.session, run, request.ticket, request.workspace, stale_target_ok=True
        )

    chat_session = (
        request.session.get(BaxterChatSession, request.chat_session_id)
        if request.chat_session_id
        else None
    )
    if chat_session is not None:
        if run is None:
            return resolve_chat_thread_root(request.session, chat_session, request.workspace)
        return resolve_chat_execution_root(request.session, run, chat_session, request.workspace)

    return resolve_workspace_root(request.workspace)


def _finish_run(session: Session, run_id: str, *, status: RunStatus, stderr: str) -> None:
    run = session.get(AgentRun, run_id)
    if not run:
        return
    # Chat settles skip orchestration.complete_run, so the NOT_RUN backstop
    # lives here for never-spawned / recorder-failed turns.
    ensure_terminal_usage_status(session, run)
    # A run something else already ended (a stop, a reaper, the Home settle)
    # keeps the stderr and finished_at that ending wrote; `settle` logs the refusal.
    if run_state.settle(run, status, failure_text=stderr, caller="agent_turn_runner._finish_run"):
        run.stderr = stderr[:4000]
        run.finished_at = datetime.now(timezone.utc)
    session.add(run)
    session.commit()


def _settle(request: AgentTurnRequest, run: AgentRun, *, status: RunStatus, stderr: str) -> None:
    """Close out the run, when this call is the one responsible for it.

    Five copies of the `manage_run` guard lived inline. Collapsing them is not
    only tidiness: each copy was a branch, and the gate counts them — adding the
    sixth for the checkout-resolution failure is what put this function over the
    complexity cap.
    """
    if request.manage_run:
        _finish_run(request.session, run.id, status=status, stderr=stderr)


def _resolve_checkout(request: AgentTurnRequest, run: AgentRun) -> Path:
    """The turn's checkout, settling the run rather than leaving it RUNNING.

    Resolution happens after `_start_run` because cutting this turn's worktree
    needs a run to attribute it to — so a raise here lands between "the run
    exists" and the block that would settle it. An un-settled run stays live in
    the UI forever and blocks the thread's next turn on the already-running
    check.
    """
    try:
        root = _resolve_turn_root(request, run)
        if not root.is_dir():
            raise ValueError(f"Workspace repo path does not exist: {root}")
    except DirtyPrimaryCheckoutError as exc:
        # Refused, not failed: nothing ran, and the turn can be retried once the
        # shared checkout is clean (864). The run's stderr names the paths, and
        # the raise is the error the conversation shows. (Ticket stage runs go
        # through the executor, which also files an artifact and parks.)
        _settle(request, run, status=RunStatus.CANCELLED, stderr=str(exc))
        raise
    except Exception as exc:
        _settle(request, run, status=RunStatus.FAILED, stderr=str(exc))
        raise
    return root


def _run_permission_bridge(request: AgentTurnRequest) -> tuple[str, str]:
    model_env = request.claude_model_env.strip()
    claude_model = (
        (os.environ.get(model_env, "").strip() if model_env else "")
        or resolve_model_for_adapter("claude", request.workspace)
        or DEFAULT_CHAT_CLAUDE_MODEL
    )
    timeout = resolve_agent_timeout(request.agent, request.profile.timeout_env)
    run = _start_run(request)
    # Renewed for the whole turn, checkout included. Chat turns run on their own
    # thread outside `supervised`, so without this nothing stamped the lease and
    # the sweep reaped every Home turn that outran AGENT_RUN_LEASE mid-answer
    # (7 home-chat runs, `last_seen_at` never set, in the fortnight to 2026-11-12).
    with lease_renewal(run.id):
        root = _resolve_checkout(request, run)
        thinking = ChatTurnThinkingSink(request.turn_id) if request.turn_id else None
        try:
            with TemporaryDirectory(prefix=request.profile.tmp_prefix) as tmp:
                prompt_file = Path(tmp) / "prompt.md"
                prompt_file.write_text(request.prompt, encoding="utf-8")
                invocation = build_interactive_invocation(
                    adapter="claude",
                    prompt_file=prompt_file,
                    workspace_root=root,
                    claude_model=claude_model,
                    claude_effort=resolve_effort_for_adapter("claude", request.workspace),
                    partial_messages=thinking is not None,
                    db_session=request.session,
                    # Chat surfaces — not pipeline stages. Keep interactive MCP open.
                    orchestrated=False,
                    # ...and name this turn, so a stage it checks out is its own.
                    chat_run_id=run.id,
                    tool_grants=agent_tool_grants(request.agent),
                    mcp_tools=list(request.agent.get("mcp_tools") or []),
                    mcp_enabled=bool(request.agent.get("mcp_enabled", True)),
                    surface=request.surface,
                    agent_slug=request.agent.get("slug") or request.agent_id,
                    extra_dirs=request.extra_dirs,
                )
                invocation.env.update(
                    command_check_env(checks_on(request.session, request.agent_id), str(root))
                )
                bridge_kwargs: dict = {
                    "run_id": run.id,
                    "invocation": invocation,
                    "prompt": request.prompt,
                    "timeout_seconds": timeout,
                    "streamer": thinking,
                }
                if request.ticket is not None:
                    bridge_kwargs["ticket"] = request.ticket
                else:
                    bridge_kwargs["workspace"] = request.workspace
                    if request.workspace_stage_key:
                        bridge_kwargs["workspace_stage_key"] = request.workspace_stage_key
                result = PermissionBridgeRunner(
                    request.session, track_workflow_stage=request.track_workflow_stage
                ).run(**bridge_kwargs)
        except Exception as exc:
            _settle(request, run, status=RunStatus.FAILED, stderr=str(exc))
            raise
        finally:
            if thinking:
                thinking.close()

        # Record before settle on every exit path that has stdout, including
        # failure / empty reply — the partial envelope is still the bill.
        # Named `record_usage` here so the writer census sees the call (AC5).
        try:
            record_usage(
                request.session,
                run,
                stdout=result.stdout or "",
                invocation=invocation,
            )
        except Exception:  # noqa: BLE001 — recorder must not become the turn's outcome
            request.session.rollback()
            logger.warning(
                "Failed to record usage for chat run %s; turn continues without figures",
                run.id,
                exc_info=True,
            )
        reply = cap_reply(
            extract_triage_reply(result.stdout),
            request.profile.reply_cap,
            label=request.profile.assistant_label,
        )
        if result.status != RunStatus.SUCCEEDED:
            _settle(request, run, status=result.status, stderr=result.stderr)
            raise RuntimeError(result.stderr or f"Agent run {result.status.value}")
        if not reply:
            _settle(request, run, status=RunStatus.FAILED, stderr=result.stderr or "empty response")
            raise RuntimeError("Agent returned an empty response")
        _settle(request, run, status=RunStatus.SUCCEEDED, stderr="")
        return reply, run.id


def _run_oneshot(request: AgentTurnRequest, *, read_only: bool, adapter: str) -> tuple[str, str]:
    run: AgentRun | None = None
    run_id = request.run_id
    if request.manage_run and not read_only:
        run = _start_run(request)
        run_id = run.id

    # Separate from `run`, which is only the run this call is responsible for
    # finishing. A surface that opens its own run (ticket triage) passes one in,
    # and that run is still what a worktree has to be attributed to — reading it
    # here is what lets an acting turn cut a tree instead of falling back to
    # reuse-only and writing into the shared checkout.
    # Every turn that carries a run renews its lease while the agent answers; see
    # `_run_permission_bridge`. A read-only turn handed an existing run renews it
    # too: `renew_agent_run_lease` stamps only a run that is still in flight.
    with lease_renewal(run_id) if run_id else nullcontext():
        owner_run = run
        if owner_run is None and run_id and not read_only:
            owner_run = request.session.get(AgentRun, run_id)

        root = _resolve_turn_root(request, owner_run)
        thinking = ChatTurnThinkingSink(request.turn_id) if request.turn_id else None

        def usage_sink(invocation: CliInvocation, stdout: str) -> None:
            if owner_run is None:
                return
            _record_owner_usage(request.session, owner_run, stdout=stdout, invocation=invocation)

        try:
            reply = run_cli_agent_turn(
                request.profile,
                workspace=request.workspace,
                prompt=request.prompt,
                user_prompt=request.user_prompt,
                run_id="" if read_only else run_id,
                workspace_slug=request.workspace.slug or "",
                granted_tools=(None if read_only else list(request.agent.get("mcp_tools") or [])),
                read_only=read_only,
                thinking_sink=thinking,
                workspace_root=root,
                surface=request.surface,
                extra_dirs=request.extra_dirs,
                adapter=adapter,
                usage_sink=usage_sink if owner_run is not None else None,
            )
        except Exception as exc:
            if run is not None:
                _settle(request, run, status=RunStatus.FAILED, stderr=str(exc))
            raise
        finally:
            if thinking:
                thinking.close()

        if run is not None:
            _settle(request, run, status=RunStatus.SUCCEEDED, stderr="")
        return reply, run_id or ""
