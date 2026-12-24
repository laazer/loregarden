"""Invariant: a terminal agent run has a non-UNKNOWN usage_status.

Report-only. The 608 historical UNKNOWN rows are left unrepaired (their cause
is unknowable after the fact); the detector only reports rows created at or
after ``since``, so backlog is not re-filed every pass (lg-cycles-one-2849).
"""

from __future__ import annotations

from datetime import date, datetime, timezone

from loregarden.models.domain import AgentRun, InvariantReentry, RunUsageStatus
from loregarden.models.domain.status_groups import TERMINAL_RUN_STATUSES
from loregarden.services.invariants import Invariant, Violation
from sqlmodel import Session, col, or_, select

#: Day after the guard lands. The live server keeps writing UNKNOWN until it
#: restarts on the merged build (same convention as failed_runs_have_a_failure_kind).
_SINCE = date(2026, 12, 2)


def terminal_runs_without_a_usage_status(session: Session) -> list[Violation]:
    """Terminal AgentRun rows whose usage_status is still UNKNOWN (or SQL NULL).

    Bounded by ``created_at >= since`` so the historical 608 are not reported
    every reconcile pass. Entered_at is ``created_at``: that is when the writer
    chose (or failed) to leave the column empty.
    """
    since = datetime(_SINCE.year, _SINCE.month, _SINCE.day, tzinfo=timezone.utc)
    rows = session.exec(
        select(
            AgentRun.id,
            AgentRun.ticket_id,
            AgentRun.created_at,
            AgentRun.run_code,
        )
        .where(col(AgentRun.status).in_(TERMINAL_RUN_STATUSES))
        .where(
            or_(
                AgentRun.usage_status == RunUsageStatus.UNKNOWN,
                col(AgentRun.usage_status).is_(None),
            )
        )
        .where(col(AgentRun.created_at) >= since)
    ).all()
    return [
        Violation(
            subject_id=run_id,
            ticket_id=ticket_id,
            entered_at=created_at,
            detail=(
                f"agent run {run_code} finished as terminal with usage_status UNKNOWN; "
                "open the run, find its writer, and route it through record_usage or "
                "mark_usage_absent"
            ),
        )
        for run_id, ticket_id, created_at, run_code in rows
    ]


TERMINAL_RUNS_HAVE_A_USAGE_STATUS = Invariant(
    name="terminal_runs_have_a_usage_status",
    ticket="lg-cycles-one-2849",
    statement="every terminal agent run has a non-UNKNOWN usage_status",
    detect=terminal_runs_without_a_usage_status,
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=_SINCE,
    prevented_by=(
        "server/tests/test_run_usage_recording.py"
        "::test_every_agent_run_writer_records_or_marks_usage"
    ),
    unrepaired_action=(
        "Open the agent run, find which writer settled it without record_usage or "
        "mark_usage_absent, and route that path through one of those helpers "
        "(or the complete_run NOT_RUN backstop)."
    ),
)
