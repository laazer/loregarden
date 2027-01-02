"""Vocabulary for the merge queue (lg-milestone-that-967).

Split out of `enums` (near its size cap), the same way `pull_request_enums` was.
"""

from __future__ import annotations

from enum import StrEnum


class MergeQueueState(StrEnum):
    """Where one candidate for the base branch is in the merge queue (lg-milestone-that-968).

    ``QUEUED`` waits its turn; one entry per workspace is past it at a time.
    ``STAGING`` is cutting the merged result on the base's current tip,
    ``TESTING`` waits for the required checks on that staged commit, and
    ``MERGING`` is landing it. The last four are terminal: ``TIMED_OUT`` is a
    wait that expired, kept apart from ``FAILED`` so an abandoned entry is
    never mistaken for one that was judged.
    """

    QUEUED = "queued"
    STAGING = "staging"
    TESTING = "testing"
    MERGING = "merging"
    MERGED = "merged"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    WITHDRAWN = "withdrawn"


#: States that hold the queue's one active slot.
MERGE_QUEUE_ACTIVE_STATES: frozenset[MergeQueueState] = frozenset(
    {MergeQueueState.STAGING, MergeQueueState.TESTING, MergeQueueState.MERGING}
)
#: States an entry never leaves on its own; a retry re-queues it.
MERGE_QUEUE_TERMINAL_STATES: frozenset[MergeQueueState] = frozenset(
    {
        MergeQueueState.MERGED,
        MergeQueueState.FAILED,
        MergeQueueState.TIMED_OUT,
        MergeQueueState.WITHDRAWN,
    }
)


class MergeQueueWait(StrEnum):
    """Why an entry that is not moving is not moving, as the operator reads it.

    ``CHECKS_UNREPORTED`` and ``GITHUB_UNREACHABLE`` are the distinction
    `ci_checks` keeps by raising: "nothing has reported on the staged commit
    yet" is a wait, "gh could not be asked" is a failure to know, and the two
    must never read alike (lg-milestone-that-969).
    """

    NONE = ""
    #: Behind the active entry.
    BEHIND = "behind"
    #: A required check has not reported on the staged commit at all.
    CHECKS_UNREPORTED = "checks_unreported"
    #: Every required check has reported; at least one is still running.
    CHECKS_RUNNING = "checks_running"
    GITHUB_UNREACHABLE = "github_unreachable"
    #: The base moved after staging; the staged commit was discarded.
    BASE_MOVED = "base_moved"
    #: Failed on a conflict only a person can resolve; the artifact is open.
    CONFLICT_ARTIFACT_OPEN = "conflict_artifact_open"


class MergeQueueAdmission(StrEnum):
    """Why an enqueue was or was not admitted. Never a bare ``False``."""

    ADMITTED = "admitted"
    #: The entry for this pull request took the new head in place.
    UPDATED = "updated"
    NO_PULL_REQUEST = "no_pull_request"
    DUPLICATE_HEAD = "duplicate_head"
    NO_TICKET = "no_ticket"
    #: The ticket is a nightly canary, which never lands (`canary_guard`).
    CANARY = "canary"


class MergeQueueAction(StrEnum):
    """What `loregarden_dequeue_merge` does to an entry."""

    #: Take it out of the queue; refused once it is merging or finished.
    WITHDRAW = "withdraw"
    #: Send a failed, timed-out or withdrawn entry to the back of the queue.
    RETRY = "retry"


class MergeQueueStopReason(StrEnum):
    """Why an entry left the queue unmerged: one per stop path in `merge_queue_loop`.

    Recorded on the entry and on the inbox card, so a stop is countable by cause
    rather than by reading prose (lg-tickets-reach-2978). What a person does
    about each, and which the loop retries on its own first, is
    `merge_queue_stop_reasons.STOP_POLICIES`.
    """

    #: Not stopped (yet).
    NONE = ""
    #: Merging onto the base conflicts; a person resolves the paths.
    CONFLICT = "conflict"
    #: git could not say whether it merges: a missing commit, merge-tree or the
    #: preservation check failing.
    MERGE_UNDETERMINED = "merge_undetermined"
    #: Fetching the base from origin failed while staging.
    BASE_FETCH_FAILED = "base_fetch_failed"
    #: Restaged `merge_queue_max_attempts` times: the base kept moving or the
    #: push kept failing.
    ATTEMPTS_EXHAUSTED = "attempts_exhausted"
    #: The staged commit's checks did not finish within the timeout.
    CHECKS_TIMED_OUT = "checks_timed_out"
    #: Neither the base's rules nor the PR head name a check to verify with.
    NO_CHECKS_TO_VERIFY = "no_checks_to_verify"
    #: A check failed on the staged commit.
    CHECKS_FAILED = "checks_failed"
    #: Every failing check is one `merge_queue_flaky_checks` names.
    FLAKY_CHECK_FAILED = "flaky_check_failed"
    #: GitHub refused to run the staged commit's jobs and said why, so nothing
    #: judged it. Apart from CHECKS_FAILED because the remedy is an account
    #: action, not a fix on the branch (`ci_never_started`).
    CHECKS_NEVER_STARTED = "checks_never_started"
    #: GitHub's head, tree or base disagreed with the staged tree before merging.
    TREE_MISMATCH = "tree_mismatch"
    #: GitHub refused the merge call and the base had not moved.
    MERGE_REFUSED = "merge_refused"
    #: The merge call kept getting a 5xx or no connection; the PR is still open.
    MERGE_UNANSWERED = "merge_unanswered"
    #: GitHub accepted the merge and then reported the PR not merged.
    MERGE_UNCONFIRMED = "merge_unconfirmed"
    #: The merge commit's tree is not the tree the checks passed on.
    LANDED_DIFFERENT_TREE = "landed_different_tree"
    #: The PR was closed, or merged with another tree, outside the queue.
    CLOSED_OUTSIDE_QUEUE = "closed_outside_queue"
