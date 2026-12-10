"""Invariants: a failure from before the agent started is never the work's.

lg-workflow-integrity-3044. The executor refuses some runs before any agent is
spawned (`run_failure.PRE_SPAWN_FAILURE_PREFIXES`), and two of those texts were
classified WORK, so their runs said `failure_kind=work`. Separately, block
settlement read a failed run's text again with the block classifier alone, which
does not know the run-only signatures, so a HARNESS or CONFLICT run became a WORK
block and was offered a repair turn that could not start either.

Kept apart from `run_failure` (the guard) for the reason
`run_failure_invariant` is: the invariant machinery reaches the orchestrator,
which imports the guard.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import (
    AgentRun,
    BlockKind,
    InvariantReentry,
    RunStatus,
    Ticket,
    TicketState,
)
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.runs.run_failure import PRE_SPAWN_FAILURE_PREFIXES, classify_run_failure
from sqlmodel import Session, col, or_, select

#: The day after the guard was written: the live server keeps writing the old
#: kinds until it reloads on the merged build.
_GUARDED_SINCE = date(2026, 12, 8)
#: The run kinds that say the agent never got to try the work.
_NOT_THE_WORK = (BlockKind.HARNESS, BlockKind.CONFLICT)


def _pre_spawn_runs_marked_work(session: Session) -> list[AgentRun]:
    return list(
        session.exec(
            select(AgentRun)
            .where(AgentRun.status == RunStatus.FAILED)
            .where(AgentRun.failure_kind == BlockKind.WORK)
            .where(or_(*(col(AgentRun.stderr).startswith(p) for p in PRE_SPAWN_FAILURE_PREFIXES)))
        ).all()
    )


def pre_spawn_runs_marked_work(session: Session) -> list[Violation]:
    """Failed runs refused before the spawn that still say the work failed."""
    return [
        Violation(
            subject_id=run.id,
            ticket_id=run.ticket_id,
            entered_at=run.finished_at or run.started_at,
            detail=f"agent run {run.id} failed before its agent started but reads as work",
        )
        for run in _pre_spawn_runs_marked_work(session)
    ]


def reclassify_pre_spawn_runs(session: Session, violations: Sequence[Violation]) -> int:
    """Classify each again from its own text; re-read, since one may have moved."""
    wanted = {violation.subject_id for violation in violations}
    repaired = 0
    for run in _pre_spawn_runs_marked_work(session):
        if run.id not in wanted:
            continue
        run.failure_kind = classify_run_failure(run.stderr or "")
        session.add(run)
        repaired += 1
    session.commit()
    return repaired


def _last_stage_run(session: Session, ticket: Ticket) -> AgentRun | None:
    return session.exec(
        select(AgentRun)
        .where(AgentRun.ticket_id == ticket.id)
        .where(AgentRun.stage_key == ticket.workflow_stage_key)
        .order_by(col(AgentRun.created_at).desc())
    ).first()


def _work_blocks_on_runs_that_never_worked(session: Session) -> list[tuple[Ticket, AgentRun]]:
    blocked = session.exec(
        select(Ticket)
        .where(Ticket.state == TicketState.BLOCKED)
        .where(Ticket.block_kind == BlockKind.WORK)
    ).all()
    found = []
    for ticket in blocked:
        run = _last_stage_run(session, ticket)
        if run is not None and run.status is RunStatus.FAILED and run.failure_kind in _NOT_THE_WORK:
            found.append((ticket, run))
    return found


def work_blocks_on_runs_that_never_worked(session: Session) -> list[Violation]:
    """Blocked tickets whose kind says WORK while the stage's failed run says otherwise.

    `entered_at` is the run's finish: the block was settled from that run.
    """
    return [
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=run.finished_at or run.started_at,
            detail=(
                f"{ticket.external_id} is blocked as work on '{ticket.workflow_stage_key}', "
                f"but its run failed as {run.failure_kind.value if run.failure_kind else '?'}"
            ),
        )
        for ticket, run in _work_blocks_on_runs_that_never_worked(session)
    ]


def take_the_runs_kind(session: Session, violations: Sequence[Violation]) -> int:
    """Give each block its run's kind; re-read, since the ticket may have moved."""
    wanted = {violation.subject_id for violation in violations}
    repaired = 0
    for ticket, run in _work_blocks_on_runs_that_never_worked(session):
        if ticket.id not in wanted:
            continue
        ticket.block_kind = run.failure_kind
        session.add(ticket)
        repaired += 1
    session.commit()
    return repaired


PRE_SPAWN_FAILURES_ARE_NOT_WORK = Invariant(
    name="pre_spawn_failures_are_not_work",
    ticket="lg-workflow-integrity-3044",
    statement="no run refused before its agent started carries failure_kind work",
    detect=pre_spawn_runs_marked_work,
    repair=reclassify_pre_spawn_runs,
    reentry=InvariantReentry.DEFECT,
    since=_GUARDED_SINCE,
    prevented_by=(
        "server/tests/test_run_failure_kind.py"
        "::test_every_failure_the_executor_writes_before_the_spawn_names_a_harness_prefix"
    ),
)

BLOCKS_TAKE_THEIR_FAILED_RUNS_KIND = Invariant(
    name="blocks_take_their_failed_runs_kind",
    ticket="lg-workflow-integrity-3044",
    statement=("no ticket is blocked as work when its stage's failed run says harness or conflict"),
    detect=work_blocks_on_runs_that_never_worked,
    repair=take_the_runs_kind,
    reentry=InvariantReentry.DEFECT,
    since=_GUARDED_SINCE,
    prevented_by=(
        "server/tests/test_block_repair.py"
        "::test_a_run_that_failed_before_its_agent_started_takes_the_runs_kind_and_no_repair"
    ),
)
