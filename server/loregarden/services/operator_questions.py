"""A workflow agent asks the operator instead of assuming, and keeps working.

The checkpoint log was where a stage's "would have asked" went, and nobody read
it: 2,062 files in a vault no inbox, ticket panel or gate looks at. Here the
question is a row in the approvals inbox carrying the default the agent is
proceeding with, and its answer has an effect:

- **Confirmed**: the row closes and nothing moves.
- **Overridden**: the answer goes on the rework ledger for the stage whose work
  depends on it (`affects`), and that stage runs again with the answer bound in
  its prompt. The reroute counts toward `MAX_REWORK_REROUTES` like any other;
  at the cap the operator's override is the deliberate decision that resets it.
- **Rejected** (API only; the inbox offers no reject): an override whose answer
  is "not the agent's default".

An answer is never refused for timing: we asked, so we take it. An override
given while a stage runs on the ticket is recorded and queued behind that run
(`queued_behind`), and `apply_queued_overrides` sends the work back when the
run completes; the `queued_overrides_apply` invariant catches a run that ended
without passing through completion.

Whether a question stops the stage is the agent's call with a floor under it
(`block_reasons`): an irreversible default, a default that writes outside the
ticket's branch, or an answer that would change criteria, scope or tests block
whatever the agent said. Low confidence blocks only when the agent did not show
its default stays on the ticket's branch (`question_default_scope`); when it
did, the default is taken as a recorded assumption the gate waits on. A
blocking question is not a new mechanism: it is the decision block that
already exists (`block_classification`), whose answer requeues the stage.

Nothing holds the run until the gate, which refuses to pass while a question
below high confidence is unanswered (`gate_hold_detail`); the ticket blocks
as `BlockKind.ANSWERS`, and answering the last one requeues the gate.

The asking run is recorded in the payload, not `Approval.run_id`: run
cancellation rejects every pending approval bound to the run, and a question
must outlive the run that asked it.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from loregarden.core.event_bus import event_bus
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    Artifact,
    ArtifactKind,
    BlockKind,
    DefaultScope,
    EventType,
    QuestionBlockReason,
    QuestionConfidence,
    QuestionOutcome,
    QuestionReversibility,
    StageType,
    Ticket,
    TicketState,
    WorkflowStageDef,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.block_classification import (
    chosen_option,
    raise_decision,
    with_operator_words,
)
from loregarden.services.decision_fold import (
    fold_question_onto_decision,
    pending_decision_restated,
)
from loregarden.services.operator_relay_record import relay_record
from loregarden.services.question_chat_posts import announce_question
from loregarden.services.question_default_scope import (
    DefaultChanges,
    DefaultCheck,
    check_default,
)
from loregarden.services.requeue import requeue_stage
from loregarden.services.rework_feedback import (
    MAX_REWORK_REROUTES,
    record_rework_feedback,
    reset_rework_budget,
    rework_reroute_count,
)
from loregarden.services.runs.run_concurrency import find_active_stage_run
from loregarden.services.tickets.ticket_stage_control import StageControl
from loregarden.services.workflow_service import resolve_ticket_stages
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: The agents whose stages settle what a ticket must do: its criteria, its
#: scope, and the tests that pin them. An answer that would send work back to
#: one of these changes the requirement, not just the implementation.
REQUIREMENT_AGENT_IDS = frozenset({"spec", "test_designer", "test_breaker"})

#: The header an operator question carries, so the inbox can tell it apart.
QUESTION_HEADER = "Assumption"
#: The rework ledger's `from_stage` for an operator's override.
OVERRIDE_FROM = "operator"
#: `response_json` keys for an override recorded while a stage was running.
_QUEUED_BEHIND = "queued_behind"
_APPLIED_AT = "applied_at"
#: The statuses an answer is recorded on: approve answers, reject overrides.
_ANSWERED = frozenset({ApprovalStatus.APPROVED, ApprovalStatus.REJECTED})
_MIN_OPTIONS = 2
_MAX_OPTIONS = 6


class OperatorQuestionMeta(BaseModel):
    """What the agent said alongside its question, stored in `tool_input_json`."""

    model_config = ConfigDict(extra="ignore")

    default: str
    confidence: QuestionConfidence
    reversibility: QuestionReversibility
    affects: str
    asked_at_stage: str
    asked_by_run_id: str = ""
    context: str = ""
    #: The question as the agent worded it. A blocking question's stored
    #: question text also carries the default and context; this does not.
    question: str = ""
    #: Options that mean nothing without the operator's own words, such as
    #: "Reject — say what is wrong". An answer picking one is refused without them.
    needs_words: list[str] = []
    #: What the default writes, as the agent stated it; None when it did not say.
    default_changes: DefaultChanges | None = None
    #: Where that is, checked against the ticket before the question was offered.
    default_scope: DefaultScope = DefaultScope.UNDECLARED


class _StoredQuestion(BaseModel):
    model_config = ConfigDict(extra="ignore")

    question: str = ""


class _StoredQuestions(BaseModel):
    """Any decision payload, read only for its question text.

    A block decision a stage report raised carries `questions` but no
    `operator_question`; reading its text through `_StoredPayload` raised, and
    the gate's hold check crashed the orchestrator on lg-carry-product-887.
    """

    model_config = ConfigDict(extra="ignore")

    questions: list[_StoredQuestion] = []


class _StoredPayload(_StoredQuestions):
    operator_question: OperatorQuestionMeta


class _MaybeAnnotated(BaseModel):
    """Any approval payload, read only for whether it carries an operator question."""

    model_config = ConfigDict(extra="ignore")

    operator_question: OperatorQuestionMeta | None = None


@dataclass(frozen=True)
class AskRequest:
    """One question, as the agent asked it. Validated by `ask_operator`."""

    question: str
    options: list[str]
    default: str
    confidence: QuestionConfidence
    reversibility: QuestionReversibility
    affects: str
    blocking: bool = False
    context: str = ""
    #: Options the operator must explain in their own words to pick.
    needs_words: tuple[str, ...] = ()
    #: What taking the default writes; None when the agent did not say.
    default_changes: DefaultChanges | None = None
    #: The stage asking; the run's stage, else the ticket's cursor.
    stage_key: str = ""
    run_id: str = ""


@dataclass(frozen=True)
class AskResult:
    approval: Approval
    blocking: bool
    reasons: tuple[QuestionBlockReason, ...]
    #: An open question already asked in the same words on this stage was returned.
    existing: bool
    #: A different decision was already open on this stage, so this blocking
    #: question was not filed; `approval` is that open decision.
    displaced: bool = False
    #: A decision offering these same options was already open on this stage,
    #: so the question was folded into it (`decision_fold`); `approval` is it.
    folded: bool = False

    @property
    def next_step(self) -> str:
        """What the asking agent does now, in a sentence it can act on."""
        if not self.blocking:
            meta = question_meta(self.approval)
            return (
                f"Carry on with '{meta.default}'. The operator can confirm it or override it; "
                f"an override sends '{meta.affects}' back with their answer, and the gate "
                "waits for an answer if your confidence was below high."
            )
        if self.folded:
            return (
                f"A decision offering these same options is already open on stage "
                f"'{self.approval.stage_key}' (approval {self.approval.id}), so your question "
                "was folded into it rather than filed twice. Stop work on this stage now and "
                "report it `blocked` with blocked_kind `decision`; the stage runs again with "
                "the operator's answer."
            )
        named = ", ".join(reason.value for reason in self.reasons)
        if self.displaced:
            return (
                f"This question blocks ({named}), but it was NOT filed: another decision is "
                f"already open on stage '{self.approval.stage_key}' (approval "
                f"{self.approval.id}), and a stage holds one decision at a time. Stop work on "
                "this stage now and report it `blocked` with blocked_kind `decision`; ask this "
                "question again when the stage re-runs with that answer."
            )
        return (
            f"This question blocks ({named}). Stop work on this stage now and report it "
            "`blocked` with blocked_kind `decision`: the question is already in the "
            f"operator's inbox (approval {self.approval.id}), and the stage runs again "
            "with their answer."
        )


def block_reasons(
    request: AskRequest,
    *,
    affects_upstream: bool,
    affects_requirements: bool,
    default_scope: DefaultScope,
) -> tuple[QuestionBlockReason, ...]:
    """Why this question must stop the stage, empty when it may carry on.

    The agent's own `blocking` is one reason among five; the others are the
    floor it cannot talk its way under. Low confidence in a default checked to
    stay on the ticket's branch is not one: it is an assumption the gate holds.
    """
    reasons: list[QuestionBlockReason] = []
    if request.blocking:
        reasons.append(QuestionBlockReason.AGENT_ASKED)
    if (
        request.confidence is QuestionConfidence.LOW
        and default_scope is not DefaultScope.TICKET_BRANCH
    ):
        reasons.append(QuestionBlockReason.LOW_CONFIDENCE)
    if request.reversibility is QuestionReversibility.IRREVERSIBLE:
        reasons.append(QuestionBlockReason.IRREVERSIBLE)
    if affects_upstream and affects_requirements:
        reasons.append(QuestionBlockReason.CHANGES_REQUIREMENTS)
    if default_scope is DefaultScope.OUTSIDE_BRANCH:
        reasons.append(QuestionBlockReason.WRITES_OUTSIDE_BRANCH)
    return tuple(reasons)


def _stage_agent_ids(stage: WorkflowStageDef) -> set[str]:
    ids = {stage.agent_id}
    ids.update(spec.agent_id for spec in stage.parallel_agents)
    ids.update(route.agent_id for route in stage.classify_routes)
    ids.discard("")
    return ids


def _asking_stage(session: Session, ticket: Ticket, request: AskRequest) -> str:
    if request.run_id:
        run = session.get(AgentRun, request.run_id)
        if run is not None and run.ticket_id == ticket.id and run.stage_key:
            return run.stage_key
    return (request.stage_key or ticket.workflow_stage_key or "").strip()


def _validated_options(request: AskRequest) -> list[str]:
    options = [option.strip() for option in request.options if option.strip()]
    if len(set(options)) != len(options):
        raise ValueError("options repeat; give each choice once")
    if not _MIN_OPTIONS <= len(options) <= _MAX_OPTIONS:
        raise ValueError(
            f"options needs {_MIN_OPTIONS} to {_MAX_OPTIONS} choices, got {len(options)}"
        )
    if request.default.strip() not in options:
        raise ValueError(f"default {request.default!r} is not one of the options")
    needs_words = {option.strip() for option in request.needs_words}
    if not needs_words <= set(options):
        raise ValueError(
            f"needs_words names {sorted(needs_words - set(options))}, which are not options"
        )
    if request.default.strip() in needs_words:
        raise ValueError("the default cannot need words: it is what happens when nobody answers")
    return options


def _stage_positions(
    stages: list[WorkflowStageDef], *, asking: str, affects: str
) -> tuple[int, WorkflowStageDef]:
    keys = [stage.key for stage in stages]
    if asking not in keys:
        raise ValueError(f"the asking stage {asking!r} is not in this ticket's workflow")
    if affects not in keys:
        raise ValueError(
            f"affects {affects!r} is not a stage of this ticket's workflow: {', '.join(keys)}"
        )
    if keys.index(affects) > keys.index(asking):
        raise ValueError(
            f"affects {affects!r} comes after the asking stage {asking!r}; name the stage "
            "whose work would have to change, at or before this one"
        )
    return keys.index(asking) - keys.index(affects), stages[keys.index(affects)]


def _open_duplicate(
    session: Session, ticket: Ticket, stage_key: str, question: str
) -> Approval | None:
    for approval in session.exec(
        select(Approval).where(
            Approval.ticket_id == ticket.id,
            Approval.stage_key == stage_key,
            Approval.kind == ApprovalKind.OPERATOR_QUESTION,
            Approval.status == ApprovalStatus.PENDING,
        )
    ).all():
        if question_text(approval) == question:
            return approval
    return None


def _open_decision(session: Session, ticket: Ticket, stage_key: str) -> Approval | None:
    return session.exec(
        select(Approval).where(
            Approval.ticket_id == ticket.id,
            Approval.stage_key == stage_key,
            Approval.kind == ApprovalKind.BLOCK_DECISION,
            Approval.status == ApprovalStatus.PENDING,
        )
    ).first()


def _annotation(approval: Approval) -> OperatorQuestionMeta | None:
    """The operator question an approval carries, or None for any other approval."""
    return _MaybeAnnotated.model_validate_json(approval.tool_input_json or "{}").operator_question


def _payload(
    request: AskRequest, options: list[str], meta: OperatorQuestionMeta, check: DefaultCheck
) -> str:
    return json.dumps(
        {
            "questions": [
                {
                    "question": request.question.strip(),
                    "header": QUESTION_HEADER,
                    "options": [
                        {
                            "label": option,
                            "description": (
                                f"The agent's default. {check.summary()}"
                                if option == meta.default
                                else ""
                            ),
                        }
                        for option in options
                    ],
                    "multiSelect": False,
                }
            ],
            "operator_question": meta.model_dump(mode="json"),
        }
    )


def ask_operator(session: Session, ticket: Ticket, request: AskRequest) -> AskResult:
    """File the question, or raise the decision block when it must stop the stage.

    Idempotent: asking the same words again on the same stage while the first
    is open returns the first, so a retried call files nothing twice. A new
    question is also posted to its ticket's chat and its initiatives' chats.
    """
    result = _file_question(session, ticket, request)
    if not result.existing or result.folded:
        announce_question(session, ticket, result.approval, request.question.strip())
    return result


def _file_question(session: Session, ticket: Ticket, request: AskRequest) -> AskResult:
    question = request.question.strip()
    if not question:
        raise ValueError("question is empty")
    options = _validated_options(request)
    asking = _asking_stage(session, ticket, request)
    if not asking:
        # An override sends the asking stage's work back; with no stage there is
        # nothing to send back. Said plainly, because the caller is usually a chat.
        raise ValueError(
            f"No stage is asking: {ticket.external_id or ticket.id} has no current stage and "
            "the call names neither a run_id nor a stage_key. An operator question belongs to "
            "a stage run; from a chat turn, ask the operator in your reply."
        )
    _, stages = resolve_ticket_stages(session, ticket)
    distance, affects_stage = _stage_positions(stages, asking=asking, affects=request.affects)
    check = check_default(session, ticket, request.default_changes)
    reasons = block_reasons(
        request,
        affects_upstream=distance > 0,
        affects_requirements=bool(_stage_agent_ids(affects_stage) & REQUIREMENT_AGENT_IDS),
        default_scope=check.scope,
    )
    meta = OperatorQuestionMeta(
        default=request.default.strip(),
        confidence=request.confidence,
        reversibility=request.reversibility,
        affects=affects_stage.key,
        asked_at_stage=asking,
        asked_by_run_id=request.run_id,
        context=request.context.strip(),
        question=question,
        needs_words=[option for option in options if option in set(request.needs_words)],
        default_changes=request.default_changes,
        default_scope=check.scope,
    )
    if reasons:
        open_decision = _open_decision(session, ticket, asking)
        if open_decision is not None:
            same = _annotation(open_decision)
            repeated = same is not None and same.question == question
            return AskResult(
                approval=open_decision,
                blocking=True,
                reasons=reasons,
                existing=repeated,
                displaced=not repeated,
            )
        message = (
            f"{question}\n\nThe agent's default: '{meta.default}' "
            f"(confidence {meta.confidence.value}; its work affects '{meta.affects}').\n\n"
            f"{check.summary()}"
        )
        if meta.context:
            message = f"{message}\n\n{meta.context}"
        decision = raise_decision(
            session,
            ticket,
            stage_key=asking,
            message=message,
            options=options,
            annotations={"operator_question": meta.model_dump(mode="json")},
        )
        return AskResult(approval=decision, blocking=True, reasons=reasons, existing=False)

    duplicate = _open_duplicate(session, ticket, asking, question)
    if duplicate is not None:
        return AskResult(approval=duplicate, blocking=False, reasons=(), existing=True)
    restated = pending_decision_restated(session, ticket, asking, options)
    if restated is not None:
        folded = fold_question_onto_decision(
            session, restated, meta.model_dump(mode="json"), shown=check.summary()
        )
        return AskResult(approval=folded, blocking=True, reasons=(), existing=True, folded=True)
    approval = Approval(
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        kind=ApprovalKind.OPERATOR_QUESTION,
        title=f"Assumed — {ticket.title}",
        level="medium" if meta.confidence is QuestionConfidence.HIGH else "high",
        stage_key=asking,
        impact=f"Proceeding with '{meta.default}'. {check.summary()} {question}",
        tool_input_json=_payload(request, options, meta, check),
        status=ApprovalStatus.PENDING,
    )
    session.add(approval)
    session.commit()
    session.refresh(approval)
    event_bus.publish(
        session,
        EventType.APPROVAL_REQUESTED,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        payload={"approval_id": approval.id, "stage_key": asking},
    )
    return AskResult(approval=approval, blocking=False, reasons=(), existing=False)


def question_meta(approval: Approval) -> OperatorQuestionMeta:
    """The agent's default, confidence and target stage for an operator question."""
    return _StoredPayload.model_validate_json(approval.tool_input_json or "{}").operator_question


def question_text(approval: Approval) -> str:
    payload = _StoredQuestions.model_validate_json(approval.tool_input_json or "{}")
    return payload.questions[0].question if payload.questions else ""


def ticket_questions(session: Session, ticket: Ticket) -> list[Approval]:
    """Every operator question on the ticket, open ones first, newest first within.

    A blocking question is a decision row carrying the question's annotation;
    decisions a stage report raised carry none and are not questions an agent
    asked.
    """
    rows = session.exec(
        select(Approval)
        .where(
            Approval.ticket_id == ticket.id,
            col(Approval.kind).in_([ApprovalKind.OPERATOR_QUESTION, ApprovalKind.BLOCK_DECISION]),
        )
        .order_by(col(Approval.created_at).desc())
    ).all()
    asked = [row for row in rows if _annotation(row) is not None]
    return sorted(asked, key=lambda row: row.status is not ApprovalStatus.PENDING)


def open_workspace_questions(session: Session, workspace_id: str) -> list[Approval]:
    """Every open operator question across a workspace's tickets, newest first."""
    rows = session.exec(
        select(Approval)
        .where(
            Approval.workspace_id == workspace_id,
            Approval.status == ApprovalStatus.PENDING,
            col(Approval.kind).in_([ApprovalKind.OPERATOR_QUESTION, ApprovalKind.BLOCK_DECISION]),
        )
        .order_by(col(Approval.created_at).desc())
    ).all()
    return [row for row in rows if _annotation(row) is not None]


def settled_answer(approval: Approval) -> tuple[str, str]:
    """(outcome, answer) for an answered question; ("", "") while open or ignored.

    An assumption's answer is recorded when it resolves. A blocking question
    resolves through the decision path, which records the pick but not the
    outcome, so it is derived here from the same rule.
    """
    if approval.status not in _ANSWERED:
        return "", ""
    stored = json.loads(approval.response_json or "{}")
    if stored.get("outcome"):
        return str(stored["outcome"]), str(stored.get("answer", ""))
    if approval.status is not ApprovalStatus.APPROVED:
        return "", ""
    picked = stored.get("updated_input", {})
    answer = _answer(approval, picked.get("answers"), str(picked.get("response") or ""))
    return answer.outcome.value, answer.text


def queued_behind(approval: Approval) -> str:
    """The stage an override is waiting on; "" once applied, or when it never waited."""
    if approval.status not in _ANSWERED:
        return ""
    stored = json.loads(approval.response_json or "{}")
    if stored.get(_APPLIED_AT):
        return ""
    return str(stored.get(_QUEUED_BEHIND) or "")


def holds_gate(approval: Approval) -> bool:
    """Whether this open row keeps the gate from passing."""
    if approval.status is not ApprovalStatus.PENDING:
        return False
    if approval.kind is ApprovalKind.BLOCK_DECISION:
        return True
    return (
        approval.kind is ApprovalKind.OPERATOR_QUESTION
        and question_meta(approval).confidence is not QuestionConfidence.HIGH
    )


def gate_holding_questions(session: Session, ticket: Ticket) -> list[Approval]:
    """Open questions the gate waits for: a decision block, or an assumption below high."""
    rows = session.exec(
        select(Approval).where(
            Approval.ticket_id == ticket.id,
            Approval.status == ApprovalStatus.PENDING,
            col(Approval.kind).in_([ApprovalKind.OPERATOR_QUESTION, ApprovalKind.BLOCK_DECISION]),
        )
    ).all()
    return [row for row in rows if holds_gate(row)]


def gate_hold_detail(session: Session, ticket: Ticket) -> str:
    """Why the gate may not pass yet, naming each question; "" when it may.

    Ids first: a long block message is cut inline, and the ids are what the
    operator opens.
    """
    holding = gate_holding_questions(session, ticket)
    if not holding:
        return ""
    ids = ", ".join(row.id for row in holding)
    lines = [f"- {row.id} ({row.stage_key}): {question_text(row) or row.impact}" for row in holding]
    return (
        f"Waiting on {len(holding)} answer(s) in the inbox: {ids}. The gate passes once the "
        "operator answers them.\n" + "\n".join(lines)
    )


def is_gate_stage(stage: WorkflowStageDef) -> bool:
    return stage.stage_type == StageType.GATE


@dataclass(frozen=True)
class _Answer:
    outcome: QuestionOutcome
    text: str


def _answer(
    approval: Approval, answers: dict[str, str | list[str]] | None, response_text: str
) -> _Answer:
    meta = question_meta(approval)
    chosen = with_operator_words(
        chosen_option(approval, answers), response_text, relay_record(approval)
    )
    if not chosen or chosen == meta.default:
        return _Answer(QuestionOutcome.CONFIRMED, meta.default)
    # Words typed beside the default are an override too: confirming would
    # deliver them nowhere. The card labels that submit "Override".
    return _Answer(QuestionOutcome.OVERRIDDEN, chosen)


def _rejection(approval: Approval, response_text: str) -> _Answer:
    """A reject says "not the default"; any words given with it say what instead."""
    said = response_text.strip()
    if said:
        return _Answer(QuestionOutcome.OVERRIDDEN, said)
    return _Answer(
        QuestionOutcome.OVERRIDDEN,
        f"Not '{question_meta(approval).default}'. The operator rejected this default; "
        "do not proceed on it.",
    )


#: What an agent's question is filed as: an inbox row, or a decision block when it stops.
_ASKED_KINDS = frozenset({ApprovalKind.OPERATOR_QUESTION, ApprovalKind.BLOCK_DECISION})


def _refuse_missing_words(
    approval: Approval, answers: dict[str, str | list[str]] | None, response_text: str
) -> None:
    # Only the two kinds an agent's question becomes carry the flag; any other
    # approval's payload is not ours to parse (a permission's can be truncated).
    if approval.kind not in _ASKED_KINDS or response_text.strip():
        return
    meta = _annotation(approval)
    if meta is None:
        return
    chosen = chosen_option(approval, answers)
    if chosen in meta.needs_words:
        raise ValueError(f"'{chosen}' needs your own words: say what, then submit again.")


def refuse_unappliable_answer(
    session: Session,
    approval: Approval,
    *,
    approved: bool,
    answers: dict[str, str | list[str]] | None,
    response_text: str,
) -> None:
    """Raise before the row closes when its answer has nowhere to take effect.

    Only a missing ticket qualifies. Everything else the operator says to a
    question we asked is taken: a reject is an override of the default, an
    override while a stage runs is queued behind it, and an override at the
    rework cap resets the cap (a person deciding the work goes back is what the
    reset is for).

    The one other refusal: an option the agent marked as needing the
    operator's words, picked without any. The card already asks for them; this
    holds every other writer to it.
    """
    if approved:
        _refuse_missing_words(approval, answers, response_text)
    if approval.kind is not ApprovalKind.OPERATOR_QUESTION:
        return
    if approved and _answer(approval, answers, response_text).outcome is (
        QuestionOutcome.CONFIRMED
    ):
        return
    if approval.ticket_id is None or session.get(Ticket, approval.ticket_id) is None:
        raise ValueError("This question's ticket no longer exists; nothing to send back.")


def _record_answer(session: Session, ticket: Ticket, approval: Approval, answer: _Answer) -> None:
    meta = question_meta(approval)
    stored = json.loads(approval.response_json or "{}")
    stored.update({"outcome": answer.outcome.value, "answer": answer.text})
    approval.response_json = json.dumps(stored)
    session.add(approval)
    session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=ArtifactKind.CONTEXT,
            title=f"Operator answer — {approval.stage_key}",
            content_json=json.dumps(
                {
                    "title": f"Operator answer — {approval.stage_key}",
                    "rows": [
                        {"k": "Question", "v": question_text(approval)},
                        {"k": "Agent's default", "v": meta.default},
                        {"k": "Answer", "v": answer.text},
                        {"k": "Outcome", "v": answer.outcome.value},
                        {
                            "k": "Decided at",
                            "v": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        },
                    ],
                }
            ),
        )
    )


#: The last line of every override an agent reads; see `_override_context`.
OVERRIDE_CONFIRMS_NOTHING = (
    "Nothing in the agent's assumption is confirmed, including the parts this answer does "
    "not mention, even if the chosen option was worded as an addition to it ('also…'). Act "
    "only on what the operator said; anything else the assumption decided is open again, so "
    "ask before relying on it."
)


def _override_context(approval: Approval, answer: _Answer) -> str:
    """What the next run of `affects` is told about an override.

    The last line is the guessed-defects trap from blob-sprite-studio-190: an
    agent guessed three defects, offered "Also wrong: proportions" as an option,
    and kept all three guesses when the operator picked it. One was long sleeves
    the operator never wanted, and every later prompt said "keep the long
    sleeves". Not choosing the default confirms nothing in it.
    """
    meta = question_meta(approval)
    return (
        f"The operator overrode an assumption made at '{meta.asked_at_stage}'. "
        f"Question: {question_text(approval)}\n"
        f"The agent assumed: {meta.default}\n"
        f"BINDING DECISION — use this instead: {answer.text}\n"
        "Redo this stage's work where it relied on the assumption.\n"
        f"{OVERRIDE_CONFIRMS_NOTHING}"
    )


def _release_answers_hold(session: Session, orch: StageControl, ticket: Ticket) -> bool:
    """Requeue the gate a ticket was held at once nothing holds it. True if it was."""
    if ticket.block_kind is not BlockKind.ANSWERS or gate_holding_questions(session, ticket):
        return False
    requeue_stage(
        session,
        orch,
        ticket,
        stage_key=ticket.workflow_stage_key,
        reason="Every question the gate was waiting for has an answer.",
        actor="human",
        state=TicketState.IN_PROGRESS,
    )
    return True


def _apply_override(
    session: Session, orch: StageControl, ticket: Ticket, approval: Approval, answer: _Answer
) -> None:
    """Send `affects` back with the answer bound, and mark the override applied."""
    affects = question_meta(approval).affects
    if rework_reroute_count(session, ticket, affects) >= MAX_REWORK_REROUTES:
        forgiven = reset_rework_budget(
            session,
            ticket,
            target_stage=affects,
            reason=f"The operator overrode an assumption at the rework cap: {answer.text}",
        )
        logger.warning(
            "operator override on %s reset '%s' rework budget (%d rounds forgiven, approval %s)",
            ticket.external_id,
            affects,
            forgiven,
            approval.id,
        )
    record_rework_feedback(
        session,
        ticket,
        target_stage=affects,
        from_stage=OVERRIDE_FROM,
        context=_override_context(approval, answer),
    )
    stored = json.loads(approval.response_json or "{}")
    if stored.get(_QUEUED_BEHIND):
        stored[_APPLIED_AT] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        approval.response_json = json.dumps(stored)
        session.add(approval)
        session.commit()
    if ticket.block_kind is BlockKind.ANSWERS and ticket.workflow_stage_key != affects:
        # The gate is BLOCKED in the stage map; left so, the reroute would run
        # back up to a gate that can never start again.
        requeue_stage(
            session,
            orch,
            ticket,
            stage_key=ticket.workflow_stage_key,
            reason="An override sends the work back past the gate's hold for answers.",
            actor="human",
            state=TicketState.IN_PROGRESS,
        )
    requeue_stage(
        session,
        orch,
        ticket,
        stage_key=affects,
        reason=f"The operator overrode an assumption: {answer.text}",
        actor="human",
        state=TicketState.IN_PROGRESS,
    )
    logger.info(
        "operator override on %s sent %s back (approval %s)",
        ticket.external_id,
        affects,
        approval.id,
    )


def _queue_override(
    session: Session, ticket: Ticket, approval: Approval, running: AgentRun
) -> None:
    stored = json.loads(approval.response_json or "{}")
    stored[_QUEUED_BEHIND] = running.stage_key
    approval.response_json = json.dumps(stored)
    session.add(approval)
    session.commit()
    logger.info(
        "operator override on %s queued behind running stage '%s' (approval %s)",
        ticket.external_id,
        running.stage_key,
        approval.id,
    )


def resolve_operator_question(
    session: Session,
    orch: StageControl,
    ticket: Ticket,
    approval: Approval,
    *,
    approved: bool,
    response_text: str = "",
) -> bool:
    """Act on a closed operator question. True when the orchestration should resume.

    Ignore closes it without an answer. A reject overrides the default. An
    override while a stage runs on the ticket is queued behind that run and
    returns False: the running orchestration carries on, and the override is
    applied when the run completes (`apply_queued_overrides`).
    """
    if approval.status is ApprovalStatus.IGNORED:
        return _release_answers_hold(session, orch, ticket)
    if approved:
        stored = json.loads(approval.response_json or "{}").get("updated_input", {})
        answer = _answer(approval, stored.get("answers"), str(stored.get("response") or ""))
    else:
        answer = _rejection(approval, response_text)
    _record_answer(session, ticket, approval, answer)
    session.commit()
    if answer.outcome is QuestionOutcome.CONFIRMED:
        return _release_answers_hold(session, orch, ticket)
    running = find_active_stage_run(session, ticket.id)
    if running is not None:
        _queue_override(session, ticket, approval, running)
        return False
    _apply_override(session, orch, ticket, approval, answer)
    return True


def queued_overrides(session: Session, ticket_id: str | None = None) -> list[Approval]:
    """Overrides recorded while a stage ran and not yet applied, oldest first."""
    query = (
        select(Approval)
        .where(Approval.kind == ApprovalKind.OPERATOR_QUESTION)
        .where(col(Approval.status).in_(_ANSWERED))
        .where(func.json_extract(Approval.response_json, f"$.{_QUEUED_BEHIND}").is_not(None))
        .where(func.json_extract(Approval.response_json, f"$.{_APPLIED_AT}").is_(None))
        .order_by(col(Approval.resolved_at))
    )
    if ticket_id is not None:
        query = query.where(Approval.ticket_id == ticket_id)
    return list(session.exec(query).all())


def apply_queued_overrides(session: Session, orch: StageControl, ticket: Ticket) -> bool:
    """Apply this ticket's queued overrides once no stage runs on it. True if any applied.

    Several queued overrides each go on their stage's rework ledger; the
    earliest affected stage is requeued last, so it is where the cursor lands
    and the later ones run again after it. A ticket closed in the meantime is
    left alone (reopening it would revive what the operator shipped) and said
    out loud.
    """
    pending = queued_overrides(session, ticket.id)
    if not pending or find_active_stage_run(session, ticket.id) is not None:
        return False
    if ticket.state in CLOSED_TICKET_STATES:
        logger.warning(
            "%s closed as %s with %d queued operator override(s) unapplied: %s",
            ticket.external_id,
            ticket.state.value,
            len(pending),
            ", ".join(row.id for row in pending),
        )
        return False
    _, stages = resolve_ticket_stages(session, ticket)
    order = {stage.key: stage.order for stage in stages}
    pending.sort(key=lambda row: order.get(question_meta(row).affects, 0), reverse=True)
    for approval in pending:
        outcome, text = settled_answer(approval)
        _apply_override(session, orch, ticket, approval, _Answer(QuestionOutcome(outcome), text))
    return True
