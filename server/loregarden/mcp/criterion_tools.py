"""`loregarden_settle_criterion`: record how one acceptance criterion is answered for.

The verify stage records criteria met, naming the tests that prove them; the
check before the gate reruns those tests at HEAD (`services.criterion_gate`).
The spec stage records criteria delegated to another ticket. An operator may
record either.

Who may call it is checked against the run, as `loregarden_decide_finding`
is: an implementer that could mark its own criteria met would be grading its
own work.
"""

from __future__ import annotations

import json
from typing import Any

from sqlmodel import Session

from loregarden.agents.registry import REPAIR_AGENT_ID, SPEC_AGENT_ID, VERIFIER_AGENT_ID
from loregarden.mcp.tool_ids import McpTool
from loregarden.mcp.tool_schemas import (
    enum_string_prop,
    string_list_prop,
    string_prop,
    tool_schema,
)
from loregarden.models.domain import (
    AgentRun,
    CriterionDisposition,
    CriterionSettlement,
    PersonJudgment,
    Ticket,
    UpdateTicketRequest,
)
from loregarden.services.acceptance_criteria import load_criteria
from loregarden.services.criterion_gate_stages import settler_of
from loregarden.services.criterion_ledger import record_delegation, settle_met, settle_person
from loregarden.services.criterion_test_ids import refuse_unresolved_tests
from loregarden.services.evidence import resolve_head_sha
from loregarden.services.named_tests import TEST_ID_SHAPE
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.person_gate import ticket_person_gate
from loregarden.services.workflow_service import resolve_ticket_stages

#: What a caller may record. `waived` is not here: only a close that says where the
#: work was delivered writes it (`ticket_state_service.choose`).
SETTLEABLE = (
    CriterionDisposition.MET,
    CriterionDisposition.DELEGATED,
    CriterionDisposition.PERSON,
)

CRITERION_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.SETTLE_CRITERION,
        "description": (
            "Record how one acceptance criterion of a ticket is answered for. A ticket cannot "
            "enter its gate until every criterion is settled. met (verify stage, or an "
            f"operator): name the tests that prove it, repo-relative, as {TEST_ID_SHAPE}; they "
            "are rerun at HEAD before the gate. Use evidence_artifact_id instead only for a "
            "criterion a test cannot show. "
            "delegated (spec stage, or an operator): hand it to target_ticket_id, which is given "
            "the criterion's exact text and which the parent waits for. person "
            "(verify stage, or an operator): only a judgment no test or capture can make; give "
            "judges and ask, the plain question the person answers at the human gate, which is "
            "then never signed by automation. Anything measurable in the criterion must already "
            "be proven, and the reason says by what. Settle by the criterion's exact current text. A reason is always required."
        ),
        "inputSchema": tool_schema(
            properties={
                "ticket_id": string_prop(
                    "The ticket whose criterion this is (UUID or external_id)."
                ),
                "criterion": string_prop("The criterion, word for word as the ticket stores it."),
                "disposition": enum_string_prop(
                    "How it is answered for.", [d.value for d in SETTLEABLE]
                ),
                "tests": string_list_prop("met: the tests that prove it, as 'path::name'."),
                "evidence_artifact_id": string_prop(
                    "met without a test: the evidence artifact (loregarden_attach_evidence) that shows it."
                ),
                "target_ticket_id": string_prop("delegated: the ticket that takes it on."),
                "judges": enum_string_prop(
                    "person: the kind of judgment.", [j.value for j in PersonJudgment]
                ),
                "ask": string_prop(
                    "person: the question, answerable by looking, listening or playing."
                ),
                "reason": string_prop(
                    "How the tests prove it, why it is the target's work, or why only a person can."
                ),
            },
            required=["ticket_id", "criterion", "disposition", "reason"],
        ),
    }
]


def _owners(
    session: Session, ticket: Ticket, disposition: CriterionDisposition
) -> tuple[list[str], set[str]]:
    """The agents a disposition belongs to on this ticket, and the stage keys they own.

    Delegating is the spec stage's. Met is the verifier's, and also the stage
    that settles criteria in the ticket's own workflow (`settler_of`) when that
    is another agent: Blobert TDD has no verify stage, and its AC gate settles them.
    The stage keys let a repair turn re-running one of those stages settle as it.
    """
    _, stages = resolve_ticket_stages(session, ticket)
    if disposition is CriterionDisposition.DELEGATED:
        owners = [SPEC_AGENT_ID]
    else:
        settler = settler_of(stages)
        owners = [VERIFIER_AGENT_ID]
        if settler is not None and settler.agent_id != VERIFIER_AGENT_ID:
            owners.append(settler.agent_id)
    return owners, {stage.key for stage in stages if stage.agent_id in owners}


def _acts_as_owner(run: AgentRun, owners: list[str], owned_stages: set[str]) -> bool:
    """The run is an owner, or the repair turn re-running an owner's stage.

    A blocked stage is re-armed for one turn under the repair agent
    (`services.block_repair`), which then does that stage's work; refusing it
    here left a verify repair that had proven every criterion unable to record one.
    """
    if run.agent_id in owners:
        return True
    return run.agent_id == REPAIR_AGENT_ID and run.stage_key in owned_stages


def _settler(
    session: Session,
    ticket: Ticket,
    disposition: CriterionDisposition,
    *,
    orchestrated: bool,
    run_id: str,
) -> str:
    """Who is settling, refused unless it is that disposition's stage on this ticket."""
    if not orchestrated:
        return "operator"
    run = session.get(AgentRun, run_id) if run_id else None
    owners, owned_stages = _owners(session, ticket, disposition)
    if run is None or run.ticket_id != ticket.id or not _acts_as_owner(run, owners, owned_stages):
        raise ValueError(
            f"A criterion is recorded {disposition.value} by the {' or '.join(owners)} stage of its own "
            "ticket. Name it in your stage report instead (unmet_criteria)."
        )
    return f"run:{run.id}"


def _settle_for_a_person(
    session: Session, ticket: Ticket, arguments: dict[str, Any], *, settled_by: str
) -> CriterionSettlement:
    if ticket_person_gate(session, ticket) is None:
        raise ValueError(
            f"{ticket.external_id} has no human gate ahead, so nobody would answer this. Prove it, "
            "or report it unmet."
        )
    if not arguments.get("judges"):
        raise ValueError("person needs judges: the kind of judgment")
    return settle_person(
        session,
        ticket,
        arguments.get("criterion") or "",
        judges=PersonJudgment(arguments["judges"]),
        ask=arguments.get("ask") or "",
        commit_sha=resolve_head_sha(session, ticket),
        settled_by=settled_by,
        reason=arguments.get("reason") or "",
    )


def _give_target(session: Session, target: Ticket, criterion: str) -> None:
    """Add the criterion to the target's own criteria, word for word, if it lacks it."""
    criteria = load_criteria(target.acceptance_criteria_json)
    if criterion in criteria:
        return
    OrchestrationService(session).update_ticket_manual(
        target, UpdateTicketRequest(acceptance_criteria=[*criteria, criterion])
    )
    session.refresh(target)


def settle_criterion_tool(
    session: Session, arguments: dict[str, Any], *, orchestrated: bool, run_id: str
) -> str:
    callbacks = OrchestrationCallbackService(session)
    ticket = callbacks.resolve_ticket(ticket_id=arguments["ticket_id"])
    disposition = CriterionDisposition(arguments["disposition"])
    if disposition not in SETTLEABLE:
        raise ValueError(
            f"A criterion is not settled {disposition.value} by hand: only a close that delivered the "
            "work elsewhere records that. Settle it met, delegated or person, or close the ticket "
            "wont_do and say why in its description."
        )
    settled_by = _settler(session, ticket, disposition, orchestrated=orchestrated, run_id=run_id)
    criterion = (arguments.get("criterion") or "").strip()
    reason = arguments.get("reason") or ""
    if disposition is CriterionDisposition.MET:
        refuse_unresolved_tests(session, ticket, list(arguments.get("tests") or []))
        row = settle_met(
            session,
            ticket,
            criterion,
            tests=list(arguments.get("tests") or []),
            evidence_artifact_id=arguments.get("evidence_artifact_id") or None,
            commit_sha=resolve_head_sha(session, ticket),
            settled_by=settled_by,
            reason=reason,
        )
    elif disposition is CriterionDisposition.PERSON:
        row = _settle_for_a_person(session, ticket, arguments, settled_by=settled_by)
    else:
        if not arguments.get("target_ticket_id"):
            raise ValueError("delegated needs target_ticket_id: the ticket that takes it on")
        target = callbacks.resolve_ticket(ticket_id=arguments["target_ticket_id"])
        _give_target(session, target, criterion)
        row = record_delegation(
            session, ticket, criterion, target=target, settled_by=settled_by, reason=reason
        )
        session.commit()
    return json.dumps(
        {
            "ticket": ticket.external_id,
            "criterion": row.criterion,
            "disposition": row.disposition.value,
            "settled_by": row.settled_by,
        },
        indent=2,
    )
