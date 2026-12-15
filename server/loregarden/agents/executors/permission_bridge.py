"""Bridge external CLI permission prompts into Loregarden approvals."""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from sqlmodel import Session

if TYPE_CHECKING:
    from loregarden.services.runs.run_stream_sink import RunStreamSink
from loregarden.agents.cli_invocation import CliInvocation, invocation_env
from loregarden.agents.executors.approval_resolution import (
    ApprovalResolution,
    poll_approval_resolution,
)
from loregarden.agents.executors.approval_scope import (  # noqa: F401
    BRANCH_TRIAGE_STAGE_KEY,
    HOME_CHAT_STAGE_KEY,
    ApprovalScope,
)
from loregarden.agents.executors.bridge_fast_approve import FastApproveMixin
from loregarden.agents.executors.bridge_scope_reroute import ScopeRerouteMixin
from loregarden.agents.executors.bridge_state import (
    BridgeResult,
    LoopState,
    LoopStep,
    RunContext,
)
from loregarden.agents.executors.stream_json import (  # noqa: F401
    build_control_response,
    build_user_message,
    parse_ndjson_line,
    parse_stored_tool_input,
    result_failure_text,
    result_payload_status,
    serialize_tool_input,
)
from loregarden.agents.executors.tool_auto_approve import (  # noqa: F401
    ASK_USER_QUESTION_TOOL,
    AUTO_APPROVED_CLI_TOOLS,
    AUTO_APPROVED_MCP_TOOLS,
    ORCHESTRATED_DENIED_MCP_TOOLS,
    approval_policy,
    bare_mcp_tool_name,
    build_ask_user_question_input,
    cli_auto_approve,
    denied_cli_tool_message,
    enrich_mcp_tool_input,
    is_ask_user_question,
    is_auto_approved_cli_tool,
    is_auto_approved_mcp_tool,
    is_chat_auto_approved_cli_tool,
    is_orchestrated_agent_denied_mcp_tool,
    orchestrated_denied_mcp_arguments,
    validate_question_answers,
)
from loregarden.agents.registry import get_agent
from loregarden.config import settings
from loregarden.db.session import engine
from loregarden.models.domain import (
    AgentRun,
    RunStatus,
    StageStatus,
    Ticket,
    Workspace,
)
from loregarden.services.process_identity import record_process_identity
from loregarden.services.runs import run_state
from loregarden.services.runs.run_cancellation import cancel_requested
from loregarden.services.runs.run_errors import TIMEOUT_HARD_CAP_MULTIPLIER, agent_timeout_message
from loregarden.services.runs.run_steering import (
    POLL_INTERVAL_SECONDS,
    mark_delivered,
    pending_messages,
)
from loregarden.services.subprocess_lines import SubprocessLineReader
from loregarden.services.tool_telemetry import (
    DECISION_APPROVED,
    DECISION_REJECTED,
)
from loregarden.services.workspace_paths import resolve_workspace_root

logger = logging.getLogger(__name__)


def _now() -> float:
    """Wall clock for every timing decision in this module, in one place.

    A seam rather than a direct `time.time()` at each site, so a test can *drive*
    the clock instead of racing it. Two tests here asserted margins that hold on
    an idle machine and not under `-n auto`: a 0.2s write cadence against a 1s
    idle budget, and a throttle that must not fire twice in a second while a
    database write happens between the calls. Both encode "this machine is not
    busy", which is not a property of the code
    (lg-workflow-integrity-654).
    """
    return time.time()


def extract_permission_request(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Normalize Claude/Cursor permission control messages."""
    msg_type = payload.get("type", "")
    if msg_type in {"control_request", "sdk_control_request"}:
        request = payload.get("request") or {}
        subtype = request.get("subtype", "")
        if subtype in {"permission", "can_use_tool"}:
            request_id = (
                payload.get("request_id") or request.get("request_id") or request.get("id") or ""
            )
            tool_name = request.get("tool_name") or request.get("tool") or "tool"
            tool_input = request.get("tool_input") or request.get("input") or {}
            return {
                "request_id": str(request_id),
                "tool_name": str(tool_name),
                "tool_input": tool_input,
                "raw": payload,
            }
    return None


def _close_stdin(proc: Any) -> None:
    stdin = getattr(proc, "stdin", None)
    if not stdin:
        return
    close = getattr(stdin, "close", None)
    if not callable(close):
        return
    try:
        close()
    except OSError:  # silent-ok: teardown — the CLI's stdin pipe is already closed or broken
        pass


def _drain_stdout_after_result(
    proc: Any,
    stdout_reader: SubprocessLineReader,
    stdout_lines: list[str],
    *,
    streamer: RunStreamSink | None,
    max_seconds: float = 5.0,
) -> None:
    """Read trailing stream-json lines and terminate a CLI that stayed alive after result."""
    import subprocess

    deadline = _now() + max_seconds
    while _now() < deadline:
        if proc.poll() is not None:
            break
        line = stdout_reader.readline(timeout=0.2)
        if line is None:
            continue
        line = line.rstrip("\n")
        stdout_lines.append(line)
        if streamer:
            streamer.append_stream_line(line)

    if proc.poll() is None:
        proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()  # silent-ok: teardown — the reap raced the kill; send SIGKILL again


def wait_for_approval_resolution(
    approval_id: str,
    *,
    poll_seconds: float = 2.0,
    timeout_seconds: float | None = None,
) -> ApprovalResolution:
    deadline = _now() + (timeout_seconds or settings.permission_approval_timeout_seconds)
    while _now() < deadline:
        resolution = poll_approval_resolution(approval_id)
        if resolution is not None:
            return resolution
        time.sleep(poll_seconds)
    raise TimeoutError(f"Timed out waiting for approval {approval_id}")


def _record_result(state: LoopState, payload: dict[str, Any], *, failed: bool) -> None:
    """Note a stream-json result event: the run is over, and how it ended."""
    state.session_id = str(payload.get("session_id") or state.session_id)
    state.finished_with_result = True
    state.result_is_error = failed
    state.result_failure = result_failure_text(payload) if failed else ""


def _settled_stderr(
    state: LoopState, stderr: str, status: RunStatus, returncode: int | None
) -> str:
    """A run's stderr as recorded. A failure carries why: the CLI states it in the
    result, and its stderr may hold only unrelated warnings, so the result leads;
    a failure never says nothing."""
    if status != RunStatus.FAILED:
        return stderr
    reasons = [state.result_failure, stderr.strip()]
    return "\n".join(r for r in reasons if r) or f"agent CLI exited {returncode} with no output"


def _ingest_exited_output(
    stdout_reader: SubprocessLineReader,
    state: LoopState,
    *,
    streamer: RunStreamSink | None,
    max_seconds: float = 5.0,
) -> None:
    """Read what an exited CLI wrote that the loop had not read yet.

    The reader takes stdout a chunk at a time, so a CLI that writes its last
    lines and exits at once (a missing login fails in milliseconds, init and
    result together) leaves them buffered when `poll()` first reports the exit.
    Dropping them lost the result, and with it the only statement of why the
    run failed.
    """
    if state.finished_with_result:
        return
    deadline = _now() + max_seconds
    while _now() < deadline:
        line = stdout_reader.readline(timeout=0.2)
        if line is None:
            return
        line = line.rstrip("\n")
        state.stdout_lines.append(line)
        if streamer:
            streamer.append_stream_line(line)
        payload = parse_ndjson_line(line)
        if payload:
            finished, failed = result_payload_status(payload)
            if finished:
                _record_result(state, payload, failed=failed)
    logger.warning(
        "An exited agent CLI was still yielding output after %ss; the rest is unread", max_seconds
    )


def _returned_result(step: LoopStep) -> BridgeResult:
    """The result a "return" step carries, which the type cannot promise.

    `LoopStep`'s docstring states the invariant and every construction site
    honours it, but `result` is `BridgeResult | None` for the other actions —
    so `run` would otherwise hand its caller a None the signature says cannot
    exist. A helper rather than a branch in `run`: that method is at the
    complexity cap, and an invariant belongs beside the type it constrains.
    """
    if step.result is None:
        raise AssertionError("a 'return' loop step carried no result")
    return step.result


def _continue_while_awaiting(
    *,
    streamer: RunStreamSink | None,
    stdout_reader: SubprocessLineReader,
    state: LoopState,
    timeout_seconds: int,
) -> LoopStep:
    line = stdout_reader.readline(timeout=0.5)
    if line is not None:
        line = line.rstrip("\n")
        state.last_persist = _now()
        state.idle_deadline = state.last_persist + timeout_seconds
        state.stdout_lines.append(line)
        if streamer:
            streamer.append_stream_line(line)
        payload = parse_ndjson_line(line)
        if payload:
            finished, failed = result_payload_status(payload)
            if finished and state.pending_approval is None:
                _record_result(state, payload, failed=failed)
                return LoopStep("break")
    elif streamer and _now() - state.last_persist >= 2.0:
        streamer.touch()
        state.last_persist = _now()
    return LoopStep("continue")


def _stop_for_an_ended_run(proc: Any, state: LoopState, resolution: ApprovalResolution) -> LoopStep:
    """Another writer ended the run and closed its card: its verdict and stage stand."""
    proc.kill()
    return LoopStep(
        "return",
        BridgeResult(
            status=RunStatus.FAILED,
            stdout="\n".join(state.stdout_lines),
            stderr=resolution.message,
            session_id=state.session_id,
        ),
    )


def _fail_after_rejection(
    runner: PermissionBridgeRunner,
    *,
    scope: ApprovalScope,
    proc: Any,
    state: LoopState,
) -> LoopStep:
    proc.kill()
    runner._mark_stage_blocked(scope, "Permission denied via Loregarden inbox")
    # The verdict is reported, not written: whoever ran this turn ends the run
    # (`complete_run` for a stage, the chat's own settle for a chat turn). A
    # FAILED written here made `complete_run` refuse the stage run's completion,
    # skipping its event, its tail and its slot release (lg-workflow-integrity-3266).
    return LoopStep(
        "return",
        BridgeResult(
            status=RunStatus.FAILED,
            stdout="\n".join(state.stdout_lines),
            stderr="Permission denied via Loregarden inbox",
            session_id=state.session_id,
        ),
    )


def _resume_after_approval(
    runner: PermissionBridgeRunner,
    *,
    scope: ApprovalScope,
    run_id: str,
    streamer: RunStreamSink | None,
) -> LoopStep:
    if runner._set_stage_status(scope, StageStatus.RUNNING):
        runner.session.add(scope.ticket)
        runner.session.commit()
    run = runner.session.get(AgentRun, run_id)
    if run:
        run_state.transition(
            run, RunStatus.RUNNING, caller="permission_bridge._resume_after_approval"
        )
        runner.session.add(run)
        runner.session.commit()
    if streamer:
        streamer.set_live("Agent running…")
    return LoopStep("continue")


def _check_cancel(run_id: str, proc: Any, state: LoopState) -> BridgeResult | None:
    """Kill the CLI when the API has requested a cancel."""
    now = _now()
    if now - state.last_cancel_poll < POLL_INTERVAL_SECONDS:
        return None
    state.last_cancel_poll = now

    if not cancel_requested(run_id):
        return None

    _close_stdin(proc)
    try:
        proc.kill()
    except OSError:  # silent-ok: teardown — the CLI already exited, so cancel is satisfied
        pass
    return BridgeResult(
        status=RunStatus.CANCELLED,
        stdout="\n".join(state.stdout_lines),
        stderr="Cancelled by operator",
        session_id=state.session_id,
    )


class PermissionBridgeRunner(FastApproveMixin, ScopeRerouteMixin):
    """Run CLIs with permission prompts routed to the Loregarden inbox."""

    def run(
        self,
        *,
        run_id: str,
        invocation: CliInvocation,
        prompt: str,
        timeout_seconds: int,
        ticket: Ticket | None = None,
        workspace: Workspace | None = None,
        workspace_stage_key: str = HOME_CHAT_STAGE_KEY,
        spawn_process: Callable[..., Any] | None = None,
        wait_for_approval: Callable[..., ApprovalResolution] | None = None,
        streamer: RunStreamSink | None = None,
    ) -> BridgeResult:
        import subprocess

        if (ticket is None) == (workspace is None):
            raise ValueError("Pass exactly one of ticket= or workspace= to scope approvals")
        scope = (
            ApprovalScope.for_ticket(ticket)
            if ticket is not None
            else ApprovalScope.for_workspace(workspace, stage_key=workspace_stage_key)
        )

        spawn = spawn_process or subprocess.Popen
        ctx = self._prepare_context(scope, run_id)
        custom_wait = wait_for_approval
        custom_wait_seen: set[str] = set()

        def resolve_poll(approval_id: str) -> ApprovalResolution | None:
            if custom_wait and approval_id not in custom_wait_seen:
                custom_wait_seen.add(approval_id)
                return custom_wait(approval_id, timeout_seconds=1)
            return poll_approval_resolution(approval_id)

        proc = None
        state = LoopState(
            stdout_lines=[],
            session_id=invocation.resume_session_id or "",
            last_persist=_now(),
        )
        try:
            proc = spawn(
                invocation.argv,
                cwd=invocation.cwd,
                env=invocation_env(invocation),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
            assert proc.stdin and proc.stdout
            # Before the first line is read: this child outlives a server
            # restart, and the restart reapers need a pid to test before they
            # declare the turn interrupted (lg-carry-product-3340).
            record_process_identity(run_id, proc.pid)

            stdout_reader = SubprocessLineReader(proc.stdout)

            user_msg = build_user_message(
                prompt,
                session_id=invocation.resume_session_id or None,
            )
            proc.stdin.write((json.dumps(user_msg) + "\n").encode("utf-8"))
            proc.stdin.flush()

            stderr_lines: list[str] = []
            start = _now()
            state.idle_deadline = start + timeout_seconds
            state.hard_deadline = start + timeout_seconds * TIMEOUT_HARD_CAP_MULTIPLIER

            while True:
                # Paused while a person is asked: the approval's own deadline ends it.
                idle = state.pending_approval is None and _now() >= state.idle_deadline
                if idle or _now() >= state.hard_deadline:
                    break
                if proc.poll() is not None:
                    _ingest_exited_output(stdout_reader, state, streamer=streamer)
                    break

                cancelled = _check_cancel(run_id, proc, state)
                if cancelled is not None:
                    return cancelled

                self._deliver_steer_messages(
                    run_id=run_id,
                    proc=proc,
                    state=state,
                    streamer=streamer,
                )

                if state.pending_approval is not None:
                    step = self._handle_pending_approval(
                        scope=scope,
                        run_id=run_id,
                        proc=proc,
                        streamer=streamer,
                        stdout_reader=stdout_reader,
                        timeout_seconds=timeout_seconds,
                        state=state,
                        resolve_poll=resolve_poll,
                    )
                elif state.finished_with_result:
                    break
                else:
                    step = self._handle_next_line(
                        ctx=ctx,
                        scope=scope,
                        run_id=run_id,
                        proc=proc,
                        invocation=invocation,
                        streamer=streamer,
                        stdout_reader=stdout_reader,
                        timeout_seconds=timeout_seconds,
                        state=state,
                    )

                if step.action == "return":
                    return _returned_result(step)
                if step.action == "break":
                    break

            return self._finalize(
                proc=proc,
                stdout_reader=stdout_reader,
                timeout_seconds=timeout_seconds,
                state=state,
                stderr_lines=stderr_lines,
                streamer=streamer,
            )
        except subprocess.TimeoutExpired:
            if proc is not None:
                proc.kill()
            return BridgeResult(
                status=RunStatus.FAILED,
                stdout="\n".join(state.stdout_lines),
                stderr=agent_timeout_message(timeout_seconds),
                session_id=state.session_id,
            )

    def _deliver_steer_messages(
        self,
        *,
        run_id: str,
        proc: Any,
        state: LoopState,
        streamer: RunStreamSink | None,
    ) -> None:
        """Write any operator messages for this run into the agent's stdin.

        Uses its own short-lived session: the API commits from a different
        connection, and the session driving the run may sit in a transaction old
        enough never to see those rows.

        A failure here is deliberately swallowed. Steering is an extra channel,
        and a broken write to it must not take down a run that is otherwise
        proceeding — the message stays undelivered, which is what the UI reports.
        """
        now = _now()
        if now - state.last_steer_poll < POLL_INTERVAL_SECONDS:
            return
        state.last_steer_poll = now

        try:
            with Session(engine) as session:
                if cancel_requested(run_id):
                    # A stop beats traffic that was already queued behind it.
                    # `_check_cancel` runs first in the loop, but it polls on its
                    # own interval and returns early inside it, so an iteration
                    # can reach here with a cancel pending and no kill yet — and
                    # then hand the agent instructions it is about to be killed
                    # for. The messages stay undelivered, which is what the UI
                    # already reports for anything the agent never received.
                    return
                messages = pending_messages(session, run_id)
                for message in messages:
                    payload = build_user_message(
                        message.content, session_id=state.session_id or None
                    )
                    proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
                    proc.stdin.flush()
                    mark_delivered(session, message)
                    if streamer:
                        streamer.append("STEER", message.content, force=True)
        except Exception:  # noqa: BLE001 - never let the side channel kill the run
            logger.warning("Could not deliver steer message for run %s", run_id, exc_info=True)

    def _prepare_context(self, scope: ApprovalScope, run_id: str) -> RunContext:
        workspace = self.session.get(Workspace, scope.workspace_id)
        workspace_slug = workspace.slug if workspace else ""
        workspace_root = str(resolve_workspace_root(workspace)) if workspace else ""
        run = self.session.get(AgentRun, run_id)
        auto_approve = bool(run and run.auto_approve)
        agent_id = run.agent_id if run else ""
        agent_config = get_agent(agent_id) if agent_id else None
        agent_name = (agent_config or {}).get("name", agent_id)
        return RunContext(
            workspace_slug=workspace_slug,
            workspace_root=workspace_root,
            auto_approve=auto_approve,
            agent_id=agent_id,
            agent_name=agent_name,
        )

    def _handle_pending_approval(
        self,
        *,
        scope: ApprovalScope,
        run_id: str,
        proc: Any,
        streamer: RunStreamSink | None,
        stdout_reader: SubprocessLineReader,
        timeout_seconds: int,
        state: LoopState,
        resolve_poll: Callable[[str], ApprovalResolution | None],
    ) -> LoopStep:
        assert state.pending_approval is not None
        if _now() > state.approval_deadline:
            proc.kill()
            return LoopStep(
                "return",
                BridgeResult(
                    status=RunStatus.FAILED,
                    stdout="\n".join(state.stdout_lines),
                    stderr=f"Timed out waiting for approval {state.pending_approval.id}",
                    session_id=state.session_id,
                ),
            )

        resolution = resolve_poll(state.pending_approval.id)
        if resolution is None:
            return _continue_while_awaiting(
                streamer=streamer,
                stdout_reader=stdout_reader,
                state=state,
                timeout_seconds=timeout_seconds,
            )

        state.pending_approval = None
        state.idle_deadline = _now() + timeout_seconds
        if resolution.run_ended:
            return _stop_for_an_ended_run(proc, state, resolution)
        allow_input = resolution.updated_input
        if (allow_input is None or allow_input == {}) and resolution.approved:
            allow_input = state.pending_tool_input
        response = build_control_response(
            request_id=state.pending_request_id,
            approved=resolution.approved,
            message=resolution.message or "Rejected in Loregarden approval inbox",
            updated_input=allow_input if resolution.approved else None,
        )
        approving_run = self.session.get(AgentRun, run_id)
        self._record(
            approving_run.agent_id if approving_run else "",
            scope,
            run_id,
            state.pending_tool_name,
            DECISION_APPROVED if resolution.approved else DECISION_REJECTED,
            decision_ms=int((_now() - state.pending_since) * 1000) if state.pending_since else 0,
        )
        state.pending_tool_input = None
        state.pending_tool_name = ""
        state.pending_since = 0.0
        self._send_response(proc, response)

        if not resolution.approved:
            return _fail_after_rejection(self, scope=scope, proc=proc, state=state)

        return _resume_after_approval(self, scope=scope, run_id=run_id, streamer=streamer)

    def _handle_next_line(
        self,
        *,
        ctx: RunContext,
        scope: ApprovalScope,
        run_id: str,
        proc: Any,
        invocation: CliInvocation,
        streamer: RunStreamSink | None,
        stdout_reader: SubprocessLineReader,
        timeout_seconds: int,
        state: LoopState,
    ) -> LoopStep:
        line = stdout_reader.readline(timeout=1.0)
        if line is None:
            if streamer and _now() - state.last_persist >= 2.0:
                streamer.touch()
                state.last_persist = _now()
            return LoopStep("continue")

        line = line.rstrip("\n")
        state.last_persist = _now()
        state.idle_deadline = state.last_persist + timeout_seconds
        state.stdout_lines.append(line)
        if streamer:
            streamer.append_stream_line(line)
        payload = parse_ndjson_line(line)
        if not payload:
            return LoopStep("continue")

        if payload.get("type") == "system" and payload.get("subtype") == "init":
            state.session_id = str(payload.get("session_id") or state.session_id)

        finished, failed = result_payload_status(payload)
        if finished and state.pending_approval is None:
            _record_result(state, payload, failed=failed)
            return LoopStep("break")

        permission = extract_permission_request(payload)
        if not permission:
            return LoopStep("continue")

        request_id = permission["request_id"] or f"perm_{len(state.stdout_lines)}"
        bare_mcp = bare_mcp_tool_name(permission["tool_name"])
        question = is_ask_user_question(permission["tool_name"])

        scope_result = self._scope_denial_result(
            ctx=ctx,
            scope=scope,
            run_id=run_id,
            proc=proc,
            request_id=request_id,
            permission=permission,
            streamer=streamer,
            state=state,
        )
        if scope_result:
            return LoopStep("return", scope_result)

        if self._try_fast_approve(
            ctx=ctx,
            scope=scope,
            run_id=run_id,
            proc=proc,
            request_id=request_id,
            permission=permission,
            bare_mcp=bare_mcp,
            question=question,
            streamer=streamer,
        ):
            return LoopStep("continue")

        if streamer:
            if question:
                streamer.append("TOOL", "Agent asked clarifying questions", force=True)
                streamer.set_live("Awaiting your answers…")
            else:
                streamer.append(
                    "TOOL", f"Permission requested: {permission['tool_name']}", force=True
                )
                streamer.set_live(f"Awaiting approval for {permission['tool_name']}…")

        if question:
            approval = self._create_question_approval(
                run_id=run_id,
                scope=scope,
                request_id=request_id,
                tool_input=permission["tool_input"],
                cli_adapter=invocation.adapter,
                cli_session_id=state.session_id,
            )
        else:
            approval = self._create_permission_approval(
                run_id=run_id,
                scope=scope,
                request_id=request_id,
                tool_name=permission["tool_name"],
                tool_input=permission["tool_input"],
                cli_adapter=invocation.adapter,
                cli_session_id=state.session_id,
            )

        remaining_for_approval = state.hard_deadline - _now()
        if remaining_for_approval <= 0:
            proc.kill()
            return LoopStep(
                "return",
                BridgeResult(
                    status=RunStatus.FAILED,
                    stdout="\n".join(state.stdout_lines),
                    stderr=agent_timeout_message(timeout_seconds),
                    session_id=state.session_id,
                ),
            )

        state.pending_approval = approval
        state.pending_request_id = request_id
        state.pending_tool_input = (
            permission["tool_input"] if isinstance(permission["tool_input"], dict) else {}
        )
        state.pending_tool_name = str(permission["tool_name"])
        # Stamped when the operator is first asked, so decision_ms is their
        # thinking time rather than the loop's polling interval.
        state.pending_since = _now()
        state.approval_deadline = _now() + min(
            remaining_for_approval, settings.permission_approval_timeout_seconds
        )
        return LoopStep("continue")

    def _finalize(
        self,
        *,
        proc: Any,
        stdout_reader: SubprocessLineReader,
        timeout_seconds: int,
        state: LoopState,
        stderr_lines: list[str],
        streamer: RunStreamSink | None,
    ) -> BridgeResult:
        import subprocess

        if state.finished_with_result:
            _close_stdin(proc)
            _drain_stdout_after_result(proc, stdout_reader, state.stdout_lines, streamer=streamer)

        remaining = min(state.idle_deadline, state.hard_deadline) - _now()
        if proc.poll() is None:
            if remaining <= 0:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    # silent-ok: teardown — the reap raced the kill; the timeout is
                    # already reported below as RunStatus.FAILED.
                    proc.kill()
                return BridgeResult(
                    status=RunStatus.FAILED,
                    stdout="\n".join(state.stdout_lines),
                    stderr=agent_timeout_message(timeout_seconds),
                    session_id=state.session_id,
                )
            try:
                proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    # silent-ok: teardown — the reap raced the kill; the timeout is
                    # already reported below as RunStatus.FAILED.
                    proc.kill()
                return BridgeResult(
                    status=RunStatus.FAILED,
                    stdout="\n".join(state.stdout_lines),
                    stderr=agent_timeout_message(timeout_seconds),
                    session_id=state.session_id,
                )
        elif proc.returncode is None:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                logger.warning(
                    "agent CLI pid %s reported exit but was not reaped within 5s; killing it",
                    proc.pid,
                )
                proc.kill()
        stderr_stream = proc.stderr
        if stderr_stream:
            stderr_lines.extend(stderr_stream.read().decode("utf-8", errors="replace").splitlines())

        stdout = "\n".join(state.stdout_lines)
        stderr = "\n".join(stderr_lines)
        if state.finished_with_result:
            status = RunStatus.FAILED if state.result_is_error else RunStatus.SUCCEEDED
        else:
            status = RunStatus.SUCCEEDED if proc.returncode == 0 else RunStatus.FAILED
        stderr = _settled_stderr(state, stderr, status, proc.returncode)
        return BridgeResult(
            status=status, stdout=stdout, stderr=stderr, session_id=state.session_id
        )
