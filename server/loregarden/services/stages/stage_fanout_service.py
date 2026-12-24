"""Running one stage N times and keeping one result.

The pipeline's other parallelism runs *different* work at once — different
tickets in lanes, different reviewers over one diff. This runs the *same* stage
several times independently and throws all but one away. It is worth the N×
tokens in exactly two places: a hard implement stage, and a stage that has
already burned a rework cycle, where a second independent attempt is cheaper
than another trip through review → implement.

It is not a default execution mode, and nothing here schedules itself.

Attempts run outside the execution-slot pool. The pool exists to bound
*tickets* in flight rather than the branches of one decision, and an attempt
parked behind a full pool would hold its group open with nothing to compare.
`MAX_ATTEMPTS` is what bounds this instead — a fan-out is a deliberate, bounded
spend, not a queue.

Launching returns at once. The group, its attempts, runs and worktrees are
prepared inside the request, so a refusal still comes back to the caller; each
attempt then runs on its own background thread (`core.background`), like every
other run, because an implement stage takes tens of minutes and a request held
open that long died with the next server reload and left the group pending
forever. However an attempt's run ends, `fanout_attempt_settle` records it on
the attempt, and the `fanout_attempts_end_with_their_run` invariant repairs one
that was missed.

Isolation is the whole design. Each attempt gets its own worktree cut from the
ticket's branch and its own branch to commit on, because the orchestrator
commits whole trees and two attempts sharing one would sweep each other's work.
Settling — promote one or decline them all — always ends with every losing
checkout released and its branch deleted; leaking those is how the queue used to
lose slots.

`stage_fanout_groups` owns the rows. This owns the git and the dispatch.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.core.background import start_in_background
from loregarden.db.session import engine
from loregarden.models.domain import (
    AgentRun,
    DispatchSurface,
    RunStatus,
    StageFanoutAttempt,
    StageFanoutAttemptStatus,
    StageFanoutGroup,
    StageFanoutGroupStatus,
    StageFanoutOutcome,
    StageStatus,
    Ticket,
    WorkflowInstance,
    Workspace,
    Worktree,
)
from loregarden.models.domain.status_groups import UNFINISHED_RUN_STATUSES
from loregarden.services import stage_state
from loregarden.services.agent_group_runs import refuse_grouped_fanout
from loregarden.services.branch_names import resolve_ticket_branch
from loregarden.services.branch_takes_target import MergeTurnSeat
from loregarden.services.dependency_hold import refuse_held_dispatch
from loregarden.services.drain import is_draining
from loregarden.services.fanout_attempt_discard import discard_attempt_tree
from loregarden.services.fanout_attempt_settle import IN_FLIGHT_ATTEMPT_STATUSES
from loregarden.services.gates.gate_dispatch_check import refuse_unchecked_gate
from loregarden.services.git.git_boundary import current_branch
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.stages import stage_fanout_groups as groups
from loregarden.services.stages.stage_report import STAGE_REPORT_SENTINEL, final_agent_message
from loregarden.services.stages.stage_retry_budget import charge_fanout_dispatch
from loregarden.services.target_branch import resolve_target_branch
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.workspace_paths import resolve_workspace_root
from loregarden.services.worktree_service import WorktreeService
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

#: More than a handful of attempts is a token bonfire, not a comparison.
MAX_ATTEMPTS = 5

#: Diffs are for reading side by side in a browser, not for archiving.
MAX_DIFF_CHARS = 200_000
#: An attempt's summary is one column of text, not its transcript.
MAX_SUMMARY_CHARS = 8_000


class FanoutError(ValueError):
    """A fan-out could not be started or settled. The message is user-facing."""


@dataclass(frozen=True)
class AttemptFile:
    """One file an attempt touched, with the numbers that make columns scannable."""

    path: str
    additions: int
    deletions: int

    def as_dict(self) -> dict:
        return {"path": self.path, "additions": self.additions, "deletions": self.deletions}


@dataclass(frozen=True)
class AttemptDiff:
    """An attempt's manifest: what it touched and by how much, not the patch.

    The patches are fetched per file (`attempt_file_diff`). Sending N whole
    diffs to open the comparison would mean shipping every attempt's entire
    output before anyone has decided which one they care about, and a fan-out
    over an implement stage is exactly where those are largest.
    """

    attempt_id: str
    branch: str
    files: list[AttemptFile]
    additions: int
    deletions: int
    #: What the attempt's agent said it did, from its run's final message. A
    #: stage that changes no file (plan, review) has nothing else to compare.
    summary: str = ""

    @property
    def files_changed(self) -> int:
        return len(self.files)

    def as_dict(self) -> dict:
        return {
            "attempt_id": self.attempt_id,
            "branch": self.branch,
            "files": [f.as_dict() for f in self.files],
            "files_changed": self.files_changed,
            "additions": self.additions,
            "deletions": self.deletions,
            "summary": self.summary,
        }


def launch_fanout(
    session: Session,
    ticket: Ticket,
    stage_key: str,
    attempt_count: int,
    *,
    agent_id: str = "",
    skill_name: str = "",
    auto_approve: bool = False,
) -> dict:
    """Start `stage_key` `attempt_count` times, each in its own worktree, and return.

    Everything that can refuse happens here, before anything runs: a held
    dispatch, an unchecked gate, an open fan-out, a worktree that cannot be
    cut. The attempts themselves run in the background; the returned group
    carries them as queued (or further along), and the caller reads the group
    again to watch them finish.
    """
    if not 2 <= attempt_count <= MAX_ATTEMPTS:
        raise FanoutError(f"attempt_count must be between 2 and {MAX_ATTEMPTS}")
    if is_draining():
        # Starting N agent runs the process is about to abandon would leave
        # them for the boot reaper seconds later.
        raise FanoutError("The server is shutting down; start the fan-out again once it is back")
    refuse_grouped_fanout(OrchestrationService(session).stage_definition(ticket, stage_key))

    workspace = workspace_for_ticket(session, ticket)
    if not workspace:
        raise FanoutError("Workspace not found")

    # Before the stage is marked RUNNING below: `start_run` holds each attempt
    # too, but by then the group exists and the stage reads as running.
    refuse_held_dispatch(session, ticket, stage_key=stage_key)
    refuse_unchecked_gate(session, ticket, stage_key=stage_key)

    open_group = _open_group_for(session, ticket.id)
    if open_group is not None:
        raise FanoutError(
            f"Ticket already has an unsettled fan-out on stage {open_group.stage_key!r}. "
            "Promote or decline it first."
        )

    group = groups.create_group(session, ticket.id, stage_key, attempt_count)
    # One dispatch for the whole fan-out, charged before any attempt launches.
    # `charge_fanout_dispatch` carries the whole policy — one and not N, up
    # front, and never refused — so it is a stated decision rather than a bare
    # counter poke in a module that does not own the counter. The group is
    # created first: the attempts below reach the standalone guard with it open,
    # which is how they are grouped into this one pass instead of charged again.
    charge_fanout_dispatch(session, ticket.id, stage_key)
    # The stage is not "running" in the ordinary sense — no single run owns it —
    # but leaving it pending would let the orchestrator dispatch it underneath
    # the fan-out.
    orchestration = OrchestrationService(session)
    orchestration.finalize_stage(ticket, stage_key, status=StageStatus.RUNNING)
    session.refresh(ticket)

    parent_branch = _parent_branch(session, ticket, workspace)
    service = WorktreeService(session, repo_path=str(resolve_workspace_root(workspace)))

    prepared: list[tuple[str, str]] = []  # (attempt_id, run_id)
    try:
        _prepare_attempts(
            session,
            ticket,
            group,
            prepared,
            service=service,
            parent_branch=parent_branch,
            options=(agent_id, skill_name, auto_approve),
        )
    except Exception as exc:  # noqa: BLE001 - undone below, then re-raised to the caller
        # Half a fan-out is not one: undo what was built rather than leave a
        # pending group whose stage reads running with nothing behind it.
        session.rollback()
        logger.exception("Preparing fan-out %s failed; undoing it", group.id)
        _abort_launch(session, group, prepared, reason=f"attempt {len(prepared)}: {exc}")
        raise

    # Read everything this session needs before the threads start, then let go
    # of its transaction. A session held open here blocks the attempts' own
    # writes — and touching it from their threads at all is unsafe.
    ticket_id = ticket.id
    group_id = group.id
    session.commit()

    for attempt_id, run_id in prepared:
        _start_attempt(ticket_id, attempt_id, run_id)

    session.expire_all()
    return groups.serialize_group(session, group_id)


def _prepare_attempts(
    session: Session,
    ticket: Ticket,
    group: StageFanoutGroup,
    prepared: list[tuple[str, str]],
    *,
    service: WorktreeService,
    parent_branch: str,
    options: tuple[str, str, bool],
) -> None:
    """Create each attempt's row, run and worktree, appending to `prepared` as it goes.

    `prepared` is the caller's, so an abort part-way still knows what to undo.
    `options` is the launch's (agent_id, skill_name, auto_approve), the same
    for every attempt's run.
    """
    agent_id, skill_name, auto_approve = options
    orchestration = OrchestrationService(session)
    for index in range(group.attempt_count):
        attempt = groups.create_attempt(session, group.id, attempt_index=index)
        run = orchestration.start_run(
            ticket,
            stage_key=group.stage_key,
            agent_id=agent_id or None,
            skill_name=skill_name or None,
            auto_approve=auto_approve,
            dispatch_surface=DispatchSurface.FANOUT,
            # The attempts compete side by side on one agent; each is its own lane.
            dispatch_lane=f"fanout:{attempt.id}",
        )
        # Recorded as soon as the run exists, so an abort from here on fails it
        # rather than leaving it RUNNING with no thread behind it.
        prepared.append((attempt.id, run.id))
        worktree = service.create_worktree(
            workspace_id=ticket.workspace_id,
            agent_run_id=run.id,
            parent_branch=parent_branch,
            branch=f"{resolve_ticket_branch(ticket)}-attempt-{index + 1}",
        )
        if worktree is None:
            raise FanoutError(
                f"Could not create a worktree for attempt {index + 1}; nothing was dispatched"
            )
        run.worktree_id = worktree.id
        session.add(run)
        session.commit()
        groups.link_attempt_run(session, attempt.id, run.id)
        groups.link_attempt_worktree(session, attempt.id, worktree.id)
        groups.update_attempt_status(session, attempt.id, StageFanoutAttemptStatus.QUEUED)


def _start_attempt(ticket_id: str, attempt_id: str, run_id: str) -> None:
    """Hand one prepared attempt to its own background thread."""
    try:
        start_in_background(
            _run_attempt,
            (ticket_id, attempt_id, run_id),
            name=f"loregarden-fanout-{attempt_id[:8]}",
        )
    except RuntimeError as exc:  # the process could not start another thread
        logger.exception("Could not start fan-out attempt %s", attempt_id)
        _fail_attempt_run(attempt_id, run_id, f"the attempt could not be started: {exc}")


def _run_attempt(ticket_id: str, attempt_id: str, run_id: str) -> None:
    """One attempt, in its own session because it runs in its own thread.

    The executor's `complete_run` settles the attempt (`fanout_attempt_settle`).
    What this adds is the boundary: a thread that dies must not leave its run
    and its attempt reading in flight.
    """
    try:
        with Session(engine) as session:
            groups.update_attempt_status(session, attempt_id, StageFanoutAttemptStatus.RUNNING)
            run = session.get(AgentRun, run_id)
            ticket = session.get(Ticket, ticket_id)
            if not run or not ticket:
                groups.update_attempt_status(
                    session,
                    attempt_id,
                    StageFanoutAttemptStatus.FAILED,
                    failure_details="run or ticket vanished before dispatch",
                )
                return
            # skip_git_branch because the attempt's worktree is already on its
            # own branch. advance_workflow=False is forced at completion for
            # every fan-out run too; passing it here says so at the call.
            CliAgentExecutor(session).execute(
                run, ticket, advance_workflow=False, skip_git_branch=True
            )
    except Exception as exc:  # noqa: BLE001 - background boundary: recorded on the run and the attempt
        logger.exception("Fan-out attempt %s failed", attempt_id)
        _fail_attempt_run(attempt_id, run_id, f"the attempt crashed: {exc}")


def _fail_attempt_run(attempt_id: str, run_id: str, message: str) -> None:
    """Fail an attempt whose thread could not finish it, run first.

    Completing the run settles the attempt on the way through. The attempt is
    failed directly only when the run is already over (or gone), since then
    nothing else will.
    """
    with Session(engine) as session:
        run = session.get(AgentRun, run_id)
        if run is not None and run.status in UNFINISHED_RUN_STATUSES:
            OrchestrationService(session).complete_run(
                run, status=RunStatus.FAILED, stderr=message, advance_workflow=False
            )
        attempt = session.get(StageFanoutAttempt, attempt_id)
        if attempt is not None and attempt.status in IN_FLIGHT_ATTEMPT_STATUSES:
            groups.update_attempt_status(
                session, attempt_id, StageFanoutAttemptStatus.FAILED, failure_details=message
            )


def attempt_diffs(session: Session, group_id: str) -> list[dict]:
    """Every attempt's manifest, all measured against the branch they share.

    The same base for every attempt is what makes them comparable — diffing
    each against its own parent would answer a different question per column.
    """
    group = _require_group(session, group_id)
    return [
        _manifest_for(session, attempt).as_dict() for attempt in _attempts_for(session, group.id)
    ]


def attempt_file_diff(session: Session, group_id: str, attempt_id: str, path: str) -> dict:
    """One file's patch from one attempt, fetched when someone opens it."""
    group = _require_group(session, group_id)
    attempt = session.get(StageFanoutAttempt, attempt_id)
    if attempt is None or attempt.group_id != group.id:
        raise FanoutError("attempt_id does not belong to this fan-out")

    tree = _attempt_tree(session, attempt)
    if tree is None:
        raise FanoutError("That attempt has no worktree to read")
    worktree_path, base = tree

    result = run_git(
        ["diff", f"{base}...HEAD", "--", path],
        cwd=worktree_path,
        check=False,
        capture_output=True,
        text=True,
    )
    body = result.stdout if result.returncode == 0 else ""
    return {
        "attempt_id": attempt_id,
        "path": path,
        "patch": body[:MAX_DIFF_CHARS],
        "truncated": len(body) > MAX_DIFF_CHARS,
    }


def _attempt_tree(session: Session, attempt: StageFanoutAttempt) -> tuple[str, str] | None:
    """An attempt's worktree path and the base to diff it against, if it has one."""
    worktree = session.get(Worktree, attempt.worktree_id) if attempt.worktree_id else None
    if not worktree or not worktree.worktree_path:
        return None
    if not Path(worktree.worktree_path).is_dir():
        return None
    return worktree.worktree_path, worktree.parent_branch or "main"


def _manifest_for(session: Session, attempt: StageFanoutAttempt) -> AttemptDiff:
    summary = _attempt_summary(session, attempt)
    tree = _attempt_tree(session, attempt)
    if tree is None:
        return AttemptDiff(attempt.id, attempt.branch, [], 0, 0, summary=summary)
    worktree_path, base = tree

    # --numstat, not --stat: machine-readable counts per file, and it says
    # "-\t-" for binaries rather than inventing line numbers for them.
    numstat = run_git(
        ["diff", "--numstat", f"{base}...HEAD"],
        cwd=worktree_path,
        check=False,
        capture_output=True,
        text=True,
    )
    files: list[AttemptFile] = []
    if numstat.returncode == 0:
        for line in numstat.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) != 3:
                continue
            added, removed, path = parts
            files.append(
                AttemptFile(
                    path=path,
                    additions=int(added) if added.isdigit() else 0,
                    deletions=int(removed) if removed.isdigit() else 0,
                )
            )
    return AttemptDiff(
        attempt_id=attempt.id,
        branch=attempt.branch,
        files=files,
        additions=sum(f.additions for f in files),
        deletions=sum(f.deletions for f in files),
        summary=summary,
    )


def _attempt_summary(session: Session, attempt: StageFanoutAttempt) -> str:
    """The attempt's final agent message without its stage report block.

    "" while the run is still going, and for a run whose CLI reported no
    result envelope; the column then shows its files alone.
    """
    run = session.get(AgentRun, attempt.agent_run_id) if attempt.agent_run_id else None
    if run is None or not run.stdout:
        return ""
    message = final_agent_message(run.stdout).split(STAGE_REPORT_SENTINEL, 1)[0].strip()
    return message[:MAX_SUMMARY_CHARS]


def promote_attempt(session: Session, group_id: str, attempt_id: str) -> dict:
    """Merge one attempt into the ticket's branch and discard the rest."""
    group = _require_group(session, group_id)
    _require_open(group)
    attempt = session.get(StageFanoutAttempt, attempt_id)
    if attempt is None or attempt.group_id != group.id:
        raise FanoutError("attempt_id does not belong to this fan-out")
    if attempt.status != StageFanoutAttemptStatus.SUCCEEDED:
        # Attempts run in the background now, so a promote can arrive while one
        # is still writing; merging a branch mid-run would land half its work.
        raise FanoutError(
            f"Only a succeeded attempt can be promoted; this one is {attempt.status.value}"
        )
    if not attempt.branch or not attempt.agent_run_id:
        raise FanoutError("That attempt never produced a branch to merge")

    ticket = session.get(Ticket, group.ticket_id)
    workspace = session.get(Workspace, group.workspace_id) if ticket else None
    if not ticket or not workspace:
        raise FanoutError("Ticket or workspace not found")

    ticket_root = _ticket_branch_checkout(session, ticket, workspace, run_id=attempt.agent_run_id)
    merge = run_git(
        ["merge", "--no-edit", attempt.branch],
        cwd=str(ticket_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if merge.returncode != 0:
        # Leave the fan-out open: the operator can pick a different attempt or
        # decline, and an aborted merge leaves the ticket tree as it was.
        abort = run_git(
            ["merge", "--abort"], cwd=str(ticket_root), check=False, capture_output=True
        )
        if abort.returncode != 0:
            logger.warning(
                "`git merge --abort` failed in %s after a failed fan-out merge; "
                "the ticket tree may be left mid-merge",
                ticket_root,
            )
        detail = (merge.stderr or merge.stdout or "merge failed").strip()
        raise FanoutError(f"Could not merge {attempt.branch} into the ticket branch: {detail}")

    groups.update_attempt_status(session, attempt.id, StageFanoutAttemptStatus.PROMOTED)
    discarded = _discard_attempts(session, group, keep_attempt_id=attempt.id)
    # The winner's own tree last: its branch is the losers' receipt until they
    # are gone, and once merged the ticket branch holds everything it had.
    _retire_winner_tree(session, workspace, attempt)
    groups.settle_group(
        session,
        group.id,
        outcome=StageFanoutOutcome.PROMOTED,
        winner_attempt_id=attempt.id,
        status=StageFanoutGroupStatus.SETTLED,
    )
    OrchestrationService(session).finalize_stage(ticket, group.stage_key, status=StageStatus.DONE)
    session.refresh(ticket)
    result = groups.serialize_group(session, group.id)
    result["discarded_attempts"] = discarded
    return result


def _retire_winner_tree(
    session: Session, workspace: Workspace, attempt: StageFanoutAttempt
) -> None:
    """Remove the promoted attempt's checkout and branch once its work is merged.

    Promote kept them, so every promote leaked one tree and one branch whose
    commits the ticket branch already holds. Through the same gate as the
    losers: the keeper's receipt is its own branch, so it is removable exactly
    when nothing in it would be lost.
    """
    repo_root = str(resolve_workspace_root(workspace))
    discard_attempt_tree(session, WorktreeService(session, repo_path=repo_root), repo_root, attempt)


def _ticket_branch_checkout(
    session: Session, ticket: Ticket, workspace: Workspace, *, run_id: str
) -> Path:
    """The ticket's own worktree, on the ticket's own branch, cut now if it has none.

    Promote used `resolve_ticket_root`, which answers the workspace's primary
    checkout for a ticket that has no worktree yet, so the winner of a fan-out
    on a ticket's first stage was merged straight onto `main`. The shared
    worktree comes from the same `get_or_create_for_ticket` call
    `resolve_execution_root` makes for a stage run, cut from the branch the
    ticket will land on, so the next stage finds the merge where it works.
    """
    workspace_root = resolve_workspace_root(workspace)
    target = resolve_target_branch(session, ticket, workspace, repo_root=workspace_root)
    worktree = WorktreeService(session, repo_path=str(workspace_root)).get_or_create_for_ticket(
        ticket,
        run_id,
        parent_branch=target,
        seat=MergeTurnSeat(session, workspace, ticket),
    )
    if worktree is None:
        raise FanoutError(
            f"Could not create {ticket.external_id}'s worktree to merge the attempt into; "
            "the fan-out is still open"
        )
    root = Path(worktree.worktree_path)
    _refuse_unsafe_merge_root(root, workspace_root, resolve_ticket_branch(ticket))
    return root


def _refuse_unsafe_merge_root(root: Path, workspace_root: Path, ticket_branch: str) -> None:
    """Refuse a merge anywhere but a ticket worktree with the ticket branch checked out.

    Whatever produced `root`, a promote must never move the primary checkout
    or the branch every other ticket is cut from.
    """
    if root.resolve() == workspace_root.resolve():
        raise FanoutError(
            f"Refusing to promote into the workspace's primary checkout ({workspace_root}); "
            "an attempt is merged only into the ticket's own worktree"
        )
    checked_out = current_branch(root)
    if checked_out != ticket_branch:
        raise FanoutError(
            f"Refusing to promote into {root}: it has {checked_out or 'no branch'} checked out, "
            f"not the ticket branch {ticket_branch}"
        )


def decline_fanout(session: Session, group_id: str, reason: str = "") -> dict:
    """Keep none of them, and put the stage back exactly as it was."""
    group = _require_group(session, group_id)
    _require_open(group)
    ticket = session.get(Ticket, group.ticket_id)
    if not ticket:
        raise FanoutError("Ticket not found")
    running = [
        a for a in _attempts_for(session, group.id) if a.status in IN_FLIGHT_ATTEMPT_STATUSES
    ]
    if running:
        # Removing a worktree an agent is still writing in strands its run.
        names = ", ".join(a.attempt_name or f"attempt {a.attempt_index + 1}" for a in running)
        raise FanoutError(f"Stop the attempts still running ({names}) before declining them all")

    discarded = _discard_attempts(session, group, keep_attempt_id=None)
    _restore_pre_fanout_state(session, group, ticket)
    groups.settle_group(
        session,
        group.id,
        outcome=StageFanoutOutcome.DECLINED,
        declined_reason=reason,
        status=StageFanoutGroupStatus.SETTLED,
    )
    result = groups.serialize_group(session, group.id)
    result["discarded_attempts"] = discarded
    return result


def _restore_pre_fanout_state(session: Session, group: StageFanoutGroup, ticket: Ticket) -> None:
    """Put back the cursor, the stage map and the agent hint the launch moved.

    The group recorded all four at launch precisely so declining is a restore
    rather than a guess.
    """
    ticket.workflow_stage_key = group.pre_fanout_workflow_stage_key
    ticket.workflow_stage_status = StageStatus(group.pre_fanout_workflow_stage_status)
    # Restoring the pin stays right now that dispatch consumes it
    # (lg-workflow-integrity-441), and the reason is the four lines around this
    # one. A decline does not resurrect a stale pin into a moved-on ticket: it
    # rewinds the cursor, the stage status, the stage map and the instance's
    # current stage to exactly what launch found. Putting the pin back with them
    # reproduces the state the ticket would have been in had the fan-out never
    # launched, so the retried stage consumes it once, as it would have.
    #
    # Restoring it WITHOUT the rest would be the bug — a consumed pin steering a
    # ticket that had already moved past the hand-off. These five assignments are
    # one operation and should not be split.
    ticket.next_agent = group.pre_fanout_next_agent
    session.add(ticket)

    instance = session.exec(
        select(WorkflowInstance).where(WorkflowInstance.ticket_id == ticket.id)
    ).first()
    if instance and group.pre_fanout_stage_map_json:
        stage_state.rewrite_stages(
            instance,
            group.pre_fanout_stage_map_json,
            caller="stages.stage_fanout_service._restore_pre_fanout_state",
        )
        instance.current_stage_key = group.pre_fanout_workflow_stage_key
        session.add(instance)
    session.commit()


def _discard_attempts(
    session: Session, group: StageFanoutGroup, *, keep_attempt_id: str | None
) -> list[str]:
    """Remove every losing attempt's worktree and branch. Returns their ids.

    A losing attempt's commits are usually exactly what nobody chose, and a
    branch left behind turns up in Branch Triage as work someone abandoned —
    but "usually" is not a premise, so each removal goes through the receipt
    gate and a refusal keeps BOTH the checkout and the branch.
    """
    workspace = session.get(Workspace, group.workspace_id)
    if not workspace:
        return []
    repo_root = str(resolve_workspace_root(workspace))
    service = WorktreeService(session, repo_path=repo_root)

    discarded: list[str] = []
    for attempt in _attempts_for(session, group.id):
        if attempt.id == keep_attempt_id:
            continue
        discard_attempt_tree(session, service, repo_root, attempt)
        if attempt.status != StageFanoutAttemptStatus.PROMOTED:
            groups.update_attempt_status(session, attempt.id, StageFanoutAttemptStatus.DECLINED)
        discarded.append(attempt.id)
    return discarded


def _abort_launch(
    session: Session,
    group: StageFanoutGroup,
    prepared: list[tuple[str, str]],
    *,
    reason: str,
) -> None:
    """Undo a half-built fan-out rather than dispatch a partial one.

    The prepared attempts' runs were started but never dispatched; each is
    failed first, so none is left reading in flight for the reaper.
    """
    orchestration = OrchestrationService(session)
    for _, run_id in prepared:
        run = session.get(AgentRun, run_id)
        if run is not None and run.status in UNFINISHED_RUN_STATUSES:
            orchestration.complete_run(
                run,
                status=RunStatus.FAILED,
                stderr=f"its fan-out was undone before it ran: {reason}"[:2000],
                advance_workflow=False,
            )
    _discard_attempts(session, group, keep_attempt_id=None)
    ticket = session.get(Ticket, group.ticket_id)
    if ticket:
        _restore_pre_fanout_state(session, group, ticket)
    groups.settle_group(
        session,
        group.id,
        outcome=StageFanoutOutcome.FAILED,
        failure_summary=reason[:2000],
        status=StageFanoutGroupStatus.FAILED,
    )
    logger.warning("Aborted fan-out %s after preparing %d attempt(s)", group.id, len(prepared))


def _parent_branch(session: Session, ticket: Ticket, workspace: Workspace) -> str:
    """The branch every attempt is cut from: the ticket's, or the base branch.

    A ticket that has not run yet has no branch in the repository, and cutting
    the attempts from a ref that does not exist fails at `git worktree add`.
    """
    branch = resolve_ticket_branch(ticket)
    exists = run_git(
        ["rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
        cwd=str(resolve_workspace_root(workspace)),
        check=False,
        capture_output=True,
    )
    if exists.returncode == 0:
        return branch
    return resolve_target_branch(
        session, ticket, workspace, repo_root=resolve_workspace_root(workspace)
    )


def _open_group_for(session: Session, ticket_id: str) -> StageFanoutGroup | None:
    return session.exec(
        select(StageFanoutGroup)
        .where(StageFanoutGroup.ticket_id == ticket_id)
        .where(StageFanoutGroup.outcome == StageFanoutOutcome.PENDING)
    ).first()


def _attempts_for(session: Session, group_id: str) -> list[StageFanoutAttempt]:
    return list(
        session.exec(
            select(StageFanoutAttempt)
            .where(StageFanoutAttempt.group_id == group_id)
            .order_by(StageFanoutAttempt.attempt_index)
        ).all()
    )


def _require_group(session: Session, group_id: str) -> StageFanoutGroup:
    group = session.get(StageFanoutGroup, group_id)
    if group is None:
        raise FanoutError(f"No such fan-out group: {group_id}")
    return group


def _require_open(group: StageFanoutGroup) -> None:
    if group.outcome != StageFanoutOutcome.PENDING:
        raise FanoutError(f"This fan-out is already settled ({group.outcome.value})")
