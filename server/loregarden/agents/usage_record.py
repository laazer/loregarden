"""Persist token usage onto an AgentRun from a CLI transcript.

Kept apart from ``agents.executors.run_evidence`` so chat and merge settle
paths can record usage without importing the git / worktree chain that
``record_changed_paths`` needs (lg-cycles-one-2849).
"""

from __future__ import annotations

from loregarden.agents.cli_adapters import CliAdapter
from loregarden.agents.cli_invocation import CliInvocation
from loregarden.agents.run_usage import parse_run_usage, usage_status_for
from loregarden.models.domain import AgentRun
from loregarden.services import claude_rate_limit_events
from sqlmodel import Session


def record_usage(
    session: Session, run: AgentRun, *, stdout: str, invocation: CliInvocation
) -> None:
    """Store what this run consumed, and what it was charged against.

    Two sources, in that order of authority. The CLI's own usage event is
    what the provider billed, so it wins; the invocation's pins are the
    fallback for the model and effort, and are all there is for an adapter
    that reports no usage at all.

    Anything neither source knows is left NULL. A killed run, an adapter
    with no usage surface and a stream that ended before its usage event
    all land here, and every one of them is *unmeasured* — writing a zero
    would put them in a cost average as free work.
    """
    adapter = CliAdapter(invocation.adapter)
    usage = parse_run_usage(stdout, adapter=adapter)
    if adapter == CliAdapter.CLAUDE:
        claude_rate_limit_events.record_from_stdout(stdout)
    run.input_tokens = usage.input_tokens
    run.output_tokens = usage.output_tokens
    run.cache_read_tokens = usage.cache_read_tokens
    run.cache_write_tokens = usage.cache_write_tokens
    run.model = usage.model or invocation.model or None
    run.effort = usage.effort or invocation.effort or None
    run.usage_status = usage_status_for(usage, adapter=adapter)
    session.add(run)
    session.commit()
