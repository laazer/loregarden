"""The warnings a run's log opens with, before the agent speaks.

Extracted from `agents.executors.cli` when the target-branch refresh this
ticket added to `render_stage_prompt` (lg-milestone-that-917) took
`CliAgentExecutor` past the organization gate's 1000-line class cap. This is
the cohesive piece to move: all four functions take only what they are handed,
touch no executor state, and answer one question — what does the operator need
told at the top of the log that the agent itself will never say.
"""

import json
import logging

from loregarden.agents.cli_invocation import CliInvocation
from loregarden.models.domain import AgentRun, WorkflowStageDef, Workspace
from loregarden.models.domain.enums import CliAdapter
from loregarden.services.cli_settings import (
    WorkspaceRuntimeSettings,
    adapter_model_pins_apply,
    adapter_override_warning,
    image_reroute_note_for_run,
    resolve_model_for_adapter,
    weak_mcp_model_warning,
)
from loregarden.services.instruction_chain import (
    format_instruction_chain,
    recorded_instruction_chain,
)
from loregarden.services.provider_fallback import RuntimeChoice, switch_note
from loregarden.services.runs.run_log_stream import RunLogStreamer
from loregarden.services.symbol_map import RefreshReport

logger = logging.getLogger(__name__)


def warn_before_run(
    *,
    streamer: RunLogStreamer,
    run: AgentRun,
    agent: dict,
    workspace: Workspace,
    ticket_runtime: WorkspaceRuntimeSettings,
    stage_def: WorkflowStageDef | None,
    invocation: CliInvocation,
    refresh_report: RefreshReport,
) -> None:
    """Every warning a run's log should open with, before the agent speaks.

    *refresh_report* is the symbol map's own account of the refresh this
    dispatch just paid for (lg-code-knowledge-284). It arrives here rather
    than at the refresh itself because there is no log stream yet at that
    moment — `RunLogStreamer` is built further down `execute`. The line it
    prints, its states and its budget are lg-code-knowledge-2731's; 284's job
    is that the number exists and travels this far.
    """
    maybe_warn_provider_switch(streamer=streamer, run=run, invocation=invocation)
    maybe_warn_symbol_map_refresh(streamer=streamer, run=run, refresh_report=refresh_report)
    maybe_warn_dispatch_waiver(streamer=streamer, run=run)
    maybe_warn_instruction_chain(streamer=streamer, run=run, invocation=invocation)
    maybe_warn_adapter_override(
        streamer=streamer,
        run=run,
        agent=agent,
        stage_def=stage_def,
        invocation=invocation,
    )
    maybe_warn_weak_mcp_model(
        streamer=streamer,
        run=run,
        agent=agent,
        workspace=workspace,
        ticket_runtime=ticket_runtime,
        stage_def=stage_def,
        selected_adapter=invocation.adapter,
    )
    maybe_warn_image_reroute(
        streamer=streamer, run=run, workspace=workspace, ticket_runtime=ticket_runtime
    )


def maybe_warn_provider_switch(
    *, streamer: RunLogStreamer, run: AgentRun, invocation: CliInvocation
) -> None:
    """Say, first in the run's log, that this run is on a fallback provider and why."""
    if not run.fallback_from_adapter or run.fallback_cause is None:
        return
    message = switch_note(
        RuntimeChoice(
            adapter=invocation.adapter,
            switched_from=run.fallback_from_adapter,
            cause=run.fallback_cause,
        )
    )
    streamer.append("WARN", message, force=True)


def maybe_warn_image_reroute(
    *,
    streamer: RunLogStreamer,
    run: AgentRun,
    workspace: Workspace,
    ticket_runtime: WorkspaceRuntimeSettings,
) -> None:
    """Say, in the run's log, that an image-judging agent was moved to claude."""
    message = image_reroute_note_for_run(
        workspace=workspace, ticket_adapter=ticket_runtime.cli_adapter, agent_id=run.agent_id
    )
    if not message:
        return
    logger.warning("run %s (%s): %s", run.run_code, run.agent_id, message)
    streamer.append("WARN", message, force=True)


def maybe_warn_symbol_map_refresh(
    *,
    streamer: RunLogStreamer,
    run: AgentRun,
    refresh_report: RefreshReport,
) -> None:
    """Say so when the symbol map could not be brought up to this tree.

    Only the failure is spoken here. The wording for the ordinary states, the
    lag figure and the cold-build budget belong to lg-code-knowledge-2731,
    which owns this line; what 284 may not do is let a refresh fail with
    nothing on screen, since the stage's reads silently fall back to live grep
    from that point on.
    """
    if refresh_report.parse_failures:
        # lg-code-knowledge-1146, criterion 7's count reaching a surface. This
        # is NOT the decline branch below: a pass that parsed most of its
        # changed set and failed the rest is `ok=True`, and before the count
        # existed it was indistinguishable from a clean one. A count no
        # surface reads is what `BuildReport`'s own docstring warns against, so
        # it is spoken once, at `warning`, and never blocks the dispatch.
        logger.warning(
            "run %s: symbol map refresh could not parse %d path(s)",
            run.run_code,
            refresh_report.parse_failures,
        )
        streamer.append(
            "WARN",
            f"symbol map: {refresh_report.parse_failures} path(s) could not be parsed; "
            f"code lookups in them fall back to live search",
            force=True,
        )
    if refresh_report.ok or refresh_report.reason is None:
        return
    logger.warning(
        "run %s: symbol map refresh declined (%s)", run.run_code, refresh_report.reason.value
    )
    streamer.append(
        "WARN",
        f"symbol map not refreshed ({refresh_report.reason.value}); "
        f"code lookups fall back to live search",
        force=True,
    )


def maybe_warn_adapter_override(
    *,
    streamer: RunLogStreamer,
    run: AgentRun,
    agent: dict,
    stage_def: WorkflowStageDef | None,
    invocation: CliInvocation,
) -> None:
    """Say, in the run's own log, that a Claude-authored model pin was dropped.

    Remaining role/stage pins apply only on a Claude harness. The trigger is
    the drop, not a higher-tier harness replacement.
    """
    message = adapter_override_warning(
        agent_id=run.agent_id,
        selected_adapter=invocation.adapter,
        dropped_model=(stage_def.model if stage_def else "") or agent.get("default_model", ""),
    )
    if not message:
        return
    logger.warning("run %s (%s): %s", run.run_code, run.agent_id, message)
    streamer.append("WARN", message, force=True)


def maybe_warn_weak_mcp_model(
    *,
    streamer: RunLogStreamer,
    run: AgentRun,
    agent: dict,
    workspace: Workspace,
    ticket_runtime: WorkspaceRuntimeSettings,
    stage_def: WorkflowStageDef | None,
    selected_adapter: str,
) -> None:
    if selected_adapter != "claude":
        return
    pins_apply = adapter_model_pins_apply(
        pin_adapter=CliAdapter.CLAUDE,
        selected_adapter=selected_adapter,
    )
    resolved_model = resolve_model_for_adapter(
        "claude",
        workspace,
        ticket_model=ticket_runtime.claude_model,
        stage_model=(stage_def.model if stage_def and pins_apply else ""),
        agent_model=agent.get("default_model", "") if pins_apply else "",
    )
    model_warning = weak_mcp_model_warning(resolved_model, "claude")
    if not model_warning:
        return
    logger.warning("run %s (%s): %s", run.run_code, run.agent_id, model_warning)
    streamer.append("WARN", model_warning, force=True)


def maybe_warn_dispatch_waiver(*, streamer, run: AgentRun) -> None:
    """Say, in the run's own log, that a person waived a failing check.

    The alternative is a run that starts in a checkout already known to be
    broken and whose log opens exactly like a healthy one — so whoever reads
    the failure later hunts the agent's output for a cause that is sitting in
    an approval row. `_record_and_check_boundary` keeps the failing check ids
    on the run; this is the part a human actually sees.

    Both the checks and the waiver are read back off the run rather than
    threaded in, so this reports what was persisted, not what was intended.
    """
    if not run.dispatch_waiver_approval_id:
        return
    try:
        waived_checks = json.loads(run.start_preflight_failures_json or "[]")
    except json.JSONDecodeError:
        # silent-ok: the column is ours and written by json.dumps, so this is
        # unreachable short of hand-editing; degrade to naming the waiver
        # rather than losing the warning that a check was waived at all.
        waived_checks = []
    detail = ", ".join(waived_checks) or "a failing pre-dispatch check"
    message = (
        f"Dispatched with {detail} waived by approval "
        f"{run.dispatch_waiver_approval_id}. The environment was NOT fixed — "
        "a failure here may be that, not the work."
    )
    logger.warning("run %s (%s): %s", run.run_code, run.agent_id, message)
    streamer.append("WARN", message, force=True)


def maybe_warn_instruction_chain(
    *, streamer: RunLogStreamer, run: AgentRun, invocation: CliInvocation
) -> None:
    """Disclose the resolved instruction-file chain filtered to `invocation.adapter`."""
    chain = recorded_instruction_chain(run)
    if chain is None:
        return
    message = format_instruction_chain(chain, adapter=invocation.adapter)
    logger.warning("run %s (%s): %s", run.run_code, run.agent_id, message)
    streamer.append("WARN", message, force=True)
