"""What each merge-queue stop asks of a person, and which stops retry first.

Every stop path in `merge_queue_loop` names a `MergeQueueStopReason`. This is
the one table that says, per reason, what the operator does next and whether
the loop retries on its own before asking.

**Retried, bounded by `merge_queue_auto_retries`** (lg-tickets-reach-2978,
measured over the 86 stops in the 30 days to 2026-12-04):

- ``CHECKS_TIMED_OUT``: 2 of 2 landed later with the same tree, untouched.
- ``FLAKY_CHECK_FAILED``: every failing check is listed in
  `merge_queue_flaky_checks`. 4 of 4 ``Suite time (vs main)`` failures landed
  later with the same tree.
- ``BASE_FETCH_FAILED``: ``git fetch origin`` refused while staging. None in
  the window, but it is a network read, and it reads nothing about the change.
- ``MERGE_UNANSWERED``: the merge call got a 5xx or no connection, and the PR is
  still open on an unmoved base. laazer/loregarden#1546 stopped on one ``502 Bad
  Gateway`` on 2026-12-21 with every check green. This one alone does not
  restage: the merge is asked for again on the same tested commit, so it costs
  no CI (`MergeQueueLoop._merge_unanswered`).

Retried before this, and still bounded where they are: a base that moved
(restage, `merge_queue_max_attempts`), a failed push (the same bound), and a
check whose runner died (re-run once, `merge_queue_failures`).

**Not retried.** A test failure: 12 of 58 landed later with the same tree, but
46 needed new code, and nothing tells the two apart before a re-run. Not
conflicts, tree mismatches, or refusals either: nothing showed them to be
transient. A refusal is GitHub's judgement of the PR (a 4xx, a branch rule); a
server error on the same call judged nothing and is ``MERGE_UNANSWERED``
(`pull_request_merge.merge_failure` tells them apart).
"""

from __future__ import annotations

from dataclasses import dataclass

from loregarden.config import settings
from loregarden.models.domain import MergeQueueEntry, MergeQueueStopReason


@dataclass(frozen=True)
class StopPolicy:
    #: The next thing a person does, in words for the card.
    action: str
    #: Whether the loop retries the entry itself first, within the bound.
    retryable: bool = False


STOP_POLICIES: dict[MergeQueueStopReason, StopPolicy] = {
    MergeQueueStopReason.CONFLICT: StopPolicy(
        "Merge the base into the branch and resolve the conflicted paths. A tree's entry "
        "retries itself once its conflict ticket is done; a PR admitted by number needs a "
        "push and a new enqueue."
    ),
    MergeQueueStopReason.MERGE_UNDETERMINED: StopPolicy(
        "git could not work out whether it merges. Check that the head commit exists in "
        "the workspace repository and that git works there, then retry."
    ),
    MergeQueueStopReason.BASE_FETCH_FAILED: StopPolicy(
        "The base could not be fetched from origin, and the automatic retries are spent. "
        "Check the workspace's network and its git remote credentials, then retry.",
        retryable=True,
    ),
    MergeQueueStopReason.ATTEMPTS_EXHAUSTED: StopPolicy(
        "The base kept moving under it, or its push kept failing. Retry once the base "
        "settles; if the pushes failed, check the remote and the PR's head branch first."
    ),
    MergeQueueStopReason.CHECKS_TIMED_OUT: StopPolicy(
        "Its checks never finished, even after the automatic retries. Check that the "
        "workflows ran on the PR head and that GitHub answers, then retry. For checks run on "
        "this machine, the reason says what stopped them.",
        retryable=True,
    ),
    MergeQueueStopReason.NO_CHECKS_TO_VERIFY: StopPolicy(
        "Nothing can verify it: the base requires no checks and none ran on the PR head. "
        "Make CI run on the PR, require checks on the base, or commit "
        "`.loregarden/merge-checks.yaml` to run them on this machine, then retry."
    ),
    MergeQueueStopReason.CHECKS_FAILED: StopPolicy(
        "Read the failing log tail. Fix the code on the PR's branch, push, and enqueue "
        "again. If the same tests also failed on other pull requests, fix them on the "
        "base first, then retry."
    ),
    MergeQueueStopReason.CHECKS_NEVER_STARTED: StopPolicy(
        "GitHub refused to run its jobs, so nothing judged the change and no retry can. "
        "The reason says what GitHub gave; the `CI refused:` card for this workspace names "
        "the account action. Enqueue again once a job reaches its first step."
    ),
    MergeQueueStopReason.FLAKY_CHECK_FAILED: StopPolicy(
        "A check known to be flaky failed on every automatic retry. Read its log: fix a "
        "real regression on the branch; otherwise retry.",
        retryable=True,
    ),
    MergeQueueStopReason.TREE_MISMATCH: StopPolicy(
        "Nothing landed: the tree GitHub would merge is not the tree the checks passed "
        "on. Retry to stage again; if it repeats, compare the PR head with the staged "
        "commit."
    ),
    MergeQueueStopReason.MERGE_REFUSED: StopPolicy(
        "GitHub refused the merge. Read its words in the reason, fix the branch rule, "
        "permission or head on GitHub, then retry."
    ),
    MergeQueueStopReason.MERGE_UNANSWERED: StopPolicy(
        "GitHub kept erroring or could not be reached when asked to merge, and the "
        "automatic retries are spent. Nothing was found wrong with the PR: check "
        "githubstatus.com and that the PR is still open, then retry.",
        retryable=True,
    ),
    MergeQueueStopReason.MERGE_UNCONFIRMED: StopPolicy(
        "GitHub accepted the merge but reports the PR unmerged. Look at the PR on GitHub; "
        "retry if it is still open."
    ),
    MergeQueueStopReason.LANDED_DIFFERENT_TREE: StopPolicy(
        "The base now holds a tree no check ran on. Compare the merge commit with the "
        "staged tree and repair the base before anything else lands; do not retry."
    ),
    MergeQueueStopReason.CLOSED_OUTSIDE_QUEUE: StopPolicy(
        "The PR was closed or merged outside the queue. Reopen it and enqueue it again if "
        "it should still land; otherwise dismiss this card."
    ),
}


def stop_policy(reason: MergeQueueStopReason) -> StopPolicy:
    """The policy for ``reason``; a reason with none is a stop path nobody described."""
    policy = STOP_POLICIES.get(reason)
    if policy is None:
        raise ValueError(f"merge queue stop reason {reason.value!r} has no policy")
    return policy


def failed_checks_reason(failing: list[str]) -> MergeQueueStopReason:
    """``FLAKY_CHECK_FAILED`` only when every failing check is a known-flaky one."""
    flaky = set(settings.merge_queue_flaky_checks)
    if failing and set(failing) <= flaky:
        return MergeQueueStopReason.FLAKY_CHECK_FAILED
    return MergeQueueStopReason.CHECKS_FAILED


def retries_left(entry: MergeQueueEntry, reason: MergeQueueStopReason) -> int:
    """Automatic retries ``entry`` may still take for ``reason``; 0 when it asks a person."""
    if not stop_policy(reason).retryable:
        return 0
    return max(settings.merge_queue_auto_retries - entry.auto_retries, 0)
