"""A ticket's checkout left behind by a move of the branch it holds.

The residual window of lg-milestone-that-3250. Every writer of a `refs/heads/*`
branch now refuses a move a holding checkout cannot take, and brings a clean one
along afterwards (`git.git_checkouts`) — but a ref move and a checkout update
cannot be one atomic step. A worktree cut between the precheck and the move, or
a filesystem that said no after it, leaves exactly lg-code-knowledge-1335's
state with a ledger row saying the branch moved.

The state, measured on 1335 before the hand repair: `git diff --cached <parent>`
0 paths, `git diff` 0 paths, `git diff --cached HEAD` 930 paths — the merge, read
backwards. So: HEAD symbolic to a branch, nothing unstaged, and the index equal
to a strict ANCESTOR of the branch tip.

What it must NOT match is work staged FORWARD of HEAD, which three live rows held
on 2026-12-11 (`chat-chat-reference-library-not-proce-52dcd086`,
`lg-scope-control-2851`, `blob-nightly-canary-286`). That is
`landing_uncommitted`'s business and a different fix; a detector that cannot tell
the two apart repairs real work away. The staged-forward index equals no ancestor
of the tip, which is what separates them.

The repair is `git_checkouts.align(checkout, ancestor, tip)` — the same two-tree
`read-tree` the guard uses, which refuses rather than overwriting, unlike the
`git reset --hard` 1335 was repaired with by hand.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import Workspace, Worktree, WorktreeState
from loregarden.services.branch_landed import map_parallel
from loregarden.services.directory_release import present_or_not_judged
from loregarden.services.git import git_checkouts
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: How many commits behind its branch a checkout may be and still read as left
#: behind by a move of that branch, rather than abandoned. The greatest distance
#: still repaired: `COMMITS_BEHIND_AT_MOST` behind is detected, one more is not.
#: A single move leaves a checkout exactly one commit behind, and a refresh that
#: merged and then rewound, or several moves between two reconcile passes, leave
#: a handful; past that nobody has touched the checkout for a long time, which is
#: a different question and not this invariant's. A3 asks for a bound rather than
#: an unbounded walk because "the index equals a strict ancestor" is otherwise
#: not computable: it is one `diff --cached` per candidate, per row, per pass.
COMMITS_BEHIND_AT_MOST = 14


@dataclass(frozen=True)
class StaleCheckout:
    """One checkout the move of its branch left behind, and the two trees to align."""

    row: Worktree
    #: The tip the checkout's index still holds: a strict ancestor of `tip`.
    ancestor: str
    #: Where the branch is now.
    tip: str
    #: How many commits back `ancestor` is, for the finding's words.
    behind: int


def _git(cwd: Path, *args: str):
    return run_git(list(args), cwd=str(cwd), check=False, capture_output=True, text=True)


def _on_its_branch(checkout: Path, branch: str) -> bool:
    """Whether ``checkout``'s HEAD is symbolic to ``branch``.

    A detached checkout has no branch tip to be behind, and the merge turn's own
    scratch worktree is detached on purpose.
    """
    head = _git(checkout, "symbolic-ref", "--quiet", "--short", "HEAD")
    return head.returncode == 0 and head.stdout.strip() == branch


def _index_is_at(checkout: Path, sha: str) -> bool:
    """Whether ``checkout``'s index holds ``sha``'s tree.

    Not `rev-parse HEAD`: a worktree's HEAD is symbolic to its branch, so the
    instant the ref moves HEAD already answers the new tip while the index and
    the files sit at the old one. That gap IS the state, so it is read off the
    index — 1335's own measurement.
    """
    diff = _git(checkout, "diff", "--cached", "--name-only", sha)
    return diff.returncode == 0 and not diff.stdout.strip()


def _recent(repo_root: Path, tip: str) -> list[str]:
    """``tip`` and its first-parent ancestors, nearest first, bounded.

    First-parent only: a merge's second parent is the branch that was merged in,
    which the checkout was never at.
    """
    listed = _git(
        repo_root,
        "rev-list",
        "--first-parent",
        f"--max-count={COMMITS_BEHIND_AT_MOST + 1}",
        tip,
    )
    if listed.returncode != 0:
        logger.warning(
            "Could not walk back from %s in %s; its checkouts are not judged this pass: %s",
            tip[:12],
            repo_root,
            (listed.stderr or "").strip(),
        )
        return []
    return listed.stdout.split()


def _left_behind(repo_root: Path, row: Worktree) -> StaleCheckout | None:
    """``row``'s checkout as a `StaleCheckout`, or None when it is not in the state."""
    checkout = Path(row.worktree_path)
    if not _on_its_branch(checkout, row.branch):
        return None
    tip = _git(repo_root, "rev-parse", "--verify", "--quiet", f"refs/heads/{row.branch}^{{commit}}")
    if tip.returncode != 0:
        # The branch is gone: `checkouts_keep_their_branch`' state, not this one.
        return None
    tip_sha = tip.stdout.strip()
    if _index_is_at(checkout, tip_sha):
        return None
    unstaged = _git(checkout, "diff", "--name-only")
    if unstaged.returncode != 0 or unstaged.stdout.strip():
        # Work of its own on the unstaged side: the alignment would be refused
        # anyway, and reporting it on every pass is noise a person cannot clear.
        return None
    walk = _recent(repo_root, tip_sha)
    for behind, ancestor in enumerate(walk[1:], start=1):
        if _index_is_at(checkout, ancestor):
            return StaleCheckout(row=row, ancestor=ancestor, tip=tip_sha, behind=behind)
    # The index equals no ancestor of the tip: work staged FORWARD of HEAD,
    # which is `landing_uncommitted`'s to refuse and not this invariant's.
    return None


def stale_ticket_checkouts(session: Session) -> list[StaleCheckout]:
    """Every live worktree row whose checkout a move of its branch left behind.

    Live is ACTIVE with no `cleaned_at`: a settled row's directory is nobody's to
    write to, whatever is in it. A row whose directory is gone is
    `active_worktree_rows_have_their_checkout`'s, not this one — two invariants
    reporting one row twice is two bug tickets for one fact.
    """
    rows = session.exec(
        select(Worktree)
        .where(
            col(Worktree.worktree_path) != "",
            col(Worktree.branch) != "",
            col(Worktree.state) == WorktreeState.ACTIVE,
            col(Worktree.cleaned_at).is_(None),
        )
        .order_by(Worktree.id)
    ).all()
    judged: list[tuple[Path, Worktree]] = []
    for row in rows:
        if not present_or_not_judged(row.worktree_path, about=f"Worktree {row.id}"):
            continue
        workspace = session.get(Workspace, row.workspace_id) if row.workspace_id else None
        if workspace is None:
            continue
        judged.append((resolve_workspace_root(workspace), row))
    # In parallel: each checkout costs three git launches, and boot waits for all of
    # them, because a stage resumed on a stale index would commit the move backwards.
    # 111 live checkouts took 7-9s one at a time. Only git runs on the workers; every
    # read of the session is done above.
    found = map_parallel(lambda pair: _left_behind(*pair), judged)
    return [stale for stale in found if stale is not None]


def align_stale_checkouts(session: Session, wanted: set[str]) -> int:
    """Bring each checkout in ``wanted`` (worktree row ids) to its branch tip.

    Re-detects rather than trusting the list it was handed: the repair writes
    files, and the world may have moved between detect and repair. A checkout
    that picked up an edit since is no longer in the state and is skipped; one
    that is still in it is aligned by `git_checkouts.align`, which refuses rather
    than overwriting — the whole reason the repair is the helper and not the
    `git reset --hard` 1335 was fixed with.
    """
    repaired = 0
    for stale in stale_ticket_checkouts(session):
        if stale.row.id not in wanted:
            continue
        refused = git_checkouts.align(Path(stale.row.worktree_path), stale.ancestor, stale.tip)
        if refused:
            logger.warning(
                "Worktree %s at %s could not be brought from %s to %s: %s",
                stale.row.id,
                stale.row.worktree_path,
                stale.ancestor[:12],
                stale.tip[:12],
                refused,
            )
            continue
        repaired += 1
    return repaired
