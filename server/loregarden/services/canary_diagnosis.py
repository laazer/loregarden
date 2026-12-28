"""What a failed canary's tickets would have told a person, kept on its row before they go.

A failed canary used to keep its tickets "for diagnosis", and nobody came: on
2026-12-19 21 canary tickets from four nights sat blocked, with a decision card
ignored for 52 hours. The diagnosis a person needs is small: where the ticket
stopped and why, and what its last runs said. This writes that onto the row
(`WorkspaceCanaryRun.diagnosis`), bounded, so the tickets can be purged the
moment a failure is recorded, and the card and the doctor still say why.

Read from the rows only (the ticket, its block, its runs, its pending cards):
the full block message lives in the ticket's "Stage blocked" error artifact
when `blocking_issues` holds only its opening, so that is read too.
"""

from __future__ import annotations

import json

from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalStatus,
    Artifact,
    RunStatus,
    Ticket,
    WorkspaceCanaryRun,
)
from loregarden.services.canary_purge import canary_tickets
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlmodel import Session, col, select

#: The whole diagnosis. Enough for a block message and three runs' reasons.
MAX_DIAGNOSIS_CHARS = 4000
#: Runs quoted, newest first.
RUNS_QUOTED = 3
#: Any one quoted reason.
_REASON_CHARS = 600
_BLOCK_CHARS = 1500


def _clip(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


class _ResultLine(BaseModel):
    """The one field read from a CLI's stream-json `result` envelope."""

    model_config = ConfigDict(extra="ignore")

    result: str = ""


def _result_text(stdout: str) -> str:
    """The CLI's own last word: a stream-json result's `result`, or the last line."""
    last = next((line for line in reversed(stdout.splitlines()) if line.strip()), "")
    try:
        return _ResultLine.model_validate_json(last).result or last
    except (
        ValidationError
    ):  # silent-ok: not a result envelope is an ordinary last line, quoted as it is
        return last


def _block_message(session: Session, ticket: Ticket) -> str:
    """The ticket's full block message: the newest "Stage blocked" artifact, else `blocking_issues`."""
    artifact = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id, col(Artifact.title).startswith("Stage blocked"))
        .order_by(col(Artifact.created_at).desc())
    ).first()
    if artifact is not None:
        try:
            message = json.loads(artifact.content_json or "{}").get("message", "")
        except ValueError:  # silent-ok: an unreadable artifact falls back to blocking_issues below
            message = ""
        if message:
            return message
    return ticket.blocking_issues or ""


def _run_line(run: AgentRun) -> str:
    kind = f" ({run.failure_kind.value})" if run.failure_kind else ""
    tokens = (
        f"{(run.input_tokens or 0) + (run.output_tokens or 0):,} tokens"
        if run.input_tokens is not None or run.output_tokens is not None
        else "tokens unmeasured"
    )
    said = run.stderr if run.status is RunStatus.FAILED else _result_text(run.stdout or "")
    return (
        f"- {run.run_code} `{run.stage_key}` {run.agent_id}/{run.model or '?'}: "
        f"{run.status.value}{kind}, {tokens}. {_clip(said, _REASON_CHARS)}"
    )


def capture_diagnosis(session: Session, run: WorkspaceCanaryRun) -> str:
    """The bounded diagnosis of ``run`` from its tickets, or "" when it has none."""
    tickets = canary_tickets(session, run)
    if not tickets:
        return ""
    lines: list[str] = []
    feature = next((t for t in tickets if t.id == run.canary_ticket_id), None)
    if feature is not None:
        status = feature.workflow_stage_status.value if feature.workflow_stage_status else "?"
        lines.append(
            f"Ticket {feature.external_id}: {feature.state.value} at "
            f"`{feature.workflow_stage_key}` ({status})."
        )
        block = _block_message(session, feature)
        if block:
            lines.append(f"Block: {_clip(block, _BLOCK_CHARS)}")
    ids = [ticket.id for ticket in tickets]
    runs = session.exec(
        select(AgentRun)
        .where(col(AgentRun.ticket_id).in_(ids))
        .order_by(col(AgentRun.created_at).desc())
        .limit(RUNS_QUOTED)
    ).all()
    if runs:
        lines.append(f"Last {len(runs)} run(s), newest first:")
        lines.extend(_run_line(agent_run) for agent_run in runs)
    pending = session.exec(
        select(Approval.kind, Approval.title).where(
            col(Approval.ticket_id).in_(ids), Approval.status == ApprovalStatus.PENDING
        )
    ).all()
    if pending:
        cards = "; ".join(f"{kind.value}: {_clip(title, 120)}" for kind, title in pending)
        lines.append(f"Pending cards closed with the purge: {cards}")
    return _clip_lines(lines)


def _clip_lines(lines: list[str]) -> str:
    text = "\n".join(lines)
    return text if len(text) <= MAX_DIAGNOSIS_CHARS else f"{text[: MAX_DIAGNOSIS_CHARS - 1]}…"


__all__ = ["MAX_DIAGNOSIS_CHARS", "capture_diagnosis"]
