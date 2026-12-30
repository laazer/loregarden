"""Where each skill is used and how often it has run: Agent Studio's Skills tab.

A run records the skill its stage named. One whose stage names none and falls back to
its agent's default skill records an empty name, so it is in no count here.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from loregarden.core.state_machine import StateMachine
from loregarden.models.domain import (
    AgentRun,
    Skill,
    StudioAgent,
    WorkflowStageDef,
    WorkflowTemplate,
)
from loregarden.models.domain.status_groups import TERMINAL_RUN_STATUSES
from pydantic import BaseModel
from sqlalchemy import case, func
from sqlmodel import Session, col, select


class SkillUse(BaseModel):
    workflow: str
    stage: str
    agent_id: str


class SkillUsage(BaseModel):
    slug: str
    #: Finished runs: succeeded, failed or cancelled.
    runs: int = 0
    #: When its latest run of any status was created (naive UTC, as stored).
    last_run_at: datetime | None = None
    uses: list[SkillUse] = []


def _stage_skills(stage: WorkflowStageDef, default_skills: dict[str, str]) -> list[tuple[str, str]]:
    """Each (skill, agent) this stage can run, by the order a run resolves its skill in."""
    members = stage.parallel_agents or stage.classify_routes or [stage]
    named = [
        (member.skill_name or stage.skill_name or default_skills.get(member.agent_id, ""), member)
        for member in members
    ]
    return list(dict.fromkeys((skill, member.agent_id) for skill, member in named if skill))


def _uses(session: Session) -> dict[str, list[SkillUse]]:
    default_skills = dict(session.exec(select(StudioAgent.slug, StudioAgent.default_skill)).all())
    uses: dict[str, list[SkillUse]] = defaultdict(list)
    for template in session.exec(select(WorkflowTemplate).order_by(col(WorkflowTemplate.slug))):
        for stage in StateMachine.parse_stages(template.stages_json):
            for skill, agent_id in _stage_skills(stage, default_skills):
                use = SkillUse(workflow=template.slug, stage=stage.key, agent_id=agent_id)
                uses[skill].append(use)
    return uses


def skill_usage(session: Session) -> list[SkillUsage]:
    """Every stored skill, including the ones nothing uses."""
    finished = case((col(AgentRun.status).in_(TERMINAL_RUN_STATUSES), 1), else_=0)
    counted = select(
        AgentRun.skill_name, func.sum(finished), func.max(AgentRun.created_at)
    ).group_by(AgentRun.skill_name)
    runs = {skill: (count, last) for skill, count, last in session.exec(counted).all()}
    uses = _uses(session)
    return [
        SkillUsage(
            slug=slug,
            runs=runs.get(slug, (0, None))[0],
            last_run_at=runs.get(slug, (0, None))[1],
            uses=uses.get(slug, []),
        )
        for slug in session.exec(select(Skill.slug).order_by(col(Skill.slug))).all()
    ]
