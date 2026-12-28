"""Record answered agent questions in the chat transcript they belong to.

Baxter's questions do not travel the chat rail. An AskUserQuestion tool call is intercepted
by the permission bridge and becomes an approval the operator answers on a card; the answer
goes back to the CLI process as a tool result. The model therefore keeps its continuity, but
the human-visible transcript never sees the exchange — the chat jumps from the operator's
message to a reply that answers a question nobody can find.

Mirror the resolved exchange into the matching conversation so the transcript reads whole.
This is a record, not a second place to answer: the approval card remains the only way to
respond. Ticket triage writes ``triage_messages``; Home Baxter writes ``baxter_chat_messages``.
"""

from __future__ import annotations

from typing import Any

from loregarden.agents.executors.approval_scope import HOME_CHAT_STAGE_KEY
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    BaxterChatMessage,
    BaxterChatSession,
    TriageMessage,
)
from loregarden.services.runs.run_concurrency import TRIAGE_STAGE_KEY
from sqlmodel import Session, col, select


def _question_texts(tool_input: dict[str, Any]) -> list[tuple[str, str]]:
    """(header, question) for each well-formed question in the payload."""
    pairs: list[tuple[str, str]] = []
    for item in tool_input.get("questions") or []:
        if not isinstance(item, dict):
            continue
        question = str(item.get("question") or "").strip()
        if not question:
            continue
        pairs.append((str(item.get("header") or "").strip(), question))
    return pairs


def format_question_message(tool_input: dict[str, Any]) -> str:
    pairs = _question_texts(tool_input)
    if not pairs:
        return ""
    if len(pairs) == 1:
        return pairs[0][1]
    return "\n".join(f"- {question}" for _, question in pairs)


def format_answer_message(
    tool_input: dict[str, Any],
    answers: dict[str, str | list[str]] | None,
    *,
    response: str = "",
) -> str:
    """The operator's reply, quoting each question so the pairing survives out of context."""
    if response.strip():
        return response.strip()

    answers = answers or {}
    lines: list[str] = []
    for _, question in _question_texts(tool_input):
        answer = answers.get(question)
        if isinstance(answer, list):
            text = ", ".join(str(part).strip() for part in answer if str(part).strip())
        else:
            text = str(answer or "").strip()
        if not text:
            continue
        lines.append(f"- {question}\n  {text}")

    if not lines:
        return ""
    if len(lines) == 1:
        # A single answer needs no question echoed back — the message above it is the question.
        return lines[0].split("\n  ", 1)[1]
    return "\n".join(lines)


def record_triage_question_exchange(
    session: Session,
    approval: Approval,
    tool_input: dict[str, Any],
    *,
    answers: dict[str, str | list[str]] | None,
    response: str = "",
) -> list[TriageMessage]:
    """Append the question and its answer to the ticket's triage chat.

    Only questions raised from the triage conversation itself are recorded; questions a stage
    run asks belong to that run, not to a conversation the operator never had. Returns the
    messages added (empty when this approval is not a recordable triage exchange).
    """
    if approval.kind != ApprovalKind.CLI_QUESTION:
        return []
    if approval.stage_key != TRIAGE_STAGE_KEY:
        return []

    question_text = format_question_message(tool_input)
    answer_text = format_answer_message(tool_input, answers, response=response)
    if not question_text or not answer_text:
        return []

    messages = [
        TriageMessage(
            ticket_id=approval.ticket_id,
            role="assistant",
            content=question_text,
            run_id=approval.run_id,
        ),
        TriageMessage(
            ticket_id=approval.ticket_id,
            role="user",
            content=answer_text,
            run_id=approval.run_id,
        ),
    ]
    for message in messages:
        session.add(message)
    return messages


def _pending_home_assistant(session: Session, workspace_id: str) -> BaxterChatMessage | None:
    """The in-flight Home Baxter turn for this workspace, if any.

    Home chat approvals are workspace-scoped (no ticket, no chat_session_id on the
    approval row). The pending assistant message is the durable turn handle, and
    only one Home turn may be in flight per workspace.
    """
    return session.exec(
        select(BaxterChatMessage)
        .join(BaxterChatSession, BaxterChatMessage.session_id == BaxterChatSession.id)
        .where(
            BaxterChatSession.workspace_id == workspace_id,
            BaxterChatMessage.status == "pending",
            BaxterChatMessage.role == "assistant",
        )
        .order_by(col(BaxterChatMessage.created_at).desc())
        .limit(1)
    ).first()


def record_home_chat_question_exchange(
    session: Session,
    approval: Approval,
    tool_input: dict[str, Any],
    *,
    answers: dict[str, str | list[str]] | None,
    response: str = "",
) -> list[BaxterChatMessage]:
    """Append the question and its answer to the Home Baxter thread in flight."""
    if approval.kind != ApprovalKind.CLI_QUESTION:
        return []
    if approval.stage_key != HOME_CHAT_STAGE_KEY:
        return []

    pending = _pending_home_assistant(session, approval.workspace_id)
    if not pending:
        return []

    question_text = format_question_message(tool_input)
    answer_text = format_answer_message(tool_input, answers, response=response)
    if not question_text or not answer_text:
        return []

    messages = [
        BaxterChatMessage(
            session_id=pending.session_id,
            role="assistant",
            content=question_text,
            status="complete",
        ),
        BaxterChatMessage(
            session_id=pending.session_id,
            role="user",
            content=answer_text,
            status="complete",
        ),
    ]
    for message in messages:
        session.add(message)
    return messages
