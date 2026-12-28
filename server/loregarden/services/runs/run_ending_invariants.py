"""Invariants about how a run ends: once, and with nothing it held left held."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from loregarden.core.event_bus import event_bus
from loregarden.core.process_boot import booted_at
from loregarden.models.domain import AgentRun, DomainEvent, EventType, InvariantReentry, Ticket
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.status_groups import TERMINAL_RUN_STATUSES
from loregarden.services.integration_merge_budget import INTEGRATION_MERGE_STAGE
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.orchestration_capacity import (
    release_terminal_run_parent,
    terminal_run_parents,
)
from loregarden.services.runs.run_finality import (
    LATE_COMPLETION_NOTE,
    completions,
    note_overwritten_runs,
    overwritten_runs,
)
from loregarden.services.runs.run_log_stream import finalize_run_log_artifact
from loregarden.services.triage_service import TRIAGE_AGENT_ID
from sqlalchemy import func
from sqlmodel import Session, col, select


def _stranded_run_parents(session: Session) -> list[Violation]:
    """Standing host leases whose orchestration is over.

    A run-scoped parent lease is the longest-lived claim on this machine — a run
    averages 17 minutes and the tail is 116 — so "held by a run that has
    finished" has a real window to enter. `entered_at` is the lease's grant
    time, which is the earliest this could have become true for that row.
    """
    return [
        Violation(
            subject_id=lease.id,
            ticket_id=lease.ticket_id,
            entered_at=lease.granted_at,
            detail=(
                f"{lease.holder_label} still holds {lease.cpus:g} cpus / "
                f"{lease.memory_mb} MB for an orchestration that has ended"
            ),
        )
        for lease in terminal_run_parents(session)
    ]


def _release_stranded_run_parents(session: Session, violations: Sequence[Violation]) -> int:
    return sum(
        1 for violation in violations if release_terminal_run_parent(session, violation.subject_id)
    )


RUN_PARENTS_END_WITH_THEIR_RUN = Invariant(
    name="run_parents_end_with_their_run",
    ticket="lg-machine-resource-1923",
    statement="no host capacity lease is held for an orchestration run that has ended",
    detect=_stranded_run_parents,
    repair=_release_stranded_run_parents,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 11, 2),
    expected_because=(
        "`BuiltinOrchestrator.execute()`'s one `finally` makes this unreachable through the "
        "driver, but a SIGKILL of the server skips every `finally` there is — the world "
        "entering the state legitimately rather than a writer failing to guard it"
    ),
    # Set even though EXPECTED does not require it: the guard is real and this is
    # the test that proves it, across every exit from execute().
    prevented_by=(
        "server/tests/test_orchestration_capacity.py"
        "::test_no_park_leaves_a_held_parent_after_execute_returns"
    ),
)


def _overwritten_runs(session: Session) -> list[Violation]:
    """`entered_at` is the second completion: the moment the first verdict was lost."""
    violations = []
    for run in overwritten_runs(session):
        events = completions(session, run.id)
        violations.append(
            Violation(
                subject_id=run.id,
                ticket_id=run.ticket_id,
                entered_at=events[1].created_at if len(events) > 1 else None,
                detail=f"{run.run_code} completed {len(events)} times; the row shows the last "
                f"({run.status.value})",
            )
        )
    return violations


def _note_overwritten_runs(session: Session, violations: Sequence[Violation]) -> int:
    return note_overwritten_runs(session, [violation.subject_id for violation in violations])


RUNS_COMPLETE_ONCE = Invariant(
    name="runs_complete_once",
    ticket="lg-run-durability-2093",
    statement="no agent run is completed after it already has a final status",
    detect=_overwritten_runs,
    repair=_note_overwritten_runs,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 4),
    prevented_by=(
        "server/tests/test_run_finality.py"
        "::test_a_late_completion_leaves_the_verdict_and_publishes_nothing"
    ),
)


def _ended_before_their_completion(session: Session) -> list[Violation]:
    """Runs whose only completion `complete_run` refused: something ended them first.

    A refused completion is noted on the run's stderr (`refuse_late_completion`).
    Beside a completion event it is a second report, which `runs_complete_once`
    covers; with none, whatever ended the run skipped the completion tail
    (workflow routing, evidence, the event). `entered_at` is the run's end.
    """
    completed = select(DomainEvent.run_id).where(
        DomainEvent.type == EventType.AGENT_RUN_COMPLETED,
        col(DomainEvent.run_id).is_not(None),
    )
    rows = session.exec(
        select(AgentRun)
        .where(col(AgentRun.stderr).contains(LATE_COMPLETION_NOTE))
        .where(col(AgentRun.id).not_in(completed))
    ).all()
    return [
        Violation(
            subject_id=run.id,
            ticket_id=run.ticket_id,
            entered_at=run.finished_at,
            detail=(
                f"{run.run_code} ended {run.status.value} outside complete_run, which then "
                "refused its completion; no completion event or tail ran for it"
            ),
        )
        for run in rows
    ]


RUNS_END_THROUGH_THEIR_COMPLETION = Invariant(
    name="runs_end_through_their_completion",
    ticket="lg-workflow-integrity-3266",
    statement="no run's only completion is one complete_run refused",
    detect=_ended_before_their_completion,
    repair=None,
    unrepaired_action=(
        "The run's verdict stands but its stage never heard it: requeue the ticket's stage "
        "(loregarden_requeue_ticket) so the workflow routes from a fresh run. A slot it held "
        "is reclaimed by every_busy_lane_has_an_occupant."
    ),
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 12),
    prevented_by=(
        "server/tests/test_permission_bridge_completion.py"
        "::test_a_rejected_permission_completes_its_run_once"
    ),
)


def _completed_run_ids():
    return select(DomainEvent.run_id).where(
        DomainEvent.type == EventType.AGENT_RUN_COMPLETED,
        col(DomainEvent.run_id).is_not(None),
    )


def _unrecorded_completions(session: Session) -> list[AgentRun]:
    """Final workflow runs that ended in an earlier process and never got their tail's record.

    Only runs that ended before this process booted: a tail runs in the process
    that claimed the run, so one claimed since boot may still be finishing (its
    git hooks take minutes) and publishing here would complete it twice. A process
    that never marked its boot (the CLI, a test) reports nothing, as
    `orphaned_orchestrations` does.

    Not these, which `complete_run_tail` never records by design: a run with no
    ticket (the tail returns before the event), a chat turn (`agent_id` triage:
    ticket, branch and home chat settle outside `complete_run`), an
    integration-merge turn (its lane settles the row itself), an asked turn
    (`asked_by_run_id`), and a run whose completion `complete_run` refused late,
    which `runs_end_through_their_completion` leaves for a person.
    """
    boot = booted_at()
    if boot is None:
        return []
    ended = func.coalesce(AgentRun.finished_at, AgentRun.created_at)
    return list(
        session.exec(
            select(AgentRun)
            .where(col(AgentRun.status).in_(list(TERMINAL_RUN_STATUSES)))
            .where(col(AgentRun.ticket_id).is_not(None))
            .where(AgentRun.agent_id != TRIAGE_AGENT_ID)
            .where(AgentRun.stage_key != INTEGRATION_MERGE_STAGE)
            .where(AgentRun.asked_by_run_id == "")
            .where(~col(AgentRun.stderr).contains(LATE_COMPLETION_NOTE))
            .where(col(AgentRun.id).not_in(_completed_run_ids()))
            .where(ended < boot)
        ).all()
    )


def _unrecorded_completion_violations(session: Session) -> list[Violation]:
    """`entered_at` is the run's end: the tail died after it."""
    return [
        Violation(
            subject_id=run.id,
            ticket_id=run.ticket_id,
            entered_at=run.finished_at,
            detail=(
                f"{run.run_code} ({run.agent_id}/{run.stage_key}) ended {run.status.value} "
                "with no AgentRunCompleted: its completion tail never finished"
            ),
        )
        for run in _unrecorded_completions(session)
    ]


def record_unrecorded_completions(session: Session, violations: Sequence[Violation]) -> int:
    """Finalize each run's log, then publish its completion, dated when it ended.

    In the tail's own order (`complete_run_tail` finalizes before it publishes),
    so a recorded event always means a finalized log. The finalization is
    idempotent (`RunLogStreamer.finalize` writes its terminal line once). The
    event carries `recovered_at`, so the record says it was written late.
    """
    still = {run.id: run for run in _unrecorded_completions(session)}
    recorded = 0
    for violation in violations:
        run = still.get(violation.subject_id)
        if run is None:
            continue
        ticket = session.get(Ticket, run.ticket_id)
        finalize_run_log_artifact(run, status=run.status, stderr=run.stderr or "")
        event = event_bus.add(
            session,
            EventType.AGENT_RUN_COMPLETED,
            workspace_id=ticket.workspace_id if ticket else run.workspace_id,
            ticket_id=run.ticket_id,
            run_id=run.id,
            payload={"status": run.status.value, "recovered_at": utcnow().isoformat()},
        )
        event.created_at = run.finished_at or event.created_at
        session.add(event)
        session.commit()
        recorded += 1
    return recorded


FINAL_RUNS_RECORD_THEIR_COMPLETION = Invariant(
    name="final_runs_record_their_completion",
    ticket="lg-workflow-integrity-3273",
    statement=(
        "no workflow run that ended before this process booted lacks its AgentRunCompleted "
        "event and its finalized run log"
    ),
    detect=_unrecorded_completion_violations,
    repair=record_unrecorded_completions,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 12),
    expected_because=(
        "`complete_run` commits the run's final status before its tail, and must: the tail "
        "commits a succeeded run's worktree through git hooks that take minutes, and no "
        "write lock may be held across them. A process killed in between enters this state "
        "legitimately (run_691cd4, 2026-11-11)"
    ),
    prevented_by=(
        "server/tests/test_crashpoints_run_completion.py"
        "::test_a_crash_before_any_completion_write_still_records_the_run_once"
    ),
)
