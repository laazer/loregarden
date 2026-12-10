"""How a CLI approval card was answered, read by the process waiting on it.

`permission_bridge` polls this while its agent waits on a person. Split out of
that module, which sits at the size cap.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from loregarden.agents.executors.stream_json import parse_stored_tool_input
from loregarden.db.session import engine
from loregarden.models.domain import Approval, ApprovalKind, ApprovalStatus
from loregarden.services.approval_ignore import denial_message
from loregarden.services.runs.run_approvals import RUN_ENDED
from pydantic import BaseModel
from sqlmodel import Session


@dataclass
class ApprovalResolution:
    approved: bool
    updated_input: dict[str, Any] | None = None
    message: str = ""
    #: Closed because another writer ended the run (`run_approvals`), not by a person.
    run_ended: bool = False


class _StoredResponse(BaseModel):
    """`Approval.response_json` as `approval_answers` writes it."""

    updated_input: dict[str, Any] | None = None


def poll_approval_resolution(approval_id: str) -> ApprovalResolution | None:
    """Return approval outcome when resolved; None while still pending."""
    with Session(engine) as session:
        approval = session.get(Approval, approval_id)
        if not approval:
            raise ValueError(f"Approval not found: {approval_id}")
        if approval.status == ApprovalStatus.APPROVED:
            stored = _StoredResponse.model_validate_json(approval.response_json or "{}")
            updated_input = stored.updated_input
            if updated_input is None and approval.kind == ApprovalKind.CLI_PERMISSION:
                updated_input = parse_stored_tool_input(approval.tool_input_json)
            return ApprovalResolution(approved=True, updated_input=updated_input)
        if approval.status in (ApprovalStatus.REJECTED, ApprovalStatus.IGNORED):
            # Ignored is a denial too: left as "pending", the agent would poll
            # out its timeout for an answer nobody can give any more.
            return ApprovalResolution(
                approved=False,
                message=denial_message(approval),
                run_ended=approval.resolved_by == RUN_ENDED,
            )
    return None
