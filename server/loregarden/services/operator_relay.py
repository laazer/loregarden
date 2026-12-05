"""An agent answers an inbox item for the operator, carrying the operator's own words.

The inbox was a person's alone (`ui_action_catalog` keeps the page's button
`human_only`), so an operator who told the ticket chat "reject it, the sleeves
should be short" got an agent that could only stage a card for them to press.
This lets the agent press it, for any kind of item, on one condition: it hands
over the words the operator said, and they are kept on the answer.

Where the words came from decides what the server checks:

- ``loregarden_chat`` — the operator typed them in a Loregarden chat (a ticket's
  triage thread, Home, a branch thread). They must appear in one of the
  operator's messages posted since the item was raised, or the answer is refused.
- ``outside_loregarden`` — the operator said them somewhere Loregarden cannot
  read, such as a terminal Claude session. Recorded as given, and labelled so in
  the inbox history.

Pipeline stage runs are never offered this (`ORCHESTRATED_DENIED_MCP_TOOLS`): a
stage is not talking to the operator, and must not sign off its own gate. That
denial, and the source a caller names, are guardrails rather than a security
boundary, for the reason `ORCHESTRATED_DENIED_MCP_TOOLS` gives (lg-workflow-integrity-584):
an MCP caller's identity is a claim. The words are what make the answer the
operator's, which is why they are required and kept.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from loregarden.models.domain import (
    Approval,
    ApprovalStatus,
    BaxterChatMessage,
    BranchTriageMessage,
    TriageMessage,
)
from loregarden.services.intervention_guard import guard_resolved_approval
from loregarden.services.operator_relay_record import (
    RELAY_KEY,
    RESOLVED_BY_RELAY,
    RelayRecord,
    WordsSource,
)
from loregarden.services.orchestration import ApprovalService
from sqlmodel import Session, col, select

_USER = "user"
_SPACE = re.compile(r"\s+")


@dataclass(frozen=True)
class RelayRequest:
    approval_id: str
    approve: bool
    operator_words: str
    source: WordsSource
    relayed_by: str
    answers: dict[str, str | list[str]] | None = None
    response_text: str = ""
    route_to_stage_key: str = ""


class OperatorWordsNotFound(ValueError):
    """The words were said to come from a Loregarden chat, and no operator message has them."""


def _normalized(text: str) -> str:
    return _SPACE.sub(" ", text).strip().casefold()


def find_operator_message(session: Session, words: str, since: datetime) -> str:
    """The id of an operator chat message posted since ``since`` that contains ``words``, or "".

    Every chat surface is searched, not only the item's own ticket: an operator
    may answer a ticket's question from Home. Bounded by time, so the search is
    over the messages sent since the question was raised.
    """
    wanted = _normalized(words)
    for table in (TriageMessage, BaxterChatMessage, BranchTriageMessage):
        rows = session.exec(
            select(table.id, table.content)
            .where(table.role == _USER, col(table.created_at) >= since)
            .order_by(col(table.created_at).desc())
        ).all()
        for message_id, content in rows:
            if wanted in _normalized(content):
                return message_id
    return ""


def relay_operator_answer(session: Session, request: RelayRequest) -> Approval:
    """Resolve an inbox item as the operator would, with their words kept on it."""
    words = request.operator_words.strip()
    if not words:
        raise ValueError(
            "operator_words is required: the operator's own words that ask for this answer"
        )
    approval = session.get(Approval, request.approval_id)
    if approval is None:
        raise ValueError("Approval not found")
    if approval.status is not ApprovalStatus.PENDING:
        raise ValueError("Approval already resolved")
    message_id = ""
    if request.source is WordsSource.LOREGARDEN_CHAT:
        message_id = find_operator_message(session, words, approval.created_at)
        if not message_id:
            raise OperatorWordsNotFound(
                "No operator chat message since this item was raised contains those words. "
                "Quote the operator exactly, or ask them to say it in the chat; if they said "
                "it outside Loregarden, pass source='outside_loregarden'."
            )
    record = RelayRecord(
        operator_words=words,
        source=request.source,
        relayed_by=request.relayed_by.strip() or "an agent",
        message_id=message_id,
    )
    resolved = ApprovalService(session).resolve(
        approval.id,
        approved=request.approve,
        answers=request.answers,
        response_text=request.response_text,
        route_to_stage_key=request.route_to_stage_key,
        resolved_by=RESOLVED_BY_RELAY,
        response_extra={RELAY_KEY: record.model_dump(mode="json")},
    )
    # The operator's own answer, so a control-plane cause ends in its guard.
    guard_resolved_approval(session, resolved)
    return resolved
