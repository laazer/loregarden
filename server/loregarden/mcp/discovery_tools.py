"""`loregarden_decide_finding`: the scope decision on a finding a run filed.

A ticket an agent run files is undecided until its source ticket's spec owner
decides whether it is that ticket's work (`services.scope_round`). The spec
stage decides during a scope round. An operator may decide any finding.

Who may call it is checked against the run, not the request: an orchestrated
call must come from a spec run on the finding's own source ticket. A reviewer
that could decide its own findings would put the decision back where it was.
"""

from __future__ import annotations

import json
from typing import Any

from sqlmodel import Session

from loregarden.agents.registry import REPAIR_AGENT_ID, SPEC_AGENT_ID
from loregarden.mcp.tool_ids import McpTool
from loregarden.mcp.tool_schemas import boolean_prop, enum_string_prop, string_prop, tool_schema
from loregarden.models.domain import AgentRun, FindingDecision, Ticket
from loregarden.services.discovered_work import undecided
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.scope_round import decide_finding, spec_stage
from loregarden.services.workflow_service import resolve_ticket_stages

DISCOVERY_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.DECIDE_FINDING,
        "description": (
            "Decide the scope of a finding an agent run filed against a ticket. Called by that "
            "ticket's spec stage during a scope round, or by an operator. amend: it is the "
            "ticket's own work; give the criterion it will be held to, and implement onward reruns. "
            "Once implement has passed, a spec run may amend only a finding that breaks "
            "something the ticket answers for, named in `breaks`. follow_up: real work beyond the criteria that the ticket's parent "
            "owns and waits for; give the parent's criterion it is needed for (a parent with "
            "no criteria waits on no finding). defer: real, but not this tree's work; it stays in the "
            "backlog and nothing waits for it. drop: not worth doing; closed wont_do. A reason "
            "is always required. Before implement has passed, findings about the tests, guards "
            "or fixtures the ticket itself built are its own work: amend. A follow_up moves the finding beside its "
            "source, under the parent that owns it. revise (operators only) changes a decision "
            "already made; the old one stays on the record."
        ),
        "inputSchema": tool_schema(
            properties={
                "ticket_id": string_prop("The finding (UUID or external_id)."),
                "decision": enum_string_prop(
                    "The scope decision.", [d.value for d in FindingDecision]
                ),
                "reason": string_prop("Why, in a sentence a person can check."),
                "criterion": string_prop(
                    "amend: the acceptance criterion the source ticket will be held to. follow_up: the "
                    "criterion of the source's parent this finding is needed for (its label or "
                    "heading is enough)."
                ),
                "breaks": string_prop(
                    "amend, once implement has passed: what the finding breaks. One of the "
                    "ticket's criteria (its label or heading is enough), 'security', or "
                    "'regression'."
                ),
                "revise": boolean_prop(
                    "Change a decision already made. Operators only; a spec run decides once."
                ),
            },
            required=["ticket_id", "decision", "reason"],
        ),
    },
    {
        "name": McpTool.RECORD_OCCURRENCE,
        "description": (
            "Record that you saw a defect that is already filed as an open ticket, instead "
            "of filing it again. loregarden_create_ticket refuses a finding that reads like "
            "an open ticket and lists the matches: when it is the same defect, call this on "
            "the match with what you saw this time. The ticket keeps the evidence, and a "
            "defect seen twice rises to priority 2, three times to priority 1. A closed "
            "ticket is refused: a defect back after its ticket closed is a regression, filed "
            "as a new finding."
        ),
    },
]


def _decider(session: Session, finding: Ticket, *, orchestrated: bool, run_id: str) -> str:
    """Who is deciding, refused unless it is the finding's spec owner or an operator."""
    if not orchestrated:
        return "operator"
    run = session.get(AgentRun, run_id) if run_id else None
    discovery = undecided(session, finding.id)
    if run is None or discovery is None:
        raise ValueError(
            "loregarden_decide_finding from a pipeline agent must come from a supervised run, "
            "on a finding still waiting for its scope decision."
        )
    if run.ticket_id != discovery.source_ticket_id or not _is_spec_run(session, run):
        raise ValueError(
            "Only the spec stage of the ticket a finding was filed against decides its scope. "
            "Name the finding in your stage report instead."
        )
    return f"run:{run.id}"


def _is_spec_run(session: Session, run: AgentRun) -> bool:
    """Whether ``run`` is the spec stage itself, or a repair turn re-running it.

    A block on the spec stage is repaired under the repair agent for one
    turn, which then does the spec stage's own work (`services.block_repair`)
    — refusing it here left a scope round a repair turn could never close.
    """
    if run.agent_id == SPEC_AGENT_ID:
        return True
    if run.agent_id != REPAIR_AGENT_ID or run.ticket_id is None:
        return False
    ticket = session.get(Ticket, run.ticket_id)
    if ticket is None:
        return False
    _, stages = resolve_ticket_stages(session, ticket)
    owner = spec_stage(stages)
    return owner is not None and run.stage_key == owner.key


def decide_finding_tool(
    session: Session, arguments: dict[str, Any], *, orchestrated: bool, run_id: str
) -> str:
    finding = OrchestrationCallbackService(session).resolve_ticket(ticket_id=arguments["ticket_id"])
    decided_by = _decider(session, finding, orchestrated=orchestrated, run_id=run_id)
    discovery = decide_finding(
        session,
        finding,
        FindingDecision(arguments["decision"]),
        reason=arguments.get("reason") or "",
        decided_by=decided_by,
        criterion=arguments.get("criterion") or "",
        breaks=arguments.get("breaks") or "",
        revise=bool(arguments.get("revise")),
    )
    session.refresh(finding)
    return json.dumps(
        {
            "finding": finding.external_id,
            "decision": discovery.decision.value if discovery.decision else None,
            "state": finding.state.value,
            "decided_by": discovery.decided_by,
        },
        indent=2,
    )
