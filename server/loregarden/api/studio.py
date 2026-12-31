from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse, Response
from loregarden.api.operation_routes import refusal, run_rest_operation
from loregarden.db.session import get_session
from loregarden.models.domain import (
    StudioAgentCreate,
    StudioAgentPreviewRequest,
    StudioAgentUpdate,
    StudioGenerateRequest,
    StudioSkillCreate,
    StudioSkillRestore,
    StudioSkillUpdate,
    StudioWorkflow,
    StudioWorkflowCreate,
    StudioWorkflowUpdate,
)
from loregarden.services.agent_rules.fill import fill_missing
from loregarden.services.agent_run_record import AgentRunRecord, agent_run_record
from loregarden.services.agent_run_stats import AgentRunStats, agent_run_stats
from loregarden.services.exit_actions import requirement_catalog
from loregarden.services.operations import OperationId
from loregarden.services.operations.agent_rules_operations import CheckBody, RuleCheckBody
from loregarden.services.studio_agent_references import AgentDeleteRefused
from loregarden.services.studio_drift import (
    StageRemovalNeedsConfirmation,
    detect_all_drift,
    detect_drift,
)
from loregarden.services.studio_service import (
    AgentSlugImmutable,
    StudioService,
    VersionHasNoPrompt,
)
from loregarden.services.workflow_usage_stats import WorkflowUsageStats, workflow_usage_stats
from pydantic import BaseModel
from sqlmodel import Session, select

router = APIRouter(prefix="/studio", tags=["studio"])


def _generated(generate: Callable[[], BaseModel]) -> dict:
    """Run a model-backed generator, its failures as statuses a client can act on:
    a description it refused 400, the model timing out 504, the model failing 502."""
    try:
        return generate().model_dump()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/exit-action-requirements")
def exit_action_requirements() -> dict:
    return requirement_catalog().model_dump(mode="json")


@router.get("/mcp-tools")
def list_mcp_tools(session: Session = Depends(get_session)) -> list[str]:
    return StudioService(session).list_mcp_tools()


@router.get("/mcp-tool-guides")
def list_mcp_tool_guides(session: Session = Depends(get_session)) -> list[dict]:
    return [item.model_dump() for item in StudioService(session).list_mcp_tool_guides()]


@router.get("/defaults")
def studio_defaults(session: Session = Depends(get_session)) -> dict:
    return StudioService(session).agent_defaults()


@router.post("/agents/preview")
def preview_studio_agent(
    body: StudioAgentPreviewRequest, session: Session = Depends(get_session)
) -> dict:
    return StudioService(session).preview_agent(body).model_dump()


@router.post("/agents/generate")
def generate_studio_agent(
    body: StudioGenerateRequest, session: Session = Depends(get_session)
) -> dict:
    return _generated(lambda: StudioService(session).generate_agent(body.description))


@router.get("/agents")
def list_studio_agents(session: Session = Depends(get_session)) -> list[dict]:
    fill_missing(session)
    return [item.model_dump() for item in StudioService(session).list_agents()]


@router.get("/agent-rule-breaks")
def list_agent_rule_breaks(session: Session = Depends(get_session)) -> dict:
    return run_rest_operation(session, OperationId.AGENT_RULE_BREAK_INDEX, {})


@router.get("/agent-run-stats")
def list_agent_run_stats(session: Session = Depends(get_session)) -> list[AgentRunStats]:
    """Runs and failures per agent id, for Agent Studio's index. Its own path
    rather than `/agents/run-stats`, which `/agents/{slug}` would also match."""
    return agent_run_stats(session)


@router.get("/agent-runs/{agent_id}")
def get_agent_run_record(agent_id: str, session: Session = Depends(get_session)) -> AgentRunRecord:
    """Where and why one agent fails, for its page in Agent Studio. Keyed by
    agent id, as runs record it, so an agent deleted since still answers."""
    return agent_run_record(session, agent_id)


@router.get("/agents/{slug}/rules")
def get_studio_agent_rules(slug: str, session: Session = Depends(get_session)) -> dict:
    return run_rest_operation(session, OperationId.AGENT_RULES_VIEW, {"slug": slug})


@router.get("/agents/{slug}/rule-choices")
def get_studio_agent_rule_choices(slug: str, session: Session = Depends(get_session)) -> dict:
    """Rules the agent could be given: from its own prompt, and from other agents."""
    return run_rest_operation(session, OperationId.AGENT_RULE_CHOICES, {"slug": slug})


@router.post("/agents/{slug}/rules")
def add_studio_agent_rule(
    slug: str, body: RuleCheckBody, session: Session = Depends(get_session)
) -> dict:
    """Give the agent a rule with its check on, from the next run."""
    return run_rest_operation(
        session, OperationId.AGENT_RULE_ADD, {**body.model_dump(), "slug": slug}
    )


@router.post("/agents/{slug}/rules/try")
def try_studio_agent_rule_check(
    slug: str, body: CheckBody, session: Session = Depends(get_session)
) -> dict:
    """The past runs a check would have caught. Saves nothing."""
    return run_rest_operation(
        session, OperationId.AGENT_RULE_CHECK_TRY, {**body.model_dump(), "slug": slug}
    )


@router.get("/agents/{slug}/rules/{rule_id}/breaks")
def get_studio_agent_rule_breaks(
    slug: str, rule_id: str, session: Session = Depends(get_session)
) -> dict:
    return run_rest_operation(
        session, OperationId.AGENT_RULE_BREAKS, {"slug": slug, "rule_id": rule_id}
    )


@router.put("/agents/{slug}/rules/{rule_id}/check")
def save_studio_agent_rule_check(
    slug: str, rule_id: str, body: RuleCheckBody, session: Session = Depends(get_session)
) -> dict:
    """Put a check on a rule and turn it on, from the next run."""
    return run_rest_operation(
        session,
        OperationId.AGENT_RULE_CHECK_SAVE,
        {**body.model_dump(), "slug": slug, "rule_id": rule_id},
    )


@router.delete("/agents/{slug}/rules/{rule_id}/check")
def turn_off_studio_agent_rule_check(
    slug: str, rule_id: str, session: Session = Depends(get_session)
) -> dict:
    """Turn a rule's check off, keeping what it says."""
    return run_rest_operation(
        session, OperationId.AGENT_RULE_CHECK_OFF, {"slug": slug, "rule_id": rule_id}
    )


@router.get("/agents/{slug}")
def get_studio_agent(slug: str, session: Session = Depends(get_session)) -> dict:
    agent = StudioService(session).get_agent(slug)
    if not agent:
        raise HTTPException(status_code=404, detail="Agent not found")
    return agent.model_dump()


@router.post("/agents")
def create_studio_agent(body: StudioAgentCreate, session: Session = Depends(get_session)) -> dict:
    try:
        return StudioService(session).create_agent(body).model_dump()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/agents/{slug}")
def update_studio_agent(
    slug: str,
    body: StudioAgentUpdate,
    session: Session = Depends(get_session),
) -> dict:
    try:
        return StudioService(session).update_agent(slug, body).model_dump()
    except AgentSlugImmutable as exc:
        # Before the generic ValueError arm below, which answers 404 — "agent
        # not found" is the wrong report for an agent that was found and whose
        # rename was refused. 422, and a sentence rather than pydantic's
        # extra_forbidden list: `http.ts` lifts `detail` into the operator's
        # toast only when it is a str.
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/agents/{slug}")
def delete_studio_agent(slug: str, session: Session = Depends(get_session)) -> Response:
    try:
        StudioService(session).delete_agent(slug)
    except AgentDeleteRefused as exc:
        # A JSONResponse rather than an HTTPException, which serialises its body
        # as exactly {"detail": ...}: the operator's toast needs the sentence
        # and the panel notice needs the structured references, and one
        # HTTPException carries only one of the two. 409 on the
        # StageRemovalNeedsConfirmation precedent — the request is well-formed
        # and the caller may proceed once told the cost.
        return JSONResponse(
            status_code=409,
            content={
                "detail": str(exc),
                "references": exc.references.model_dump(mode="json"),
            },
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return JSONResponse(content={"ok": True})


@router.get("/skills")
def list_studio_skills(session: Session = Depends(get_session)) -> list[dict]:
    return [item.model_dump() for item in StudioService(session).list_skills()]


@router.get("/skill-usage")
def list_skill_usage(session: Session = Depends(get_session)) -> list[dict]:
    """Runs and stages per skill. Its own path, as `/agent-run-stats` is."""
    return run_rest_operation(session, OperationId.STUDIO_SKILL_USAGE, {})


@router.get("/skills/{slug}/prompt")
def get_studio_skill_prompt(slug: str, session: Session = Depends(get_session)) -> dict:
    """The skill's text as a prompt carries it, split where the cap cuts it."""
    return run_rest_operation(
        session,
        OperationId.STUDIO_SKILL_PROMPT,
        {"slug": slug},
        refusals={ValueError: refusal(404)},
    )


@router.get("/skills/{slug}/file")
def compare_studio_skill_file(slug: str, session: Session = Depends(get_session)) -> dict:
    """The live skill beside the text of its file."""
    return run_rest_operation(
        session,
        OperationId.STUDIO_SKILL_FILE_COMPARE,
        {"slug": slug},
        refusals={ValueError: refusal(404)},
    )


@router.post("/skills/{slug}/file/use")
def use_studio_skill_file(slug: str, session: Session = Depends(get_session)) -> dict:
    """Make the file's text the live skill, as a new version."""
    return run_rest_operation(
        session,
        OperationId.STUDIO_SKILL_FILE_USE,
        {"slug": slug},
        refusals={ValueError: refusal(404)},
    )


@router.get("/skills/{slug}")
def get_studio_skill(slug: str, session: Session = Depends(get_session)) -> dict:
    skill = StudioService(session).get_skill(slug)
    if not skill:
        raise HTTPException(status_code=404, detail="Skill not found")
    return skill.model_dump()


@router.post("/skills")
def create_studio_skill(body: StudioSkillCreate, session: Session = Depends(get_session)) -> dict:
    try:
        return StudioService(session).create_skill(body).model_dump()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/skills/{slug}")
def update_studio_skill(
    slug: str,
    body: StudioSkillUpdate,
    session: Session = Depends(get_session),
) -> dict:
    try:
        return StudioService(session).update_skill(slug, body).model_dump()
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/skills/{slug}/versions")
def list_studio_skill_versions(slug: str, session: Session = Depends(get_session)) -> list[dict]:
    try:
        return [v.model_dump() for v in StudioService(session).list_skill_versions(slug)]
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/skills/{slug}/versions/{version}")
def get_studio_skill_version(
    slug: str, version: int, session: Session = Depends(get_session)
) -> dict:
    try:
        version_view = StudioService(session).get_skill_version(slug, version)
        payload = version_view.model_dump()
        if version_view.snapshot:
            payload.update(version_view.snapshot.model_dump())
        return payload
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/skills/{slug}/versions/{version}/restore")
def restore_studio_skill_version(
    slug: str,
    version: int,
    body: StudioSkillRestore,
    session: Session = Depends(get_session),
) -> dict:
    try:
        return StudioService(session).restore_skill_version(slug, version, body).model_dump()
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/agents/{slug}/role-file")
def compare_studio_agent_role_file(slug: str, session: Session = Depends(get_session)) -> dict:
    """The agent's live prompt beside the text of the file it came from."""
    return run_rest_operation(
        session,
        OperationId.STUDIO_ROLE_FILE_COMPARE,
        {"slug": slug},
        refusals={ValueError: refusal(404)},
    )


@router.post("/agents/{slug}/role-file/use")
def use_studio_agent_role_file(slug: str, session: Session = Depends(get_session)) -> dict:
    """Make the file's text the live prompt, as a new version."""
    return run_rest_operation(
        session,
        OperationId.STUDIO_ROLE_FILE_USE,
        {"slug": slug},
        refusals={ValueError: refusal(404)},
    )


@router.get("/agents/{slug}/versions")
def list_studio_agent_versions(slug: str, session: Session = Depends(get_session)) -> list[dict]:
    try:
        return [v.model_dump() for v in StudioService(session).list_agent_versions(slug)]
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/agents/{slug}/versions/{version}")
def get_studio_agent_version(
    slug: str, version: int, session: Session = Depends(get_session)
) -> dict:
    try:
        return StudioService(session).get_agent_version(slug, version).model_dump()
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/agents/{slug}/versions/{version}/restore")
def restore_studio_agent_version(
    slug: str, version: int, session: Session = Depends(get_session)
) -> dict:
    try:
        return StudioService(session).restore_agent_version(slug, version).model_dump()
    except VersionHasNoPrompt as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/workflows")
def list_studio_workflows(session: Session = Depends(get_session)) -> list[dict]:
    return [item.model_dump() for item in StudioService(session).list_workflows()]


@router.post("/workflows/generate")
def generate_studio_workflow(
    body: StudioGenerateRequest, session: Session = Depends(get_session)
) -> dict:
    return _generated(lambda: StudioService(session).generate_workflow(body.description))


@router.get("/workflow-usage")
def list_workflow_usage(session: Session = Depends(get_session)) -> list[WorkflowUsageStats]:
    """Tickets per workflow template, for Workflow Studio's index. Its own path
    for the same reason as `/agent-run-stats`: `/workflows/{slug}` would match."""
    return workflow_usage_stats(session)


@router.get("/workflows/drift")
def studio_workflow_drift_all(session: Session = Depends(get_session)) -> list[dict]:
    """Declared before `/workflows/{slug}`, which would otherwise match `drift`."""
    return [item.model_dump() for item in detect_all_drift(session)]


@router.get("/workflows/{slug}")
def get_studio_workflow(slug: str, session: Session = Depends(get_session)) -> dict:
    workflow = StudioService(session).get_workflow(slug)
    if not workflow:
        raise HTTPException(status_code=404, detail="Workflow not found")
    return workflow.model_dump()


@router.post("/workflows")
def create_studio_workflow(
    body: StudioWorkflowCreate, session: Session = Depends(get_session)
) -> dict:
    try:
        return StudioService(session).create_workflow(body).model_dump()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.patch("/workflows/{slug}")
def update_studio_workflow(
    slug: str,
    body: StudioWorkflowUpdate,
    session: Session = Depends(get_session),
) -> dict:
    try:
        return StudioService(session).update_workflow(slug, body).model_dump()
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/workflows/{slug}")
def delete_studio_workflow(slug: str, session: Session = Depends(get_session)) -> dict:
    try:
        StudioService(session).delete_workflow(slug)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True}


@router.get("/workflows/{slug}/drift")
def studio_workflow_drift(slug: str, session: Session = Depends(get_session)) -> dict:
    workflow = session.exec(select(StudioWorkflow).where(StudioWorkflow.slug == slug)).first()
    if not workflow:
        raise HTTPException(status_code=404, detail=f"Studio workflow not found: {slug}")
    return detect_drift(session, workflow).model_dump()


@router.post("/workflows/{slug}/publish")
def publish_studio_workflow(
    slug: str,
    confirm_stage_removal: bool = False,
    session: Session = Depends(get_session),
) -> dict:
    try:
        return (
            StudioService(session)
            .publish_workflow(slug, confirm_stage_removal=confirm_stage_removal)
            .model_dump()
        )
    except StageRemovalNeedsConfirmation as exc:
        # 409, not 400: the draft is valid and the caller may proceed once told
        # what it costs. A 400 would read as "fix your input".
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/workflows/{slug}/versions")
def list_studio_workflow_versions(slug: str, session: Session = Depends(get_session)) -> list[dict]:
    try:
        return [v.model_dump() for v in StudioService(session).list_workflow_versions(slug)]
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/workflows/{slug}/versions/{version}")
def get_studio_workflow_version(
    slug: str, version: int, session: Session = Depends(get_session)
) -> dict:
    try:
        return StudioService(session).get_workflow_version(slug, version).model_dump()
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/workflows/{slug}/versions/{version}/restore")
def restore_studio_workflow_version(
    slug: str, version: int, session: Session = Depends(get_session)
) -> dict:
    try:
        return StudioService(session).restore_workflow_version(slug, version).model_dump()
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
