"""Re-anchoring one document, as an operation.

Written twice before this: `mcp.document_tools.reanchor_document_tool` built
its own JSON and `api.tickets.reanchor_ticket_document` built another, both
calling `services.document_anchors.reanchor.reanchor` directly. One operation
now runs it for both transports; only the reply shape differs; per
`document_anchors.freshness.as_wire`'s own note, the wire shape has one
spelling and this is where it is used from the MCP side too.

The REST route still resolves the artifact against its path's `ticket_id`
itself (`api.tickets.reanchor_ticket_document`) before calling this, the same
way `api.github_issues._ticket` resolves a ticket before its operation runs:
that 404 is about the path, not the re-anchor, and the MCP tool has no
ticket_id to check it against.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from loregarden.services.document_anchors import freshness
from loregarden.services.document_anchors.reanchor import reanchor
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session


class DocumentReanchorArgs(BaseModel):
    """What a re-anchor call carries. The anchor set itself is never an
    argument: it is derived from the document's own citations (AC4)."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    artifact_id: str
    """The one document version to re-anchor."""
    reason: str = ""
    """Why it is being re-anchored when its body has not changed, e.g.
    'formatting-only'. Stored with who and when: the witness is that a person
    said something and it is on the record."""
    foreign_attested: bool = False
    """Attest, for THIS document, that its citations resolving to no file
    tracked here name files in another repository rather than files this
    repository deleted. No check can tell those two apart."""
    actor: str = "operator"
    """Who is attesting, recorded on the anchoring row. Ignored for an
    orchestrated caller, which is recorded as the agent run it is (`_actor`):
    the row's `anchored_by` answers "who said so", and an argument the caller
    chooses cannot answer that about the caller."""


@dataclass(frozen=True)
class ReanchorResult:
    artifact_id: str
    status: freshness.AnchorStatus


def _actor(args: DocumentReanchorArgs, caller: Caller) -> str:
    """Who to record as having re-anchored, from the CALLER and not its argument.

    `anchored_by` and `foreign_attested_by` are the record of who stood behind
    the stamp, and an orchestrated pipeline agent passing `actor="operator"`
    would write a person's name against its own re-anchor — the mass form of
    which is a corpus whose attribution says a human read every document.
    `foreign_attested` is refused to an orchestrated caller outright
    (`ORCHESTRATED_DENIED_MCP_ARGUMENTS`); this closes the smaller half, so
    that even the re-anchor an agent IS allowed to make is attributed to it.
    """
    if caller.orchestrated:
        return f"agent:{caller.run_id}" if caller.run_id else "agent"
    return args.actor


def _reanchor(session: Session, args: DocumentReanchorArgs, caller: Caller) -> ReanchorResult:
    status = reanchor(
        session,
        args.artifact_id,
        repo_root=freshness.repo_root_for_read(),
        reason=args.reason,
        foreign_attested=args.foreign_attested,
        actor=_actor(args, caller),
    )
    return ReanchorResult(artifact_id=args.artifact_id, status=status)


def _mcp_reply(_session: Session, result: ReanchorResult) -> dict[str, Any]:
    status = result.status
    return {
        "ok": True,
        "artifact_id": result.artifact_id,
        "state": status.state.value,
        "anchor_count": status.anchor_count,
        "anchored_at": status.anchored_at.isoformat() if status.anchored_at else None,
        "reason": status.reason,
    }


def _rest_reply(_session: Session, result: ReanchorResult) -> dict[str, Any]:
    return {"artifact_id": result.artifact_id, "freshness": freshness.as_wire(result.status)}


DOCUMENT_REANCHOR_OPERATIONS = (
    Operation(
        id=OperationId.DOCUMENT_REANCHOR,
        effect=Effect.WRITE,
        args=DocumentReanchorArgs,
        handler=_reanchor,
        replies={
            Transport.MCP: _mcp_reply,
            Transport.CLI: _mcp_reply,
            Transport.REST: _rest_reply,
        },
    ),
)
