"""Invariant: no open fan-out holds an attempt in flight after its run has ended.

An open fan-out group keeps its stage reading RUNNING (`stage_liveness` counts
it as live), and an attempt still in flight keeps the group from being
promoted or declined. So an attempt whose run is over but whose row was never
told is a stage nobody can move: the shape a server reload left behind when
the launch request ran the attempts itself and died with them.

The guard is `run_completion.complete_run_tail`, which settles a fan-out
attempt from every run completion (`fanout_attempt_settle`); a violation here
is a writer that ended a run around `complete_run`, or a completion whose tail
raised before it reached the settle. The repair settles the attempt from what
its run recorded, the same way the guard would have.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import (
    AgentRun,
    InvariantReentry,
    StageFanoutAttempt,
    StageFanoutAttemptStatus,
    StageFanoutGroup,
    StageFanoutOutcome,
    Workspace,
    Worktree,
    WorktreeState,
)
from loregarden.models.domain.status_groups import UNFINISHED_RUN_STATUSES
from loregarden.services.fanout_attempt_discard import discard_attempt_tree
from loregarden.services.fanout_attempt_settle import (
    IN_FLIGHT_ATTEMPT_STATUSES,
    settle_fanout_attempt,
)
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.stages import stage_fanout_groups as groups
from loregarden.services.workspace_paths import resolve_workspace_root
from loregarden.services.worktree_lifecycle import fanout_attempt_keep_reason
from loregarden.services.worktree_service import WorktreeService
from sqlmodel import Session, col, select

_RUN_GONE = "its agent run no longer exists, so it can never finish"


def _ended(run: AgentRun | None) -> bool:
    return run is None or run.status not in UNFINISHED_RUN_STATUSES


def attempts_outliving_their_run(session: Session) -> list[Violation]:
    """In-flight attempts of open groups whose run is terminal or missing.

    Entered at the run's `finished_at`; a missing run has none, so it reads as
    re-entry, which is right: nothing deletes an attempt's run.
    """
    rows = session.exec(
        select(StageFanoutAttempt, StageFanoutGroup, AgentRun)
        .join(StageFanoutGroup, col(StageFanoutGroup.id) == col(StageFanoutAttempt.group_id))
        .outerjoin(AgentRun, col(AgentRun.id) == col(StageFanoutAttempt.agent_run_id))
        .where(StageFanoutGroup.outcome == StageFanoutOutcome.PENDING)
        .where(col(StageFanoutAttempt.status).in_(list(IN_FLIGHT_ATTEMPT_STATUSES)))
    ).all()
    return [
        Violation(
            subject_id=attempt.id,
            ticket_id=group.ticket_id,
            entered_at=run.finished_at if run else None,
            detail=(
                f"fan-out attempt {attempt.attempt_index + 1} on stage '{group.stage_key}' "
                f"reads {attempt.status.value} but its run "
                + (f"{run.run_code} ended {run.status.value}" if run else "is gone")
            ),
        )
        for attempt, group, run in rows
        if _ended(run)
    ]


def settle_attempts_from_their_run(session: Session, violations: Sequence[Violation]) -> int:
    """Settle each attempt from its run's recorded outcome. Re-checks each first."""
    repaired = 0
    for violation in violations:
        attempt = session.get(StageFanoutAttempt, violation.subject_id)
        if attempt is None or attempt.status not in IN_FLIGHT_ATTEMPT_STATUSES:
            continue
        run = session.get(AgentRun, attempt.agent_run_id) if attempt.agent_run_id else None
        if not _ended(run):
            continue
        if run is None:
            groups.update_attempt_status(
                session, attempt.id, StageFanoutAttemptStatus.FAILED, failure_details=_RUN_GONE
            )
        else:
            settle_fanout_attempt(
                session, run, status=run.status, stdout=run.stdout or "", stderr=run.stderr or ""
            )
        repaired += 1
    return repaired


FANOUT_ATTEMPTS_END_WITH_THEIR_RUN = Invariant(
    name="fanout_attempts_end_with_their_run",
    ticket="lg-worktree-isolation-347",
    statement="no open fan-out holds an attempt in flight whose agent run has ended",
    detect=attempts_outliving_their_run,
    repair=settle_attempts_from_their_run,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 10),
    prevented_by=(
        "server/tests/test_stage_fanout_service.py"
        "::test_every_way_an_attempt_s_run_ends_settles_the_attempt"
    ),
)


def spare_attempt_trees(session: Session) -> list[Violation]:
    """Settled groups' unpromoted attempts whose tree is still live and safe to remove.

    "Safe" is the gate's own answer (`fanout_attempt_keep_reason` is None), so
    an attempt whose commits nobody chose is never reported: keeping it is the
    gate working. Entered at the group's `settled_at`, when the settle should
    have removed it.
    """
    rows = session.exec(
        select(StageFanoutAttempt, StageFanoutGroup, Worktree)
        .join(StageFanoutGroup, col(StageFanoutGroup.id) == col(StageFanoutAttempt.group_id))
        .join(Worktree, col(Worktree.id) == col(StageFanoutAttempt.worktree_id))
        .where(StageFanoutGroup.outcome != StageFanoutOutcome.PENDING)
        .where(StageFanoutAttempt.status != StageFanoutAttemptStatus.PROMOTED)
        .where(Worktree.state == WorktreeState.ACTIVE)
    ).all()
    return [
        Violation(
            subject_id=attempt.id,
            ticket_id=group.ticket_id,
            entered_at=group.settled_at,
            detail=(
                f"fan-out attempt {attempt.attempt_index + 1} on stage '{group.stage_key}' "
                f"was settled but its tree {worktree.worktree_path} and branch "
                f"{attempt.branch} are still there, holding nothing anyone would lose"
            ),
        )
        for attempt, group, worktree in rows
        if fanout_attempt_keep_reason(session, worktree) is None
    ]


def remove_spare_attempt_trees(session: Session, violations: Sequence[Violation]) -> int:
    """Remove each through the same discard settling uses. Re-checks each first."""
    removed = 0
    for violation in violations:
        attempt = session.get(StageFanoutAttempt, violation.subject_id)
        group = session.get(StageFanoutGroup, attempt.group_id) if attempt else None
        workspace = session.get(Workspace, group.workspace_id) if group else None
        if attempt is None or workspace is None or group.outcome == StageFanoutOutcome.PENDING:
            continue
        repo_root = str(resolve_workspace_root(workspace))
        service = WorktreeService(session, repo_path=repo_root)
        if discard_attempt_tree(session, service, repo_root, attempt):
            removed += 1
    return removed


SETTLED_ATTEMPTS_LEAVE_NO_SPARE_TREE = Invariant(
    name="settled_fanout_attempts_leave_no_spare_tree",
    ticket="lg-worktree-isolation-347",
    statement=(
        "no settled fan-out keeps an unpromoted attempt's tree and branch that "
        "hold nothing anyone would lose"
    ),
    detect=spare_attempt_trees,
    repair=remove_spare_attempt_trees,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 10),
    expected_because=(
        "the settle's removal can be refused for a reason that passes: a process still "
        "claiming the tree, or a directory the OS would not release yet"
    ),
)
