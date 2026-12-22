"""Inline review comments on a diff, shared by the ticket and branch-triage routes.

A ticket's diff (`diff_review`) and a branch's diff (`branch_triage`) take the same
comment, show it the same way and hand it to an agent as the same message; only
what the comment is anchored to (a ticket, or a workspace and branch) differs.
"""

from collections.abc import Sequence
from typing import Any, TypeVar

from loregarden.models.domain import BranchDiffComment, TicketDiffComment
from pydantic import BaseModel, Field
from sqlmodel import Session

DiffComment = TicketDiffComment | BranchDiffComment
_Comment = TypeVar("_Comment", TicketDiffComment, BranchDiffComment)


class DiffCommentCreate(BaseModel):
    file_path: str
    line_index: int = Field(ge=0)
    line_kind: str = "c"
    content: str = Field(min_length=1)
    created_by: str = "reviewer"


class DiffCommentSubmit(BaseModel):
    instructions: str = ""
    created_by: str = "reviewer"
    include_resolved: bool = False


def comment_fields(comment: DiffComment) -> dict[str, Any]:
    """The comment itself, without its anchor; each route adds its own anchor keys."""
    return {
        "file_path": comment.file_path,
        "line_index": comment.line_index,
        "line_kind": comment.line_kind,
        "content": comment.content,
        "resolved": comment.resolved,
        "created_at": comment.created_at.isoformat(),
        "created_by": comment.created_by,
        "updated_at": comment.updated_at.isoformat(),
    }


def new_comment_fields(body: DiffCommentCreate) -> dict[str, Any]:
    """The columns a new comment takes from the request, content trimmed."""
    return {
        "file_path": body.file_path,
        "line_index": body.line_index,
        "line_kind": body.line_kind,
        "content": body.content.strip(),
        "created_by": body.created_by,
    }


def save_comment(session: Session, comment: _Comment) -> _Comment:
    """Commit the comment and reload it, so the response carries its stored timestamps."""
    session.add(comment)
    session.commit()
    session.refresh(comment)
    return comment


def review_message(heading: str, comments: Sequence[DiffComment], instructions: str) -> str:
    """The review an agent receives: comments grouped by file, in line order, then
    any free-text instructions."""
    lines: list[str] = [heading]
    by_file: dict[str, list[DiffComment]] = {}
    for comment in comments:
        by_file.setdefault(comment.file_path, []).append(comment)

    for file_path, file_comments in sorted(by_file.items()):
        lines.append(f"\n### {file_path}")
        for comment in sorted(file_comments, key=lambda c: c.line_index):
            kind = comment.line_kind
            prefix = "+" if kind == "a" else "−" if kind == "d" else " "
            lines.append(f"- Line {comment.line_index + 1} ({prefix}): {comment.content}")

    if instructions.strip():
        lines.append(f"\n## Additional instructions\n{instructions.strip()}")
    return "\n".join(lines)
