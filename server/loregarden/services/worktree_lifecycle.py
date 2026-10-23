"""Retiring a ticket's worktree, on completion and after a crash.

Worktrees are cheap to create and easy to leak: the queue has leaked both slots
and directories before, and a server restart mid-run leaves a row saying
"active" for a tree nothing is working in. Two entry points close that:
`release_ticket_worktree` when a ticket reaches a terminal state, and
`reconcile_worktrees` at startup for everything the last process left behind.

Uncommitted work is never destroyed. Removing a checkout is only safe because
the branch's commits outlive it in the shared object store, and that argument
has three premises the destructive step now checks instead of assuming: the tree
holds no changes (tracked *or* untracked), HEAD reaches no commit that no ref
reaches, and the branch holds commits its base does not. The first and the last
ask whether anything *survives* removing the checkout; the middle one asks the
other question, of HEAD, because an interrupted rebase or a `git bisect` leaves
a commit no branch, tag or remote ref can reach while both branch-shaped
premises still hold. The external-harness path never commits at stage
transitions, so a ticket driven that way reaches its terminal state with the
first and last premises both false — an
observed case had 1164 uncommitted lines across seven files and an empty
`git log base..HEAD`. Any premise failing keeps the tree on disk, with a log
line naming which one.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from loregarden.core.state_machine import StateMachine
from loregarden.models.domain import (
    BaxterChatSession,
    Ticket,
    Workspace,
    Worktree,
    WorktreeState,
)
from loregarden.services.git_subprocess import run_git
from loregarden.services.publish_ref import comparison_ref
from loregarden.services.workspace_paths import resolve_workspace_root
from loregarden.services.worktree_service import CleanupRefusal, WorktreeService
from sqlmodel import Session, select

logger = logging.getLogger(__name__)


def _is_dirty(path: Path) -> bool:
    """True when the tree holds changes no commit has captured.

    `--untracked-files=all` is explicit rather than implied: untracked files are
    the majority of what an agent produces before its first commit (three of the
    seven files in the observed near-miss), and `status.showUntrackedFiles=no` in
    a repo's config would otherwise turn this guard into a rubber stamp.
    """
    status = run_git(
        ["status", "--porcelain", "--untracked-files=all"],
        cwd=str(path),
        check=False,
        capture_output=True,
        text=True,
    )
    if status.returncode != 0:
        # An unreadable tree is not a tree we should be deleting.
        return True
    return bool(status.stdout.strip())


def _base_ref(path: Path, parent_branch: str) -> str | None:
    """The ref the ticket branch was cut from, as this checkout can name it.

    The remote-tracking ref is preferred: it is what a later PR would be opened
    against, so it is the ref that decides whether a commit is worth preserving.
    An integration branch is the exception: the remote never holds its history,
    so its local ref is the branch (`publish_ref.comparison_ref`). The local
    branch is also the fallback for a repository with no remote.
    """
    for ref in dict.fromkeys((comparison_ref(parent_branch), parent_branch)):
        probe = run_git(
            ["rev-parse", "--verify", "--quiet", ref],
            cwd=str(path),
            check=False,
            capture_output=True,
            text=True,
        )
        if probe.returncode == 0:
            return ref
    return None


def _has_preserved_commits(path: Path, worktree: Worktree) -> bool:
    """True when the branch holds commits its base does not.

    Those commits are the entirety of what survives removing the checkout. The
    question is asked of the *branch*, not of the tree's HEAD, because a branch
    ref is what keeps commits reachable once the worktree is gone — work
    committed on a detached HEAD counts for nothing here, and should not.

    A base that cannot be resolved, or a `rev-list` that fails, answers False:
    an unprovable premise is not a satisfied one.
    """
    base = _base_ref(path, worktree.parent_branch)
    if base is None:
        return False
    counted = run_git(
        ["rev-list", "--count", f"{base}..{worktree.branch or 'HEAD'}"],
        cwd=str(path),
        check=False,
        capture_output=True,
        text=True,
    )
    if counted.returncode != 0:
        return False
    total = counted.stdout.strip()
    return total.isdigit() and int(total) > 0


def _has_stranded_commits(path: Path) -> bool:
    """True when HEAD reaches a commit that no ref reaches.

    The counterpart of :func:`_has_preserved_commits`, and a different question:
    that one asks whether anything survives removing the checkout, which is a
    property of the *branch*. This one asks whether anything dies, which is a
    property of HEAD measured against every ref there is. Both must hold.

    `HEAD --not --branches --tags --remotes` is the only spelling that answers
    it. `--not --all` includes HEAD itself and so answers 0 for the very shape
    this is guarding against; dropping any of the three ref classes over-refuses
    a commit something still reaches. A remote-tracking ref counts as a ref:
    a commit reachable only from `origin/x` is published and genuinely outlives
    the checkout.

    Fails closed, like the premises beside it. A non-zero exit (an unborn HEAD
    answers 128, so does a ref pointing at a missing object) or a count that is
    not a number keeps the checkout: an unprovable premise is not a satisfied
    one.
    """
    counted = run_git(
        ["rev-list", "--count", "HEAD", "--not", "--branches", "--tags", "--remotes"],
        cwd=str(path),
        check=False,
        capture_output=True,
        text=True,
    )
    if counted.returncode != 0:
        return True
    total = counted.stdout.strip()
    if not total.isdigit():
        return True
    return int(total) > 0


def _service_for(session: Session, workspace_id: str) -> WorktreeService | None:
    workspace = session.get(Workspace, workspace_id)
    if not workspace:
        return None
    return WorktreeService(session, repo_path=str(resolve_workspace_root(workspace)))


class KeepReason(StrEnum):
    """Why a finished worktree's checkout stays on disk."""

    UNCOMMITTED = "uncommitted changes"
    STRANDED_HEAD = "a commit no branch or tag reaches"
    NOTHING_COMMITTED = "no commits beyond its base"


def _keep_reason(worktree: Worktree) -> KeepReason | None:
    """The premise that fails for removing this checkout, or None when all hold.

    Ordered by what the operator can act on. Uncommitted work is destroyed
    outright, so it is said first; a stranded commit survives in the object
    store and only loses its last reference, and its reason names the recovery;
    an empty branch is last, because when a tree also holds one of the other
    two, its emptiness is a consequence rather than the cause.
    """
    path = Path(worktree.worktree_path) if worktree.worktree_path else None
    if path is None or not path.is_dir():
        return None
    if _is_dirty(path):
        return KeepReason.UNCOMMITTED
    if _has_stranded_commits(path):
        return KeepReason.STRANDED_HEAD
    if not _has_preserved_commits(path, worktree):
        return KeepReason.NOTHING_COMMITTED
    return None


def checkout_loss(path: Path) -> KeepReason | None:
    """What removing the checkout at `path` would destroy, or None when nothing.

    The two premises of `_keep_reason` that are about the *tree*, for a caller
    that holds a path rather than a `Worktree` row (disk cleanup, which sees
    every repository's worktrees, tracked or not). `NOTHING_COMMITTED` is left
    out on purpose: it is a ticket's question ("did the agent produce
    anything?"), and an empty clean checkout loses nothing when it goes.
    """
    if _is_dirty(path):
        return KeepReason.UNCOMMITTED
    if _has_stranded_commits(path):
        return KeepReason.STRANDED_HEAD
    return None


def _reason_detail(reason: KeepReason, worktree: Worktree) -> str:
    """What this refusal is about, for one tree, in the words it is reported in.

    One home for the per-reason wording, read by both `retire_worktree`'s
    warning and `_kept_summary`'s grouped lines. A member with no detail of its
    own repeats its own value, never a neighbour's sentence.
    """
    if reason is KeepReason.UNCOMMITTED:
        return "the changes exist in this tree and nowhere else"
    if reason is KeepReason.STRANDED_HEAD:
        return (
            f"HEAD has moved off {worktree.branch or 'the branch'}; put a branch "
            "or a tag on the commit to keep it"
        )
    if reason is KeepReason.NOTHING_COMMITTED:
        return f"{worktree.branch or 'HEAD'} = {worktree.parent_branch}"
    return reason.value


#: What `retire_worktree` reports when every premise held and the removal was
#: attempted and raised — a permission error, a busy file, an NFS stall. Often
#: transient, so the clause invites the retry that usually clears it. The value
#: is byte-identical to what lg-external-harness-954 measured against the
#: four-line toast clamp, and stays so.
REMOVAL_FAILED = "removing its checkout failed"

#: Its never-retryable counterpart: the recorded path is not under the
#: service's base, so nothing was attempted and no boot will settle it. A
#: separate clause rather than a reworded first one, because "removing its
#: checkout failed" invites a retry that cannot work here.
REMOVAL_REFUSED_OUTSIDE_BASE = "its checkout is outside the worktrees folder"

#: The one place the two vocabularies are paired, read only by
#: `retire_worktree`. A mapping rather than a branch per member so a member
#: added later has no clause and fails loudly instead of inheriting a sentence
#: written for the other cause.
_FAILURE_CLAUSE: dict[CleanupRefusal, str] = {
    CleanupRefusal.REMOVE_RAISED: REMOVAL_FAILED,
    CleanupRefusal.OUTSIDE_BASE: REMOVAL_REFUSED_OUTSIDE_BASE,
}


@dataclass(frozen=True)
class Retirement:
    """Whether a checkout is gone, and if not, which of the two reasons it is.

    Three answers, and the collapse this exists to prevent is between the last
    two: a premise *chose* to keep the tree, or the removal was attempted and
    failed. Both leave a directory on disk and neither has a `KeepReason` for
    the second, so a `KeepReason | None` return said "removed" about a checkout
    a permission error had just refused to unlink — `release_ticket_worktree`
    answered True, `delete_chat_session` dropped the row that owned the
    directory, and the chat sweep deleted the branch out from under it
    (lg-external-harness-954). `removed` is this function's own decision and is
    never inferred from the other two fields, nor copied from the seam's bool.
    """

    removed: bool
    #: Why we chose not to remove it — `_keep_reason`'s vocabulary, unchanged.
    keep_reason: KeepReason | None = None
    #: Empty unless a removal was attempted and failed.
    failure: str = ""
    #: The seam's own member, so `delete_chat_session` can pick a sentence
    #: without parsing `failure`'s prose: the boot log and the delete toast need
    #: different words for the same cause, so the prose cannot be the
    #: discriminator. Additive and defaulted — no existing caller sets it, and
    #: no `__post_init__` pairs it with `failure`, because a caller legitimately
    #: constructs `failure` alone.
    refusal: CleanupRefusal | None = None

    @property
    def kept_because(self) -> str:
        """Words for a caller to print, or empty when the checkout went.

        A failure outranks a premise. No branch here sets both, but the order is
        the one a caller constructing a `Retirement` by hand would get wrong,
        and reporting a premise that chose nothing about a removal that failed
        is the whole defect restated one layer up.
        """
        return self.failure or (self.keep_reason.value if self.keep_reason else "")


@dataclass(frozen=True)
class ChatWorktreeHold:
    """A chat thread's checkout that stayed on disk, and whether anything tried.

    `delete_chat_session` refuses the delete either way — the row is the only
    thing that owns the directory and no sweeper reaps a chat checkout — but the
    two holds need different words. "Commit or discard it" cannot clear a
    permission error, so the fact travels here and the sentence stays with the
    caller that raises.
    """

    worktree: Worktree
    #: Which refusal the seam answered, or `None` when nothing was attempted —
    #: a premise chose to keep the tree, or the workspace could not be resolved.
    #: The member, not a bool: "clear the path, then delete again" is the wrong
    #: instruction for a checkout outside the worktrees folder.
    refusal: CleanupRefusal | None = None


def retire_worktree(session: Session, service: WorktreeService, worktree: Worktree) -> Retirement:
    """Remove a worktree's checkout, unless doing so would lose something.

    Returns a `Retirement`: whether the checkout is gone, and when it is not,
    whether a premise refused or the removal itself failed. `removed` is the one
    thing that says the checkout went; a failed removal reported as a removal
    would tell three callers a checkout is gone while it is still on disk — the
    sweep would delete the published remote ref it had just kept, and
    `delete_chat_session` would drop the row that owns the directory. The
    reason is carried rather than collapsed into a bool because
    `chat_branch_sweep` reports to an operator *which* premise fired, and a
    sweep that says "uncommitted work" about a stranded commit sends them
    looking for edits that are not there.

    Public because `chat_branch_sweep` deletes on the strength of it unattended,
    and the refusals in `_keep_reason` are the whole safety argument for that. A
    sweep reaching in through an underscore is how a safety bar gets relaxed by
    someone who never saw the caller relying on it.

    The refusal is on `reason is not None`, never a branch per member: the
    fallthrough here is the destructive step, so a `KeepReason` this function
    has no case for would delete the checkout it was added to protect.
    """
    reason = _keep_reason(worktree)
    if reason is not None:
        logger.warning(
            "Worktree %s at %s kept on disk: %s (%s)",
            worktree.id,
            worktree.worktree_path,
            reason.value,
            _reason_detail(reason, worktree),
        )
        return Retirement(removed=False, keep_reason=reason)
    refusal = service.remove_checkout(worktree)
    if refusal is not None:
        logger.warning(
            "Worktree %s at %s satisfied every premise but its removal failed (%s); "
            "the checkout is still on disk and still owned",
            worktree.id,
            worktree.worktree_path,
            refusal.value,
        )
        return Retirement(removed=False, failure=_FAILURE_CLAUSE[refusal], refusal=refusal)
    return Retirement(removed=True)


def _kept_summary(kept: dict[KeepReason, list[Worktree]]) -> str:
    """One grouped block for every finished tree startup left on disk.

    A restart after a busy week kept a dozen trees, each as its own wall-width
    line; grouped by reason, the two that hold real work stand apart from the
    ten that merely hold nothing.
    """
    total = sum(len(trees) for trees in kept.values())
    lines = [f"Kept {total} finished ticket worktree(s) on disk:"]
    for reason in KeepReason:
        trees = kept.get(reason, [])
        if not trees:
            continue
        lines.append(f"  {reason.value} ({len(trees)}):")
        for tree in sorted(trees, key=lambda t: t.worktree_path or ""):
            lines.append(f"    {tree.worktree_path or tree.id}  [{_reason_detail(reason, tree)}]")
    return "\n".join(lines)


def release_ticket_worktree(session: Session, ticket: Ticket) -> bool:
    """Remove the worktree a finished ticket was using. Returns True if removed.

    The ticket's branch survives — its commits live in the shared repository's
    object store, so a PR opened later still has them. Only the checkout goes.
    That holds exactly as far as `retire_worktree` proves it does: a tree with
    local changes, a HEAD carrying a commit no ref reaches, or a branch carrying
    no commits of its own, is kept instead. So is one whose removal was tried
    and failed, which answers False here rather than claiming a checkout that
    is still on disk is gone.
    """
    if ticket.state not in StateMachine.TERMINAL_TICKET_STATES:
        return False

    service = _service_for(session, ticket.workspace_id)
    if not service:
        return False

    worktree = service.active_worktree_for_ticket(ticket.id)
    if not worktree:
        return False
    return retire_worktree(session, service, worktree).removed


def release_chat_worktree(
    session: Session, chat_session: BaxterChatSession
) -> ChatWorktreeHold | None:
    """Remove the worktree a chat thread was using.

    Returns None when nothing is left holding the thread, and otherwise a
    `ChatWorktreeHold` — a failure that carries its subject, so a caller can
    say which branch and which directory rather than "no", and carries whether
    a removal was *attempted*, so it can say why rather than guessing.

    The conversational counterpart of :func:`release_ticket_worktree`, and
    subject to the same refusals: `retire_worktree` keeps a tree with
    uncommitted changes, a HEAD holding a commit no ref reaches, or a branch
    carrying no commits of its own, because removing any of them loses work. A
    removal that failed is returned here too — the thread still has a checkout,
    so the caller must not drop the row that owns it.
    """
    # Read the row before the service, so a workspace that cannot be resolved
    # still reports the tree it is leaving behind. Deriving it from the service
    # instead made that case return "nothing to release", and the checkout was
    # then orphaned on disk with the column set to NULL by the delete.
    worktree = session.exec(
        select(Worktree)
        .where(Worktree.chat_session_id == chat_session.id)
        .where(Worktree.state == WorktreeState.ACTIVE)
    ).first()
    if worktree is None:
        return None

    service = _service_for(session, chat_session.workspace_id)
    if service is None:
        logger.warning(
            "Chat session %s has no resolvable workspace; its worktree at %s stays put",
            chat_session.id,
            worktree.worktree_path,
        )
        # Nothing was attempted — there was no service to attempt it with — so
        # this is a hold, not a failed removal, and the caller keeps the wording
        # written for a tree the server chose to leave alone.
        return ChatWorktreeHold(worktree=worktree)

    outcome = retire_worktree(session, service, worktree)
    if outcome.removed:
        return None
    return ChatWorktreeHold(worktree=worktree, refusal=outcome.refusal)


def _report_failed_cleanup(
    worktree: Worktree, refusal: CleanupRefusal, worktree_base: Path
) -> None:
    """Say that a row startup meant to settle did not settle, and which kind.

    `reconcile_worktrees` calls `remove_checkout` directly rather than through
    `retire_worktree`, because it reads `_keep_reason` itself so `_kept_summary`
    can group every refusal into one block. That shortcut also skipped
    `retire_worktree`'s report of a failed removal, so a tree still on disk —
    or a row still ACTIVE — was dropped out of an `elif` with no log and no
    `kept` entry, three lines from the branch that does report one. One record
    per tree, not per run: a boot settles every active row in one pass, so a
    blanket line would name the trees that went as well.

    The single chooser between the two records, which is the whole point of
    widening the signature. A retryable failure keeps the warning verbatim: the
    next boot may well clear it. A permanent one is its own record at `error`,
    naming the base the recorded path falls outside of and saying outright that
    no boot will settle it — because this one repeats on every boot, and a
    reader who met the retryable sentence twice would read "transient
    recurrence" about a fault only an operator can clear.
    """
    if refusal is CleanupRefusal.OUTSIDE_BASE:
        logger.error(
            "Worktree %s records a checkout at %s, which is outside this workspace's "
            "worktrees folder %s; nothing was attempted and no boot will settle this "
            "row — fix the recorded path or the workspace's repo_path",
            worktree.id,
            worktree.worktree_path,
            worktree_base,
        )
        return
    logger.warning(
        "Worktree %s at %s could not be cleaned up at startup; the row stays active",
        worktree.id,
        worktree.worktree_path,
    )


def reconcile_worktrees(session: Session) -> int:
    """Settle worktrees the last process left active. Returns how many changed.

    Three cases, and only the first two are this function's business: the
    directory is gone (the row is stale bookkeeping), or the ticket has since
    finished (nothing will ever use the tree again). A live tree for an
    unfinished ticket is left alone — the orchestration resume path picks it
    back up, and deleting it would throw away the work that survived the crash.
    """
    rows = session.exec(select(Worktree).where(Worktree.state == WorktreeState.ACTIVE)).all()
    settled = 0
    kept: dict[KeepReason, list[Worktree]] = {}
    for worktree in rows:
        service = _service_for(session, worktree.workspace_id)
        if not service:
            continue

        path = Path(worktree.worktree_path) if worktree.worktree_path else None
        if path is None or not path.is_dir():
            logger.info("Worktree %s is recorded active but gone from disk", worktree.id)
            refusal = service.remove_checkout(worktree)
            if refusal is None:
                settled += 1
            else:
                _report_failed_cleanup(worktree, refusal, service.worktree_base)
            continue

        ticket = session.get(Ticket, worktree.ticket_id) if worktree.ticket_id else None
        if not ticket or ticket.state not in StateMachine.TERMINAL_TICKET_STATES:
            continue
        reason = _keep_reason(worktree)
        if reason is not None:
            kept.setdefault(reason, []).append(worktree)
            continue
        refusal = service.remove_checkout(worktree)
        if refusal is None:
            settled += 1
        else:
            _report_failed_cleanup(worktree, refusal, service.worktree_base)

    if kept:
        logger.warning(_kept_summary(kept))
    if settled:
        logger.info("Reconciled %d orphaned worktree(s) at startup", settled)
    return settled
