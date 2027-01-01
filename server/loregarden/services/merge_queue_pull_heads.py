"""Pull requests the merge queue admits by number, whose head branch someone else owns.

A tree's entry stages onto ``publish/<branch>``, a ref only loregarden writes,
from an integration branch in the workspace's own repository. A pull request
admitted by number (an interactive session's branch) is neither: its head may
have been pushed from another clone, so the commit is fetched before it can be
cut, and its author may push again while it waits, so a head the queue did not
stage is the author's newer work to adopt, never a stale ref to overwrite.

The fetched head is pinned under ``refs/loregarden/merge-queue/`` so the commit
stays reachable after the queue pushes its staged commit over the branch.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import MergeQueueEntry
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.git.remote_base import fetch_commit

PIN_PREFIX = "refs/loregarden/merge-queue/pr-"


@dataclass(frozen=True)
class TreeHeadComparison:
    """A tree entry's integration branch and PR head, as staging finds them."""

    #: The integration branch's tip now; "" when it has none.
    source_tip: str = ""
    #: Why the comparison could not be made; "" when it was.
    error: str = ""
    #: The commits on the PR head that staging replaces and loregarden did not
    #: put there; "" when there are none.
    overwrites: str = ""


def compare_tree_publish_head(repo_root: Path, entry: MergeQueueEntry) -> TreeHeadComparison:
    """Name the commits on a tree's PR head that staging would overwrite, adopting none.

    The head is read from GitHub, the ref the queue pushes to. A local branch of
    the same name is nobody's record of it: one left behind on 2026-12-13 held
    #1704, and the five entries behind it, for six hours on 2027-01-01.

    Ours, so never named: the integration branch's own commits, the cuts the
    queue and the publisher pushed, and the base each cut was made on.
    """
    source_tip = branch_tip(repo_root, entry.source_branch)
    if not source_tip:
        return TreeHeadComparison(
            error=f"{entry.source_branch} has no tip in {repo_root}, "
            "so what to stage could not be read"
        )
    held, failure = fetch_branch_head(repo_root, entry.pr_number, entry.pr_head_branch)
    if failure:
        return TreeHeadComparison(source_tip, error=failure)
    recorded = (entry.head_sha, entry.admitted_head_sha, entry.pushed_sha)
    ours = [source_tip, f"refs/remotes/origin/{entry.base_branch}", *filter(None, recorded)]
    # A cut recorded weeks ago may have been pruned here; the others still answer.
    commits = run_git(
        ["log", "--ignore-missing", "--reverse", "--format=%h %s", held, "--not", *ours],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if commits.returncode != 0:
        return TreeHeadComparison(
            source_tip,
            error=f"could not compare {entry.pr_head_branch} at {held[:12]} with "
            f"{entry.source_branch}: {(commits.stderr or commits.stdout).strip()}",
        )
    return TreeHeadComparison(source_tip, overwrites="; ".join(commits.stdout.splitlines()))


def branch_tip(repo_root: Path, branch: str) -> str:
    """``branch``'s local tip in ``repo_root``; ``""`` when it has none."""
    tip = run_git(
        ["rev-parse", "--verify", f"refs/heads/{branch}^{{commit}}"],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    return tip.stdout.strip() if tip.returncode == 0 else ""


def author_owns_head(entry: MergeQueueEntry) -> bool:
    """True for a PR admitted by number: its head branch is its author's, not the queue's."""
    return entry.ticket_id is None


def pin_ref(pr_number: int) -> str:
    return f"{PIN_PREFIX}{pr_number}"


def fetch_pull_head(repo_root: Path, pr_number: int) -> tuple[str, str]:
    """Fetch PR ``pr_number``'s head as GitHub reports it into its pin; (sha, "") or ("", why not).

    GitHub's ``refs/pull/N/head``: what the PR record (and so its checks)
    names. Right for admission, which compares it with the PR read. Wrong for a
    push lease, because GitHub can stop syncing it from the branch; lease on
    `fetch_branch_head`.
    """
    return _fetch_into_pin(repo_root, pr_number, f"refs/pull/{pr_number}/head", "head")


def fetch_branch_head(repo_root: Path, pr_number: int, branch: str) -> tuple[str, str]:
    """Fetch PR ``pr_number``'s head branch itself into its pin; (sha, "") or ("", why not).

    The ref the queue pushes to, so the only one a ``--force-with-lease`` on
    it may be read from. GitHub's pull ref can lag it indefinitely: on
    laazer/loregarden#1270 it kept naming the old head after the queue's push
    landed, and every later push leased on that and was refused as stale.
    """
    return _fetch_into_pin(repo_root, pr_number, f"refs/heads/{branch}", f"branch {branch}")


def _fetch_into_pin(repo_root: Path, pr_number: int, source: str, what: str) -> tuple[str, str]:
    got = fetch_commit(repo_root, source, pin_ref(pr_number))
    if got.fetch_failed:
        return "", f"could not fetch PR #{pr_number}'s {what} from origin: {got.fetch_failed}"
    if got.unreadable:
        return "", f"fetched PR #{pr_number}'s {what} but cannot read it: {got.unreadable}"
    return got.sha, ""


def drop_pull_pin(repo_root: Path, pr_number: int) -> str:
    """Delete PR ``pr_number``'s pin once it has landed; "" when done or absent, else why not."""
    ref = pin_ref(pr_number)
    exists = run_git(
        ["show-ref", "--verify", "--quiet", ref],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if exists.returncode != 0:
        return ""
    deleted = run_git(
        ["update-ref", "-d", ref],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if deleted.returncode != 0:
        return f"could not delete {ref}: {(deleted.stderr or deleted.stdout).strip()}"
    return ""
