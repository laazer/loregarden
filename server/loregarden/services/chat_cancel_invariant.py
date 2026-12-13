"""Invariant: a chat turn cancelled while queued is never started.

A chat turn (ticket triage, branch triage, Home chat) exists as a ``queued`` run
before its background starter runs. A cancel in that window ended the run, and
the starter then set ``running`` whatever the row held and settled the turn over
the cancel (lg-workflow-integrity-3265). The starters now claim ``queued ->
running`` by compare-and-swap and skip a run that is no longer queued.

Read back from the row: a turn whose start was stamped after its cancel request
and that ended in a verdict other than the cancel. A turn the cancel reached
after its starter won the claim is started before it is cancelled, and stays
``cancelled``. Report-only: the verdict is final (`run_state`), and the reply the
turn gave is already in its thread.
"""

from __future__ import annotations

from datetime import date

from loregarden.models.domain import AgentRun, InvariantReentry, RunStatus
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.triage_service import TRIAGE_AGENT_ID
from sqlmodel import Session, col, select


def chat_turns_started_after_their_cancel(session: Session) -> list[Violation]:
    """Chat runs started after a cancel was requested, and settled over it.

    `entered_at` is the start: the moment the cancelled turn was revived.
    """
    rows = session.exec(
        select(AgentRun)
        .where(AgentRun.agent_id == TRIAGE_AGENT_ID)
        .where(col(AgentRun.cancel_requested_at).is_not(None))
        .where(col(AgentRun.started_at) > col(AgentRun.cancel_requested_at))
        .where(col(AgentRun.status).in_([RunStatus.SUCCEEDED, RunStatus.FAILED]))
    ).all()
    return [
        Violation(
            subject_id=run.id,
            ticket_id=run.ticket_id,
            entered_at=run.started_at,
            detail=(
                f"chat run {run.run_code} was cancelled at {run.cancel_requested_at}, "
                f"started at {run.started_at}, and ended {run.status.value}"
            ),
        )
        for run in rows
    ]


CHAT_TURNS_CANCELLED_WHILE_QUEUED_STAY_UNSTARTED = Invariant(
    name="chat_turns_cancelled_while_queued_stay_unstarted",
    ticket="lg-workflow-integrity-3265",
    statement="a chat turn cancelled before its starter ran is never started",
    detect=chat_turns_started_after_their_cancel,
    repair=None,
    unrepaired_action=(
        "Nothing on the row can be undone: its verdict is final and the turn's reply is in "
        "its thread. Read the reply to see whether the turn did work the operator had "
        "cancelled, and revert that work by hand if so."
    ),
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 12),
    prevented_by=(
        "server/tests/test_chat_turn_cancelled_while_queued.py"
        "::test_a_triage_turn_cancelled_while_queued_is_not_started"
    ),
)
