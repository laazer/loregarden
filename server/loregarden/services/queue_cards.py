"""What the board shows for an occupied slot.

Two card shapes, one per occupant kind: a lane running a whole ticket, and a
single-stage run. Split out of `parallel_queue` by size; `_occupant_card`
there picks which to build and layers the repair hold on top.
"""

from __future__ import annotations

from loregarden.models.domain import AgentRun, OrchestrationRun
from loregarden.models.domain.enums import comparable_utc
from sqlmodel import Session, col, select


def _stamp(run: AgentRun) -> str | None:
    """A run's liveness stamp as an ISO instant, or None if never renewed.

    Normalised through `comparable_utc` because the column reads back **naive**
    from SQLite (`enums.utcnow`: the `DateTime` type drops tzinfo on write), and
    a bare `isoformat()` of that is `"2026-11-27T11:59:30"` — an ISO date-time
    with no offset, which ECMA-262 tells a browser to read as *local* time. The
    Floor's `livenessAt` then shifts every age by the operator's own offset, so
    east of UTC a run that renewed seconds ago renders stale and west of it a
    run quiet for hours renders live. Same convention as every other server
    reader of this column (`run_concurrency._as_utc`, `run_lease`).
    """
    return comparable_utc(run.last_seen_at).isoformat() if run.last_seen_at else None


def orchestration_card(session: Session, orchestration_run_id: str) -> dict | None:
    """A lane's card: the ticket it is running, described by its live stage.

    The status is the *lane's*, not the stage's. A ticket's pipeline spans
    many agent runs and the lane keeps holding the slot between them, so
    reporting whichever run finished last would have the card read
    "succeeded" while the ticket is still going.
    """
    orch_run = session.get(OrchestrationRun, orchestration_run_id)
    if not orch_run:
        return None

    run = session.exec(
        select(AgentRun)
        .where(AgentRun.orchestration_run_id == orchestration_run_id)
        .order_by(col(AgentRun.started_at).desc())
    ).first()
    return {
        "run_id": run.id if run else "",
        "orchestration_run_id": orch_run.id,
        "ticket_id": orch_run.ticket_id,
        # The pool is shared, so which workspace a card belongs to has to
        # travel with the card.
        "workspace_id": orch_run.workspace_id,
        "agent_id": run.agent_id if run else "",
        "stage_key": run.stage_key if run else orch_run.current_stage_key,
        "status": orch_run.status.value,
        # The stamp of the run this card *names*, not the lane's newest: a card
        # reporting one run's id beside another's liveness contradicts itself.
        # A lane claimed but not yet dispatched has no `AgentRun` at all, which
        # is `None` rather than an error.
        "last_seen_at": _stamp(run) if run else None,
    }


def run_card(run: AgentRun) -> dict:
    """A single-stage run's card."""
    return {
        "run_id": run.id,
        "orchestration_run_id": run.orchestration_run_id or "",
        "ticket_id": run.ticket_id,
        "workspace_id": run.workspace_id,
        "agent_id": run.agent_id,
        "stage_key": run.stage_key,
        "status": run.status.value,
        # Never coalesced to `assigned_at`, `now` or "": null means the feed has
        # no reading, which the Floor renders as *unknown* rather than as a
        # stale or idle run (2 of 561 live runs carry no stamp).
        "last_seen_at": _stamp(run),
    }
