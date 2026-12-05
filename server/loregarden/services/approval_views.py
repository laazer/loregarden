"""Serialize approval records for inbox and triage APIs."""

from __future__ import annotations

import json
import logging

from loregarden.core.workflow_loader import stage_display_name
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    IgnoreEffect,
    SurveyCardKind,
    Ticket,
    WorkflowTemplate,
    Workspace,
)
from loregarden.services.approval_ignore import ignore_effect
from loregarden.services.gate_checklist import (
    expand_gate_checklist_for_ticket,
    gate_checklist_for_ticket,
)
from loregarden.services.operator_relay_record import RelayRecord, relay_record
from loregarden.services.prepared_action import PreparedAction
from loregarden.services.reference_survey.card_view import SurveyCardView, survey_card_view
from loregarden.services.review_kit import TicketReviewKit, review_kits_for
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


#: Kinds whose resolution routes the workflow, and so need somewhere to route
#: to. Mirrors `orchestration._ROUTABLE_APPROVAL_KINDS`; a rework pause offers
#: the same upstream targets a gate does, because it is asking the same
#: question — accept this stage, or send the work back and where to.
_ROUTABLE_KINDS = frozenset({ApprovalKind.WORKFLOW_GATE, ApprovalKind.REWORK_PAUSE})

#: Kinds that ask a person to judge the ticket's work, so the card shows the
#: review kit an agent captured for them. A decision question asked mid-stage
#: ("approve this canonical before any action sheets?") once named its
#: evidence by id in prose while the screenshots sat unreachable on the
#: ticket. A tool permission or a parked dispatch asks about neither.
_KIT_KINDS = frozenset(
    {
        ApprovalKind.WORKFLOW_GATE,
        ApprovalKind.REWORK_PAUSE,
        ApprovalKind.BLOCK_DECISION,
        ApprovalKind.OPERATOR_QUESTION,
        ApprovalKind.CLI_QUESTION,
        ApprovalKind.HUMAN_ACTION,
    }
)
#: Questions carry no checklist of their own, so the kit's steps say what to
#: look at. A human action's checklist holds its findings and is left alone.
_KIT_STEPS_FILL_EMPTY_CHECKLIST = frozenset(
    {ApprovalKind.BLOCK_DECISION, ApprovalKind.OPERATOR_QUESTION, ApprovalKind.CLI_QUESTION}
)


def _gate_route_options(session: Session, ticket: Ticket | None, gate_stage_key: str) -> list[dict]:
    """Stages upstream of a workflow gate, offered as approve-and-rework targets."""
    from loregarden.services.workflow_service import resolve_ticket_stages

    if not ticket or not gate_stage_key:
        return []
    _, stages = resolve_ticket_stages(session, ticket)
    ordered = sorted(stages, key=lambda s: s.order)
    options: list[dict] = []
    for stage in ordered:
        if stage.key == gate_stage_key:
            break
        options.append({"key": stage.key, "name": stage.name})
    return options


class _QuestionPayload(BaseModel):
    """The shape a CLI_QUESTION approval stores in `tool_input_json`.

    Modelled rather than shape-checked by hand: the payload is written by a CLI
    adapter, and `questions` arriving as something other than a list used to be
    caught with `isinstance`, which is the hand-rolled schema check the
    organization gate exists to stop. `extra="ignore"` does that work, and a
    payload of the wrong shape now fails validation in one place.
    """

    model_config = ConfigDict(extra="ignore")

    questions: list[dict] = []


def _parsed_questions(approval: Approval) -> list[dict]:
    """The questions a CLI_QUESTION approval carries, or none for other kinds."""
    if approval.kind != ApprovalKind.CLI_QUESTION:
        return []
    try:
        return _QuestionPayload.model_validate_json(approval.tool_input_json or "{}").questions
    except ValidationError:
        # An approval that renders with no questions looks exactly like one that
        # asked none, and the operator is left with a prompt they cannot answer.
        logger.warning(
            "approval %s has an unparseable question payload; showing none",
            approval.id,
            exc_info=True,
        )
        return []


def _parsed_prepared_action(approval: Approval) -> dict | None:
    """The prepared action a HUMAN_ACTION approval carries.

    Parsed here rather than in the client, the same way `questions` is: the
    shape is the server's contract, and a UI re-deriving it drifts
    (lg-workflow-integrity-460).
    """
    if approval.kind != ApprovalKind.HUMAN_ACTION:
        return None
    try:
        action = PreparedAction.model_validate_json(approval.tool_input_json or "{}")
    except ValidationError:
        return None
    return action.model_dump(mode="json")


def _stage_name(session: Session, ws: Workspace | None, stage_key: str) -> str:
    if ws and ws.workflow_template_id:
        tpl = session.get(WorkflowTemplate, ws.workflow_template_id)
        if tpl:
            return stage_display_name(tpl, stage_key)
    return stage_key


def _close_only(
    approval: Approval, prepared_action: dict | None, survey_card: SurveyCardView | None
) -> bool:
    """True when Approve and Reject would only close the card: a hand-over with
    nothing prepared to run, where no handler acts on either answer. A survey
    admission card is the exception: approving it admits the source."""
    if approval.kind != ApprovalKind.HUMAN_ACTION or prepared_action is not None:
        return False
    return survey_card is None or survey_card.kind is not SurveyCardKind.ADMISSION


def _kit_and_checklist(
    session: Session, ticket: Ticket, kind: ApprovalKind, checklist: list[str]
) -> tuple[TicketReviewKit | None, list[str]]:
    """The review kit a card shows, and the checklist it asks."""
    review_kit: TicketReviewKit | None = None
    if kind in _KIT_KINDS:
        # What the agent captured for the person deciding. Without it on the
        # card, the screenshots were reachable only from the review page.
        review_kit = review_kits_for(session, [ticket.id]).get(ticket.id)
    if kind == ApprovalKind.WORKFLOW_GATE or (
        kind in _KIT_STEPS_FILL_EMPTY_CHECKLIST and not checklist
    ):
        # A gate asked questions written for another ticket until its kit's
        # steps replaced them.
        return review_kit, gate_checklist_for_ticket(session, ticket, checklist, review_kit)
    # Gates recorded before the checklist was expanded still hold a raw
    # {{acceptance_criteria}} token; expand on read so it never reaches the UI.
    return review_kit, expand_gate_checklist_for_ticket(session, ticket, checklist)


def approval_to_view(session: Session, approval: Approval) -> dict:
    # Workspace-scoped approvals (Home Baxter chat) carry no ticket.
    ticket = session.get(Ticket, approval.ticket_id) if approval.ticket_id else None
    ws = session.get(Workspace, approval.workspace_id)
    stage_name = _stage_name(session, ws, approval.stage_key)

    questions = _parsed_questions(approval)

    resolved_answers = None
    if approval.response_json and approval.response_json != "{}":
        try:
            stored = json.loads(approval.response_json)
            resolved_answers = stored.get("updated_input", {}).get("answers")
        except json.JSONDecodeError:
            resolved_answers = None

    try:
        checklist = json.loads(approval.checklist_json or "[]")
    except json.JSONDecodeError:
        checklist = []
    human_required_actions = []
    allowed_actions = []
    if approval.kind == ApprovalKind.WORKFLOW_GATE:
        try:
            exit_action_payload = json.loads(approval.tool_input_json or "{}")
            human_required_actions = exit_action_payload.get("human_required_actions", [])
            allowed_actions = exit_action_payload.get("allowed_actions", [])
        except json.JSONDecodeError:
            human_required_actions = []
            allowed_actions = []
    review_kit: TicketReviewKit | None = None
    if ticket:
        review_kit, checklist = _kit_and_checklist(session, ticket, approval.kind, checklist)

    prepared_action = _parsed_prepared_action(approval)
    survey_card = survey_card_view(session, approval)

    route_options: list[dict] = []
    if approval.kind in _ROUTABLE_KINDS and approval.status == ApprovalStatus.PENDING:
        route_options = _gate_route_options(session, ticket, approval.stage_key)

    return {
        "id": approval.id,
        "title": approval.title,
        "level": approval.level,
        "workspace_slug": ws.slug if ws else "",
        "stage_key": approval.stage_key,
        "stage_name": stage_name,
        "impact": approval.impact,
        "checklist": checklist,
        "review_kit": review_kit.model_dump(mode="json") if review_kit else None,
        "route_options": route_options,
        "prepared_action": prepared_action,
        "survey_card": survey_card.model_dump(mode="json") if survey_card else None,
        "close_only": _close_only(approval, prepared_action, survey_card),
        "ticket_id": approval.ticket_id or "",
        "ticket_external_id": ticket.external_id if ticket else "",
        "kind": approval.kind.value if hasattr(approval.kind, "value") else str(approval.kind),
        "status": approval.status.value
        if hasattr(approval.status, "value")
        else str(approval.status),
        "run_id": approval.run_id or "",
        "tool_name": approval.tool_name,
        "tool_input_json": approval.tool_input_json,
        "cli_adapter": approval.cli_adapter,
        "human_required_actions": human_required_actions,
        "allowed_actions": allowed_actions,
        "questions": questions,
        "resolved_answers": resolved_answers,
        "created_at": approval.created_at.isoformat() if approval.created_at else "",
        "resolved_at": approval.resolved_at.isoformat() if approval.resolved_at else "",
        "ticket_state": ticket.state.value if ticket else "",
        "ignore_effect": (
            ignore_effect(session, approval).value
            if approval.status == ApprovalStatus.PENDING
            else IgnoreEffect.NONE.value
        ),
    }


#: More than any ticket has resolved (51 at most, measured 2026-10-08), so the
#: cap only guards against a runaway, it never hides a real decision.
APPROVAL_HISTORY_LIMIT = 200


class ApprovalHistoryItem(BaseModel):
    """One decided approval — what was asked, and how it was answered."""

    id: str
    title: str
    kind: ApprovalKind
    stage_key: str
    stage_name: str
    status: ApprovalStatus
    #: "automation" for an auto_approve run's own sign-off; "" for a person;
    #: `operator_relay.RESOLVED_BY_RELAY` for an agent passing on their words.
    resolved_by: str
    resolved_at: str
    #: The relay, when an agent answered with the operator's words.
    relay: RelayRecord | None = None
    ticket_id: str
    ticket_external_id: str


def approval_history(session: Session, scope_ids: list[str]) -> list[ApprovalHistoryItem]:
    """Decided approvals on these tickets, newest first.

    Lean on purpose: the full view expands checklists and resolves route options
    per row, which a list of past answers never shows.
    """
    rows = session.exec(
        select(Approval)
        .where(col(Approval.ticket_id).in_(scope_ids))
        .where(Approval.status != ApprovalStatus.PENDING)
        .order_by(col(Approval.resolved_at).desc(), col(Approval.created_at).desc())
        .limit(APPROVAL_HISTORY_LIMIT)
    ).all()
    workspaces: dict[str, Workspace | None] = {}
    external_ids: dict[str, str] = {}
    items: list[ApprovalHistoryItem] = []
    for row in rows:
        if row.workspace_id not in workspaces:
            workspaces[row.workspace_id] = session.get(Workspace, row.workspace_id)
        ticket_id = row.ticket_id or ""
        if ticket_id not in external_ids:
            ticket = session.get(Ticket, ticket_id)
            external_ids[ticket_id] = ticket.external_id if ticket else ""
        items.append(
            ApprovalHistoryItem(
                id=row.id,
                title=row.title,
                kind=row.kind,
                stage_key=row.stage_key,
                stage_name=_stage_name(session, workspaces[row.workspace_id], row.stage_key),
                status=row.status,
                resolved_by=row.resolved_by,
                resolved_at=row.resolved_at.isoformat() if row.resolved_at else "",
                relay=relay_record(row),
                ticket_id=ticket_id,
                ticket_external_id=external_ids[ticket_id],
            )
        )
    return items
