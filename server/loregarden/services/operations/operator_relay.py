"""An agent answering an inbox item with the operator's words (`services.operator_relay`)."""

from __future__ import annotations

from typing import Any

from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from loregarden.services.operator_relay import RelayRequest, relay_operator_answer
from loregarden.services.operator_relay_record import WordsSource, relay_record
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session

_LENIENT = ConfigDict(extra="ignore", use_attribute_docstrings=True)


class RelayAnswerCall(BaseModel):
    model_config = _LENIENT

    approval_id: str
    """The inbox item: an operator question's `id`, or any approval's id."""
    approve: bool
    """True to approve, or to give a question the answer below; false to reject."""
    operator_words: str
    """The operator's own words asking for this answer, quoted exactly. Kept on the answer."""
    source: WordsSource = WordsSource.LOREGARDEN_CHAT
    """Where they said it. 'loregarden_chat' (a ticket, Home or branch chat): the words must
    appear in one of their messages since the item was raised. 'outside_loregarden' (a terminal
    session, say): recorded as given and labelled so."""
    answers: dict[str, str | list[str]] = {}
    """For a question: the question text mapped to the chosen option, word for word, or to the
    operator's own answer. Empty for a gate or a permission."""
    response_text: str = ""
    """What goes with the answer: a reason for a reject, the operator's words beside a pick."""
    route_to_stage_key: str = ""
    """For a gate or rework pause: the earlier stage to send the work back to."""
    relayed_by: str = ""
    """Your name for yourself, shown beside the answer ("Baxter", "Claude Code")."""


def _relay(session: Session, call: RelayAnswerCall, _caller: Caller) -> dict[str, Any]:
    approval = relay_operator_answer(
        session,
        RelayRequest(
            approval_id=call.approval_id,
            approve=call.approve,
            operator_words=call.operator_words,
            source=call.source,
            relayed_by=call.relayed_by,
            answers=call.answers or None,
            response_text=call.response_text,
            route_to_stage_key=call.route_to_stage_key.strip(),
        ),
    )
    record = relay_record(approval)
    return {
        "approval_id": approval.id,
        "status": approval.status.value,
        "operator_words": record.operator_words if record else "",
        "found_in_message": record.message_id if record else "",
    }


OPERATOR_RELAY = (
    Operation(
        id=OperationId.APPROVAL_RELAY,
        effect=Effect.WRITE,
        args=RelayAnswerCall,
        handler=_relay,
        unavailable_on={
            Transport.REST: "a person answers on the page itself; this is an agent passing "
            "their words on",
        },
    ),
)
