"""What git says a repository has changed: dirty now, or committed since a sha.

Two reads, lifted out of `git_commit_push_service` so that asking git what
changed does not drag in what commits and pushes it. That module reaches a
ticket's checkout (`ticket_worktree`), which reaches `branch_takes_target`,
which reaches `integration_merge_agent` — so `run_evidence`, which needs
`paths_committed_since` and nothing else from there, could not be imported from
anywhere in that ring. Recording a merge turn's usage needs exactly that
(lg-milestone-that-1428), and a function-local import to dodge a cycle is the
thing this repo's review rules refuse.

Both answer None when git could not be asked, never an empty set: "I could not
look" and "there was nothing there" are different facts, and collapsing them is
what made the original measurement in lg-workflow-integrity-406 unrecoverable.
"""

from __future__ import annotations

from pathlib import Path

from loregarden.services.worktree_snapshot import git_reading, read_tree


def paths_committed_since(repo_root: Path, base_sha: str, tip: str = "HEAD") -> set[str] | None:
    """Paths the commits after `base_sha` touched, or None if git could not say.

    The companion to `working_tree_paths`, and the reason it is needed: a run
    whose agent commits its own work leaves a CLEAN tree, so the dirty-path delta
    is empty and the run records nothing — indistinguishable from an agent that
    wrote no code. Reproduced against real git; see
    lg-workflow-integrity-406.

    None rather than an empty set when git cannot answer, for the reason the
    whole of 406's first half exists: "I could not look" and "there was nothing
    there" are different facts, and collapsing them is what made the original
    measurement unrecoverable.

    An empty `base_sha` is not a failure — a repository with no commit at its
    start has nothing to diff against, and its work will be uncommitted anyway,
    so the dirty set already covers it.

    Only the run's own commits count: the non-merge commits on HEAD's first
    parents since `base_sha`. A `git diff base..HEAD` also charged the run with
    everything a merge brought in. lg-reference-sources-2160's survey run had
    `origin/main` merged into its branch mid-run, recorded the 35 files main
    carried, and the carried-work guard then refused to land a branch with "no
    commit of its own". Merged-in commits sit on a merge's second parent, so the
    first-parent walk skips them, the same walk `carries_own_work` takes. A
    fast-forward onto another branch has no merge to skip and is still counted.
    """
    if not base_sha:
        return set()
    proc = git_reading(
        [
            "log",
            "--first-parent",
            "--no-merges",
            "--format=",
            "--name-only",
            "-z",
            f"{base_sha}..{tip}",
        ],
        repo_root=repo_root,
        describing=f"log {base_sha}..{tip}",
    )
    if proc is None:
        return None
    return {path for path in proc.stdout.split("\0") if path}


def paths_merged_in_since(repo_root: Path, base_sha: str, tip: str) -> set[str] | None:
    """Paths `base_sha..tip` changed that no own commit on its first parents touched.

    What merges alone brought onto the branch, which a run recorded before
    `paths_committed_since` walked first parents claimed as its own. None when
    git could not say, for the same reason as there.
    """
    if not base_sha:
        return set()
    own = paths_committed_since(repo_root, base_sha, tip)
    proc = git_reading(
        ["diff", "--name-only", "-z", f"{base_sha}..{tip}"],
        repo_root=repo_root,
        describing=f"diff {base_sha}..{tip}",
    )
    if own is None or proc is None:
        return None
    return {path for path in proc.stdout.split("\0") if path} - own


def working_tree_paths(repo_root: Path) -> set[str] | None:
    """Every path git currently reports as dirty, untracked included.

    Returns None when git could not answer — NOT an empty set. The two are
    different facts and this function used to report both as "nothing is dirty",
    which is the shape lg-workflow-integrity-450 fixed for gates: a diagnostic
    that cannot tell "the check passed" from "the check could not run" reports
    success it never had.

    It matters most for `_record_changed_paths`, which stores this as the record
    of what a run touched. A failed `git status` there produced an empty delta,
    which was written as "this run changed nothing" — indistinguishable in the
    database from a run that genuinely changed nothing, and unrecoverable
    afterwards. Two thirds of loregarden's own code-writing runs record nothing
    (lg-workflow-integrity-406), and until this told the difference there was no
    way to know how much of that was real.

    One `git status` through `read_tree`; a caller that also needs HEAD or the
    branch at the same moment should take the `TreeSnapshot` instead of asking
    git twice.
    """
    dirty = read_tree(repo_root).dirty_paths
    return None if dirty is None else set(dirty)
