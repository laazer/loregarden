"""Invariants over worktree rows and the checkouts they name.

This module is the path `lg-milestone-that-1428` split them out to; the landed
`worktree_invariants` is the path `integration/lg-milestone-that-491` split the
same four out to, when the registry reached its 1500-line cap. Both extractions
were the same code under two names, so the merge keeps one definition — there —
and keeps this import path, because nothing should have to know which branch
named it. `invariant_registry` imports the four from here and lists them in
`INVARIANTS`.
"""

from __future__ import annotations

from loregarden.services.worktree_invariants import (
    ACTIVE_WORKTREE_ROWS_HAVE_THEIR_CHECKOUT,
    CHECKOUTS_KEEP_THEIR_BRANCH,
    CLEANED_WORKTREE_ROWS_LEAVE_NO_CHECKOUT,
    WORKTREE_PARKED_AT_NAMES_A_LIVE_PATH,
)

__all__ = [
    "ACTIVE_WORKTREE_ROWS_HAVE_THEIR_CHECKOUT",
    "CHECKOUTS_KEEP_THEIR_BRANCH",
    "CLEANED_WORKTREE_ROWS_LEAVE_NO_CHECKOUT",
    "WORKTREE_PARKED_AT_NAMES_A_LIVE_PATH",
]
