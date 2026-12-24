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

from dataclasses import dataclass

from loregarden.models.domain import (
    AgentRun,
    OrchestrationDriver,
    OrchestrationRun,
    RunStatus,
    Ticket,
)
from loregarden.services.runs.run_reattach import surviving_runs
from sqlmodel import Session


@dataclass(frozen=True)
class CutShort:
    """The in-flight work a restart would end: what a landed change waits for."""

    runs: list[AgentRun]
    orchestrations: list[OrchestrationRun]
    tickets: list[Ticket]
    tree_publishes: list[dict]

    def __bool__(self) -> bool:
        return bool(self.runs or self.orchestrations or self.tickets or self.tree_publishes)


def work_a_restart_cuts_short(
    session: Session,
    *,
    runs: list[AgentRun],
    orchestrations: list[OrchestrationRun],
    tickets: list[Ticket],
    tree_publishes: list[dict],
) -> CutShort:
    """What in flight does not outlive a restart; falsy when all of it does."""
    adoptable = {run.id for run in surviving_runs(session)}
    survivors = [
        run
        for run in runs
        if run.id in adoptable
        and run.agent_transport is not None
        and run.status is RunStatus.RUNNING
        and run.handoff_accepted_at is None
    ]
    kept = {run.id for run in survivors}
    driven = {run.orchestration_run_id for run in survivors}
    staged = {run.ticket_id for run in survivors}
    return CutShort(
        runs=[run for run in runs if run.id not in kept],
        orchestrations=[
            orch
            for orch in orchestrations
            if orch.driver is not OrchestrationDriver.BUILTIN_AUTOPILOT or orch.id not in driven
        ],
        tickets=[ticket for ticket in tickets if ticket.id not in staged],
        tree_publishes=tree_publishes,
    )
