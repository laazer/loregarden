"""The one place `worktrees.state` moves, and the table it moves by.

Four writers used to stamp CLEANUP themselves, each remembering to set
`cleaned_at` beside it: `WorktreeService._retire_missing`,
`WorktreeService._mark_cleaned` and `disk_usage.cleanup._forget_worktree`
(the fourth, `_add_worktree`, inserts at the model default). Nothing said
which moves were legal, so nothing could refuse one. This module is the
`ticket_state_service` shape applied to worktree rows: a table, one function
that checks a move against it and writes the dependent fields with it, a
typed refusal, and `test_worktree_state.py::test_no_module_writes_worktree_state_directly`
forbidding a write anywhere else.

**The table, and the evidence for each entry** (read off origin/main at
2083dfc69, and the live database: 76 ``active`` rows all with `cleaned_at`
null, 799 ``cleanup`` rows all with it set, none in any other state):

==========  ===========  ==============================================================
from        to           evidence
==========  ===========  ==============================================================
(insert)    ``active``   `WorktreeService._add_worktree`, the only constructor of a row;
                         `Worktree.state` defaults to it.
``active``  ``cleanup``  The checkout is gone and the workspace no longer owns one at
                         this path. `_mark_cleaned` after `remove_checkout` releases it
                         or `settle_absent_checkout` finds it absent (both reached from
                         `worktree_lifecycle.retire_worktree`, `reconcile_worktrees`,
                         the parallel-run cleanup route, `checkout_release`,
                         `chat_branch_sweep`, `fanout_attempt_discard`, `canary_purge`);
                         `_retire_missing` when a ticket or chat reuse finds the
                         directory vanished; `disk_usage.cleanup._forget_worktree`
                         after the checkout went to the trash.
``cleanup`` ``cleanup``  Re-settling a row already settled, which restamps
                         `cleaned_at`. ``POST /api/parallel/worktree/{id}/cleanup``
                         retires any row by id, settled or not, and is how an operator
                         clears what `cleaned_worktree_rows_leave_no_checkout` reports:
                         a CLEANUP row
                         whose directory is still there. Refusing it would leave that
                         report-only invariant with no remedy inside the product.
``merged``  ``cleanup``  Legacy states: the merge endpoints that wrote them from
``failed``  ``cleanup``  ``active`` were removed in c80248415 (#969), and nothing
                         writes or reads them now (no live row holds either). A row
                         written before that can still be swept:
                         `disk_usage.cleanup._forget_worktree` settles any row that is
                         not ``cleanup`` once its checkout is in the trash
                         (`test_disk_usage.py::test_trashing_a_worktree_prunes_it_and_keeps_the_branch`
                         does it from ``merged``). Nothing enters either state any more,
                         so every edge INTO them is refused.
==========  ===========  ==============================================================

``active -> active`` is refused: no writer makes it, and a re-claim
(`WorktreeService._restamp_claim`) touches the claim columns, not the state.
``cleanup -> active`` is refused: no writer revives a row; reuse cuts a new one
(`get_or_create_for_ticket` retires the old row and calls `_add_worktree`).

So ``cleanup`` is terminal (its only edge is to itself), and ``merged`` and
``failed`` are unreachable: a row can only leave them, for ``cleanup``.

**Dependent fields.** Entering ``cleanup`` stamps `cleaned_at`, which
`cleaned_worktree_rows_leave_no_checkout` reads as the moment a writer said
the checkout was gone. `parked_at` and `unresolved_reason` are not written
here: they record what the last sweep decided about an ``active`` row
(`worktree_lifecycle._record_refusal`, `stale_parked_at_rows`), and clearing
them on a settle is `_record_refusal`'s job, after the release it describes.

**Known guard gap.** ``active -> cleanup`` is legal as an edge, but its meaning
(the workspace owns no checkout for this row) is false while `parked_at` still
names a live directory. `reconcile_worktrees` refuses that settle
(`KeepReason.PARKED_CHECKOUT`); `_retire_missing` does not consult it. That is
a precondition on the filesystem, not a property of the edge, so it is not
checked here; it is recorded as a strict-xfail repro in
`test_open_defect_repros.py`.

**Prior art.** django-fsm (`django-commons/django-fsm-2`,
`django_fsm/__init__.py` at ddb3385f) refuses a direct assignment at runtime
with a ``protected`` field descriptor and moves state only through decorated
transition methods that raise `TransitionNotAllowed`. Ours enforces the same
rule with a source scan instead, as `ticket_state_service` already does,
because an SQLAlchemy attribute listener would still miss `update(Worktree)`
and raw SQL (which the scan covers), and one convention across the two state
machines is worth more than the runtime check.
"""

from __future__ import annotations

import logging

from loregarden.models.domain import Worktree, WorktreeState
from loregarden.models.domain.enums import utcnow

logger = logging.getLogger(__name__)

#: Every legal move. A state absent from a value set may not be entered from
#: the key. See the module docstring for the evidence behind each entry.
WORKTREE_TRANSITIONS: dict[WorktreeState, frozenset[WorktreeState]] = {
    WorktreeState.ACTIVE: frozenset({WorktreeState.CLEANUP}),
    WorktreeState.CLEANUP: frozenset({WorktreeState.CLEANUP}),
    WorktreeState.MERGED: frozenset({WorktreeState.CLEANUP}),
    WorktreeState.FAILED: frozenset({WorktreeState.CLEANUP}),
}

#: The state a row is inserted in, and the only one.
INITIAL_WORKTREE_STATE = WorktreeState.ACTIVE


class IllegalWorktreeTransition(ValueError):
    """A move `WORKTREE_TRANSITIONS` does not allow. Nothing was written."""

    def __init__(
        self,
        *,
        worktree_id: str,
        ticket_id: str | None,
        current: WorktreeState | None,
        target: WorktreeState,
        caller: str,
    ) -> None:
        self.worktree_id = worktree_id
        self.ticket_id = ticket_id
        self.current = current
        self.target = target
        self.caller = caller
        legal = sorted(state.value for state in WORKTREE_TRANSITIONS.get(current, frozenset()))
        super().__init__(
            f"worktree {worktree_id} (ticket {ticket_id}): {_label(current)} -> "
            f"{target.value} is not a legal transition, refused for {caller}; "
            f"legal from {_label(current)}: {', '.join(legal) or 'nothing'}"
        )


#: How a state is named in a refusal. A column holding something that is not a
#: member (a hand-written row, a test double) is named by its repr instead.
_LABELS = {state: state.value for state in WorktreeState}


def _label(state: WorktreeState | None) -> str:
    return _LABELS.get(state, repr(state))


def can_transition(current: WorktreeState | None, target: WorktreeState) -> bool:
    """True when ``current -> target`` is in the table; nothing leaves a non-member."""
    return target in WORKTREE_TRANSITIONS.get(current, frozenset())


def transition(worktree: Worktree, target: WorktreeState, *, caller: str) -> None:
    """Move ``worktree`` to ``target``, with the fields that move with it.

    Raises `IllegalWorktreeTransition`, naming the row, the edge and
    ``caller``, and writes nothing, when the table does not allow the move.
    Mutates only: committing is the caller's transaction, exactly as each
    writer committed before it was routed here.
    """
    current = worktree.state
    if not can_transition(current, target):
        raise IllegalWorktreeTransition(
            worktree_id=worktree.id,
            ticket_id=worktree.ticket_id,
            current=current,
            target=target,
            caller=caller,
        )
    worktree.state = target
    if target is WorktreeState.CLEANUP:
        worktree.cleaned_at = utcnow()
    logger.info("Worktree %s: %s -> %s (%s)", worktree.id, _label(current), target.value, caller)
