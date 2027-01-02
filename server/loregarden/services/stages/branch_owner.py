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
`rework_routing.owner_of_finding`; nor do the fixtures one side's work records
in the other's tree (`SHARED_PATHS`).

Files in both scopes are the full-stack implementer's, where the stage offers
it. Over the 30 days to 2026-12-30, 25 tickets reached implement with files in
both trees and 22 of them went on to change both, against 1 of the 69 with
server files alone. Handing such a ticket between the scoped implementers cost
it a median of 4 implement runs (lg-adopt-from-3488). A stage that does not
offer that agent, or a branch with no scoped file, is left to keyword routing.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from loregarden.agents.registry import FULLSTACK_AGENT_ID
from loregarden.core.event_bus import event_bus
from loregarden.models.domain import (
    AgentRun,
    EventType,
    OrchestratorDecision,
    RunStatus,
    Ticket,
    WorkflowStageDef,
)
from loregarden.services.agent_scope import AGENT_PATH_SCOPES, SHARED_PATHS, is_path_in_scope
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.rework_routing import owner_of_finding
from loregarden.services.studio_routing import stage_offers_agent
from pydantic import TypeAdapter, ValidationError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)
_CHANGED_PATHS = TypeAdapter(list[str])


@dataclass(frozen=True)
class BranchOwner:
    """The one implementer that may change every scoped file the branch changed."""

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

    Files in two scopes belong to the full-stack implementer. None for any stage
    but a classify stage, when the branch changed no scoped file, or when
    ``stage`` cannot run the owner: keyword routing decides then.
    """
    if stage.stage_type != "classify":
        return None
    owners: dict[str, list[str]] = {}
    for path in _changed_paths(session, ticket):
        if is_path_in_scope(path, SHARED_PATHS):
            continue
        for agent_id, prefixes in AGENT_PATH_SCOPES.items():
            if is_path_in_scope(path, prefixes):
                owners.setdefault(agent_id, []).append(path)
    if not owners:
        return None
    agent_id = next(iter(owners)) if len(owners) == 1 else FULLSTACK_AGENT_ID
    paths = {path for held in owners.values() for path in held}
    offered = stage_offers_agent(stage, agent_id)
    if offered is None:
        return None
    return BranchOwner(agent_id=agent_id, skill_name=offered[1], paths=tuple(sorted(paths)))


def rework_owner(
    session: Session,
    ticket: Ticket,
    stage: WorkflowStageDef | None,
    context: str,
    *,
    named: str = "",
) -> str:
    """Who a reject to ``stage`` goes to, or "" to leave it to routing. ``named`` is the reject's ask.

    A branch in both trees, or one the full-stack implementer built, stays with
    that agent even when the finding cites one tree and the reviewer names its
    implementer: that run holds the session, and a scoped sibling could not
    follow the fix across. All three full-stack builds reviewers sent back by
    2027-01-02 (lg-carry-product-3560, -3563, lmkr-deploy-product-54) named a
    scoped one, and two of them then ran both halves. A named agent that is not
    a scoped implementer (a debugger) is a different kind of ask, and stands.
    Any other branch goes to ``named``, then to `owner_of_finding`.
    """
    if stage is None:
        return named
    if not named or named in AGENT_PATH_SCOPES:
        owner = branch_owner(session, ticket, stage)
        if owner is not None and owner.agent_id == FULLSTACK_AGENT_ID:
            return owner.agent_id
        if _last_builder(session, ticket, stage) == FULLSTACK_AGENT_ID and stage_offers_agent(
            stage, FULLSTACK_AGENT_ID
        ):
            return FULLSTACK_AGENT_ID
    return named or owner_of_finding(stage, context)


def _last_builder(session: Session, ticket: Ticket, stage: WorkflowStageDef) -> str:
    """The implementer whose run of ``stage`` last succeeded, or ""."""
    return (
        session.exec(
            select(AgentRun.agent_id)
            .where(
                AgentRun.ticket_id == ticket.id,
                AgentRun.stage_key == stage.key,
                col(AgentRun.status) == RunStatus.SUCCEEDED,
                col(AgentRun.agent_id).in_([FULLSTACK_AGENT_ID, *AGENT_PATH_SCOPES]),
            )
            .order_by(col(AgentRun.created_at).desc())
        ).first()
        or ""
    )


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
