"""The table `merge_queue_entries.state` moves by, and the refusal of every other move.

`merge_queue.transition` was already the one writer: a compare-and-swap that
every state change in the queue goes through, so the loop never acts on an
entry someone has just withdrawn. What it never had was a rule. It would move
an entry from any state to any other, so a loop step that named the wrong
target (a retry from ``merging``, a revived ``merged`` entry) was a write, not
an error. This module is that rule, in the `ticket_state_service` /
`worktree_state` shape: a table, a check `transition` runs before its UPDATE,
a typed refusal that names the entry, the edge and the caller, and
`test_merge_queue_state.py::test_no_module_writes_merge_queue_state_directly`
forbidding a write anywhere else.

**The table, and the evidence for each entry** (read off origin/main at
2083dfc69; a self-edge is a field update that leaves the state where it is,
which `transition` performs whenever ``state=`` is not passed):

=============  =============  ==========================================================
from           to             writer (evidence)
=============  =============  ==========================================================
(insert)       ``queued``     `merge_queue._insert`, the only constructor; the default
``queued``     ``queued``     `merge_queue_behind.relabel_behind` (the ``wait`` label);
                              `_take_new_head` (new work on the PR); test-only position
                              and retry-budget edits
``queued``     ``staging``    `MergeQueueCycle._begin_staging`
``queued``     ``withdrawn``  `merge_queue.withdraw` (no step, so cancellable)
``staging``    ``queued``     `_stage`/`_authors_head`/`_staged_message` hold it back
                              (`_hold`); `_take_new_head`; `_retry_automatically` after a
                              retryable stop (``base_fetch_failed``)
``staging``    ``testing``    `_stage`, the staged commit pushed
``staging``    ``failed``     `_stop` (attempts exhausted, a cut that cannot be retried);
                              `_conflicted`
``staging``    ``withdrawn``  `withdraw` (`Step.CUT` is cancellable)
``testing``    ``testing``    `_wait`/`_checks_failed`/`_land` record why it waits (`_hold`)
``testing``    ``queued``     `_restage` after the base moved; `_take_new_head`;
                              `_retry_automatically` (``checks_timed_out``,
                              ``flaky_check_failed``)
``testing``    ``merging``    `_land`; `_closed_outside` (relabel before `_stop`)
``testing``    ``failed``     `_stop` (checks failed, none to verify, closed outside)
``testing``    ``timed_out``  `_stop` (``checks_timed_out``, budget spent)
``testing``    ``withdrawn``  `withdraw` (`Step.WAIT` is cancellable)
``merging``    ``merging``    `_merge_refused`/`_confirm_merged`/`_resume_merging` (`_hold`);
                              `_merge_unanswered` before it asks again
``merging``    ``testing``    `_merge_refused`/`_resume_merging` hand it back to the wait
``merging``    ``merged``     `_confirm_merged`
``merging``    ``failed``     `_stop` (tree mismatch, merge refused, unanswered, unconfirmed)
``failed``     ``failed``     `_conflicted` records the conflict's ticket (`artifact_ref`)
``failed``     ``queued``     `merge_queue.retry` (a person's retry)
``failed``     ``withdrawn``  `merge_queue_closed_prs.withdraw_stopped_entries`
``timed_out``  ``queued``     `retry`
``timed_out``  ``withdrawn``  `withdraw_stopped_entries`
``withdrawn``  ``queued``     `retry`
``merged``     (none)         Landed. Nothing moves it, and nothing may.
=============  =============  ==========================================================

What the table refuses, beyond "no writer does it":

- **Anything out of ``merged``.** The landing happened; a row that moved off
  it would describe a landing as one that did not.
- **``merging`` to ``queued`` or ``withdrawn``.** GitHub has been asked to
  move the base. `withdraw` already refuses it (`Step.LAND` is not
  cancellable); the table makes the same true of `_retry_automatically`, which
  would re-queue from ``merging``. The one retryable stop reason used there,
  ``merge_unanswered``, holds in ``merging`` instead (`_merge_unanswered`).
- **Skipping a step:** ``queued`` straight to ``testing``, ``merging`` or a
  verdict, and ``staging`` straight to ``merging``. Each skip lands or judges a
  commit the queue did not stage or test.
- **``timed_out`` and ``withdrawn`` self-edges.** No writer edits a stopped
  entry other than `_conflicted` on ``failed``.

``merged`` is the only terminal state. ``failed``, ``timed_out`` and
``withdrawn`` are terminal for the loop (`MERGE_QUEUE_TERMINAL_STATES`) but a
person's retry re-queues them, and a stopped one can be withdrawn.

**Prior art.** django-fsm (`django-commons/django-fsm-2`,
`django_fsm/__init__.py` at ddb3385f) checks ``source -> target`` in
`change_state` and raises `TransitionNotAllowed`; that is this check. Its
``protected`` descriptor, which refuses a direct assignment at runtime, is
replaced here by the source scan, as for tickets and worktrees, because the
writer here is a SQL UPDATE that no attribute descriptor would see.
"""

from __future__ import annotations

import inspect

from loregarden.models.domain import MergeQueueEntry, MergeQueueState

_Q = MergeQueueState

#: Every legal move. See the module docstring for the writer behind each.
MERGE_QUEUE_TRANSITIONS: dict[MergeQueueState, frozenset[MergeQueueState]] = {
    _Q.QUEUED: frozenset({_Q.QUEUED, _Q.STAGING, _Q.WITHDRAWN}),
    _Q.STAGING: frozenset({_Q.QUEUED, _Q.TESTING, _Q.FAILED, _Q.WITHDRAWN}),
    _Q.TESTING: frozenset(
        {_Q.TESTING, _Q.QUEUED, _Q.MERGING, _Q.FAILED, _Q.TIMED_OUT, _Q.WITHDRAWN}
    ),
    _Q.MERGING: frozenset({_Q.MERGING, _Q.TESTING, _Q.MERGED, _Q.FAILED}),
    _Q.MERGED: frozenset(),
    _Q.FAILED: frozenset({_Q.FAILED, _Q.QUEUED, _Q.WITHDRAWN}),
    _Q.TIMED_OUT: frozenset({_Q.QUEUED, _Q.WITHDRAWN}),
    _Q.WITHDRAWN: frozenset({_Q.QUEUED}),
}

#: The state an entry is inserted in, and the only one.
INITIAL_MERGE_QUEUE_STATE = MergeQueueState.QUEUED

#: How a state is named in a refusal; a non-member is named by its repr.
_LABELS = {state: state.value for state in MergeQueueState}


class IllegalMergeQueueTransition(ValueError):
    """A move `MERGE_QUEUE_TRANSITIONS` does not allow. Nothing was written."""

    def __init__(
        self,
        *,
        entry_id: str,
        pr_number: int,
        current: MergeQueueState,
        target: MergeQueueState,
        caller: str,
    ) -> None:
        self.entry_id = entry_id
        self.pr_number = pr_number
        self.current = current
        self.target = target
        self.caller = caller
        legal = sorted(state.value for state in MERGE_QUEUE_TRANSITIONS.get(current, frozenset()))
        super().__init__(
            f"merge queue entry {entry_id} (PR #{pr_number}): {_label(current)} -> "
            f"{_label(target)} is not a legal transition, refused for {caller}; "
            f"legal from {_label(current)}: {', '.join(legal) or 'nothing'}"
        )


def _label(state: MergeQueueState) -> str:
    return _LABELS.get(state, repr(state))


def can_transition(current: MergeQueueState, target: MergeQueueState) -> bool:
    """True when ``current -> target`` is in the table; nothing leaves a non-member."""
    return target in MERGE_QUEUE_TRANSITIONS.get(current, frozenset())


def check_transition(
    entry: MergeQueueEntry, *, current: MergeQueueState, target: MergeQueueState
) -> None:
    """Raise `IllegalMergeQueueTransition` unless ``current -> target`` is legal.

    ``entry`` is read only to name it in a refusal: the writer usually holds
    an expired instance, and touching it on every legal move would cost a
    SELECT per write. The caller is read off the stack rather than passed:
    `merge_queue.transition` has seventeen call sites, two of them wrappers
    (`_hold`, `_relabel`), so the refusal names the two frames above the
    writer. That is read only on the refusal path too.
    """
    if can_transition(current, target):
        return
    raise IllegalMergeQueueTransition(
        entry_id=entry.id,
        pr_number=entry.pr_number,
        current=current,
        target=target,
        caller=_callers(),
    )


def _callers() -> str:
    """The two frames above `merge_queue.transition`, innermost first."""
    frames = [info.frame.f_code.co_qualname for info in inspect.stack(context=0)[3:5]]
    return " <- ".join(frames)
