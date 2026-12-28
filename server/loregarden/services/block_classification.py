"""Classify a block by who can unblock it, and act on the kinds a person need not see.

The control plane wrote most block messages itself — a lease expiry, a reaped
parent, a missing stage report — so it can name those `harness` without
asking anyone. An agent's own `blocked` report says its kind in
`blocked_kind`; when it does not, the message decides between `human_action`
(the same phrase test the inbox already uses) and `work`. A `decision` is not
left as a dead ticket: it becomes an approval carrying the agent's options,
and resolving it records the choice and requeues the ticket itself (749).

Imports nothing from the orchestration modules, so those can import it.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone

from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    Artifact,
    ArtifactKind,
    BlockKind,
    OrchestratorDecision,
    Ticket,
    TicketState,
    UpdateTicketRequest,
)
from loregarden.models.domain.block_kinds import is_block_pointer
from loregarden.models.domain.wait_tables import ParkWait, WaitKind
from loregarden.services import missing_input_decision
from loregarden.services.approval_requests import raise_card
from loregarden.services.capacity.capacity_errors import CAPACITY_UNAVAILABLE_PREFIX
from loregarden.services.decision_fold import fold_question_into_decision, pending_question_restated
from loregarden.services.interruption_messages import (
    DISPATCH_REFUSED_TERMINAL_PARENT_PREFIX,
    INTERRUPTED_RUN_MESSAGE,
    ORCHESTRATION_LEASE_EXPIRED_PREFIX,
    ORPHAN_OF_TERMINAL_ORCH_MESSAGE,
    STRANDED_STAGE_MESSAGE,
    SUPERSEDED_RUN_MESSAGE,
)
from loregarden.services.operation_criteria import (
    OPERATION_DECISION_OPTIONS,
    SPLIT_OPTION,
    keep_operation_criteria,
    pending_operation_criteria,
    split_operation_criteria,
)
from loregarden.services.operator_relay_record import RelayRecord, relay_record
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.requeue import requeue_stage
from loregarden.services.tickets.ticket_stage_control import StageControl
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

#: How a block message asks for a person rather than mentioning one. It was a
#: list of bare substrings ("a human", "an operator", "manually"), and every
#: HUMAN_ACTION card that list ever filed was a mention: "Paused for a human",
#: "block the ticket for a human", "for a human who is not there"
#: (lg-workflow-integrity-914). Each pattern below needs a verb of need or
#: obligation next to the person, or "by hand"/"manually" attached to doing
#: something. Deliberately narrow: a false negative reads as `work`, which is
#: where an unexplained block belongs anyway. `tests/test_human_work_corpus.py`
#: pins the real phrasings on both sides.
_PERSON = r"(?:a |an |the )?(?:human|operator|person)"
HUMAN_WORK_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        # "needs a person to", "requires a human", "need a human decision"
        rf"\b(?:needs?|requires?|waiting (?:on|for)|ask(?:ing)?)\s+{_PERSON}\b",
        # "a human must", "an operator has to", "a human/operator must"
        r"\b(?:a |an |the )?(?:human|operator|person)(?:/operator)?\s+"
        r"(?:must|has to|needs to|should|will have to)\b",
        # "has to be done by hand", "do this manually", "run it manually"
        r"\b(?:done|do (?:this|it)|run (?:this|it)|be (?:done|run|checked|tested))\s+"
        r"(?:in the [\w -]+ )?(?:by hand|manually)\b",
    )
)

#: Openings of the messages the control plane writes for its own failures.
#: Prefixes rather than the constants themselves because several carry a
#: run code or a stage name after the fixed part.
_HARNESS_SIGNATURES = (
    INTERRUPTED_RUN_MESSAGE,
    STRANDED_STAGE_MESSAGE,
    ORPHAN_OF_TERMINAL_ORCH_MESSAGE,
    SUPERSEDED_RUN_MESSAGE,
    DISPATCH_REFUSED_TERMINAL_PARENT_PREFIX,
    ORCHESTRATION_LEASE_EXPIRED_PREFIX,
    "Agent run lease expired",
    "Agent run exited successfully but emitted no parseable",
    "Environment preflight failed",
    "Baxter was interrupted by a server restart",
    "died of an infrastructure failure",
    "Workspace Trust Required",
    "usage limit",
    "hit your session limit",
    "could not examine",
    CAPACITY_UNAVAILABLE_PREFIX,
)

#: What a decision approval is called in the inbox; the same shape a CLI
#: question uses, so the inbox renders the options without a new card.
DECISION_QUESTION_HEADER = "Decision"

#: From this many decisions on one stage, the question also offers to park the
#: ticket. Each answer requeues the stage under a fresh orchestration, so the
#: rework loop cap (`MAX_REWORK_REROUTES`), which counts within one, never sees
#: the repeats: 782 blocked on implement four times, four orchestrations, about
#: 2.3M input tokens a round, and every answer bought another round
#: (lg-milestone-that-929's follow-up).
DECISION_ROUNDS_BEFORE_PARK_OFFER = 3

#: The option that ends the rounds. Chosen, it parks the ticket (owed to a
#: person, not stuck) instead of requeueing the stage.
PARK_OPTION = "Park this ticket: stop running it until a person picks it up"


def looks_like_human_work(message: str) -> bool:
    """Whether a block message asks a person to do something."""
    text = message or ""
    return any(pattern.search(text) for pattern in HUMAN_WORK_PATTERNS)


def is_checkout_conflict(message: str) -> bool:
    """Whether a block is a ticket branch that could not take its target over conflicts.

    The checkout's own words (`worktree_service`, `git_branch`): "could not take
    X before starting", with the conflicted files. Deliberately not the merge
    turn's messages, which name conflicts too: the turn's attempt budget counts
    its failures by kind, and must keep reading them as it does.
    """
    lowered = (message or "").lower()
    return "could not take" in lowered and "before starting" in lowered and "conflict" in lowered


def classify_block_message(message: str) -> BlockKind:
    """The kind a block message alone supports — used when no agent declared one."""
    text = message or ""
    lowered = text.lower()
    if is_checkout_conflict(text):
        return BlockKind.CONFLICT
    if any(sig.lower() in lowered for sig in _HARNESS_SIGNATURES):
        return BlockKind.HARNESS
    if looks_like_human_work(text):
        return BlockKind.HUMAN_ACTION
    return BlockKind.WORK


def _decision_question(stage_key: str, message: str, options: list[str]) -> dict:
    return {
        "questions": [
            {
                "question": message,
                "header": DECISION_QUESTION_HEADER,
                "options": [{"label": option} for option in options],
                "stage_key": stage_key,
            }
        ]
    }


def _decision_rounds(session: Session, ticket: Ticket, stage_key: str) -> int:
    """How many decisions this ticket has already been asked on `stage_key`."""
    return len(
        session.exec(
            select(Approval.id).where(
                Approval.ticket_id == ticket.id,
                Approval.stage_key == stage_key,
                Approval.kind == ApprovalKind.BLOCK_DECISION,
            )
        ).all()
    )


def raise_decision(
    session: Session,
    ticket: Ticket,
    *,
    stage_key: str,
    message: str,
    options: list[str],
    annotations: dict[str, object] | None = None,
) -> Approval:
    """The pending decision on `stage_key`, filed now unless one is already open.

    Public for `operator_questions`, whose blocking questions are this same
    decision raised before the stage reports `blocked`; the report that follows
    finds it open and files nothing twice. `annotations` are stored beside the
    question in `tool_input_json` (an operator question's default and target).

    A stage report's decision (no `annotations`) over a pending operator
    question on the stage offering the same options is the same choice: the
    question becomes this decision rather than a second card (`decision_fold`).
    """
    existing = session.exec(
        select(Approval).where(
            Approval.ticket_id == ticket.id,
            Approval.stage_key == stage_key,
            Approval.kind == ApprovalKind.BLOCK_DECISION,
            Approval.status == ApprovalStatus.PENDING,
        )
    ).first()
    if existing is not None:
        return existing
    restated = (
        pending_question_restated(session, ticket, stage_key, options)
        if annotations is None
        else None
    )
    if restated is not None:
        return fold_question_into_decision(session, restated, message)
    rounds = _decision_rounds(session, ticket, stage_key) + 1
    if rounds >= DECISION_ROUNDS_BEFORE_PARK_OFFER and PARK_OPTION not in options:
        options = [*options, PARK_OPTION]
        message = (
            f"Decision {rounds} on '{stage_key}': each answer so far has started another "
            f"round on this stage.\n\n{message}"
        )
    approval = Approval(
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        kind=ApprovalKind.BLOCK_DECISION,
        title=f"Decision needed — {ticket.title}",
        level="high",
        stage_key=stage_key,
        impact=message,
        tool_input_json=json.dumps(
            {**_decision_question(stage_key, message, options), **(annotations or {})}
        ),
        status=ApprovalStatus.PENDING,
    )
    return raise_card(session, approval, stage_key=stage_key)


def _how_classified(declared: BlockKind | None, kind_as_written: str) -> str:
    if declared:
        return ""
    if kind_as_written:
        return (
            f" (the agent named an unknown kind {kind_as_written!r}; classified from the message)"
        )
    return " (the agent named no kind; classified from the message)"


def record_block(
    session: Session,
    ticket: Ticket,
    *,
    stage_key: str,
    message: str,
    declared: BlockKind | None = None,
    options: list[str] | None = None,
    kind_as_written: str = "",
) -> BlockKind:
    """Stamp the kind on the ticket, say so in the history, and act on it.

    `declared` is the agent's own word from its stage report; without one the
    message decides. A `decision` raises the approval that asks the question.

    Call it through `block_settlement.settle_block`, never directly —
    `test_block_settlement` fails any other caller. Classifying without
    offering the repair turn is what made every block look handled while three
    call sites out of twenty-five offered one, so the two halves are no longer
    separable in practice even though Python cannot say so (802).
    """
    kind = declared or classify_block_message(message)
    ticket.block_kind = kind
    session.add(ticket)
    reason = (
        f"Block on '{stage_key}' classified as {kind.value}"
        + _how_classified(declared, kind_as_written)
        + "."
    )
    record_orchestrator_decision(
        session,
        ticket,
        decision=OrchestratorDecision.CLASSIFIED_BLOCK,
        stage_key=stage_key,
        reason=reason,
        evidence={"block_kind": kind.value, "options": list(options or [])},
    )
    session.commit()
    if kind is BlockKind.DECISION:
        raise_decision(
            session, ticket, stage_key=stage_key, message=message, options=list(options or [])
        )
    return kind


def block_message_for(session: Session, ticket: Ticket) -> str:
    """The block's own words: the inline text, or the artifact it points at."""
    inline = ticket.blocking_issues or ""
    if not is_block_pointer(inline):
        return inline
    artifact = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.ERROR)
        .order_by(Artifact.created_at.desc())
    ).first()
    if artifact is None:
        return inline
    try:
        message = json.loads(artifact.content_json or "{}").get("message")
    except json.JSONDecodeError:
        logger.warning("error artifact %s on %s is unreadable", artifact.id, ticket.external_id)
        return inline
    return str(message or inline)


def chosen_option(approval: Approval, answers: dict[str, str | list[str]] | None) -> str:
    """The option a person picked on a decision approval, as text."""
    question = json.loads(approval.tool_input_json or "{}").get("questions", [{}])[0]
    raw = (answers or {}).get(str(question.get("question") or ""), "")
    if isinstance(raw, list):  # py-org: allow-isinstance — answers are a foreign shape
        raw = ", ".join(str(part) for part in raw if str(part).strip())
    return str(raw or "").strip()


def with_operator_words(choice: str, response_text: str, relay: RelayRecord | None = None) -> str:
    """A person's pick, with whatever they typed beside it.

    The card sends the pick and the typed words separately. Reading `pick or
    words` kept only the pick, so on blob-sprite-studio-190 "Reject — regenerate
    canonical (say what is wrong)" reached the agent with nothing said, and the
    agent guessed the defects itself.

    When an agent relayed the answer (`operator_relay`), the text beside the pick
    is the agent's note, not the operator's: labelling it as their words put an
    agent's paraphrase in the operator's mouth on blob-sprite-studio-192. The
    operator's own words come from the relay record, and the note is named as
    the relaying agent's.
    """
    words = response_text.strip()
    if not words or words == choice:
        return choice or words
    if relay is not None:
        said = f"In the operator's words: {relay.operator_words}"
        if words != relay.operator_words:
            said += f"\nNote from {relay.relayed_by}, who relayed it: {words}"
        return f"{choice}\n{said}" if choice else said
    if not choice:
        return words
    return f"{choice}\nIn the operator's words: {words}"


#: What each way of acting on an answer is called in the history.
_DECISION_OUTCOMES: dict[OrchestratorDecision, str] = {
    OrchestratorDecision.REQUEUED_AFTER_DECISION: "requeued there",
    OrchestratorDecision.PARKED_AFTER_DECISION: "parked the ticket",
    OrchestratorDecision.ADVANCED_AFTER_DECISION: "carried it out and moved the stage on",
    OrchestratorDecision.CLOSED_AFTER_DECISION: "closed the ticket as done",
}


def record_decision_outcome(
    session: Session,
    ticket: Ticket,
    approval: Approval,
    *,
    choice: str,
    decision: OrchestratorDecision = OrchestratorDecision.REQUEUED_AFTER_DECISION,
) -> None:
    """The choice, on the ticket where the next stage will read it."""
    session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=ArtifactKind.CONTEXT,
            title=f"Decision — {approval.stage_key}",
            content_json=json.dumps(
                {
                    "title": f"Decision — {approval.stage_key}",
                    "rows": [
                        {"k": "Question", "v": approval.impact},
                        {"k": "Choice", "v": choice},
                        {
                            "k": "Decided at",
                            "v": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        },
                    ],
                }
            ),
        )
    )
    record_orchestrator_decision(
        session,
        ticket,
        decision=decision,
        stage_key=approval.stage_key,
        reason=(
            f"A person chose '{choice}' for the block on '{approval.stage_key}'; "
            f"{_DECISION_OUTCOMES[decision]}."
        ),
        evidence={"approval_id": approval.id, "choice": choice},
    )
    session.commit()


def _decision_park_wait(approval: Approval) -> ParkWait:
    """The wait a ticket parked at a block decision carries: the block a person still owes."""
    owed = approval.impact.strip() or approval.title.strip()
    return ParkWait(
        kind=WaitKind.PERSON,
        reason=f"A person chose to park it at the block on '{approval.stage_key}': {owed}",
    )


def resolve_block_decision(
    session: Session,
    orch: StageControl,
    ticket: Ticket,
    approval: Approval,
    *,
    approved: bool,
    response_text: str,
) -> bool:
    """Act on a person's answer. True when the stage was requeued and the run
    should resume; False when the block stays (rejected, with their words on it)
    or the person parked the ticket.

    The whole point is that nobody has to requeue by hand afterwards.
    """
    if not approved:
        ticket.blocking_issues = response_text.strip() or approval.impact
        session.add(ticket)
        session.commit()
        return False
    answers = json.loads(approval.response_json or "{}").get("updated_input", {}).get("answers")
    choice = chosen_option(approval, answers) or response_text.strip()
    if choice == PARK_OPTION:
        record_decision_outcome(
            session,
            ticket,
            approval,
            choice=choice,
            decision=OrchestratorDecision.PARKED_AFTER_DECISION,
        )
        orch.update_ticket_manual(
            ticket,
            UpdateTicketRequest(state=TicketState.PARKED, wait=_decision_park_wait(approval)),
        )
        return False
    if choice in OPERATION_DECISION_OPTIONS:
        _settle_operation_criteria(session, orch, ticket, approval, choice=choice)
        return True
    if missing_input_decision.is_missing_input_answer(choice):
        relay = relay_record(approval)
        record_decision_outcome(
            session,
            ticket,
            approval,
            choice=with_operator_words(choice, response_text, relay),
            decision=missing_input_decision.outcome_of(choice),
        )
        # The operator's own words, never a relaying agent's note or the echoed pick.
        words = relay.operator_words if relay is not None else response_text
        return missing_input_decision.carry_out(
            session,
            orch,
            ticket,
            approval,
            choice=choice,
            words="" if words.strip() == choice else words,
        )
    choice = with_operator_words(choice, response_text, relay_record(approval))
    record_decision_outcome(session, ticket, approval, choice=choice)
    requeue_stage(
        session,
        orch,
        ticket,
        stage_key=approval.stage_key,
        reason=f"Decision answered: {choice}",
        actor="workflow",
        state=TicketState.IN_PROGRESS,
    )
    return True


def _settle_operation_criteria(
    session: Session, orch: StageControl, ticket: Ticket, approval: Approval, *, choice: str
) -> None:
    """Carry out the answer to a spec's operation-criteria question, then move on.

    The spec's own work passed; only its criteria were in question. So the
    stage advances as a pass instead of requeueing, which would run the spec
    agent again to reach the same criteria.
    """
    pending = pending_operation_criteria(session, ticket)
    if pending and choice == SPLIT_OPTION:
        split_operation_criteria(session, ticket, pending)
    elif pending:
        keep_operation_criteria(session, ticket, pending)
    record_decision_outcome(
        session,
        ticket,
        approval,
        choice=choice,
        decision=OrchestratorDecision.ADVANCED_AFTER_DECISION,
    )
    # `auto_state`: the person chose how to settle the criteria, not the ticket's
    # state. Naming a state through the manual path pins it (`state_locked`), and
    # a pinned state reads to the rollup, the lane's repair hold and the
    # autopilot as an operator's decision that nothing may override, so a ticket
    # answered this way could never be repaired or retried again.
    orch.update_ticket_manual(
        ticket, UpdateTicketRequest(state=TicketState.IN_PROGRESS, auto_state=True)
    )
    orch.route_workflow_stage(ticket, from_stage_key=approval.stage_key, outcome="pass")
