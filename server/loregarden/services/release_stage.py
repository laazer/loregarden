"""Which stage a ticket starts at once nothing holds it.

A driver leaves `ticket.workflow_stage_key` on the stage it last finished
(`workflow_state.next_executable_stage`), and it pauses on a hold between
stages. `dependency_release` requeued that cursor, which put a stage that had
already passed back to PENDING: over the 30 days to 2027-01-01, 62 runs (13.7
hours) repeated a clean pass that way, and 25 of them had nothing new to read.

So a release starts the next stage. The exception is a finished plan whose
ground moved while it waited: when what landed changed a file the ticket
claims, or nothing says which files it changed, the plan is made again, by a
planner given the old one to check (`plan_recheck`). A wait that ended without
landing moved nothing: lmkr-deploy-product-46 was planned twice because the
ticket it waited on blocked, and that ticket's unlanded files were counted.
"""

from __future__ import annotations

import logging

from loregarden.agents.plan_context import PLANNING_STAGE_KEYS
from loregarden.models.domain import (
    AgentRun,
    OrchestrationDriver,
    OrchestrationRun,
    StageStatus,
    Ticket,
    TicketState,
)
from loregarden.services.dependency_hold import held_on_since
from loregarden.services.hierarchy_service import descendants_by_root
from loregarden.services.path_claims import paths_overlap, ticket_claims
from loregarden.services.recorded_paths import (
    ticket_recorded_paths,
    tickets_that_recorded_writing_nothing,
)
from loregarden.services.workflow_service import resolve_ticket_stages, workflow_instance_for
from loregarden.services.workflow_state import next_executable_stage, parse_stage_map
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


def release_stage(session: Session, ticket: Ticket, previous: OrchestrationRun | None) -> str:
    """The stage ``ticket`` starts at when its hold ends; ``previous`` is its last drive.

    The cursor's own stage when it has not finished, and for anything but an
    autopilot drive with stages left to run: a person who ran one stage by hand,
    or stopped the drive at one, did not ask for the stage after it.
    """
    cursor = ticket.workflow_stage_key
    if previous is None or previous.driver is not OrchestrationDriver.BUILTIN_AUTOPILOT:
        return cursor
    instance = workflow_instance_for(session, ticket.id)
    _, stages = resolve_ticket_stages(session, ticket)
    if instance is None or not stages:
        return cursor
    stage_map = parse_stage_map(instance, stages)
    if stage_map.get(cursor) is not StageStatus.DONE:
        return cursor
    if stage_map.get(previous.stop_at_stage_key) is StageStatus.DONE:
        return cursor
    following = next_executable_stage(stages, stage_map)
    if following is None:
        return cursor
    if cursor in PLANNING_STAGE_KEYS:
        stale = plan_outdated_by(session, ticket, cursor)
        if stale:
            logger.warning("%s: '%s' runs again: %s", ticket.external_id, cursor, stale)
            return cursor
    return following


def plan_outdated_by(
    session: Session, ticket: Ticket, stage_key: str, planned: AgentRun | None = None
) -> str:
    """Why the finished plan may no longer hold, or "" when what landed left it alone.

    ``planned`` is the run that made it; the stage's newest run when not given.
    """
    planned = (
        planned
        or session.exec(
            select(AgentRun)
            .where(AgentRun.ticket_id == ticket.id, AgentRun.stage_key == stage_key)
            .order_by(col(AgentRun.created_at).desc())
        ).first()
    )
    if planned is None:
        return "no run of it is recorded"
    awaited = held_on_since(session, ticket.id, planned.created_at)
    if not awaited:
        return "no hold since it ran says what it waited for"
    claimed = ticket_claims(session, ticket).claims
    if not claimed:
        return "it names no files to compare with what landed"
    changed: set[str] = set()
    for prerequisite in session.exec(select(Ticket).where(col(Ticket.id).in_(awaited))).all():
        paths = _paths_landed(session, prerequisite)
        if paths is None:
            return f"nothing records which files {prerequisite.external_id} changed"
        changed |= paths
    shared = sorted({mine for mine in claimed for theirs in changed if paths_overlap(mine, theirs)})
    return f"what landed changed {', '.join(shared[:3])}" if shared else ""


def _paths_landed(session: Session, prerequisite: Ticket) -> set[str] | None:
    """Every file ``prerequisite`` and the tickets under it landed; None when unknown.

    Only a ticket that is done has landed anything.
    """
    under = descendants_by_root(session, [prerequisite.id])[prerequisite.id]
    done = [t for t in (prerequisite, *under) if t.state is TicketState.DONE]
    if not done:
        return set()
    paths = {path for ticket in done for path in ticket_recorded_paths(session, ticket)}
    if paths:
        return paths
    silent = tickets_that_recorded_writing_nothing(session, [t.id for t in done])
    return set() if len(silent) == len(done) else None
