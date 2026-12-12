"""Bring a ticket's branch up to its target when a plain merge conflicts.

Before a stage runs, the ticket's branch takes its target (the tree's
integration branch, or the base): a prerequisite that landed since the branch
was cut must be in the tree the agent works on (769, 779). A conflict there
raised and blocked the ticket, and nothing resolved it. On 2026-10-14 that
held three tickets and paused an initiative's autopilot: 918 and 920, whose
only commits were 801's from before 491's tree reached main (so their work was
already on the target, and only history conflicted), and 954, with seven
commits of real work against a `chat_branch_sweep.py` main had rewritten.

Four answers, tried in order, before a person is asked:

1. **The branch adds nothing the target lacks** (`work_landed.landing_commit`: some
   commit in the target's history already holds all of it, which a squash
   merge leaves invisible to ancestry). The branch is moved to the target by
   compare-and-swap. Its commits stay in the reflog, and their content is on
   the target. 918 and 920.
2. **It holds a squash of the target, not the target** (`squash_twin`: a
   branch commit and a target commit with the same tree, neither side's
   ancestor). The target commit is recorded as merged with the branch's own
   tree, which changes no file, and the merge is previewed again. On
   2026-10-20 lg-external-harness-1026 had merged `publish_tree`'s squash of
   its integration branch; two checkout merges then conflicted in seven test
   files it already held, each costing a 900s merge turn.
3. **Its own commits apply to the target, and the rest is held there**
   (`branch_replay`): the branch was cut from an integration branch that has
   since been squashed and moved, so it carries history its target replaced.
   Its own commits are replayed onto the target and the branch moved by
   compare-and-swap. Needs the workspace's base, so only where a merge turn
   could run. On 2026-11-13 lg-milestone-that-1424 conflicted in 201 files;
   its six commits touched one.
4. **It has work of its own**: the agent's merge turn
   (`integration_merge_agent.merge_base_by_agent`) merges the target in, in a
   throwaway worktree. Loregarden writes the commit, the workspace gates grade
   what the merge adds, and the branch moves only when it passes. Under the
   same switch and per-tip budget as an integration branch's turn. 954.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import Ticket, Workspace
from loregarden.services.branch_replay import replay_own_commits
from loregarden.services.git import git_checkouts
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_merge_noco import (
    SquashTwin,
    merge_preview,
    record_merged,
    rev,
    squash_twin,
)
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.integration_merge_agent import merge_base_by_agent
from loregarden.services.work_landed import landing_commit
from sqlmodel import Session

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MergeTurnSeat:
    """What an agent's merge turn needs that a git-only caller does not have."""

    session: Session
    workspace: Workspace
    ticket: Ticket


@dataclass(frozen=True)
class TakeTarget:
    """Whether ``branch`` can now take its target; ``moved_from`` is set when
    this moved the branch, so a tree holding it can be brought along."""

    ok: bool
    detail: str = ""
    moved_from: str = ""
    moved_to: str = ""


def take_target(
    repo_root: Path, branch: str, target: str, *, seat: MergeTurnSeat | None = None
) -> TakeTarget:
    """Make ``branch`` able to take ``target``; ``ok`` means the caller's merge can go ahead."""
    branch_sha = rev(repo_root, f"refs/heads/{branch}")
    target_sha = rev(repo_root, target)
    if not branch_sha or not target_sha:
        # Not a conflict, so not this module's to resolve: a repository whose base
        # branch does not exist yet, or a branch not cut yet. Stepping aside keeps
        # the caller's own handling, which already copes with a missing start point
        # (cut from HEAD, or fall back to the shared checkout) and reports the rest.
        # Refusing here blocked a parallel stage that had always run (CI, 2026-10-15).
        return TakeTarget(True, f"nothing to take: cannot read {branch!r} and {target!r}")
    preview = merge_preview(repo_root, branch_sha, target_sha)
    if preview.ok:
        return TakeTarget(True)
    if not preview.conflicted_files:
        return TakeTarget(False, preview.detail)
    original = branch_sha
    settled = _without_a_turn(repo_root, branch, target, branch_sha, target_sha)
    if settled.answer is not None:
        return settled.answer
    conflicted = settled.conflicted_files or preview.conflicted_files
    files = ", ".join(conflicted)
    if seat is None:
        return TakeTarget(False, f"conflicts in {files}, and no merge turn can run on this path")
    current = rev(repo_root, f"refs/heads/{branch}")
    replayed, unreplayed = _replay(
        repo_root, branch, target, current, target_sha, base=base_branch(seat.workspace)
    )
    if replayed is not None:
        if not replayed.ok:
            return replayed
        return TakeTarget(True, moved_from=original, moved_to=replayed.moved_to)
    resolution = merge_base_by_agent(
        seat.session,
        seat.workspace,
        seat.ticket,
        repo_root=repo_root,
        branch=branch,
        base=target,
        files=conflicted,
        about=ticket_branch_brief(seat.ticket, branch=branch, target=target),
    )
    if not resolution.ok:
        return TakeTarget(
            False, f"conflicts in {files}; {resolution.detail}; not replayed: {unreplayed}"
        )
    return TakeTarget(True, moved_from=original, moved_to=rev(repo_root, f"refs/heads/{branch}"))


@dataclass(frozen=True)
class _Settled:
    """What the git-only answers decided: a final ``answer``, or None when only a
    merge turn can go on, with the files still conflicting if a twin moved the
    branch (empty when the first preview's files still stand)."""

    answer: TakeTarget | None = None
    conflicted_files: tuple[str, ...] = ()


def _without_a_turn(
    repo_root: Path, branch: str, target: str, branch_sha: str, target_sha: str
) -> _Settled:
    """Answers 1 and 2 of the module docstring: history alone, no agent."""
    try:
        superseded = landing_commit(repo_root, branch_sha, target_sha)
    except RuntimeError as exc:
        return _Settled(
            TakeTarget(False, f"could not tell whether {target!r} holds {branch!r}: {exc}")
        )
    if superseded:
        return _Settled(
            _move(
                repo_root,
                branch,
                branch_sha,
                target_sha,
                why=f"superseded; {superseded[:12]} holds its work",
            )
        )
    try:
        twin = squash_twin(repo_root, branch_sha, target_sha)
    except RuntimeError as exc:
        return _Settled(
            TakeTarget(
                False, f"could not tell whether {branch!r} holds a squash of {target!r}: {exc}"
            )
        )
    if twin is None:
        return _Settled()
    healed = record_twin(repo_root, branch, branch_sha, twin)
    if not healed.ok:
        return _Settled(healed)
    preview = merge_preview(repo_root, healed.moved_to, target_sha)
    if preview.ok:
        return _Settled(healed)
    if not preview.conflicted_files:
        return _Settled(TakeTarget(False, preview.detail))
    return _Settled(conflicted_files=preview.conflicted_files)


def _replay(
    repo_root: Path, branch: str, target: str, branch_sha: str, target_sha: str, *, base: str
) -> tuple[TakeTarget | None, str]:
    """Answer 3 of the module docstring: a final answer, or None and why it did not replay."""
    try:
        replay = replay_own_commits(repo_root, branch_sha, target_sha, base)
    except RuntimeError as exc:
        logger.warning("Could not replay %s's own commits onto %s: %s", branch, target, exc)
        return None, f"git could not replay it ({exc})"
    if not replay.sha:
        logger.warning("Not replaying %s onto %s: %s", branch, target, replay.detail)
        return None, replay.detail
    moved = _move(
        repo_root,
        branch,
        branch_sha,
        replay.sha,
        why=f"replayed its {replay.replayed} own commit(s) onto {target}",
    )
    return moved, ""


def ticket_branch_brief(ticket: Ticket, *, branch: str, target: str) -> str:
    """What the merge turn is told ``branch`` is, in place of an integration branch's brief."""
    return (
        f"`{branch}` is the branch of {ticket.external_id} ({ticket.title}): its stages run "
        f"on it, and the next one cannot start while it cannot take `{target}`, the branch "
        f"its work lands on. `{target}` holds work that has already landed; `{branch}` holds "
        "this ticket's own work so far."
    )


def _move(repo_root: Path, branch: str, old: str, new: str, *, why: str) -> TakeTarget:
    """Compare-and-swap the TICKET branch, bringing the worktrees holding it along.

    One of the three writers that can move a branch a ticket's own worktree has
    checked out, and a caller of `integration_branch_moves` in neither
    direction, so the guard is called here too (lg-milestone-that-3250). It is
    `git_checkouts`, a leaf with no database in it, because these paths may hold
    no `MergeTurnSeat` and so nothing to pass one.
    """
    try:
        holding = git_checkouts.checkouts_holding(repo_root, branch)
        in_the_way = git_checkouts.refuse_before_moving(holding, before=old, after=new)
    except git_checkouts.CheckoutLookupError as exc:
        return TakeTarget(
            False,
            f"{branch} was not moved: whether a worktree has it checked out could not be "
            f"read, and 'unknown' is not 'nobody': {exc}",
        )
    if in_the_way:
        return TakeTarget(False, f"{branch} was not moved: {in_the_way}")
    moved = run_git(
        [
            "update-ref",
            "-m",
            f"loregarden: {branch} {why}",
            f"refs/heads/{branch}",
            new,
            old,
        ],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if moved.returncode != 0:
        return TakeTarget(
            False,
            f"{branch} moved while it was being brought up: "
            f"{(moved.stderr or moved.stdout).strip()}",
        )
    stale = git_checkouts.align_after_moving(holding, before=old, after=new)
    if stale:
        return TakeTarget(
            False, f"{branch} has already moved to {new[:12]} and the move is refused: {stale}"
        )
    logger.warning(
        "Moved %s from %s to %s: %s (the old tip stays in the reflog)",
        branch,
        old[:12],
        new[:12],
        why,
    )
    return TakeTarget(True, moved_from=old, moved_to=new)


def record_twin(repo_root: Path, branch: str, branch_sha: str, twin: SquashTwin) -> TakeTarget:
    """Give ``branch`` the history its squash of the target left out.

    ``twin.on_branch`` is a snapshot the target also holds, as
    ``twin.on_target``, so recording that commit as merged changes no file
    and is true: from there on the branch has everything it had. Later merges
    of the target then compare from it, not from the base the two diverged at.
    """
    subject = (
        f"Record {twin.on_target[:12]} as merged into {branch}; tree unchanged\n\n"
        f"{twin.on_branch[:12]} on {branch} is the same snapshot as {twin.on_target[:12]} "
        "on its target, with none of its history (a squash of the target, merged in)."
    )
    recorded = record_merged(
        repo_root, branch=branch, branch_sha=branch_sha, merged_sha=twin.on_target, subject=subject
    )
    if not recorded.ok:
        return TakeTarget(
            False,
            f"{branch} holds {twin.on_branch[:12]}, a copy of {twin.on_target[:12]} with no "
            f"shared history, and recording the merge failed: {recorded.detail}",
        )
    logger.warning(
        "Recorded %s as merged into %s (%s, tree unchanged): %s on the branch is the same "
        "snapshot with none of its history",
        twin.on_target[:12],
        branch,
        recorded.sha[:12],
        twin.on_branch[:12],
    )
    return TakeTarget(True, moved_from=branch_sha, moved_to=recorded.sha)
