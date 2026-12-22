"""A canary stopped by the machine or a provider is not a pipeline failure.

On 2026-12-14 six workspaces' canaries stopped at their first stage within a
minute of 07:00: Claude's "You've hit your weekly limit · resets Dec 17", zero
tokens. One cause became six failure cards and twelve blocked tickets, and
nothing tried again. A canary answers "would a real ticket stop here tonight?";
a provider out of quota says nothing about the workspace's pipeline.

**The rule.** A canary that stopped at a stage is transient when its last agent
run FAILED and that run's own failure says infrastructure, read by the modules
that already own each reading:

- a provider usage limit (`usage_limits.run_usage_limit`);
- the network unreachable (`network_wait.is_network_unreachable`, on stderr and
  the CLI's last line only, since the rest of stdout is the agent's prose);
- the provider's API or CLI erroring (`provider_errors.provider_error`);
- the run interrupted by a server reload (`INTERRUPTED_RUN_MESSAGE`).

A stage that ran and judged the work (a gate, a reject, a block the agent
reported) is never transient: its last run succeeded or failed on the work.

**What happens.** A transient stop is retried once, by purging the stopped
tickets and starting fresh ones under the same night's row, unless no retry
tonight could pass: a usage limit whose reset is unknown or after the night's
timeout. A stop that is still transient, or not worth retrying, is recorded as
`CanaryStatus.TRANSIENT` with its cause, files no card, and is reported by the
doctor as one finding naming every workspace the same cause stopped that night.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from loregarden.config import settings
from loregarden.models.domain import (
    AgentRun,
    CanaryStatus,
    DoctorCheck,
    DoctorFinding,
    DoctorStatus,
    RunStatus,
    Workspace,
    WorkspaceCanaryRun,
    comparable_utc,
)
from loregarden.services.canary_purge import canary_tickets, unpurged_note
from loregarden.services.interruption_messages import INTERRUPTED_RUN_MESSAGE
from loregarden.services.network_wait import is_network_unreachable
from loregarden.services.provider_errors import provider_error
from loregarden.services.usage_limits import run_usage_limit
from sqlmodel import Session, col, select

#: How many times one night's canary is restarted after a transient stop.
MAX_TRANSIENT_RETRIES = 1


@dataclass(frozen=True)
class TransientStop:
    #: What stopped it, worded the same for every workspace one cause stopped, so
    #: the doctor can group on it.
    cause: str
    #: Whether a retry tonight could pass (false: a limit that outlasts the night).
    retry: bool


def last_run(session: Session, run: WorkspaceCanaryRun) -> AgentRun | None:
    """The newest agent run on the canary's tickets."""
    ids = [ticket.id for ticket in canary_tickets(session, run)]
    if not ids:
        return None
    return session.exec(
        select(AgentRun)
        .where(col(AgentRun.ticket_id).in_(ids))
        .order_by(col(AgentRun.created_at).desc())
    ).first()


def _deadline(run: WorkspaceCanaryRun) -> datetime:
    return comparable_utc(run.started_at) + timedelta(hours=settings.nightly_canary_timeout_hours)


def transient_stop(session: Session, run: WorkspaceCanaryRun) -> TransientStop | None:
    """Why ``run``'s canary stopped on infrastructure, or None when it stopped on the pipeline."""
    agent_run = last_run(session, run)
    if agent_run is None or agent_run.status is not RunStatus.FAILED:
        return None
    stdout, stderr = agent_run.stdout or "", agent_run.stderr or ""
    ended = agent_run.finished_at or agent_run.started_at
    limit = run_usage_limit(
        RunStatus.FAILED, stdout, stderr, now=comparable_utc(ended) if ended else None
    )
    if limit is not None:
        resets = f" (resets {limit.reset_text})" if limit.reset_text else ""
        fits = limit.reset_at is not None and comparable_utc(limit.reset_at) < _deadline(run)
        return TransientStop(
            f"{limit.provider_label} {limit.window_label} reached{resets}",
            retry=limit.clears_on_reset and fits,
        )
    last_line = next((line for line in reversed(stdout.splitlines()) if line.strip()), "")
    if is_network_unreachable(last_line, stderr):
        return TransientStop("the network was unreachable", retry=True)
    broke = provider_error(stdout, stderr)
    if broke:
        return TransientStop(f"the agent's provider failed: {broke}", retry=True)
    if stderr.startswith(INTERRUPTED_RUN_MESSAGE):
        return TransientStop("a server reload interrupted its agent run", retry=True)
    return None


def check_transient_canary(
    session: Session, run: WorkspaceCanaryRun, workspace: Workspace
) -> DoctorFinding:
    """WARN for a transient night: its cause, and every workspace that cause stopped that night."""
    same = session.exec(
        select(Workspace.slug)
        .join(WorkspaceCanaryRun, col(WorkspaceCanaryRun.workspace_id) == col(Workspace.id))
        .where(
            WorkspaceCanaryRun.night == run.night,
            WorkspaceCanaryRun.status == CanaryStatus.TRANSIENT,
            WorkspaceCanaryRun.cause == run.cause,
        )
        .order_by(Workspace.slug)
    ).all()
    others = [slug for slug in same if slug != workspace.slug]
    shared = (
        f" The same cause stopped {len(same)} workspaces' canaries that night: {', '.join(same)}."
        if others
        else ""
    )
    retried = (
        " It stopped the same way after its retry."
        if run.transient_retries
        else " It was not retried tonight: no retry could have passed, or its tickets would not go."
    )
    return DoctorFinding(
        check=DoctorCheck.NIGHTLY_CANARY,
        status=DoctorStatus.WARN,
        finding=(
            f"The {run.night} canary for {workspace.slug} could not test the pipeline: "
            f"{run.cause}.{retried}{shared}{unpurged_note(run)}"
        ),
        remediation=(
            "Not a pipeline failure, so no inbox card was filed. Clear the cause (wait for the "
            "limit to reset, raise it, or add a provider to the workspace's fallback chain with "
            "`loregarden_set_fallback_chain`); this clears when the next canary finishes."
        ),
    )


__all__ = [
    "MAX_TRANSIENT_RETRIES",
    "TransientStop",
    "check_transient_canary",
    "last_run",
    "transient_stop",
]
