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
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from loregarden.models.domain import (
    BaxterChatSession,
    ProcessState,
    Ticket,
    Workspace,
    Worktree,
    WorktreeState,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.directory_release import (
    DirectoryReleaseFailed,
    DirectoryState,
    ReleaseDisposition,
    directory_state,
)
from loregarden.services.git.git_merge_noco import is_ancestor
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.own_tree_files import excluding_own_files
from loregarden.services.parent_ref import parent_comparison_ref
from loregarden.services.process_identity import (
    BootIdentityUnavailable,
    ClaimIdentity,
    claim_is_live,
    parse_claim,
)
from loregarden.services.workspace_paths import resolve_workspace_root
from loregarden.services.worktree_premises import (
    KeepReason,
    RemovalFailure,
    RetirementRefusal,
)
from loregarden.services.worktree_receipt import resolve_receipt
from loregarden.services.worktree_service import CleanupRefusal, WorktreeService
from sqlmodel import Session, select

__all__ = [
    "ChatWorktreeHold",
    "KeepReason",
    "NotAttempted",
    "ReleaseAnswer",
    "RemovalFailure",
    "Retirement",
    "RetirementRefusal",
    "TicketRelease",
    "discarded_work_keep_reason",
    "finished_tree_keep_reason",
    "reconcile_worktrees",
    "release_chat_worktree",
    "release_closed_ticket_checkout",
    "release_ticket_worktree",
    "retire_worktree",
]

logger = logging.getLogger(__name__)


def _is_dirty(path: Path) -> bool:
    """True when the tree holds changes no commit has captured.

    `--untracked-files=all` is explicit rather than implied: untracked files are
    the majority of what an agent produces before its first commit (three of the
    seven files in the observed near-miss), and `status.showUntrackedFiles=no` in
    a repo's config would otherwise turn this guard into a rubber stamp.
    """
    status = run_git(
        ["status", "--porcelain", "--untracked-files=all", *excluding_own_files(path)],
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
    return parent_comparison_ref(path, parent_branch)


def _rev(path: Path, ref: str) -> str:
    """The commit `ref` names in this checkout, or "" when it names nothing."""
    read = run_git(
        ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        cwd=str(path),
        check=False,
        capture_output=True,
        text=True,
    )
    return read.stdout.strip() if read.returncode == 0 else ""


def _has_preserved_commits(path: Path, worktree: Worktree) -> bool:
    """True when the branch names something other than its base.

    This used to count `base..branch` and require more than zero, and that
    reading cannot survive beside the receipt premise: a branch that has
    LANDED is contained by its base by definition, so `base..branch` is 0 for
    every tree the gate is otherwise ready to release, and every landed
    checkout would be kept forever. The count was always a proxy for "does
    anything survive removing this checkout", and with a receipt on record the
    answer to that is yes — the landing preserved it, on the target, which is
    what the receipt re-verified in git.

    So the premise asks what is left to ask: whether the branch names its base
    and nothing else, which is the tree where nothing was ever committed. The
    question is asked of the *branch*, not of the tree's HEAD, because a branch
    ref is what keeps commits reachable once the worktree is gone — work
    committed on a detached HEAD counts for nothing here, and should not.

    A base that cannot be resolved, or a ref that cannot be read, answers
    False: an unprovable premise is not a satisfied one.
    """
    base = _base_ref(path, worktree.parent_branch)
    if base is None:
        return False
    base_sha = _rev(path, base)
    branch_sha = _rev(path, worktree.branch or "HEAD")
    if not base_sha or not branch_sha:
        return False
    return base_sha != branch_sha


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


def _claim_state(worktree: Worktree) -> ProcessState | None:
    """Whether a live process still holds this checkout, or `None` for nobody.

    An EMPTY claim reads as "nobody claims this". That is the single deliberate
    fail-open in this change, and its reason is bounded: every `worktrees` row
    written before the claim columns existed carries no claim, and reading
    those as uncertainty would make every checkout existing at deploy time
    permanently unretirable — a worse outage than the one being fixed. The
    bound is that the claim is not the only premise: no receipt, no removal,
    whoever does or does not own the tree.

    A claim that is PRESENT and unreadable is a different row and is not
    granted that fail-open: three columns, one of them garbage, written by
    something that got part way. `parse_claim` answers `None` for both, so the
    columns decide which case this is.

    Raises `BootIdentityUnavailable` from `claim_is_live`, caught at the
    decision site below.
    """
    claim = parse_claim(
        claim_pid=worktree.claim_pid,
        claim_birth=worktree.claim_birth,
        claim_boot_id=worktree.claim_boot_id,
    )
    if claim is not None:
        state = claim_is_live(claim)
        if state is ProcessState.ALIVE and claim == ClaimIdentity.current():
            # OUR OWN claim, which is not somebody else working in the tree.
            # The claim is stamped by the process that cuts or reuses a tree,
            # and that is the same process that retires it when the ticket
            # finishes — so reading a self-claim as a live claimant would keep
            # every checkout this server ever cut, forever. What the claim
            # guards against is a DIFFERENT live process: another server, a
            # detached agent, a second checkout of the control plane.
            #
            # Read AFTER `claim_is_live`, never instead of it: that call is
            # where an unreadable boot stamp raises, and skipping it for our own
            # rows would make the machine that cannot say which boot it is on
            # answer "unclaimed" for exactly the trees it is working in.
            return None
        return state
    if worktree.claim_pid or worktree.claim_birth or worktree.claim_boot_id:
        # Written, and not readable. Uncertainty, not absence.
        raise _ClaimUnreadable(
            f"worktree {worktree.id} records a claim nothing can parse: "
            f"pid={worktree.claim_pid!r} birth={worktree.claim_birth!r} "
            f"boot={worktree.claim_boot_id!r}"
        )
    return None


class _ClaimUnreadable(RuntimeError):
    """A claim that is present and garbled. Private: it never leaves this module."""


#: The premise gate `retire_worktree` asks, as a type both members satisfy.
#: `_keep_reason` is the ticket's set and the default;
#: `discarded_work_keep_reason` is the set for a caller who has said the work
#: is discarded. Named rather than written inline at the call sites so the
#: session argument cannot drift out of one of them.
KeepReasonGate = Callable[[Session, Worktree], KeepReason | None]


def _keep_reason(session: Session, worktree: Worktree) -> KeepReason | None:
    """The premise that fails for removing this checkout, or None when all hold.

    The RECEIPT is asked first, before any premise about the shape of the tree.
    That is this ticket's subject: committed, clean, a branch ahead of its base
    and HEAD on the branch is an observation of *shape*, and shape is what a
    crash looks like from the outside. A tree that is also dirty reports the
    receipt, because an unlanded tree's dirt is not what is keeping it.

    Only asked about a checkout the caller has already OBSERVED. Whether there
    is a directory at all is not a premise about what the tree contains — with
    nothing on disk there is no destructive act to gate, and refusing there
    would pin every leaked row at ACTIVE forever — so that reading is taken
    once, by `_observed_state`, and is carried to the removal rather than
    re-taken here. Re-stating it as a stat of its own is what gave an absence
    read HERE the power to license a release of whatever the path held by the
    time the rename ran (AC9).

    The rest are ordered by what the operator can act on. Uncommitted work is
    destroyed outright, so it is said first; a stranded commit survives in the
    object store and only loses its last reference, and its reason names the
    recovery; an empty branch is last, because when a tree also holds one of
    the other two, its emptiness is a consequence rather than the cause.
    """
    path = Path(worktree.worktree_path)
    claimed = _claim_refusal(_claim_state(worktree))
    if claimed is not None:
        return claimed
    kept = resolve_receipt(session, worktree).keep_reason
    if kept is not None:
        return kept
    loss = checkout_loss(path)
    if loss is not None:
        return loss
    if not _has_preserved_commits(path, worktree):
        return KeepReason.NOTHING_COMMITTED
    return None


#: What each answer about the claim means for the tree. A mapping over the
#: whole of `ProcessState` rather than a test for the one member somebody
#: thought of: `_claim_state` answering ALIVE used to be the only reading, so
#: UNKNOWN — which `liveness` returns when `ps` could not answer at all, and
#: whose own docstring says "none may read it as GONE" — fell through every
#: premise about the claim and reached the rename. GONE is the ONE answer that
#: releases a tree, and a member added later gets CLAIM_UNPROVEN by default,
#: because the fallthrough in this module is the destructive step (AC11).
_CLAIM_REFUSAL: dict[ProcessState, KeepReason | None] = {
    ProcessState.ALIVE: KeepReason.CLAIMANT_LIVE,
    ProcessState.UNKNOWN: KeepReason.CLAIM_UNPROVEN,
    ProcessState.GONE: None,
}


def discarded_work_keep_reason(session: Session, worktree: Worktree) -> KeepReason | None:
    """`_keep_reason` without its TICKET questions, for work the caller discarded.

    Two callers, one question. A chat thread being deleted and a closed
    ticket's checkout released on demand
    (`operations/ticket_checkout_release_operations.py`) are both a caller
    SAYING the work is discarded, and neither of the two premises this drops
    can be answered for such a tree. A chat that only read code never commits,
    so "no commits beyond its base" held every such thread's checkout forever
    and the delete reported it as unpublished work; a ticket somebody closed by
    hand has no landing for a receipt to record, so the receipt would refuse
    every one. Deleting is the caller's own decision, and a clean checkout of
    an empty branch loses nothing when it goes.

    The receipt is left out for the same reason, and it is the same question one
    step up: "does a record say this tree's work landed?" is asked of a landing,
    and neither caller here is waiting for one, so a receipt gate would refuse
    forever with `NO_RECEIPT` in place of the `NOTHING_COMMITTED` this function
    was written to drop.

    What is NOT dropped is any premise that can lose something: a live claimant
    still holds its tree against the caller's delete, because the holder is
    another process and not this decision, and `checkout_loss` still speaks for
    uncommitted changes and a stranded HEAD. That is the whole difference from
    `canary_keep_reason`, whose claimant-only bar is safe only because
    `canary_guard` holds every landing writer to refusing a canary row — a
    guard neither caller here has.

    `session` is unused and is in the signature because this and `_keep_reason`
    are the two members of one seam (`retire_worktree`'s `keep_reason`); two
    shapes for one parameter is how a caller ends up passing the wrong one.
    """
    del session  # the seam's signature; this variant asks the row only
    claimed = _claim_refusal(_claim_state(worktree))
    if claimed is not None:
        return claimed
    return checkout_loss(Path(worktree.worktree_path))


def canary_keep_reason(session: Session, worktree: Worktree) -> KeepReason | None:
    """`_keep_reason` for a passed nightly canary's checkout: a live claimant only.

    The canary's work is throwaway by design (`nightly_canary`): it never lands,
    so the receipt would refuse every one, and its commits, dirt and HEAD are
    discarded with it on purpose. What still holds the tree is another process
    working in it, which is not this decision to overrule.
    """
    del session  # the seam's signature; this variant asks the row only
    return _claim_refusal(_claim_state(worktree))


def fanout_attempt_keep_reason(session: Session, worktree: Worktree) -> KeepReason | None:
    """`_keep_reason` for a settled fan-out attempt, which may commit nothing.

    A ticket tree with nothing committed is kept, because from outside that is
    what a crashed stage looks like. A fan-out attempt is different: its run
    has settled before anything retires it, and an attempt at a stage that
    writes no files (plan, review) or that lost with no commits commits
    nothing by design. Its branch then names commits its parent branch already
    reaches, so removing the checkout and the branch loses nothing, and
    keeping them leaked one tree and one branch per such attempt.

    An attempt WITH commits still answers every premise of `_keep_reason`,
    the receipt included: work nobody chose keeps its only ref.
    """
    claimed = _claim_refusal(_claim_state(worktree))
    if claimed is not None:
        return claimed
    path = Path(worktree.worktree_path)
    loss = checkout_loss(path)
    if loss is not None:
        return loss
    if _parent_reaches_branch(path, worktree):
        return None
    return _keep_reason(session, worktree)


def _parent_reaches_branch(path: Path, worktree: Worktree) -> bool:
    """True when the branch holds no commit its parent branch does not.

    Asked of the local parent and of the comparison ref, since either one
    keeps the commits reachable once the branch is gone. Unreadable answers
    False: an unprovable premise is not a satisfied one.
    """
    tip = _rev(path, worktree.branch) if worktree.branch else ""
    if not tip or not worktree.parent_branch:
        return False
    parents = {f"refs/heads/{worktree.parent_branch}", _base_ref(path, worktree.parent_branch)}
    return any(
        is_ancestor(path, tip, parent_tip)
        for parent_tip in (_rev(path, ref) for ref in parents if ref)
        if parent_tip
    )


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


def _claim_refusal(state: ProcessState | None) -> KeepReason | None:
    """The premise this claim reading refuses with, or `None` for nobody holding it.

    `None` in means an EMPTY claim — the deliberate fail-open `_claim_state`
    documents — and is not the same question as GONE, which is a claim that was
    read and whose process has exited. Both release; neither is uncertainty.
    """
    if state is None:
        return None
    return _CLAIM_REFUSAL.get(state, KeepReason.CLAIM_UNPROVEN)


#: The never-retryable counterpart of `RemovalFailure.CLEANUP_FAILED`: the
#: recorded path is not under the service's base, so nothing was attempted and
#: no boot will settle it. A separate clause rather than a reworded first one,
#: because "removing its checkout failed" invites the retry that cannot work
#: here.
REMOVAL_REFUSED_OUTSIDE_BASE = "its checkout is outside the worktrees folder"

#: The one place the seam's vocabulary and this module's are paired, read only
#: by `retire_worktree`. A mapping rather than a branch per member so a cause
#: added later has no clause and fails loudly instead of inheriting a sentence
#: written for the other one.
_FAILURE_CLAUSE: dict[CleanupRefusal, str] = {
    CleanupRefusal.REMOVE_RAISED: RemovalFailure.CLEANUP_FAILED.value,
    CleanupRefusal.OUTSIDE_BASE: REMOVAL_REFUSED_OUTSIDE_BASE,
}


def _failure_clause(cause: object | None) -> str:
    """The clause `_refusal_detail` interpolates into INTACT and STILL_PARKED.

    Looked up by membership and never indexed blind, for the reason
    `_clause_for` gives three functions down: a cause nobody wrote a clause for
    must still answer a REFUSAL. `DirectoryReleaseFailed.refusal` defaults to
    `None` — "left for the seam to stamp", per its own docstring — so an
    unstamped raise is representable without anybody writing a bug, and a third
    `CleanupRefusal` member is one line away. `_FAILURE_CLAUSE[None]` raised
    `KeyError` out of `_remove`, which is the one place AC14 says catches, and
    *loudly* on that path means ending the sweep with every remaining row
    unvisited — the thing AC11 forbids in the same breath as the inherited
    sentence.

    The fallback is `CLEANUP_FAILED`'s own wording rather than a neighbour's:
    it says the removal was attempted and did not happen, which is true of
    every cause that reaches here. RESTORED skips this clause: that mapping
    entry has no `{clause}` slot, and `_remove` still looks the clause up
    rather than passing an empty one.
    """
    if cause in _FAILURE_CLAUSE:
        return _FAILURE_CLAUSE[cause]
    return RemovalFailure.CLEANUP_FAILED.value


#: What each premise says to the operator, beyond naming itself. One home for
#: the per-reason wording, read by the returned `detail`, by `retire_worktree`'s
#: warning and by `_kept_summary`'s grouped lines. Each member's sentence is its
#: own and repeats no neighbour's: five reasons sharing one sentence is five
#: reasons nobody can tell apart, which is the state this gate replaces.
_REASON_CLAUSE: dict[KeepReason, str] = {
    KeepReason.UNCOMMITTED: "the changes exist in this tree and nowhere else",
    KeepReason.STRANDED_HEAD: (
        "HEAD has moved off the branch; put a branch or a tag on the commit to keep it"
    ),
    KeepReason.NOTHING_COMMITTED: "its branch holds nothing its base does not",
    KeepReason.NO_RECEIPT: (
        "nothing on record says its work finished — land the branch, or publish the tree, "
        "and the next sweep will take it"
    ),
    KeepReason.RECEIPT_DOES_NOT_COVER: (
        "the landing on record predates what is in this tree, so landing again is what clears it"
    ),
    KeepReason.CLAIM_UNPROVEN: "nobody could prove who holds it, so it is treated as held",
    KeepReason.UNREADABLE: "the filesystem would not say whether it is there",
    KeepReason.WORKSPACE_GONE: (
        "the workspace that cut this checkout is no longer on record, so the worktrees folder cannot be named"
    ),
    KeepReason.CLAIMANT_LIVE: "an agent is still working in it",
    KeepReason.PARKED_CHECKOUT: (
        "the recorded checkout is gone, but parked_at still names a live directory"
    ),
}


def _reason_detail(reason: KeepReason, worktree: Worktree) -> str:
    """The grouped boot summary's per-tree note. One line, no path."""
    clause = _REASON_CLAUSE.get(reason)
    if clause is None:
        return reason.value
    if reason is KeepReason.STRANDED_HEAD:
        return clause.replace("the branch", worktree.branch or "the branch", 1)
    if reason is KeepReason.NOTHING_COMMITTED:
        return f"{worktree.branch or 'HEAD'} = {worktree.parent_branch}"
    return clause


#: Operator sentence per `ReleaseDisposition`. A mapping rather than a branch
#: per member so a later member has no sentence and fails loudly. `parked_path`
#: interpolates into STILL_PARKED as a name, never as the discriminator.
#: RESTORED has no `{clause}` slot — that branch skips `_FAILURE_CLAUSE`.
#: `None` (premises, `_unreadable`) uses the INTACT template; emptiness is not
#: RESTORED.
_INTACT_REFUSAL = "Nothing was deleted: {path} is still owned — {clause}."
_REFUSAL_SENTENCE: dict[ReleaseDisposition | None, str] = {
    None: _INTACT_REFUSAL,
    ReleaseDisposition.INTACT: _INTACT_REFUSAL,
    ReleaseDisposition.STILL_PARKED: (
        "Nothing was deleted: {path} is still owned, and its checkout is parked at "
        "{parked_path} — {clause}."
    ),
    ReleaseDisposition.RESTORED: (
        "The directory is still at {path} and is still owned, but part of it may be gone "
        "and git no longer lists it as a worktree — delete it again, or remove the "
        "directory by hand."
    ),
}


def _refusal_detail(
    refusal: RetirementRefusal,
    worktree: Worktree,
    *,
    parked_path: str,
    clause: str,
    disposition: ReleaseDisposition | None = None,
) -> str:
    """The words a refusal is REPORTED in: what was not deleted, and where it is.

    Asserted on by callers and by tests, which is why it is built here and not
    in a log record: the operator reads the answer, not the source. Selected
    from `_REFUSAL_SENTENCE` by `ReleaseDisposition`, never from whether
    `parked_path` is set. RESTORED interpolates `{path}` only; INTACT and
    `None` interpolate `{path}` and `{clause}`; STILL_PARKED interpolates the
    parked path as a name. A later member with no mapping entry fails loudly.
    """
    path = worktree.worktree_path or worktree.id
    del refusal
    return _REFUSAL_SENTENCE[disposition].format(path=path, parked_path=parked_path, clause=clause)


@dataclass(frozen=True)
class Retirement:
    """What happened to a checkout, and if nothing did, what is still owed.

    `refusal is None` means — and means only — that the checkout is gone. The
    collapse this exists to prevent is between a premise that *chose* to keep
    the tree and a removal that was attempted and failed: both leave a
    directory on disk, and a `KeepReason | None` return said "removed" about a
    checkout a permission error had just refused to unlink
    (lg-external-harness-954). Which kind it was is the refusal's own type, so
    an answer cannot carry both and the ordering a caller would get wrong is
    unrepresentable rather than merely documented.

    Frozen, because this travels to a caller that decides whether to delete a
    branch: a mutable answer is one an intermediate layer can "normalize" into
    the success it was supposed to prevent.
    """

    #: `KeepReason` for a premise, `RemovalFailure` for a removal that failed,
    #: `None` for a checkout that is gone.
    refusal: RetirementRefusal | None
    #: Always True on a refusal, and this function's own decision rather than a
    #: coercion of whatever the seam answered.
    deleted_nothing: bool
    #: Where a failed removal left the checkout, or "".
    parked_path: str
    #: Words for a caller to print.
    detail: str
    #: The seam's own member for a failed removal, which `refusal` deliberately
    #: collapses into the single `CLEANUP_FAILED`. Additive and never the
    #: discriminator: a caller asking "is the checkout gone" reads `refusal`,
    #: and this is only how `delete_chat_session` picks a sentence for which of
    #: the two causes happened without parsing `detail`'s prose.
    cause: CleanupRefusal | None = None


class ReleaseAnswer(StrEnum):
    """What `release_ticket_worktree` did, as four answers nothing collapses.

    The bool this replaced said "removed" or "not removed", and "not removed"
    covered a premise that chose to keep the tree, a removal that was attempted
    and failed, and a call that never looked at a tree at all. `NOT_ATTEMPTED`
    is the one the old reading hurt most: a ticket with no worktree row is not
    a ticket whose checkout is gone, and `release_finished_trees` counted both
    as the same thing.
    """

    REMOVED = "removed"
    REFUSED = "refused"
    PARKED = "parked"
    NOT_ATTEMPTED = "not_attempted"


class NotAttempted(StrEnum):
    """Why no premise was ever asked about this ticket's checkout.

    Not a `KeepReason`: a premise refusal says something looked at this tree
    and kept it, and every member here says nothing looked. Filing these under
    `KeepReason` would group them with the premises in the boot summary and
    report "an agent is still working in it" as though a tree had been judged.
    """

    #: Outside `CLOSED_TICKET_STATES`, so the tool has no business here.
    TICKET_NOT_CLOSED = "ticket_not_closed"
    #: The workspace is no longer on record, so the worktrees folder cannot be named.
    WORKSPACE_GONE = "workspace_gone"
    #: No ACTIVE `worktrees` row names this ticket; there is no checkout to act on.
    NO_ACTIVE_CHECKOUT = "no_active_checkout"
    #: A run on the ticket has not settled, so something may still be working
    #: in the tree. The ticket-level counterpart of the claim gate, which
    #: answers for the process holding the DIRECTORY.
    LIVE_RUN = "live_run_holds_it"


@dataclass(frozen=True)
class TicketRelease:
    """What happened to a closed ticket's checkout, with no truth value to read.

    Deliberately NOT a bool, NOT an `Optional` and with no `__bool__`:
    `release_finished_trees` logged "Released N" off `if
    release_ticket_worktree(...)`, so a `Retirement | None` would make every
    REFUSAL truthy and count it as a release. A caller reads `answer`, which
    is one of four named members, or it reads nothing.

    Frozen for `Retirement`'s reason: this travels to callers that decide
    whether to report a tree gone, and a mutable answer is one an intermediate
    layer can "normalize" into the success it exists to prevent.
    """

    #: Which of the four happened. The only discriminator.
    answer: ReleaseAnswer
    #: The premise that kept it (`KeepReason`) or the failure that could not
    #: remove it (`RemovalFailure`); `None` on REMOVED and NOT_ATTEMPTED.
    keep_reason: RetirementRefusal | None = None
    #: The gate's own sentence, as written to `worktrees.unresolved_reason`.
    detail: str = ""
    #: Where a failed removal left the checkout, or "".
    parked_path: str = ""
    #: Why nothing was attempted; `None` unless `answer` is NOT_ATTEMPTED.
    not_attempted: NotAttempted | None = None


def _not_attempted(reason: NotAttempted) -> TicketRelease:
    """One home for the answer that looked at no tree, so none can be spelled twice."""
    return TicketRelease(answer=ReleaseAnswer.NOT_ATTEMPTED, not_attempted=reason)


def _release_answer(outcome: Retirement) -> TicketRelease:
    """One `Retirement`, in the shape a ticket's caller reads.

    Branched on the refusal's own fields and never coerced: PARKED is decided
    by `parked_path`, the same reading `checkout_release._as_removal` makes, so
    the two surfaces cannot disagree about which checkout is still on disk.
    """
    if outcome.refusal is None:
        return TicketRelease(answer=ReleaseAnswer.REMOVED)
    return TicketRelease(
        answer=ReleaseAnswer.PARKED if outcome.parked_path else ReleaseAnswer.REFUSED,
        keep_reason=outcome.refusal,
        detail=outcome.detail,
        parked_path=outcome.parked_path,
    )


@dataclass(frozen=True)
class ChatWorktreeHold:
    """A chat thread's checkout that stayed on disk, and what is holding it.

    `delete_chat_session` refuses the delete either way — the row is the only
    thing that owns the directory and no sweeper reaps a chat checkout — but
    the holds need different words. "Commit or discard it" cannot clear a
    permission error.

    Two fields carrying two DIFFERENT facts, which is what replaced the one
    bool that carried neither. `outcome` is the gate's own answer, and AC17
    needs three values from it: a premise refusal, a failed removal, a parked
    outcome. `cause` is the seam's own member, which the gate deliberately
    collapses into the single `CLEANUP_FAILED`, so without it the caller could
    not tell a path outside the base from an `rmtree` that raised except by
    parsing prose — and prose is the thing a wording tweak changes.
    """

    worktree: Worktree
    #: The gate's answer. Not defaulted: a hold with no outcome is the bool
    #: again, one field along.
    outcome: Retirement
    #: `None` when nothing was attempted — a premise chose to keep the tree, or
    #: the workspace could not be resolved.
    cause: CleanupRefusal | None = None


def _record_refusal(session: Session, worktree: Worktree, outcome: Retirement) -> None:
    """Write what this pass decided onto the row, replacing what the last one did.

    "Evidence records uncertainty; it never releases ownership" — both halves.
    A refusal nobody can see afterwards is a tree that sits on disk for a month
    with no answer to "why is this still here?", and the row is the only place
    that answer survives the sweep that produced it.

    Cleared, not appended, when the tree settles: a row that is gone from disk
    while still carrying "kept because: no receipt" is a record false about its
    own subject, and an operator reading the kept-tree list acts on it.
    """
    worktree.unresolved_reason = "" if outcome.refusal is None else outcome.detail
    worktree.parked_at = outcome.parked_path
    session.add(worktree)
    session.commit()


def _refused(
    session: Session,
    worktree: Worktree,
    refusal: RetirementRefusal,
    clause: str,
    *,
    parked_path: str,
    cause: CleanupRefusal | None = None,
    disposition: ReleaseDisposition | None = None,
) -> Retirement:
    """Build and record one refusal. The only place a `Retirement` refuses."""
    outcome = Retirement(
        refusal=refusal,
        deleted_nothing=True,
        parked_path=parked_path,
        detail=_refusal_detail(
            refusal,
            worktree,
            parked_path=parked_path,
            clause=clause,
            disposition=disposition,
        ),
        cause=cause,
    )
    _record_refusal(session, worktree, outcome)
    return outcome


def _clause_for(refusal: RetirementRefusal) -> str:
    """The sentence this refusal is reported with.

    A lookup, not a branch per member: the fallthrough in this module is the
    destructive step, so a member nobody wrote a clause for must still answer a
    refusal rather than fall through — it reports its own value, which is
    thinner than a written clause and is not a neighbour's sentence.
    """
    return _REASON_CLAUSE.get(refusal, refusal.value)


#: The two premises whose clause an operator needs the PROBE's own words for:
#: "nothing on record says this landed" is the rule, and which record was
#: consulted — or which git call could not be made — is the part that tells them
#: what to do next.
_RECEIPT_PREMISES = (KeepReason.NO_RECEIPT, KeepReason.RECEIPT_DOES_NOT_COVER)


def _premise_clause(session: Session, worktree: Worktree, refusal: RetirementRefusal) -> str:
    """The sentence this refusal is reported with, probe detail included.

    Re-asking `resolve_receipt` on the refusal path is deliberate and cheap
    where it happens: a tree that is being released asks once, and only a tree
    that is being KEPT pays for the second read — which is the one that has to
    explain itself to a person. The alternative was threading a second value
    out of `_keep_reason`, whose answer every caller and every test treats as
    one member.
    """
    clause = _clause_for(refusal)
    if refusal not in _RECEIPT_PREMISES:
        return clause
    answer = resolve_receipt(session, worktree)
    return f"{clause} ({answer.detail})" if answer.detail else clause


def _settle(
    session: Session,
    service: WorktreeService,
    worktree: Worktree,
    *,
    keep_reason: KeepReasonGate | None = None,
) -> Retirement:
    """Remove the checkout, unless a premise refuses or the removal fails.

    `keep_reason` is the caller's choice of premise set, passed through from
    `retire_worktree` rather than read here: a chat thread's delete asks a
    strictly smaller question than a ticket's sweep, and the uncertainty
    conversion below is the same for both.

    The one place `DirectoryReleaseFailed` is caught, per row, so a sweep keeps
    sweeping: the seam raises rather than answering a value a caller can forget
    to read, and a raise that escaped here would end the pass and leave every
    worktree after this one unvisited.

    Builds the answer by BRANCHING. Nothing is coerced from what the seam
    returned — a `MagicMock`'s default answer is a truthy `Mock`, and
    `deleted_nothing=bool(not removed)` would pass every behavioural test here
    and silently become wrong the day the removal path answers something other
    than a bool.
    """
    try:
        observed = _observed_state(worktree)
    except OSError:
        return _unreadable(session, worktree)
    if observed is DirectoryState.ABSENT and parked_at_holds_live_directory(worktree):
        # Hand-built: `_refused` writes parked_path onto the row, and "" is the wipe.
        return Retirement(
            refusal=KeepReason.PARKED_CHECKOUT,
            deleted_nothing=True,
            parked_path="",
            detail=_refusal_detail(
                KeepReason.PARKED_CHECKOUT,
                worktree,
                parked_path="",
                clause=_clause_for(KeepReason.PARKED_CHECKOUT),
            ),
        )
    refusal = _premise_or_uncertainty(session, worktree, observed, keep_reason=keep_reason)
    if refusal is not None:
        return _refused(
            session, worktree, refusal, _premise_clause(session, worktree, refusal), parked_path=""
        )
    return _remove(session, service, worktree, observed=observed)


def _remove(
    session: Session,
    service: WorktreeService,
    worktree: Worktree,
    *,
    observed: DirectoryState,
) -> Retirement:
    """Hand the checkout to the seam, every premise having held.

    The one place `DirectoryReleaseFailed` is caught, and it is caught per row.

    `observed` is this pass's OWN reading of the recorded path, and it decides
    which half of the seam runs. An absence is not a licence: a row stays
    ACTIVE while its checkout is missing, `resolve_execution_root` reuses that
    row and recreates the checkout, and this sweep runs on a timer — so an
    ABSENT reading spent on a rename-then-delete deletes whatever a later run
    cut into the same path, having asked no premise about it (AC9). The row is
    still settled, and containment is still judged; only the destructive half
    is skipped.
    """
    try:
        if observed is DirectoryState.PRESENT:
            service.remove_checkout(worktree)
        else:
            service.settle_absent_checkout(worktree)
    except DirectoryReleaseFailed as failed:
        return _refused(
            session,
            worktree,
            RemovalFailure.CLEANUP_FAILED,
            _failure_clause(failed.refusal),
            parked_path=failed.parked_path,
            cause=failed.refusal,
            disposition=failed.disposition,
        )
    # ORDERED AFTER the arm above, because `DirectoryReleaseFailed` subclasses
    # `OSError` and the reversed order would swallow every parked outcome into
    # a premise refusal that names no path. The seam reads the filesystem for
    # itself before releasing, and that read raises on any errno that is not
    # ENOENT/ENOTDIR — the same uncertainty about the same path the decision
    # site converts, so it answers the same way here rather than escaping
    # `_remove`, `_settle_one` and the sweep loop and ending the pass with
    # every remaining row unvisited (AC11).
    except OSError:
        return _unreadable(session, worktree)
    settled = Retirement(refusal=None, deleted_nothing=False, parked_path="", detail="")
    _record_refusal(session, worktree, settled)
    return settled


def _unreadable(session: Session, worktree: Worktree) -> Retirement:
    """Keep a tree the kernel would not describe, and record that it was asked.

    One home for the conversion, read by both entry points: a stat that will
    not answer is one step short of a delete, and the two callers must not
    drift into answering it differently.
    """
    logger.warning(
        "Worktree %s at %s: the filesystem would not say whether it is there",
        worktree.id,
        worktree.worktree_path,
        exc_info=True,
    )
    return _refused(
        session,
        worktree,
        KeepReason.UNREADABLE,
        _clause_for(KeepReason.UNREADABLE),
        parked_path="",
    )


def _premise_or_uncertainty(
    session: Session,
    worktree: Worktree,
    observed: DirectoryState,
    *,
    keep_reason: KeepReasonGate | None = None,
) -> KeepReason | None:
    """The premise gate, with the two raises it is allowed to make converted here.

    The gate is looked up per call and never bound as a default argument: a
    default would freeze the function object at import, past any later
    rebinding of the module name (which is how the tests substitute it).

    Uncertainty is converted AT THE DECISION SITE and never inside
    `directory_release` or `process_identity`. Catching it there would mean
    picking a value to return, and every value available recreates the
    empty-string-compares-equal bug the throw prevents — `""` compares equal to
    an unstamped column, and `False` is what a delete was once licensed by.
    """
    if observed is DirectoryState.ABSENT:
        return None
    try:
        return (keep_reason or _keep_reason)(session, worktree)
    except (_ClaimUnreadable, BootIdentityUnavailable):
        logger.warning(
            "Worktree %s at %s: its claim could not be proved, so it stays claimed",
            worktree.id,
            worktree.worktree_path,
            exc_info=True,
        )
        return KeepReason.CLAIM_UNPROVEN
    except OSError:
        logger.warning(
            "Worktree %s at %s: the filesystem would not say whether it is there",
            worktree.id,
            worktree.worktree_path,
            exc_info=True,
        )
        return KeepReason.UNREADABLE


def retire_worktree(
    session: Session,
    service: WorktreeService,
    worktree: Worktree,
    *,
    keep_reason: KeepReasonGate | None = None,
) -> Retirement:
    """Remove a worktree's checkout, unless doing so would lose something.

    Returns a :class:`Retirement`: `refusal is None` says the checkout is gone
    and says nothing else. A failed removal reported as a removal would tell
    three callers a checkout is gone while it is still on disk — the sweep would
    delete the published remote ref it had just kept, and `delete_chat_session`
    would drop the row that owns the directory.

    Public because `chat_branch_sweep` deletes on the strength of it unattended,
    and the premises are the whole safety argument for that. A sweep reaching in
    through an underscore is how a safety bar gets relaxed by someone who never
    saw the caller relying on it.

    The refusal is on `refusal is not None`, never a branch per member: the
    fallthrough here is the destructive step, so a premise this function has no
    case for would delete the checkout it was added to protect.

    One record per call, at `warning` — below that is reported nowhere.
    `reconcile_worktrees` reports for itself, because a boot settles every
    active row in one pass and needs the premises grouped and the two removal
    causes told apart.
    """
    outcome = _settle(session, service, worktree, keep_reason=keep_reason)
    if outcome.refusal is not None:
        logger.warning(
            "Worktree %s at %s kept on disk: %s (%s)",
            worktree.id,
            worktree.worktree_path,
            outcome.refusal.value,
            outcome.detail,
        )
    return outcome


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


def finished_tree_keep_reason(session: Session, worktree: Worktree) -> KeepReason | None:
    """Why the startup sweep would keep this checkout, or None when it would remove it.

    The premises `reconcile_worktrees` reads, for one tree, with nothing
    written and nothing removed: the invariants in `finished_ticket_trees` ask
    it between boots, so a tree that would go is released then and not at the
    next restart, and one kept for a reason only a person can clear is
    reported rather than written into a log line nobody reads. An absent
    checkout answers None, as in the sweep; its caller has already skipped it.
    """
    try:
        observed = _observed_state(worktree)
    except OSError:
        return KeepReason.UNREADABLE
    return _premise_or_uncertainty(session, worktree, observed)


def release_closed_ticket_checkout(
    session: Session,
    ticket: Ticket,
    *,
    keep_reason: KeepReasonGate | None = None,
) -> TicketRelease:
    """Remove a closed ticket's checkout under `keep_reason`'s premise set.

    The ticket's branch survives — its commits live in the shared repository's
    object store, so a PR opened later still has them. Only the checkout goes.
    That holds exactly as far as `retire_worktree` proves it does.

    The three states in which nothing is attempted are answered apart from the
    refusals, because "nothing was attempted" is not "the checkout is gone":
    a ticket that is not closed was never judged, a workspace that is gone
    cannot have its worktrees folder named, and a ticket with no ACTIVE row has
    no checkout to act on. The bool this replaced returned False for all three
    and for every premise refusal alike.

    `keep_reason` is the caller's premise set, passed through to
    `retire_worktree`: `None` is `_keep_reason`'s receipt-first bar, which the
    ordinary close keeps, and the on-demand removal of a disposable ticket
    passes `discarded_work_keep_reason` (or, where the caller has said the
    contents go too, `canary_keep_reason`).
    """
    if ticket.state not in CLOSED_TICKET_STATES:
        return _not_attempted(NotAttempted.TICKET_NOT_CLOSED)

    service = _service_for(session, ticket.workspace_id)
    if not service:
        return _not_attempted(NotAttempted.WORKSPACE_GONE)

    worktree = service.active_worktree_for_ticket(ticket.id)
    if not worktree:
        return _not_attempted(NotAttempted.NO_ACTIVE_CHECKOUT)
    return _release_answer(retire_worktree(session, service, worktree, keep_reason=keep_reason))


def release_ticket_worktree(session: Session, ticket: Ticket) -> TicketRelease:
    """Remove the worktree a finished ticket was using, on the ordinary close.

    `_keep_reason`'s receipt-first bar, unrelaxed: a tree with local changes, a
    HEAD carrying a commit no ref reaches, a branch carrying no commits of its
    own, or no record that its work landed, is kept instead. Closing a ticket
    is not a statement that its work is discarded, so the fix this path gets is
    that it REPORTS which premise kept the tree, not that it removes silently.

    Returns a :class:`TicketRelease`, which has no truth value to read: callers
    name a `ReleaseAnswer` member. `if release_ticket_worktree(...)` counted
    every refusal as a release.
    """
    return release_closed_ticket_checkout(session, ticket)


def release_chat_worktree(
    session: Session, chat_session: BaxterChatSession
) -> ChatWorktreeHold | None:
    """Remove the worktree a chat thread was using.

    Returns None when nothing is left holding the thread, and otherwise a
    :class:`ChatWorktreeHold` — a refusal that carries its subject, so a caller
    can say which branch and which directory rather than "no", and carries the
    gate's own answer plus the seam's cause, so it can say *why* rather than
    guessing. A bare `Worktree` could not tell a premise, a failed removal and
    a parked outcome apart, and the caller guessed "unpublished work" every
    time — which for a permission error is advice about a condition that may
    not exist.

    The conversational counterpart of :func:`release_ticket_worktree`, and
    subject to the refusals that lose work: `retire_worktree` keeps a tree with
    uncommitted changes, a HEAD holding a commit no ref reaches, or a claimant
    this machine can see is still live. Not the two refusals that ask a
    ticket's question — the empty branch and the receipt (see
    `discarded_work_keep_reason`): a thread that never committed has nothing on its
    branch to lose, and it has no landing for a receipt to record. A removal
    that failed is returned here too — the thread still has a checkout, so the
    caller must not drop the row that owns it.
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
        # this is a premise-shaped hold, and the caller keeps the wording
        # written for a tree the server chose to leave alone.
        return ChatWorktreeHold(
            worktree=worktree,
            outcome=_refused(
                session,
                worktree,
                KeepReason.UNREADABLE,
                "its workspace could not be resolved, so nothing could be attempted",
                parked_path="",
            ),
        )

    outcome = retire_worktree(session, service, worktree, keep_reason=discarded_work_keep_reason)
    if outcome.refusal is None:
        return None
    return ChatWorktreeHold(worktree=worktree, outcome=outcome, cause=outcome.cause)


def _report_failed_cleanup(
    worktree: Worktree, cause: CleanupRefusal | None, worktree_base: Path
) -> None:
    """Say that a row startup meant to settle did not settle, and which kind.

    One record per tree, not per run: a boot settles every active row in one
    pass, so a blanket line would name the trees that went as well.

    The single chooser between the two records. A retryable failure keeps the
    warning verbatim: the next boot may well clear it. A permanent one is its
    own record at `error`, naming the base the recorded path falls outside of
    and saying outright that no boot will settle it — because this one repeats
    on every boot, and a reader who met the retryable sentence twice would read
    "transient recurrence" about a fault only an operator can clear.
    """
    if cause is CleanupRefusal.OUTSIDE_BASE:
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

    Every refusal is handled INSIDE the loop, per row. A stat the kernel
    refuses, a boot stamp that cannot be read and a release that failed are all
    raises, and any of them escaping would end the pass with every remaining
    worktree unvisited — silently, because an aborted sweep and a clean sweep
    both finish with no error.
    """
    rows = session.exec(select(Worktree).where(Worktree.state == WorktreeState.ACTIVE)).all()
    settled = 0
    kept: dict[KeepReason, list[Worktree]] = {}
    for worktree in rows:
        service = _service_for(session, worktree.workspace_id)
        if not service:
            continue

        try:
            observed = _observed_state(worktree)
        except OSError:
            kept.setdefault(KeepReason.UNREADABLE, []).append(worktree)
            _unreadable(session, worktree)
            continue

        if observed is DirectoryState.ABSENT:
            if parked_at_holds_live_directory(worktree):
                continue
            logger.info("Worktree %s is recorded active but gone from disk", worktree.id)
            settled += _settle_one(session, service, worktree, observed=observed)
            continue

        ticket = session.get(Ticket, worktree.ticket_id) if worktree.ticket_id else None
        if not ticket or ticket.state not in CLOSED_TICKET_STATES:
            continue
        reason = _premise_or_uncertainty(session, worktree, observed)
        if reason is not None:
            kept.setdefault(reason, []).append(worktree)
            _refused(
                session,
                worktree,
                reason,
                _premise_clause(session, worktree, reason),
                parked_path="",
            )
            continue
        # `_remove` rather than `_settle`: the premises were just read, for the
        # grouped summary above, and asking the repository a second time per
        # row doubles a boot's git calls for an answer that cannot have changed.
        settled += _settle_one(session, service, worktree, observed=observed)

    if kept:
        logger.warning(_kept_summary(kept))
    if settled:
        logger.info("Reconciled %d orphaned worktree(s) at startup", settled)
    return settled


def parked_at_holds_live_directory(worktree: Worktree) -> bool:
    """True when `parked_at` still names a directory — the bytes are there.

    A reading, not a settle. Called after the recorded checkout is already
    gone. Empty `parked_at` is the original hand-removed checkout and must
    not be stated: `directory_state("")` can read cwd as PRESENT.
    """
    parked_at = worktree.parked_at
    if not parked_at:
        return False
    try:
        observed = directory_state(parked_at)
    except OSError:
        logger.warning(
            "Worktree %s parked_at %s: the filesystem would not say whether it is there",
            worktree.id,
            parked_at,
            exc_info=True,
        )
        return True
    return observed is DirectoryState.PRESENT


def _observed_state(worktree: Worktree) -> DirectoryState:
    """What is at the recorded path. Raises when the kernel will not say.

    Taken ONCE per pass and carried to the removal, rather than taken at the
    decision site and taken again by the seam: two readings of the same path
    are two chances to disagree, and the disagreement AC9 names is the one
    where the gate reads absent, concludes there is nothing to gate, and the
    seam then finds a checkout and releases it with no premise consulted.
    """
    if not worktree.worktree_path:
        return DirectoryState.ABSENT
    return directory_state(Path(worktree.worktree_path))


def _settle_one(
    session: Session,
    service: WorktreeService,
    worktree: Worktree,
    *,
    observed: DirectoryState,
) -> int:
    """Remove one checkout for the sweep. Returns 1 when the row moved.

    `settled` counts `None` and nothing else, per row: a pass that counted a
    refusal would make the boot count stop meaning "rows that moved", which is
    the leaked-row failure reported as its own fix.
    """
    outcome = _remove(session, service, worktree, observed=observed)
    if outcome.refusal is None:
        return 1
    _report_failed_cleanup(worktree, outcome.cause, service.worktree_base)
    return 0


def settle_row_whose_checkout_is_gone(session: Session, worktree: Worktree) -> bool:
    """Settle one ACTIVE row whose recorded checkout is not there. True if it moved.

    The same settle `reconcile_worktrees` runs for an ABSENT reading, exposed
    for the invariant that catches the state between boots
    (lg-external-harness-1452). Nothing is deleted on this path — an absence
    is not a licence — so a second definition of the settle would be a second
    place deciding what to do about one row.
    """
    service = _service_for(session, worktree.workspace_id)
    if service is None:
        logger.warning(
            "Worktree %s records a checkout at %s and its workspace is gone, so "
            "nothing can settle it",
            worktree.id,
            worktree.worktree_path,
        )
        return False
    return bool(_settle_one(session, service, worktree, observed=DirectoryState.ABSENT))
