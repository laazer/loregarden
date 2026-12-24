"""Whether a restart would cut short what is running, or only hand it over.

A stage's agent is detached from the server (`agent_spawn`), and the next boot
adopts it (`run_reattach`), settles it, and queues its ticket to carry on
(`orphaned_orchestrations`). So a landed change need not wait for an agent like
that, and waiting is what stops the work: every lane is held until the slowest
agent finishes. On 2026-12-23 two landings idled the whole machine for 12 and 3
minutes, and left one ticket of six working for the 20 minutes before that.

What a restart does still cut short, and is waited for:

- work with no surviving process: a stage between agents (its gates and commit run
  in this process), a run still being started, a tree publish, a chat turn or a
  permission prompt (their pipes end here);
- work this server does not drive, which may be between two calls to it;
- an orchestration with no surviving agent of its own, such as a parent driving a
  child.

Anything unrecognised is waited for. A wrong "it survives" loses a stage's work;
a wrong "it does not" costs a wait.
"""

from __future__ import annotations

from loregarden.models.domain import (
    AgentRun,
    OrchestrationDriver,
    OrchestrationRun,
    RunStatus,
    Ticket,
)
from loregarden.services.runs.run_reattach import surviving_runs
from sqlmodel import Session


def restart_cuts_nothing_short(
    session: Session,
    *,
    runs: list[AgentRun],
    orchestrations: list[OrchestrationRun],
    tickets: list[Ticket],
    tree_publishes: list[dict],
) -> bool:
    """Whether everything in flight outlives a restart and is picked up after it."""
    if tree_publishes:
        return False
    adoptable = {run.id for run in surviving_runs(session)}
    survivors = [
        run
        for run in runs
        if run.id in adoptable
        and run.agent_transport is not None
        and run.status is RunStatus.RUNNING
        and run.handoff_accepted_at is None
    ]
    if len(survivors) != len(runs):
        return False
    driven = {run.orchestration_run_id for run in survivors}
    staged = {run.ticket_id for run in survivors}
    return all(
        orch.driver is OrchestrationDriver.BUILTIN_AUTOPILOT and orch.id in driven
        for orch in orchestrations
    ) and all(ticket.id in staged for ticket in tickets)
