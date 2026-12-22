"""A transition gate that could not run parks its stage for a retry, not a person.

A gate that never ran graded nothing: its cause is the machine (a capacity line
that stalled, a child lease the parent could not cover, a binary not on PATH, a
command that timed out twice). Until lg-tickets-reach-2977 recovery blocked the
ticket for a person to "fix the environment, then requeue", and a requeue
re-runs the stage's *agent*: eleven such blocks from 2026-11-06 to 11-25, every
one cleared by a full CLI run of a stage that had already passed, and
lg-reference-sources-1912 sat 25 days behind one holding its milestone.

So the stage is parked instead. It stays BLOCKED, as a HARNESS block whose words
say it retries by itself, and `unrun_gate_resume` re-runs only the gate once the
machine is clear: the stage is set DONE again and the builtin driver's owed-gate
check (`owed_gate`) runs the gate before anything else. No agent re-runs.

Each retry is charged to the stage's transient-retry budget (the counter a
stranded stage and a capacity block use), so an environment that stays broken
stops after `max_transient_retries` with a block that says a person is needed.

This module is what the writer (`gate_recovery`) needs: the artifact title, the
block's words and how to recognise them. The resume lives apart because it
reaches the orchestration recovery machinery, which reaches the orchestrator,
which imports `gate_recovery`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from loregarden.core.timestamps import as_utc
from loregarden.models.domain import (
    BlockKind,
    DomainEvent,
    EventType,
    GateOutcome,
    StageStatus,
    Ticket,
    TicketState,
)
from loregarden.services.stages.stage_retry_budget import resolve_stage_retry_budget
from loregarden.services.stages.stage_transient_retry import count_transient_retries
from pydantic import BaseModel
from sqlmodel import Session, col, select

#: Names this retry in the transient-retry ledger.
UNRUN_GATE_RETRY_REASON = "unrun_gate"

#: How long after the gate last could not run before it is tried again, doubled
#: per retry already spent: 10, 20, 40, 80, 160 minutes under the default budget
#: of five, about five hours in all. Long enough for a stalled line to drain or a
#: person to put a tool back on PATH; short enough that nobody waits on a ticket
#: the machine could have carried.
RETRY_BACKOFF = timedelta(minutes=10)

#: The opening words of every block this writes, before and after 2977: the
#: summary the old harness block wrote began the same way, so a block left by
#: either is recognised (lg-reference-sources-1912 carries the old one).
_OPENINGS = ("Gate at '{stage}' could not run", "Gate at '{stage}' timed out twice")


def unrun_gate_artifact_title(stage_key: str) -> str:
    """Title of the error artifact holding what a gate that could not run said.

    Deliberately NOT `gate_failure_artifact_title`: that string is the gate-fix
    budget's counter (`count_gate_fix_attempts`) and what settles an owed gate
    (`owed_gate.gate_settled`). Filed under it, a gate that never ran spent an
    agent retry nobody took, and the retry below would find its gate settled.
    """
    return f"Transition gate could not run — {stage_key}"


@dataclass(frozen=True)
class UnrunGateBudget:
    """How many automatic gate retries this stage has had, of how many."""

    spent: int
    limit: int

    @property
    def exhausted(self) -> bool:
        return self.spent >= self.limit


def unrun_gate_budget(session: Session, ticket: Ticket, stage_key: str) -> UnrunGateBudget:
    return UnrunGateBudget(
        spent=count_transient_retries(session, ticket.id, stage_key),
        limit=resolve_stage_retry_budget(session, ticket).max_transient_retries,
    )


def unrun_gate_summary(stage_key: str, outcome: GateOutcome, budget: UnrunGateBudget) -> str:
    """The block's words: what happened, that it is not the work, what happens next.

    Kept under `BLOCKING_ISSUE_INLINE_LIMIT` for ordinary stage names, so the
    board shows all of it; what the gate reported is on the Timeline tab.
    """
    if outcome is GateOutcome.TIMEOUT:
        happened = f"Gate at '{stage_key}' timed out twice; no verdict, not a finding in this code."
    else:
        happened = (
            f"Gate at '{stage_key}' could not run, so nothing was checked; an environment "
            "fault, not a finding in this code."
        )
    if budget.exhausted:
        fix = "raise its timeout" if outcome is GateOutcome.TIMEOUT else "fix what it reported"
        return (
            f"{happened} Its {budget.limit} automatic retries are spent: {fix} (Timeline "
            "tab), then requeue."
        )
    return (
        f"{happened} It re-runs by itself, with no agent run, once the machine is clear "
        f"(retry {budget.spent + 1} of {budget.limit})."
    )


def is_unrun_gate_block(blocking_issues: str, stage_key: str) -> bool:
    """Whether a ticket's block is a gate at `stage_key` that could not run."""
    return bool(stage_key) and any(
        (blocking_issues or "").startswith(opening.format(stage=stage_key)) for opening in _OPENINGS
    )


class _Verdict(BaseModel):
    from_stage: str = ""
    message: str = ""


@dataclass(frozen=True)
class UnrunGatePark:
    """A stage parked on a gate that could not run, and where its retries stand."""

    ticket: Ticket
    stage_key: str
    budget: UnrunGateBudget
    #: When the gate last could not run, and what it said; from its evaluation.
    last_tried_at: datetime
    cause: str

    @property
    def due_at(self) -> datetime:
        return self.last_tried_at + RETRY_BACKOFF * (2**self.budget.spent)


def _last_verdict(session: Session, ticket: Ticket, stage_key: str) -> tuple[datetime, str]:
    events = session.exec(
        select(DomainEvent)
        .where(DomainEvent.ticket_id == ticket.id, DomainEvent.type == EventType.GATE_EVALUATED)
        .order_by(col(DomainEvent.created_at).desc())
    ).all()
    for event in events:
        verdict = _Verdict.model_validate_json(event.payload_json)
        if verdict.from_stage == stage_key:
            return as_utc(event.created_at), verdict.message
    # No evaluation on record (a writer that never recorded one): the block's
    # own time stands in, so the retry still waits out its backoff from there.
    return as_utc(ticket.updated_at), ""


def parked_unrun_gates(session: Session, *, workspace_id: str = "") -> list[UnrunGatePark]:
    """Every open ticket blocked on a gate that could not run, retries left or not."""
    query = select(Ticket).where(
        Ticket.state == TicketState.BLOCKED,
        Ticket.block_kind == BlockKind.HARNESS,
        Ticket.workflow_stage_status == StageStatus.BLOCKED,
    )
    if workspace_id:
        query = query.where(Ticket.workspace_id == workspace_id)
    parks: list[UnrunGatePark] = []
    for ticket in session.exec(query).all():
        stage_key = ticket.workflow_stage_key
        if not is_unrun_gate_block(ticket.blocking_issues, stage_key):
            continue
        tried_at, cause = _last_verdict(session, ticket, stage_key)
        parks.append(
            UnrunGatePark(
                ticket=ticket,
                stage_key=stage_key,
                budget=unrun_gate_budget(session, ticket, stage_key),
                last_tried_at=tried_at,
                cause=cause,
            )
        )
    return parks
