"""A planner run again is given the plan it already made, to check rather than redo.

The planning stage is never shown a plan (`plan_context`), so a second run
started from the ticket text: 108 plan stages ran again in the three weeks to
2027-01-02, at 31,000 output tokens each. The old plan goes in with what changed
since, when that is known.

Nothing is shown when the plan is being replaced, because a person sent it back
or its criteria changed (`replaced_plan`), or to a lane with a different skill:
parallel planners are asked for independent answers.
"""

from __future__ import annotations

import logging

from loregarden.agents.plan_context import PLANNING_STAGE_KEYS, SYNTHESIS_SKILL, render_plan
from loregarden.core.json_payload import parse_object
from loregarden.models.domain import AgentRun, Artifact, ArtifactKind, RunStatus, Ticket
from loregarden.services.release_stage import plan_outdated_by
from loregarden.services.replaced_plan import requeued_by_a_person_since
from loregarden.services.spec_snapshot import run_spec_drift
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


def _own_earlier_plan(
    session: Session, ticket: Ticket, run: AgentRun
) -> tuple[Artifact, AgentRun] | None:
    """The newest plan an earlier successful run of this stage and skill attached, and that run."""
    return session.exec(
        select(Artifact, AgentRun)
        .join(AgentRun, col(AgentRun.id) == Artifact.run_id)
        .where(
            Artifact.ticket_id == ticket.id,
            Artifact.kind == ArtifactKind.PLAN,
            AgentRun.id != run.id,
            AgentRun.stage_key == run.stage_key,
            AgentRun.skill_name == run.skill_name,
            col(AgentRun.status) == RunStatus.SUCCEEDED,
        )
        .order_by(col(Artifact.created_at).desc())
    ).first()


def build_plan_recheck(session: Session, ticket: Ticket, run: AgentRun) -> str:
    """The earlier plan and what to do with it, or "" when this run plans from scratch."""
    if run.stage_key not in PLANNING_STAGE_KEYS or run.skill_name == SYNTHESIS_SKILL:
        return ""
    earlier = _own_earlier_plan(session, ticket, run)
    if earlier is None:
        return ""
    plan, author = earlier
    drift = run_spec_drift(session, ticket, author)
    if (drift is not None and drift.unsettles_criteria) or requeued_by_a_person_since(
        session, ticket, plan
    ):
        return ""
    try:
        content = parse_object(plan.content_json or "{}")
    except (TypeError, ValueError):
        logger.warning("Plan artifact %s is unreadable; planning from scratch", plan.id)
        return ""
    if not content:
        return ""
    changed = plan_outdated_by(session, ticket, run.stage_key, author)
    return (
        "You already planned this ticket. Unless something above sends that plan back, check it; "
        "do not start over. "
        + (f"Why it is being checked: {changed}. " if changed else "")
        + "Read only what may have changed since, and any answer given to a question it asked. "
        "Keep every decision that still holds, change what does not, and attach the whole plan "
        "again, saying first what you changed or that nothing did.\n\n" + render_plan(content)
    )
