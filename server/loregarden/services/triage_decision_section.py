"""The decision a blocked ticket is waiting on, as the triage assistant must see it.

The ticket card gave Baxter `blocking_issues`, which holds 200 characters and,
for a refused stage, ends "The history says what to do." On lg-carry-product-887
that sent the assistant into the source to rebuild what the control plane already
knew. It found the cause, then offered two routes it had not checked, recommended
neither, and offered to file the friction instead of acting. The decision itself
was sitting in the inbox with an id and options the whole time.

So the prompt now carries that decision: its question, the control plane's full
reason when a stage was refused for a missing input, its options, and what to do
with them — recommend one, and on the operator's go-ahead answer it through
`loregarden_relay_operator_answer` with their words, rather than sending them to
press a button.
"""

from __future__ import annotations

import json

from loregarden.mcp.tool_ids import McpTool
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    DomainEvent,
    EventType,
    OrchestratorDecision,
    Ticket,
)
from sqlmodel import Session, col, select


def _pending_decision(session: Session, ticket: Ticket) -> Approval | None:
    return session.exec(
        select(Approval)
        .where(
            Approval.ticket_id == ticket.id,
            Approval.kind == ApprovalKind.BLOCK_DECISION,
            Approval.status == ApprovalStatus.PENDING,
        )
        .order_by(col(Approval.created_at).desc())
    ).first()


def _refusal_reason(session: Session, ticket: Ticket, stage_key: str) -> str:
    """The full reason a stage was refused for a missing input, or ""."""
    rows = session.exec(
        select(DomainEvent.payload_json)
        .where(
            DomainEvent.ticket_id == ticket.id,
            DomainEvent.type == EventType.ORCHESTRATOR_DECISION,
        )
        .order_by(col(DomainEvent.created_at).desc())
    ).all()
    for raw in rows:
        payload = json.loads(raw or "{}")
        if (
            payload.get("decision") == OrchestratorDecision.STAGE_INPUTS_MISSING.value
            and payload.get("stage_key") == stage_key
        ):
            return str(payload.get("reason") or "")
    return ""


def build_decision_section(session: Session, ticket: Ticket) -> list[str]:
    """The prompt lines for the decision this ticket waits on; [] when none is pending."""
    approval = _pending_decision(session, ticket)
    if approval is None:
        return []
    question = json.loads(approval.tool_input_json or "{}").get("questions", [{}])[0]
    text = str(question.get("question") or approval.impact)
    options = [str(option.get("label") or "") for option in question.get("options", [])]
    lines = [
        "",
        f"## Decision waiting on '{approval.stage_key}'",
        f"approval_id `{approval.id}`. The control plane is asking the operator:",
        text,
    ]
    reason = _refusal_reason(session, ticket, approval.stage_key)
    if reason:
        lines.extend(["", "Why, in the control plane's words:", reason])
    if options:
        lines.extend(["", "Its answers:"])
        lines.extend(f"- {option}" for option in options if option)
    lines.extend(
        [
            "",
            "Check what each answer rests on (read the evidence, rerun the cheap checks), "
            "then recommend exactly one, saying why in a sentence. Do not list routes you "
            "have not checked. When the operator tells you to go ahead, answer it yourself "
            f"with `{McpTool.RELAY_OPERATOR_ANSWER.value}`: approval_id above, approve=true, "
            f'answers={{"<the question above, verbatim>": "<the option, verbatim>"}}, and '
            "operator_words quoting their message. Do not send them to press it, and do not "
            "offer to file the friction in place of resolving the block; file it as well "
            "if it is new.",
        ]
    )
    return lines
