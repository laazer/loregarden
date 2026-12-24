"""Is a branch's work on a ref? The one place that answers.

Publishing a tree squashes it onto the base (#621), so afterwards no base
commit is a commit on the branch, and ancestry says "not landed" about work
that is plainly there. Every surface that asked had to learn that on its own,
and six fixes taught six of them (#609, #627, #631, #654, #655, #659) with four
different checks: ancestry, `adds_nothing` (one merge against the tip),
`superseding_commit`, and ancestry inside `merge_tips`. They disagreed. A squash
that the base later edited read as unlanded to `adds_nothing` and as landed to
`superseding_commit`, so the same tree could have its publish card closed and
an empty PR opened for it.

**The answer.** The work is on the ref when some commit in the ref's history
holds everything the branch adds: merging the branch into that commit would
leave it unchanged. That is ancestry when history is shared, and
`superseding_commit` when it is not (a squash, a cherry-pick). It is a fact
about history: a revert on the ref afterwards is the ref's own later change,
not the branch's work failing to land, and a later edit to the same lines is
the case `superseding_commit` exists for (lg-durable-remote-335).

A branch that adds nothing (no commits of its own, or commits that cancel out)
is held trivially, as `land_ticket` has always treated a branch its target
contains: there is nothing to deliver, so nothing is missing.

`test_work_landed` builds each shape of history for real and checks the answer,
and fails any module other than this one that reaches for the building blocks.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from loregarden.services.git.git_merge_noco import (
    adds_nothing,
    is_ancestor,
    merge_base,
    superseding_commit,
)


def landing_commit(repo_root: Path, branch_sha: str, ref_sha: str) -> str:
    """A commit on ``ref_sha``'s history holding everything ``branch_sha`` adds.

    "" when there is none. Raises `RuntimeError` when git cannot tell, which is
    not an answer either way: the caller decides whether "unknown" waits,
    blocks or retries, and says so.

    Remembered per process. Both inputs are commit hashes, and commits are
    immutable, so the answer for a pair never changes. The ticket page asks it
    for every done prerequisite on every one-to-three-second poll, at up to
    four git subprocesses each. A commit git does not have makes `merge-base`
    raise, and a raise is never remembered, so a later fetch is seen.

    `is_ancestor` answers False when git fails as well as when the answer is
    no. That is safe here only because every route past it proves the answer
    with calls that raise on failure; keep it so, or a git error is remembered
    as "not landed" (`test_a_failing_ancestry_check_never_reads_as_not_landed`).
    """
    if not branch_sha or not ref_sha:
        return ""
    return _landing_commit(str(repo_root), branch_sha, ref_sha)


@lru_cache(maxsize=4096)
def _landing_commit(repo: str, branch_sha: str, ref_sha: str) -> str:
    repo_root = Path(repo)
    if branch_sha == ref_sha or is_ancestor(repo_root, branch_sha, ref_sha):
        return branch_sha
    # Asked once: `superseding_commit` diffs from it, and the fallback below
    # merges onto it. A failure raises here, as it did inside the former.
    fork = merge_base(repo_root, branch_sha, ref_sha)
    holder = superseding_commit(repo_root, branch_sha, ref_sha, fork=fork)
    if holder:
        return holder
    # `superseding_commit` only tries base commits touching a path the branch
    # changed, so a branch whose commits cancel out has no candidate at all,
    # though it adds nothing. The fork point holds that nothing.
    if fork and adds_nothing(repo_root, fork, branch_sha):
        return fork
    return ""


def work_is_on(repo_root: Path, branch_sha: str, ref_sha: str) -> bool:
    """`landing_commit`, for a caller that needs only yes or no."""
    return bool(landing_commit(repo_root, branch_sha, ref_sha))
