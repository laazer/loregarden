"""Invariant: a stopped triage turn keeps the stop's record.

A stop (`cancel_triage_turn`) or a restart reap (`fail_interrupted_triage_turns`)
ends a live ticket-triage turn and replies for it in the same transaction:
`stderr` is the reply, `finished_at` the moment before the reply row. The turn's
CLI may still exit afterwards, and its settle used to stamp its own `stderr` and
`finished_at` over the stop's (lg-workflow-integrity-3264); the run then read as
ending minutes after the operator was told it had stopped.

Scoped to ticket triage, the one chat surface whose stop leaves a row this can be
read back from: branch triage and Home chat settle the stop onto the turn's own
pending assistant row, which a late settle on branch triage overwrote, and Home
chat's double settle (`agent_turn_runner`, then its own) moved `finished_at` by
milliseconds with nothing recording the first value.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime

from loregarden.models.domain import AgentRun, InvariantReentry, TriageMessage
from loregarden.services.interruption_messages import RESTART_INTERRUPTION_MARKER
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.triage_run_service import CANCELLED_TURN_MESSAGE
from loregarden.services.triage_service import TRIAGE_AGENT_ID
from sqlalchemy import or_
from sqlmodel import Session, col, select


def _naive(moment: datetime) -> datetime:
    """Stored naive UTC (`utcnow`); an instance a writer just stamped may be aware."""
    return moment.replace(tzinfo=None)


def _rewritten_stops(session: Session) -> list[tuple[AgentRun, TriageMessage]]:
    rows = session.exec(
        select(AgentRun, TriageMessage)
        .join(TriageMessage, col(TriageMessage.run_id) == col(AgentRun.id))
        .where(AgentRun.agent_id == TRIAGE_AGENT_ID)
        .where(TriageMessage.role == "assistant")
        .where(
            or_(
                col(TriageMessage.content) == CANCELLED_TURN_MESSAGE,
                col(TriageMessage.content).contains(RESTART_INTERRUPTION_MARKER),
            )
        )
    ).all()
    return [
        (run, reply)
        for run, reply in rows
        if (run.finished_at is not None and _naive(run.finished_at) > _naive(reply.created_at))
        or not (run.stderr or "").startswith(reply.content[:4000])
    ]


def stopped_triage_turns_rewritten(session: Session) -> list[Violation]:
    """Stopped triage runs whose `stderr` or `finished_at` is not the stop's.

    `entered_at` is the rewritten `finished_at`: when the late settle wrote it.
    """
    return [
        Violation(
            subject_id=run.id,
            ticket_id=run.ticket_id,
            entered_at=run.finished_at,
            detail=(
                f"triage run {run.run_code} was stopped at {reply.created_at} but reads "
                f"finished at {run.finished_at} with stderr {(run.stderr or '')[:80]!r}"
            ),
        )
        for run, reply in _rewritten_stops(session)
    ]


def restore_stopped_triage_turns(session: Session, violations: Sequence[Violation]) -> int:
    """Put the stop's `stderr` and time back. Leaves the status: `run_state` owns it.

    The stop wrote `finished_at` just before its reply row in one transaction,
    so the reply's `created_at` is the stop's time to within that transaction.
    """
    wanted = {violation.subject_id for violation in violations}
    repaired = 0
    for run, reply in _rewritten_stops(session):
        if run.id not in wanted:
            continue
        run.stderr = reply.content[:4000]
        run.finished_at = reply.created_at
        session.add(run)
        repaired += 1
    session.commit()
    return repaired


STOPPED_TRIAGE_TURNS_KEEP_THE_STOP = Invariant(
    name="stopped_triage_turns_keep_the_stop",
    ticket="lg-workflow-integrity-3264",
    statement="a triage turn a stop or restart ended keeps the stop's stderr and finished_at",
    detect=stopped_triage_turns_rewritten,
    repair=restore_stopped_triage_turns,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 12),
    prevented_by=(
        "server/tests/test_triage_late_settle.py"
        "::test_a_stopped_triage_turn_keeps_its_stop_when_the_cli_exits"
    ),
)
