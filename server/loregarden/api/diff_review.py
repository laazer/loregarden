"""Inline code review comments on ticket git diffs."""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from loregarden.api.diff_comments import (
    DiffCommentCreate,
    DiffCommentSubmit,
    comment_fields,
    new_comment_fields,
    review_message,
    save_comment,
)
from loregarden.db.session import get_session
from loregarden.models.domain import Ticket, TicketDiffComment
from loregarden.services.triage_service import send_triage_message
from sqlmodel import Session, select

router = APIRouter(prefix="/tickets", tags=["diff-review"])


def _serialize(comment: TicketDiffComment) -> dict:
    return {"id": comment.id, "ticket_id": comment.ticket_id, **comment_fields(comment)}


def _get_ticket(session: Session, ticket_id: str) -> Ticket:
    ticket = session.get(Ticket, ticket_id)
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket not found")
    return ticket


@router.get("/{ticket_id}/diff-comments")
def list_diff_comments(ticket_id: str, session: Session = Depends(get_session)) -> dict:
    _get_ticket(session, ticket_id)
    comments = session.exec(
        select(TicketDiffComment)
        .where(TicketDiffComment.ticket_id == ticket_id)
        .order_by(
            TicketDiffComment.file_path, TicketDiffComment.line_index, TicketDiffComment.created_at
        )
    ).all()
    return {
        "ticket_id": ticket_id,
        "comments": [_serialize(c) for c in comments],
        "total": len(comments),
    }


@router.post("/{ticket_id}/diff-comments")
def add_diff_comment(
    ticket_id: str,
    body: DiffCommentCreate,
    session: Session = Depends(get_session),
) -> dict:
    _get_ticket(session, ticket_id)
    comment = TicketDiffComment(ticket_id=ticket_id, **new_comment_fields(body))
    return _serialize(save_comment(session, comment))


@router.post("/{ticket_id}/diff-comments/submit-to-agent")
def submit_diff_comments_to_agent(
    ticket_id: str,
    body: DiffCommentSubmit,
    session: Session = Depends(get_session),
) -> dict:
    ticket = _get_ticket(session, ticket_id)
    stmt = select(TicketDiffComment).where(TicketDiffComment.ticket_id == ticket_id)
    if not body.include_resolved:
        stmt = stmt.where(TicketDiffComment.resolved.is_(False))
    comments = session.exec(stmt).all()
    if not comments and not body.instructions.strip():
        raise HTTPException(status_code=400, detail="No review comments to submit")

    message = review_message("## Inline code review", comments, body.instructions)
    triage = send_triage_message(session, ticket, message)

    return {
        "ticket_id": ticket_id,
        "submitted_comments": len(comments),
        "message_preview": message[:500],
        "triage": triage,
        "submitted_at": datetime.now(timezone.utc).isoformat(),
        "submitted_by": body.created_by,
    }
