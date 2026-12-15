"""Landing a ticket that lost the compare-and-swap on its integration branch.

lg-carry-product-3280 blocked at `done` with land-verify *passed*: a sibling's
landing moved `integration/lg-carry-product-817` between this landing's read of
the tip and its own compare-and-swap, so git refused the swap and `landing`
turned the refusal into a blocking issue. Nothing was wrong with the work, the
merge or the verification — the landing lost a race it could simply re-run.

With several siblings landing onto one integration branch, losing the swap is
the ordinary outcome of a retried loop, not a terminal state: the attempt is
abandoned, the reason recorded, and the next attempt re-reads the tip, re-merges
onto the commit that won, re-verifies, and swaps again. Only a landing that
keeps losing, or whose re-merge genuinely conflicts, reaches a person.

What is deliberately *not* retried is in `lost_to_a_sibling`: a conflict, a
refused verification, and a swap that failed for any reason other than the ref
having moved. Retrying any of those would either spin on a merge only a person
can resolve, or hand a refused tree a second chance to publish.
"""

from __future__ import annotations

import logging
from pathlib import Path

from loregarden.services.git.git_merge_noco import MergeOutcome, rev

logger = logging.getLogger(__name__)

#: How many times one landing re-merges onto the tip that beat it before it
#: blocks. Four: every attempt past the first is a sibling landing that got
#: there first, and a milestone has never had four land inside one landing's
#: merge-and-verify window. A landing that loses this many times is not racing,
#: it is starving, and that is what a person should read.
LANDING_SWAP_ATTEMPTS = 4


def lost_to_a_sibling(
    repo_root: Path,
    target: str,
    *,
    compared_against: str,
    outcome: MergeOutcome,
    verification_refused: bool,
) -> bool:
    """Whether ``outcome`` is a swap lost to another writer, and so re-runnable.

    Every half must hold, and each states the loss it prevents:

    * the merge did not conflict — a conflict is the work's own problem, and
      re-merging it would spin on a resolution only a person can make;
    * the verification did not refuse — a refused tree must never be handed a
      second chance to publish, which is the whole point of verifying between
      the `commit-tree` and the `update-ref`;
    * this landing read a tip to compare against — a landing that compared
      against nothing lost no race, it created the branch;
    * the branch is no longer at the tip this landing compared against — a swap
      that failed with the ref still where it was failed for another reason (a
      worktree in the way, a landing the move would drop, a bad ref), and
      retrying would hide that refusal behind four attempts.

    The lease stays the authority: this reads the ref only to classify a
    refusal git already made, never to decide that a move is safe.
    """
    if outcome.ok or outcome.conflicted or verification_refused or not compared_against:
        return False
    tip_now = rev(repo_root, f"refs/heads/{target}")
    if tip_now == compared_against:
        return False
    logger.info(
        "%s moved from %s to %s under this landing: re-merging onto the tip that won",
        target,
        compared_against[:12],
        tip_now[:12] or "nothing",
    )
    return True


def kept_losing(target: str, *, attempts: int, detail: str) -> str:
    """The detail for a landing that lost the swap every attempt it had."""
    return (
        f"Could not land on {target}: lost the compare-and-swap to another writer "
        f"{attempts} times running, so the merge was never the tip's. "
        f"The last refusal was: {detail}"
    )


def remerge_conflicted(target: str, *, attempts: int, detail: str) -> str:
    """The detail for a landing whose re-merge onto the winning tip conflicts."""
    return (
        f"Could not land on {target}: the swap was lost to another writer and the "
        f"re-merge onto the tip that won conflicts, after {attempts} attempt(s). "
        f"{detail}"
    )
