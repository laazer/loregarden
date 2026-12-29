"""Studio generation: prompts for the agent/workflow authoring models and payload parsing."""

from __future__ import annotations

import logging
import re

from loregarden.models.domain import (
    ClassifyRoute,
    ParallelAgentSpec,
    StudioGeneratedAgent,
    StudioGeneratedWorkflow,
    StudioWorkflowStage,
    Workspace,
)
from loregarden.services.active_workspaces import active_workspaces
from loregarden.services.cli_agent_runner import CliAgentProfile, run_cli_agent_turn, stub_response
from loregarden.services.json_reply import extract_json_block
from sqlmodel import Session

logger = logging.getLogger(__name__)


def _drop_unknown_skill(skill_name: str, known: set[str], *, where: str) -> str:
    """Blank a generated skill reference that names no real skill.

    Blanking is right — a generated workflow should not fail to parse over one
    bad field — but doing it silently produced a stage that looks like it has a
    procedure attached and has none. That is the same state that let phantom
    skill names sit in templates unnoticed, so the drop is logged.
    """
    if skill_name and skill_name not in known:
        logger.warning("studio generation dropped unknown skill %r on %s", skill_name, where)
        return ""
    return skill_name


def tool_names() -> list[str]:
    from loregarden.mcp.tools import tool_names

    return tool_names()


STUDIO_GENERATE_AGENT_ID = "planner"

MAX_STUDIO_GENERATE_CHARS = 4000

STUDIO_GENERATE_CLI_PROFILE = CliAgentProfile(
    agent_id=STUDIO_GENERATE_AGENT_ID,
    assistant_label="Studio generate assistant",
    cli_label="Studio generate",
    stub_env="LOREGARDEN_STUDIO_GENERATE_STUB_RESPONSE",
    timeout_env="LOREGARDEN_STUDIO_GENERATE_TIMEOUT",
    tmp_prefix="loregarden-studio-generate-",
    reply_cap=12000,
    judged_on_work=False,
)

AGENT_GENERATE_JSON_SCHEMA = """```json
{
  "name": "Localization Reviewer",
  "slug": "localization-reviewer",
  "description": "One line — when the orchestrator should reach for this agent",
  "role_body": "Detailed role instructions, constraints, and output expectations",
  "default_skill": "plan",
  "mcp_tools": ["loregarden_get_ticket", "loregarden_attach_artifact"]
}
```"""

WORKFLOW_GENERATE_JSON_SCHEMA = """```json
{
  "name": "Quick Review",
  "slug": "quick-review",
  "description": "Plan then review with optional gate",
  "stages": [
    {
      "key": "plan",
      "name": "Plan",
      "stage_type": "agent",
      "agent_id": "planner",
      "skill_name": "plan",
      "optional": false,
      "order": 1,
      "exit_actions_enabled": false,
      "exit_actions": [],
      "classify_routes": []
    }
  ]
}
```"""


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "agent"


#: The `detail` a 400 from either studio generate route carries when there is no
#: workspace to generate into. The old message ("No workspace available for
#: studio generation") named neither the cause nor the remedy, and it is rendered
#: inline, verbatim, by `StudioDescribeBar`.
NO_ACTIVE_WORKSPACE_MESSAGE = (
    "No active workspace for studio generation: every workspace is archived, or none "
    "exists. Restore one or add one on the Workspaces page, then generate again."
)


def _default_studio_workspace(session: Session) -> Workspace:
    """The workspace studio generation runs in: `loregarden` if it is active, else the first.

    Both arms come from `active_workspaces`, which is the single home for the
    unarchived predicate. An archived row used to win the slug lookup here, so
    generation ran in a workspace a person had finished with and the failure arm
    below was unreachable.
    """
    active = active_workspaces(session)
    for workspace in active:
        if workspace.slug == "loregarden":
            return workspace
    if not active:
        raise ValueError(NO_ACTIVE_WORKSPACE_MESSAGE)
    return active[0]


def build_agent_generate_prompt(
    description: str,
    *,
    agent_ids: list[str],
    skills: list[str],
    mcp_tools: list[str],
) -> str:
    trimmed = (description or "").strip()[:MAX_STUDIO_GENERATE_CHARS]
    return "\n".join(
        [
            "# Loregarden Agent Studio",
            "You help operators draft custom Loregarden agents.",
            "Respond with a single fenced JSON block only — no markdown tables or prose outside the block.",
            "",
            "## Operator description",
            trimmed or "—",
            "",
            "## Available agent slugs (for reference only — do not reuse built-in slugs for new agents)",
            ", ".join(agent_ids[:40]),
            "",
            "## Available skills",
            ", ".join(skills) or "—",
            "",
            "## Available MCP tools",
            ", ".join(mcp_tools[:40]),
            "",
            "## Task",
            "Draft a custom agent definition from the operator description.",
            "Pick MCP tools appropriate to the role; prefer loregarden_get_ticket for stage agents.",
            "Write concrete role_body instructions with constraints and expected outputs.",
            "Do not include the Loregarden MCP/memory preamble — the studio adds that automatically.",
            AGENT_GENERATE_JSON_SCHEMA,
        ]
    )


def build_workflow_generate_prompt(
    description: str,
    *,
    agent_ids: list[str],
    skills: list[str],
) -> str:
    trimmed = (description or "").strip()[:MAX_STUDIO_GENERATE_CHARS]
    return "\n".join(
        [
            "# Loregarden Workflow Studio",
            "You help operators draft custom Loregarden workflow pipelines.",
            "Respond with a single fenced JSON block only — no markdown tables or prose outside the block.",
            "",
            "## Operator description",
            trimmed or "—",
            "",
            "## Available agent slugs",
            ", ".join(agent_ids[:40]),
            "",
            "## Available skills",
            ", ".join(skills) or "—",
            "",
            "## Task",
            "Draft a workflow with ordered stages from the operator description.",
            "Use stage_type agent | classify | gate.",
            "For classify stages include classify_routes with languages, specialties, agent_id, skill_name, default.",
            "Use unique stage keys and sequential order values starting at 1.",
            "Prefer existing built-in agents (planner, spec, backend_implementer, gatekeeper, etc.) when they fit.",
            WORKFLOW_GENERATE_JSON_SCHEMA,
        ]
    )


def invoke_studio_generate_model(session: Session, prompt: str) -> str:
    stub = stub_response(STUDIO_GENERATE_CLI_PROFILE)
    if stub is not None:
        return stub

    return run_cli_agent_turn(
        STUDIO_GENERATE_CLI_PROFILE,
        workspace=_default_studio_workspace(session),
        prompt=prompt,
    )


def _named_payload(text: str) -> tuple[dict, str, str] | None:
    """The reply's JSON block with its name and slug, or None when it names nothing.

    Every generated thing is refused without a name; the slug falls back to one
    made from the name.
    """
    payload = extract_json_block(text)
    if not payload:
        return None
    name = str(payload.get("name") or "").strip()
    if not name:
        return None
    return payload, name, slugify(str(payload.get("slug") or name))


def parse_agent_generate_payload(
    text: str, *, skills: list[str] | None = None
) -> StudioGeneratedAgent | None:
    named = _named_payload(text)
    if named is None:
        return None
    payload, name, slug = named
    tools_raw = payload.get("mcp_tools") or []
    mcp_tools = [str(item).strip() for item in tools_raw if str(item).strip()]
    known_tools = set(tool_names())
    mcp_tools = [tool for tool in mcp_tools if tool in known_tools]
    default_skill = str(payload.get("default_skill") or "").strip()
    if skills is not None:
        default_skill = _drop_unknown_skill(
            default_skill, set(skills), where=f"agent {slug!r} default_skill"
        )
    return StudioGeneratedAgent(
        name=name,
        slug=slug,
        description=str(payload.get("description") or "").strip(),
        role_body=str(payload.get("role_body") or "").strip(),
        default_skill=default_skill,
        mcp_tools=mcp_tools,
    )


def _normalize_generated_stage(
    raw: dict, *, order: int, agent_ids: set[str], skills: set[str]
) -> StudioWorkflowStage | None:
    key = slugify(str(raw.get("key") or f"stage_{order}"))
    name = str(raw.get("name") or key.replace("-", " ").title()).strip()
    stage_type = str(raw.get("stage_type") or "agent").strip().lower()
    if stage_type not in {"agent", "classify", "gate", "parallel", "verify"}:
        stage_type = "agent"
    agent_id = str(raw.get("agent_id") or "").strip()
    skill_name = str(raw.get("skill_name") or "").strip()
    if stage_type == "gate" and not agent_id:
        agent_id = "gatekeeper"
        skill_name = skill_name or ""
    if stage_type == "agent" and agent_id and agent_id not in agent_ids:
        agent_id = "planner" if "planner" in agent_ids else next(iter(agent_ids), "planner")
    skill_name = _drop_unknown_skill(skill_name, skills, where=f"stage {key!r}")
    routes: list[ClassifyRoute] = []
    for route_raw in raw.get("classify_routes") or []:
        if not isinstance(route_raw, dict):
            continue
        route_agent = str(route_raw.get("agent_id") or "").strip()
        if route_agent and route_agent not in agent_ids:
            route_agent = "backend_implementer" if "backend_implementer" in agent_ids else agent_id
        route_skill = _drop_unknown_skill(
            str(route_raw.get("skill_name") or "").strip(), skills, where=f"stage {key!r} route"
        )
        routes.append(
            ClassifyRoute(
                languages=[
                    str(item).strip()
                    for item in (route_raw.get("languages") or [])
                    if str(item).strip()
                ],
                specialties=[
                    str(item).strip()
                    for item in (route_raw.get("specialties") or [])
                    if str(item).strip()
                ],
                agent_id=route_agent or "backend_implementer",
                skill_name=route_skill,
                default=bool(route_raw.get("default")),
            )
        )
    if stage_type == "classify" and not routes:
        routes = [
            ClassifyRoute(
                languages=["python"],
                specialties=["backend"],
                agent_id="backend_implementer"
                if "backend_implementer" in agent_ids
                else agent_id or "planner",
                skill_name="apply_patch" if "apply_patch" in skills else skill_name,
                default=True,
            )
        ]
    parallel_agents: list[ParallelAgentSpec] = []
    for member_raw in raw.get("parallel_agents") or []:
        if not isinstance(member_raw, dict):
            continue
        member_agent = str(member_raw.get("agent_id") or "").strip()
        if member_agent and member_agent not in agent_ids:
            continue
        member_skill = _drop_unknown_skill(
            str(member_raw.get("skill_name") or "").strip(),
            skills,
            where=f"stage {key!r} parallel member {member_agent!r}",
        )
        if member_agent:
            parallel_agents.append(
                ParallelAgentSpec(agent_id=member_agent, skill_name=member_skill)
            )
    if stage_type == "parallel" and not parallel_agents:
        stage_type = "agent"
    return StudioWorkflowStage(
        key=key,
        name=name,
        stage_type=stage_type,
        agent_id=agent_id,
        skill_name=skill_name,
        optional=bool(raw.get("optional")),
        order=order,
        exit_actions_enabled=bool(raw.get("exit_actions_enabled")),
        exit_actions=raw.get("exit_actions") or [],
        classify_routes=routes,
        parallel_agents=parallel_agents,
    )


def parse_workflow_generate_payload(
    text: str,
    *,
    agent_ids: list[str],
    skills: list[str],
) -> StudioGeneratedWorkflow | None:
    named = _named_payload(text)
    if named is None:
        return None
    payload, name, slug = named
    agent_id_set = set(agent_ids)
    skill_set = set(skills)
    stages: list[StudioWorkflowStage] = []
    for index, raw in enumerate(payload.get("stages") or [], start=1):
        if not isinstance(raw, dict):
            continue
        stage = _normalize_generated_stage(
            raw,
            order=index,
            agent_ids=agent_id_set,
            skills=skill_set,
        )
        if stage:
            stages.append(stage)
    if not stages:
        stages = [
            StudioWorkflowStage(
                key="plan",
                name="Plan",
                stage_type="agent",
                agent_id="planner" if "planner" in agent_id_set else agent_ids[0],
                skill_name="plan" if "plan" in skill_set else "",
                optional=False,
                order=1,
                exit_actions_enabled=False,
                exit_actions=[],
                classify_routes=[],
            )
        ]
    return StudioGeneratedWorkflow(
        name=name,
        slug=slug,
        description=str(payload.get("description") or "").strip(),
        stages=stages,
    )
