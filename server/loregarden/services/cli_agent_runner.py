"""Run a single CLI agent turn and return its reply.

Four surfaces drive a one-shot CLI agent this way — triage chat, branch triage chat, ticket
studio, and studio agent generation. Each used to carry its own copy of the same forty lines:
write the prompt to a temp file, build the invocation, Popen it, feed stdin, wait with a
timeout, unpack a non-zero exit, and pull the reply out of stdout. Only the agent id, some
labels, two env var names and a reply cap ever differed, so those are the profile and the rest
lives here.

Not for the approval-gated runs: those go through PermissionBridgeRunner, which is a genuinely
different mechanism (tool interception, mid-run approvals) rather than another copy of this one.

A turn here can still stream. Pass a ``thinking_sink`` and the CLI is asked for NDJSON, stdout is
read as it arrives, and the agent's reasoning reaches the operator's chat panel while the turn
runs — the reply itself is still returned when the process exits. That is the whole difference
between the two paths now: approvals, not visibility.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from loregarden.agents.cli_adapters import build_triage_invocation
from loregarden.agents.cli_invocation import CliInvocation, invocation_env
from loregarden.agents.registry import get_agent
from loregarden.agents.tool_grants import agent_tool_grants
from loregarden.config import settings
from loregarden.core.json_payload import parse_object
from loregarden.models.domain import ChatSurface, Workspace
from loregarden.services.agent_rules.checks import chat_command_env
from loregarden.services.cli_output import extract_triage_reply
from loregarden.services.cli_settings import resolve_effective_adapter
from loregarden.services.runs.run_stream_sink import RunStreamSink
from loregarden.services.subprocess_lines import SubprocessLineReader
from loregarden.services.workspace_paths import resolve_workspace_root

logger = logging.getLogger(__name__)

MIN_AGENT_TIMEOUT_SECONDS = 30

#: How long to block on stdout before checking the clock again. Short enough
#: that a turn cancelled by its timeout dies promptly, long enough that a
#: thinking agent is not polled hundreds of times a second.
STREAM_READ_TIMEOUT_SECONDS = 0.5


class CliTurnTimeout(TimeoutError):
    """The turn ran out of time. ``output`` is the stdout the CLI wrote before it
    was killed, so a caller can still record what the agent did and said."""

    def __init__(self, message: str, output: str) -> None:
        super().__init__(message)
        self.output = output


@dataclass(frozen=True)
class CliAgentProfile:
    """The per-surface facts about driving one CLI agent."""

    agent_id: str
    assistant_label: str
    """Operator-facing name, used when the turn times out or comes back empty."""
    cli_label: str
    """Process-facing name, used when the CLI itself exits non-zero."""
    stub_env: str
    timeout_env: str
    tmp_prefix: str
    reply_cap: int
    judged_on_work: bool
    """The turn works alone and is judged on the work it leaves, not on its reply. It
    then gets a stage run's guards: it may not end while a command it started still
    runs, nor call the control plane's HTTP API from its shell. No default: merge
    turns went without both because nothing asked (`agents/guard_coverage`)."""


REPLY_TRUNCATION_MARKER = "\n\n[Reply truncated at {cap:,} of {total:,} characters.]"


def cap_reply(reply: str, cap: int, *, label: str) -> str:
    """Bound a reply at `cap` characters, saying so where the operator will see it.

    The cap is a guard against runaway output, not a length budget: a reply that hits it
    keeps a visible marker at the cut and logs a warning, so a truncated answer never
    reads as a complete one.
    """
    if len(reply) <= cap:
        return reply
    logger.warning("%s reply truncated from %d to %d characters", label, len(reply), cap)
    return reply[:cap] + REPLY_TRUNCATION_MARKER.format(cap=cap, total=len(reply))


#: The most of a failure an operator reads in a chat bubble; the log keeps the rest.
FAILURE_DETAIL_CAP = 600

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _stream_events(stdout_text: str) -> list[dict]:
    events: list[dict] = []
    for line in stdout_text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = parse_object(line)
        except ValueError:  # silent-ok: a non-JSON line is plain CLI output, read below
            continue
        if event is not None:
            events.append(event)
    return events


def cli_failure_detail(stdout_text: str, stderr_text: str) -> str:
    """What went wrong, in the CLI's own words — not its whole event stream.

    A failing stream-json run prints init, hook and usage events before the one
    line that matters; passing all of it through put kilobytes of JSON in the
    chat thread with "Failed to authenticate" buried at the end. Preference:
    stderr, then the stream's error result, then plain stdout lines. ANSI
    colour is stripped and the result capped; the full output is logged.
    """
    logger.warning("CLI turn failed; stderr=%r stdout=%r", stderr_text[-4000:], stdout_text[-4000:])
    detail = stderr_text.strip()
    if not detail:
        events = _stream_events(stdout_text)
        errors = [
            str(e.get("result") or e.get("error") or "")
            for e in events
            if e.get("type") == "result" and (e.get("is_error") or e.get("error"))
        ]
        detail = next((d for d in reversed(errors) if d), "")
        if not detail and not events:
            detail = stdout_text.strip()
    detail = _ANSI.sub("", detail).strip()
    if len(detail) > FAILURE_DETAIL_CAP:
        detail = detail[:FAILURE_DETAIL_CAP].rstrip() + " …"
    return detail


def stub_response(profile: CliAgentProfile) -> str | None:
    """The canned reply for tests, or None to actually run the agent.

    Callers check this before building a prompt so a stubbed turn touches neither the
    workspace nor the model.
    """
    return os.environ.get(profile.stub_env)


def resolve_agent_timeout(agent: dict, env_var: str) -> int:
    env = os.environ.get(env_var)
    if env:
        return max(MIN_AGENT_TIMEOUT_SECONDS, int(env))
    return int(agent.get("timeout", settings.triage_timeout_seconds))


#: Handed the invocation and the stdout the exit had. Evidence, not the turn.
UsageSink = Callable[[CliInvocation, str], None]


def _price(sink: UsageSink | None, invocation: CliInvocation, stdout_text: str) -> None:
    """Hand this exit to the usage recorder, and never let it become the exit.

    `integration_merge_agent._attempt` reads a turn's outcome off the exception's
    TYPE — a `CliTurnTimeout` kept the agent's partial reply and spends an
    attempt, a `ValueError` means the CLI never started and spends none, and the
    two reach different `BlockKind`s. A recorder raising inside one of the
    handlers below would replace that diagnosis with its own, and the merge
    agent would report a harness failure for a turn that ran for forty minutes.

    So the failure is reported rather than raised. It is bookkeeping about a turn
    that has already happened; the turn's own answer outranks it.

    That holds for a recorder whose *commit* fails only because the sink leaves
    its own Session usable: a driver error inside `session.commit()` deactivates
    that transaction, and swallowing it here would make the caller's next write
    raise `PendingRollbackError` instead. `integration_merge_agent`'s `price`
    closure rolls back before re-raising for exactly that reason; a sink that
    does not is a sink whose failure this swallow cannot contain
    (lg-milestone-that-1428 AC9).
    """
    if sink is None:
        return
    try:
        sink(invocation, stdout_text)
    except Exception:
        logger.exception(
            "Could not record usage for a %s turn; the turn's own outcome stands",
            invocation.adapter,
        )


def _drain_to_sink(
    proc: subprocess.Popen,
    sink: RunStreamSink,
    *,
    timeout: int,
    assistant_label: str,
) -> str:
    """Read stdout line by line into `sink`, returning the whole of it.

    The buffered `communicate()` this replaces is still the right call when
    nobody is watching; it is only wrong when someone is, because it hands over
    everything the agent said at the moment it stops saying it.

    stderr is left to `communicate()` afterwards. It is small, it is not read
    until the process has exited, and the pipe holds far more than a CLI's
    stderr ever fills — so there is no deadlock to design around here.
    """
    assert proc.stdout is not None
    reader = SubprocessLineReader(proc.stdout)
    lines: list[str] = []
    deadline = time.time() + timeout
    last_touch = time.time()

    while True:
        if time.time() >= deadline:
            proc.kill()
            # What the CLI wrote before the kill is still in the pipe: a loaded
            # host lets the deadline pass before this loop reads it, and raising
            # with only the lines read so far lost the turn's last words. The
            # drain stops at end of file, which the kill brings, or when quiet.
            _drain(reader, lines, sink)
            raise CliTurnTimeout(f"{assistant_label} timed out after {timeout}s", "".join(lines))
        line = reader.readline(timeout=STREAM_READ_TIMEOUT_SECONDS)
        if line is None:
            if proc.poll() is not None:
                break
            # Nothing arrived; keep whatever is buffered in the sink from
            # sitting unwritten through a long silence.
            if time.time() - last_touch >= 2.0:
                sink.touch()
                last_touch = time.time()
            continue
        lines.append(line)
        sink.append_stream_line(line)
        last_touch = time.time()

    # The process is gone (poll() said so) but its pipe may still hold output.
    _drain(reader, lines, sink)
    return "".join(lines)


def _drain(reader: SubprocessLineReader, lines: list[str], sink: RunStreamSink) -> None:
    """Take every line left from a process that has exited or been killed."""
    for line in reader.drain():
        lines.append(line)
        sink.append_stream_line(line)


def _collect_cli_stdout(
    proc: subprocess.Popen,
    *,
    thinking_sink: RunStreamSink | None,
    timeout: int,
    assistant_label: str,
    on_timeout_output: Callable[[str], None] | None,
) -> tuple[str, str]:
    """Drain the process pipes; fire ``on_timeout_output`` before raising timeout.

    Isolates the two ways a turn's output is collected (streamed to
    `thinking_sink` versus buffered via `communicate()`) so the timeout
    handling for each — which must hand the partial output to the caller's
    recorder before re-raising — does not add its branching to the caller's
    own. The callback is what keeps this function free of the usage sink: the
    caller routes it through `_price`, so a recorder that raises cannot become
    the turn's outcome.
    """
    if thinking_sink is not None:
        try:
            stdout_text = _drain_to_sink(
                proc,
                thinking_sink,
                timeout=timeout,
                assistant_label=assistant_label,
            )
        except CliTurnTimeout as exc:
            # `exc.output`, not "": a turn killed after its `result` event
            # already said what it cost, and a merge turn that resolved the
            # conflicts and then ran out of time is the most expensive run
            # this control plane produces.
            if on_timeout_output is not None:
                on_timeout_output(exc.output)
            raise
        # Process already exited and stdout is drained; only stderr remains.
        # Do not call ``communicate()`` — same closed-stdin trap, and it would
        # also try to re-read stdout. Match the stage print-mode runner.
        stderr_text = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
        return stdout_text, stderr_text

    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        # Collect what it wrote before the kill; the pipes close with the process.
        stdout, _stderr = proc.communicate()
        stdout_text = stdout.decode("utf-8", errors="replace")
        if on_timeout_output is not None:
            on_timeout_output(stdout_text)
        raise CliTurnTimeout(
            f"{assistant_label} timed out after {timeout}s",
            stdout_text,
        ) from None
    return (
        stdout.decode("utf-8", errors="replace"),
        stderr.decode("utf-8", errors="replace"),
    )


def run_cli_agent_turn(
    profile: CliAgentProfile,
    *,
    workspace: Workspace,
    prompt: str,
    reply_cap: int | None = None,
    # py-clone: allow - these keywords are forwarded one for one to
    # build_triage_invocation, a different layer with its own callers; a shared
    # parameter object would change ~40 call sites, and **kwargs hides typos.
    user_prompt: str | None = None,
    run_id: str = "",
    workspace_slug: str = "",
    granted_tools: list[str] | None = None,
    read_only: bool = False,
    extra_dirs: Sequence[Path | str] = (),
    thinking_sink: RunStreamSink | None = None,
    usage_sink: UsageSink | None = None,
    workspace_root: Path | None = None,
    surface: ChatSurface = ChatSurface.HOME,
    adapter: str = "",
) -> str:
    """Run one turn to completion and return the assistant's reply.

    `workspace` should already carry any runtime overrides for this surface. `reply_cap`
    overrides the profile's cap for a turn whose output is legitimately larger.

    ``run_id`` / ``granted_tools`` are forwarded for LM Studio so the runner can
    speak MCP; Claude/Cursor ignore them (they configure MCP themselves).
    `extra_dirs` grants read access to directories outside the workspace repo.
    ``workspace_root`` overrides the workspace's default repo path (branch triage
    checkouts).

    `thinking_sink` makes the turn visible while it runs: the CLI is asked for
    NDJSON and stdout is read as it arrives rather than in one block at the end.
    Claude and Cursor produce token deltas; Codex produces completed message
    items as the turn progresses. Other adapters may leave the sink empty,
    which is why it is safe to pass one unconditionally.

    `usage_sink` is handed the invocation and the stdout each exit had, for a
    caller that keeps a run row to price (`integration_merge_agent`, and the
    chat/merge `owner_run` of lg-cycles-one-2849). It fires at EVERY exit past
    the point the invocation exists, not just the happy one: success, a non-zero
    returncode, an empty reply, and a `CliTurnTimeout` carrying partial stdout.
    A turn that timed out or exited non-zero still wrote a run row, and is
    precisely the run whose cost you want (lg-milestone-that-1428). See
    `_price` for why its own failure cannot become the turn's outcome.
    """
    repo_root = workspace_root or resolve_workspace_root(workspace)
    if not repo_root.is_dir():
        raise ValueError(f"Workspace repo path does not exist: {repo_root}")

    agent = get_agent(profile.agent_id)
    if not agent:
        raise ValueError(f"Unknown {profile.cli_label.lower()} agent: {profile.agent_id}")

    timeout = resolve_agent_timeout(agent, profile.timeout_env)
    tools = granted_tools
    if tools is None and run_id:
        tools = list(agent.get("mcp_tools") or [])

    with tempfile.TemporaryDirectory(prefix=profile.tmp_prefix) as tmp:
        prompt_file = Path(tmp) / "prompt.md"
        prompt_file.write_text(prompt, encoding="utf-8")
        selected = (adapter or "").strip() or resolve_effective_adapter(workspace=workspace)
        invocation = build_triage_invocation(
            agent_id=profile.agent_id,
            adapter=selected,
            prompt=prompt,
            prompt_file=prompt_file,
            skill_name="",
            workspace_root=repo_root,
            workspace=workspace,
            # The one pin tier a one-shot turn has. `agent` is already in hand
            # for the timeout and the tool list; before lg-milestone-that-1428
            # this call asked the resolver a shorter question than every other
            # caller did, so `repair`'s Sonnet pin never reached argv.
            agent_model=agent.get("default_model", ""),
            user_prompt=user_prompt,
            run_id=run_id,
            workspace_slug=workspace_slug or workspace.slug or "",
            granted_tools=tools,
            read_only=read_only,
            extra_dirs=extra_dirs,
            stream_json=thinking_sink is not None,
            tool_grants=agent_tool_grants(agent),
            mcp_tools=list(agent.get("mcp_tools") or []),
            mcp_enabled=bool(agent.get("mcp_enabled", True)),
            surface=surface,
            judged_on_work=profile.judged_on_work,
        )

        invocation.env.update(chat_command_env(profile.agent_id, str(repo_root)))

        def _fire_usage(stdout: str) -> None:
            _price(usage_sink, invocation, stdout)

        try:
            proc = subprocess.Popen(
                invocation.argv,
                cwd=invocation.cwd or str(repo_root),
                env=invocation_env(invocation),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.PIPE if invocation.stdin_prompt else None,
                bufsize=0,
            )
        except OSError:
            # The binary is not installed, or the cwd is gone. A caller keeping a
            # run row still has one, and it is unmeasurable for good — so record
            # that nothing could be measured rather than leaving the row silent,
            # which is the shape a report-only detector can never clear.
            _fire_usage("")
            raise
        if invocation.stdin_prompt and proc.stdin:
            proc.stdin.write(invocation.stdin_prompt.encode("utf-8"))
            proc.stdin.close()
            # CPython's ``communicate()`` flushes stdin even after we closed it,
            # which raises ``ValueError: I/O operation on closed file`` (Codex
            # feeds the prompt on stdin). Drop the handle so a later communicate
            # — or any flush — does not touch the closed pipe.
            proc.stdin = None
        stdout_text, stderr_text = _collect_cli_stdout(
            proc,
            thinking_sink=thinking_sink,
            timeout=timeout,
            assistant_label=profile.assistant_label,
            on_timeout_output=_fire_usage,
        )

        if proc.returncode != 0:
            _fire_usage(stdout_text)
            raise RuntimeError(
                cli_failure_detail(stdout_text, stderr_text)
                or f"{profile.cli_label} CLI exited with code {proc.returncode}"
            )

        # Reads plain text and NDJSON alike, so the reply does not depend on
        # whether anyone happened to be watching this turn.
        reply = extract_triage_reply(stdout_text)
        if not reply:
            _fire_usage(stdout_text)
            raise RuntimeError(f"{profile.assistant_label} returned an empty response")
        _fire_usage(stdout_text)
        return cap_reply(
            reply,
            reply_cap if reply_cap is not None else profile.reply_cap,
            label=profile.assistant_label,
        )
