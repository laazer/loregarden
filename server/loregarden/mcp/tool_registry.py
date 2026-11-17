"""Tools dispatched by table instead of another branch in `execute_tool`.

``execute_tool`` is a long if-chain over tool names, already past the complexity
cap — so every tool appended to it makes the next one harder to add, and the
gates now say so. This is the seam out: a tool that needs only a session and its
arguments registers a handler here and lives in its own module.

``search_prior_work`` moved here as the first resident. It never needed the run
and ticket context the chain resolves midway, and moving it kept the chain's
branch count flat while `check_organization` was added.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from sqlmodel import Session

from loregarden.mcp.branch_moves_tool import branch_moves_tool
from loregarden.mcp.chat_wait_tool import HANDLERS as CHAT_WAIT_HANDLERS
from loregarden.mcp.chat_wait_tool import (
    TOOL_DEFINITIONS as CHAT_WAIT_TOOL_DEFINITIONS,  # noqa: F401 — re-export for tools.py
)
from loregarden.mcp.deferral_tool import defer_ticket_tool
from loregarden.mcp.devdocs_tool import search_reference_tool
from loregarden.mcp.disk_usage_tool import disk_usage_tool
from loregarden.mcp.docker_capacity_tool import (
    docker_capacity_status_tool,
    force_release_docker_lease_tool,
    release_docker_capacity_tool,
    renew_docker_lease_tool,
    reserve_docker_capacity_tool,
)
from loregarden.mcp.doctor_tool import doctor
from loregarden.mcp.document_tools import HANDLERS as DOCUMENT_HANDLERS
from loregarden.mcp.external_harness_tools import (
    begin_external_stage_tool,
    finish_external_stage_tool,
)
from loregarden.mcp.feature_loop_tools import HANDLERS as FEATURE_LOOP_HANDLERS
from loregarden.mcp.fix_coverage_tools import HANDLERS as FIX_COVERAGE_HANDLERS
from loregarden.mcp.github_issue_tool import sync_github_issues
from loregarden.mcp.initiative_membership_tools import HANDLERS as INITIATIVE_MEMBERSHIP_HANDLERS
from loregarden.mcp.initiative_plan_tools import HANDLERS as INITIATIVE_PLAN_HANDLERS
from loregarden.mcp.local_instance_tools import HANDLERS as LOCAL_INSTANCE_HANDLERS
from loregarden.mcp.merge_queue_tools import HANDLERS as MERGE_QUEUE_HANDLERS
from loregarden.mcp.organization_tool import check_organization
from loregarden.mcp.reference_tool import fetch_reference_tool
from loregarden.mcp.research_tools import HANDLERS as RESEARCH_HANDLERS
from loregarden.mcp.survey_tools import HANDLERS as SURVEY_HANDLERS
from loregarden.mcp.tool_ids import McpTool
from loregarden.mcp.ui_action_tools import HANDLERS as UI_ACTION_HANDLERS
from loregarden.mcp.ux_answers_tools import HANDLERS as UX_ANSWERS_HANDLERS
from loregarden.services.prior_work import search_prior_work

ToolHandler = Callable[[Session, dict[str, Any]], str]


def _search_prior_work(session: Session, arguments: dict[str, Any]) -> str:
    """The envelope an agent actually reads, basis included.

    `search_prior_work` returns `{results, basis}`; a basis the service
    produces and the tool drops is the same empty answer with more code
    behind it. `partial` carries values rather than key names — the producer
    already holds the answer, and naming only the key would discard it.
    """
    answer = search_prior_work(
        session,
        arguments["query"],
        workspace_slug=arguments.get("workspace_slug", ""),
        exclude_ticket_id=arguments.get("ticket_id", ""),
    )
    basis = answer["basis"]
    partial: dict[str, Any] = {}
    if basis.not_examined:
        partial["not_examined"] = basis.not_examined
    if basis.dropped_terms:
        partial["terms"] = dict(basis.dropped_terms)
    return json.dumps(
        {"results": answer["results"], "basis": basis.as_dict(), "partial": partial},
        indent=2,
    )


EXTENDED_TOOLS: dict[str, ToolHandler] = {
    McpTool.CHECK_ORGANIZATION.value: check_organization,
    McpTool.SEARCH_PRIOR_WORK.value: _search_prior_work,
    McpTool.DOCTOR.value: doctor,
    McpTool.DISK_USAGE.value: disk_usage_tool,
    McpTool.BRANCH_MOVES.value: branch_moves_tool,
    McpTool.DEFER_TICKET.value: defer_ticket_tool,
    McpTool.BEGIN_EXTERNAL_STAGE.value: begin_external_stage_tool,
    McpTool.FINISH_EXTERNAL_STAGE.value: finish_external_stage_tool,
    McpTool.FETCH_REFERENCE.value: fetch_reference_tool,
    McpTool.SEARCH_REFERENCE.value: search_reference_tool,
    McpTool.RESERVE_DOCKER_CAPACITY.value: reserve_docker_capacity_tool,
    McpTool.RENEW_DOCKER_LEASE.value: renew_docker_lease_tool,
    McpTool.RELEASE_DOCKER_CAPACITY.value: release_docker_capacity_tool,
    McpTool.DOCKER_CAPACITY_STATUS.value: docker_capacity_status_tool,
    McpTool.FORCE_RELEASE_DOCKER_LEASE.value: force_release_docker_lease_tool,
    **LOCAL_INSTANCE_HANDLERS,
    **INITIATIVE_PLAN_HANDLERS,
    **INITIATIVE_MEMBERSHIP_HANDLERS,
    **FEATURE_LOOP_HANDLERS,
    **CHAT_WAIT_HANDLERS,
    **UI_ACTION_HANDLERS,
    McpTool.SYNC_GITHUB_ISSUES.value: sync_github_issues,
    **DOCUMENT_HANDLERS,
    **UX_ANSWERS_HANDLERS,
    **FIX_COVERAGE_HANDLERS,
    **MERGE_QUEUE_HANDLERS,
    **SURVEY_HANDLERS,
    **RESEARCH_HANDLERS,
}
