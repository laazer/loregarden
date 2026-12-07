"""Which stages produce a design plan: the stages a run's `approve_design_plans` dial governs.

Split from `design_plan_gate` so the gate policy (`autopilot_sign_off`) can ask
it without importing the module that records a design-plan sign-off.
"""

from __future__ import annotations

from loregarden.agents.registry import UI_DESIGN_AGENT_ID
from loregarden.models.domain import WorkflowStageDef

#: The agents whose stage output is a design plan. Agent ids are registry
#: rows, not an enum we own, so the closed set lives here in one place.
DESIGN_PLAN_AGENTS = frozenset({"planner", UI_DESIGN_AGENT_ID})  # py-org: allow-string


def is_design_plan_stage(stage: WorkflowStageDef) -> bool:
    """Whether the work this stage produces is a plan a person might want to see."""
    if stage.agent_id in DESIGN_PLAN_AGENTS:
        return True
    return any(member.agent_id in DESIGN_PLAN_AGENTS for member in stage.parallel_agents)
