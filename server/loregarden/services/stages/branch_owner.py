"""Which implementer owns a ticket's work, read from the files its branch already changed.

A classify stage picks its agent by scoring the ticket's text. A ticket whose
text reads frontend went to `frontend_implementer` even when every file on
its branch was under `server/`: in the 30 days to 2026-12-16, 23 implement
runs changed nothing and handed the stage to the sibling, and in 13 of them
the files earlier stages had changed (test-design's tests, chiefly) were all
in the other implementer's scope. Each cost a whole run.

The files are a fact the control plane already records on every run
(`AgentRun.changed_paths_json`), and `agent_scope.AGENT_PATH_SCOPES` says whose
each is. When every scoped file the ticket's earlier runs changed is in one
implementer's scope, that implementer is the owner. Files in no scope
(`agent_context/`, `.lefthook/`) neither pick an owner nor veto one, as in
`rework_routing.owner_of_finding`. Files in two scopes, or none at all, leave
the choice to keyword routing.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from loregarden.core.event_bus import event_bus
from loregarden.models.domain import (
    AgentRun,
    EventType,
    OrchestratorDecision,
    RunStatus,
    Ticket,
    WorkflowStageDef,
)
from loregarden.services.agent_scope import AGENT_PATH_SCOPES, is_path_in_scope
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.studio_routing import stage_offers_agent
from pydantic import TypeAdapter, ValidationError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)
_CHANGED_PATHS = TypeAdapter(list[str])


@dataclass(frozen=True)
class BranchOwner:
    """The one implementer whose scope holds every scoped file the branch changed."""

    agent_id: str
    skill_name: str
    #: The scoped files that decided it, for the decision's evidence.
    paths: tuple[str, ...]


def _changed_paths(session: Session, ticket: Ticket) -> list[str]:
    paths: list[str] = []
    rows = session.exec(
        select(AgentRun.run_code, AgentRun.changed_paths_json).where(
            AgentRun.ticket_id == ticket.id,
            col(AgentRun.status) == RunStatus.SUCCEEDED,
        )
    ).all()
    for run_code, raw in rows:
        try:
            paths.extend(_CHANGED_PATHS.validate_json(raw or "[]"))
        except ValidationError:
            # One bad row must not decide routing; the rest still count.
            logger.warning("run %s has unreadable changed_paths_json", run_code)
    return paths


def branch_owner(session: Session, ticket: Ticket, stage: WorkflowStageDef) -> BranchOwner | None:
    """The implementer ``stage`` should run for ``ticket``, by its branch's files, or None.

    None for any stage but a classify stage, when the branch changed no scoped
    file, when its files span two scopes, or when ``stage`` cannot run the
    owner: keyword routing decides then, as before.
    """
    if stage.stage_type != "classify":
        return None
    owners: dict[str, list[str]] = {}
    for path in _changed_paths(session, ticket):
        for agent_id, prefixes in AGENT_PATH_SCOPES.items():
            if is_path_in_scope(path, prefixes):
                owners.setdefault(agent_id, []).append(path)
    if len(owners) != 1:
        return None
    ((agent_id, paths),) = owners.items()
    offered = stage_offers_agent(stage, agent_id)
    if offered is None:
        return None
    return BranchOwner(agent_id=agent_id, skill_name=offered[1], paths=tuple(sorted(set(paths))))


def unpinned(ticket: Ticket) -> bool:
    """Whether nothing has asked for a particular agent on this ticket's next dispatch.

    A pin (a scope reroute, a reject naming an agent, an orchestrator's own
    pick) is a decision about this dispatch; the branch's files only stand in
    for keyword scoring.
    """
    return not (ticket.scope_reroute_agent or "").strip() and not (ticket.next_agent or "").strip()


def record_routed_by_branch(
    session: Session, ticket: Ticket, run: AgentRun, owner: BranchOwner
) -> None:
    """Say on the history that the branch's files, not the ticket's text, chose the agent."""
    shown = ", ".join(owner.paths[:5]) + (
        f" and {len(owner.paths) - 5} more" if len(owner.paths) > 5 else ""
    )
    record_orchestrator_decision(
        session,
        ticket,
        decision=OrchestratorDecision.ROUTED_BY_BRANCH_PATHS,
        stage_key=run.stage_key,
        reason=(
            f"Dispatched {owner.agent_id}: every file {ticket.external_id}'s branch has changed "
            f"is in its scope ({shown}), so its text was not scored."
        ),
        run_id=run.id,
        evidence={"agent_id": owner.agent_id, "paths": list(owner.paths)},
    )


def announce_run_started(
    session: Session, ticket: Ticket, run: AgentRun, by_branch: BranchOwner | None
) -> None:
    """Publish that ``run`` started and, when the branch chose its agent, say so."""
    event_bus.publish(
        session,
        EventType.AGENT_RUN_STARTED,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_id=run.id,
        payload={"agent_id": run.agent_id, "stage_key": run.stage_key},
    )
    if by_branch is not None:
        record_routed_by_branch(session, ticket, run, by_branch)
