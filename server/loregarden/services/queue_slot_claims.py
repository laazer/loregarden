"""Who holds a slot, and when its claim may be taken.

One question, asked from three places: `queue_lanes` releasing the lane an
entry names, `parallel_queue` sweeping lanes whose occupant is gone, and the
`every_busy_lane_has_an_occupant` invariant's detector. It used to be written
out by hand in the first two, and they disagreed — see `claim_is_fresh` for the
input they disagreed on and the direction this resolves it in (775).

Pure questions about an `AgentSlot`: no session, no clock of their own. The
callers hand in the window they mean, because they do not mean the same one —
the sweep asks "was this claimed too recently to collect?" and the lane asks
"is this claim someone else's?", and a predicate that answered both at once
would give each caller the other's window.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from loregarden.core.timestamps import as_utc
from loregarden.models.domain import AgentSlot, QueuedRun

logger = logging.getLogger(__name__)

#: How long a slot claimed by a reservation may name nothing before a sweep
#: treats it as residue. Long enough to cover reserve-to-bind, which is a few
#: statements on the same thread; short enough that a caller which dies between
#: them costs one lane for one minute rather than until restart.
RESERVATION_GRACE = timedelta(seconds=60)


def slot_is_busy_with_nothing(slot: AgentSlot) -> bool:
    """Whether the slot reads occupied while naming no occupant at all.

    The bad state 775 is about, and not the ordinary residue beside it: a slot
    still naming a run that finished is swept by occupant liveness, while a
    slot naming *nothing* is one nothing can ever release. Occupancy is either
    id, because a lane is held by an orchestration and a single dispatched
    stage by an agent run; an id written as an empty string is no occupant,
    which is how both original readers already read it.
    """
    if slot.is_available:
        return False
    return not (slot.current_orchestration_run_id or slot.current_run_id)


def claim_is_fresh(
    slot: AgentSlot,
    *,
    now: datetime | None = None,
    not_claimed_after: datetime | None = None,
) -> bool:
    """Whether this claim must be left alone. True means do not take the slot.

    Two independent reasons to leave it, and either is enough:

    - `now` — the claim is inside `RESERVATION_GRACE`. `claim_free_slot` takes a
      row with both ids null so two requests cannot read it as free, and the
      caller fills them in on `bind`; a sweep landing in that window would let a
      second orchestration into the lane. Only the sweep passes this: the lane's
      own release must not inherit the grace, or a lane added to and completed
      within the minute would never be released.
    - `not_claimed_after` — the claim postdates that instant, so it belongs to
      something later than whoever is asking (the entry's `promoted_at`).

    **A claim with no `assigned_at` is treated as fresh**, which is the stricter
    of the two answers the hand-written copies gave. `queue_lanes._claimed_after`
    said "not a later claim" and released it; `parallel_queue`'s grace test said
    "not recent" and reclaimed it. Both took the slot, and a claim we cannot
    date is a claim we cannot prove is dead — so it is left in place. Every
    claim writer stamps `assigned_at`, so the only rows this reaches are ones
    written by hand, and those are exactly the ones not to pull a lane out from
    under (775, AC6).

    Both comparisons coerce through `core.timestamps.as_utc`: SQLite hands back
    naive UTC, and an offset-aware value has to be *converted* rather than
    relabelled or a claim made an hour ago at +09:00 reads as hours in the
    future and the lane becomes unreclaimable.
    """
    assigned_at = slot.assigned_at
    if assigned_at is None:
        return True
    claimed = as_utc(assigned_at)
    if now is not None and as_utc(now) - claimed < RESERVATION_GRACE:
        return True
    return not_claimed_after is not None and claimed > as_utc(not_claimed_after)


def claim_left_busy_by(entry: QueuedRun, slot: AgentSlot | None) -> AgentSlot | None:
    """``slot``, the one ``entry`` names, if it is busy with nothing in it and the claim is ours.

    A slot with both ids null and `is_available=0` is either this entry's
    own claim with the ids already cleared — release it — or a *fresh
    reservation* by a later request, which claims with null ids until
    `bind` and must be left alone. The two are told apart by when the slot
    was claimed, which is `claim_is_fresh`'s question: a claim stamped after
    this entry was promoted, or one with no time on it at all, is not this
    entry's to release. Every other shape is logged and left, so a release
    that finds nothing to release does not pass for one that succeeded.
    """
    if slot is None:
        logger.warning(
            "Lane entry %s names slot %d, which no longer exists; nothing to release",
            entry.id,
            entry.slot_number,
        )
        return None
    if slot.is_available:
        return None
    if not slot_is_busy_with_nothing(slot):
        logger.warning(
            "Lane entry %s names slot %d, but that slot is now held by %s; leaving it in place",
            entry.id,
            entry.slot_number,
            slot.current_orchestration_run_id or slot.current_run_id,
        )
        return None
    # No `now=`: the release asks only whether the claim is someone else's.
    # Inheriting the sweep's grace would leave a lane added to and completed
    # inside the minute unreleasable, which is the bug this fixed.
    if claim_is_fresh(slot, not_claimed_after=entry.promoted_at):
        logger.warning(
            "Lane entry %s names slot %d, whose claim is not this entry's to release "
            "(assigned %s, entry promoted %s); leaving it in place",
            entry.id,
            entry.slot_number,
            slot.assigned_at,
            entry.promoted_at,
        )
        return None
    logger.warning(
        "Lane entry %s names slot %d, which reads busy with no occupant; "
        "releasing it by slot number",
        entry.id,
        entry.slot_number,
    )
    return slot
