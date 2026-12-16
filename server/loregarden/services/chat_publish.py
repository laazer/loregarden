"""Land a chat turn's work, and say where it went either way.

An acting chat turn writes real code. Until this module existed nothing then
happened to it: no commit, no branch, no report — the edits simply sat in
whatever checkout the turn ran in, discoverable only by an operator who thought
to run `git status`. Two of them were found that way, a day later, on `main`.

So this does two things, and the second matters as much as the first:

1. Runs the workspace's configured publish steps, through the same
   `git_automation` chain a ticket's stage run uses.
2. Returns a note for the reply saying what happened — including, and
   especially, when the policy published nothing. A thread whose work is sitting
   uncommitted on a branch nobody has been told about is the same silent failure
   as the loose edits on `main`, just better hidden.

The two surfaces differ on the first point only. A Home chat thread owns its
branch and nothing else will ever publish it, so it publishes its own work. A
ticket triage turn writes into the ticket's worktree — publishing there would
open a pull request out of a conversation — so it commits through the same
helper a writing stage uses, without pushing, and reports what happened. It
never claims a later stage will commit the files.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import (
    AgentRun,
    BaxterChatMessage,
    BaxterChatSession,
    Ticket,
    Workspace,
    Worktree,
)
from loregarden.models.domain.chat_primitives import PrCyclePart
from loregarden.models.domain.merge_queue_enums import (
    MERGE_QUEUE_TERMINAL_STATES,
    MergeQueueState,
)
from loregarden.models.domain.merge_queue_tables import MergeQueueEntry
from loregarden.services.git.git_automation import (
    AutomationResult,
    StepResult,
    publish_run,
    subject_for_chat_session,
)
from loregarden.services.git.git_automation_config import base_branch, resolve_git_automation
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.own_tree_files import excluding_own_files
from loregarden.services.runs.run_worktree_commit import (
    RunWorktreeCommit,
    WorktreeCommitSkip,
    commit_succeeded_run_worktree,
)
from loregarden.services.workspace_paths import resolve_run_root, resolve_workspace_root
from sqlmodel import Session, col, or_, select

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TurnPublishOutcome:
    """What became of an acting turn's edits, in words an operator can act on."""

    #: Where the turn actually wrote. The shared workspace checkout when no
    #: worktree could be used, which is the case the note must not hide.
    repo_root: Path
    #: The branch the work is on, or "" when the turn ran in the shared checkout
    #: and is therefore on whatever the operator had checked out.
    branch: str
    #: Whether the turn left uncommitted changes behind.
    dirty: bool
    #: The publish chain's report. None when nothing tried to publish — either
    #: the turn changed nothing, or this surface deliberately does not publish.
    automation: AutomationResult | None
    #: Set when this surface leaves publishing to something else, naming what.
    #: Distinct from an automation of None with no handler: "nobody published
    #: this" and "the ticket's pipeline will" need different advice.
    deferred_to: str = ""
    #: Commits on the thread's branch that neither the base nor any remote
    #: reached when the turn settled, before publishing (the steps say what then
    #: became of them): work the agent committed itself, which leaves the tree clean and
    #: is just as stranded as an uncommitted edit until something pushes it.
    unpublished_commits: int = 0

    @property
    def left_work(self) -> bool:
        """Whether there is anything on this checkout nobody has published yet."""
        return self.dirty or self.unpublished_commits > 0

    def cycle_part(self, workspace_slug: str) -> PrCyclePart | None:
        """The `pr_cycle` card for this publish, or None when nothing was pushed.

        Only a push runs the pre-push suite, so a publish whose chain never
        reached `push` (commit-only, or stopped at `commit`) has no cycle to show.
        """
        if not self.branch or self.automation is None:
            return None
        push = next((step for step in self.automation.steps if step.step == "push"), None)
        if push is None:
            return None
        return PrCyclePart(
            workspace_slug=workspace_slug,
            branch=self.branch,
            pre_push="passed" if push.ok else "failed",
            pre_push_detail="" if push.ok else push.detail,
        )

    def as_note(self) -> str:
        """:meth:`summary` as a block to append to a reply, or "" if silent."""
        summary = self.summary()
        return f"\n\n---\n{summary}" if summary else ""

    def summary(self) -> str:
        """One sentence on where the work is, or "" when there is nothing to say.

        Empty only when the checkout holds nothing unpublished — the one case
        where there is genuinely nothing to tell anyone. Separate from :meth:`as_note` because
        the Home rail delivers this as a message of its own rather than appended
        to a reply, and a leading `---` in a standalone message is a rule across
        an empty bubble.
        """
        if not self.left_work:
            return ""

        where = f"`{self.branch}`" if self.branch else f"`{self.repo_root}` (shared checkout)"
        if self.deferred_to:
            return f"**Work left on {where}**, for {self.deferred_to} to commit."

        commits = _commits(self.unpublished_commits)
        if (self.automation is None or not self.automation.steps) and not self.dirty:
            return (
                f"**{commits} on {where}, not pushed.** This workspace's git "
                "automation has publishing off, so nothing pushed them or opened "
                "a pull request. Push the branch yourself, or turn `push` and "
                "`open_pr` on in the workspace's orchestration profile."
            )

        if self.automation is None or not self.automation.steps:
            return (
                f"**Work left on {where}, uncommitted.** "
                "This workspace's git automation has `commit` off, so nothing was "
                "published. Commit it yourself, or turn the step on in the "
                "workspace's orchestration profile."
            )

        failure = self.automation.failure
        if failure:
            return (
                f"**Work is on {where}, but publishing stopped at "
                f"`{failure.step}`:** {failure.detail}"
            )

        steps = [step.step for step in self.automation.steps]
        if steps == ["commit"]:
            # The common case under a commit-only policy, and "published" would
            # overstate it: the branch is local, and a reader who believed
            # otherwise would go looking for a pull request that is not there.
            if self.dirty:
                return f"**Committed to {where}.** Not pushed."
            return f"**{commits} on {where}.** Not pushed."

        done = ", ".join(f"`{step}`" for step in steps)
        line = f"**Published from {where}:** {done}."
        if self.automation.pr_url:
            line += f" {self.automation.pr_url}"
        return line


def _commits(count: int) -> str:
    return "1 commit" if count == 1 else f"{count} commits"


def unpublished_commits(repo_root: Path, base: str) -> int | None:
    """Commits at HEAD that no remote ref reaches and whose patch ``base`` lacks.

    Both halves are needed. Reachability alone counted landed work: the merge
    queue squashes the branch and deletes it, so a commit already on the base
    is reachable from nothing, and Drive woke four times to publish it (#1347,
    #1349, #1351, #1353); asking the queue for an identical head fixed only the
    branches it merged itself, and a re-squashed landing still read as unpushed.
    Patch equivalence alone would count work pushed to its own branch and
    waiting on a pull request, which is published and nobody's to push again.

    None when git could not count (logged): each caller decides what an
    unknown count means for it, and a display must not render it as zero.
    """
    unreached = _git_shas(
        repo_root,
        ["rev-list", "HEAD", "--not", base, "--remotes"],
        f"count unpublished commits against {base}",
    )
    if unreached is None:
        return None
    if not unreached:
        return 0
    # `+ <sha>` is a commit the base carries no equivalent of; `- <sha>` is one it does.
    absent = _git_shas(
        repo_root,
        ["cherry", base, "HEAD"],
        f"compare HEAD's patches against {base}",
        keep=lambda line: line.startswith("+"),
    )
    if absent is None:
        return None
    return len(unreached & absent)


def _git_shas(
    repo_root: Path,
    args: list[str],
    what: str,
    keep: Callable[[str], bool] = lambda _line: True,
) -> set[str] | None:
    """The commit shas `args` lists, or None when git could not say (logged)."""
    read = run_git(args, cwd=repo_root, check=False, capture_output=True, text=True)
    if read.returncode != 0:
        logger.warning("Could not %s in %s: %s", what, repo_root, (read.stderr or "").strip())
        return None
    return {line.split()[-1] for line in read.stdout.splitlines() if line.strip() and keep(line)}


def _is_dirty(repo_root: Path) -> bool | None:
    """Whether `repo_root` has uncommitted changes. None if git could not say.

    Three-valued on purpose: "clean" and "unreadable" must not collapse, because
    "clean" is what suppresses the note that tells the operator where their work
    is.
    """
    status = run_git(
        ["status", "--porcelain", *excluding_own_files(repo_root)],
        cwd=repo_root,
        check=False,
        capture_output=True,
        text=True,
    )
    if status.returncode != 0:
        logger.warning(
            "Could not read git status in %s: %s",
            repo_root,
            (status.stderr or "").strip(),
        )
        return None
    return bool(status.stdout.strip())


@dataclass(frozen=True)
class _TurnCheckout:
    run: AgentRun
    repo_root: Path
    branch: str
    dirty: bool
    #: Only counted on a branch the turn owns; 0 in the shared checkout, whose
    #: commits are the operator's.
    unpublished_commits: int = 0


def _inspect(session: Session, run_id: str, workspace: Workspace) -> _TurnCheckout | None:
    """Where this turn ran and whether it left anything, or None if it had no run."""
    run = session.get(AgentRun, run_id) if run_id else None
    if run is None:
        return None

    repo_root = resolve_run_root(session, run, resolve_workspace_root(workspace))
    worktree = session.get(Worktree, run.worktree_id) if run.worktree_id else None
    branch = worktree.branch if worktree else ""
    # An unreadable status counts as dirty: the note is the only thing that tells
    # the operator where to look, and staying quiet because git would not answer
    # is exactly the failure this module exists to prevent.
    return _TurnCheckout(
        run=run,
        repo_root=repo_root,
        branch=branch,
        dirty=_is_dirty(repo_root) is not False,
        unpublished_commits=(
            # Unknown reads as 0 here: the uncommitted check still reports a
            # tree git cannot read, and "N commits not pushed" said on a guess
            # would send the operator looking for work that may not exist.
            (unpublished_commits(repo_root, base_branch(workspace)) or 0) if branch else 0
        ),
    )


def publish_chat_turn(
    session: Session,
    run_id: str,
    chat_session: BaxterChatSession,
    workspace: Workspace,
) -> TurnPublishOutcome | None:
    """Publish what a Home chat turn wrote, and report where it ended up.

    Returns None only when there is no run to publish from — an advisory turn,
    or an adapter that never opened one. Every other path returns an outcome,
    including the ones that published nothing.
    """
    checkout = _inspect(session, run_id, workspace)
    if checkout is None:
        return None
    if not checkout.dirty and (
        not checkout.unpublished_commits
        or _carried_by_the_queue(session, workspace.id, _head_sha(checkout.repo_root))
    ):
        return TurnPublishOutcome(
            repo_root=checkout.repo_root, branch=checkout.branch, dirty=False, automation=None
        )

    # A clean tree with commits ahead still runs the chain: `commit` answers
    # "nothing to commit" and `push`/`open_pr` publish what the agent committed.
    automation = publish_run(
        session,
        checkout.run,
        workspace,
        subject_for_chat_session(session, checkout.run, chat_session),
        resolve_git_automation(workspace),
    )
    if not automation.ok:
        logger.warning(
            "Chat thread %s could not publish: %s", chat_session.id, automation.as_dict()
        )
    return TurnPublishOutcome(
        repo_root=checkout.repo_root,
        branch=checkout.branch,
        dirty=checkout.dirty,
        automation=automation if automation.steps else None,
        unpublished_commits=checkout.unpublished_commits,
    )


def report_ticket_turn(
    session: Session,
    run_id: str,
    ticket: Ticket,
    workspace: Workspace,
) -> TurnPublishOutcome | None:
    """Commit a ticket triage turn's dirty worktree, or report why it was not.

    The ticket's pipeline owns that branch, so this path must not push or open a
    PR. It calls `commit_succeeded_run_worktree` with the still-RUNNING triage
    run so a live sibling writer is the only `live_writer` skip. `deferred_to`
    stays empty: no later stage is going to commit this for the operator.
    """
    checkout = _inspect(session, run_id, workspace)
    if checkout is None:
        return None
    if not checkout.dirty:
        return TurnPublishOutcome(
            repo_root=checkout.repo_root,
            branch=checkout.branch,
            dirty=False,
            automation=None,
        )
    result = commit_succeeded_run_worktree(session, ticket, checkout.run)
    return TurnPublishOutcome(
        repo_root=checkout.repo_root,
        branch=checkout.branch,
        dirty=True,
        automation=_ticket_turn_automation(result),
    )


def _ticket_turn_automation(result: RunWorktreeCommit) -> AutomationResult | None:
    """Map the helper onto existing Home-rail copy. Never sets deferred_to."""
    if result.committed:
        return AutomationResult(steps=[StepResult("commit", True)])
    if result.skipped is WorktreeCommitSkip.LIVE_WRITER:
        return AutomationResult(
            steps=[StepResult("commit", False, "another agent run is still writing this worktree")]
        )
    if result.error:
        return AutomationResult(steps=[StepResult("commit", False, result.error)])
    return None


@dataclass(frozen=True)
class UnpushedThreadWork:
    branch: str
    commits: int


def unpushed_thread_work(
    session: Session, chat_session: BaxterChatSession
) -> UnpushedThreadWork | None:
    """Commits the thread's latest turn left on its branch that no remote has.

    None when there are none, when the turn had no branch of its own, or when
    the workspace's git automation does not push (there "not pushed" is the
    policy, already said on the thread, not a stall). A Drive thread's three
    fixes sat like this behind a publish that failed, and nothing looked.
    """
    workspace = session.get(Workspace, chat_session.workspace_id)
    if workspace is None or not resolve_git_automation(workspace).push:
        return None
    run_id = session.exec(
        select(BaxterChatMessage.run_id)
        .where(
            BaxterChatMessage.session_id == chat_session.id,
            col(BaxterChatMessage.run_id).is_not(None),
        )
        .order_by(col(BaxterChatMessage.created_at).desc())
        .limit(1)
    ).first()
    if not run_id:
        return None
    run = session.get(AgentRun, run_id)
    worktree = session.get(Worktree, run.worktree_id) if run and run.worktree_id else None
    if run is None or worktree is None or not worktree.branch:
        return None
    repo_root = resolve_run_root(session, run, resolve_workspace_root(workspace))
    if not repo_root.is_dir():
        # The worktree was reaped; whatever it held is no longer the thread's to push.
        return None
    commits = unpublished_commits(repo_root, base_branch(workspace))
    if not commits:
        return None
    if _carried_by_the_queue(session, workspace.id, _head_sha(repo_root)):
        return None
    branch = _checked_out_branch(repo_root) or worktree.branch
    return UnpushedThreadWork(branch=branch, commits=commits)


def _head_sha(repo_root: Path) -> str:
    """The commit `repo_root` has checked out, or "" when git could not say."""
    return _git_line(repo_root, ["rev-parse", "HEAD"], "read HEAD")


def _checked_out_branch(repo_root: Path) -> str:
    """The branch `repo_root` is on now, or "" when detached or unreadable.

    A worktree's recorded branch is the one it was created on; a turn that
    checks another branch out leaves the two different, and the count is taken
    from HEAD. Naming the recorded branch while measuring HEAD sends an
    operator to a branch holding none of the commits the label claims.
    """
    name = _git_line(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"], "read the branch")
    return "" if name == "HEAD" else name


def _git_line(repo_root: Path, args: list[str], what: str) -> str:
    read = run_git(args, cwd=repo_root, check=False, capture_output=True, text=True)
    if read.returncode != 0:
        logger.warning("Could not %s in %s: %s", what, repo_root, (read.stderr or "").strip())
        return ""
    return read.stdout.strip()


def _carried_by_the_queue(session: Session, workspace_id: str, head_sha: str) -> bool:
    """Whether the merge queue merged exactly this commit, or is landing it now.

    Merged: the queue lands a squashed commit of its own and the source branch
    is then deleted, so a landed head is reachable from neither the base nor any
    remote ref: `unpublished_commits` counts it as never pushed, and Drive woke
    the thread to publish work already on the base. Four no-op pull requests
    were opened from that reading before this asked the queue.

    Landing: while it stages, the queue pushes its own cut to the PR's head
    branch, so the remote ref moves off this commit and it reads as unpushed
    again. Pushing it then is refused as non-fast-forward, and if it ever went
    through it would overwrite the commit the queue is testing. On 2026-12-16
    PR #1455's thread reported a failed publish for exactly that. "" (git could
    not read HEAD) is never carried.
    """
    if not head_sha:
        return False
    carried = session.exec(
        select(MergeQueueEntry.id).where(
            MergeQueueEntry.workspace_id == workspace_id,
            MergeQueueEntry.head_sha == head_sha,
            or_(
                MergeQueueEntry.state == MergeQueueState.MERGED,
                col(MergeQueueEntry.state).not_in(MERGE_QUEUE_TERMINAL_STATES),
            ),
        )
    ).first()
    return carried is not None
