"""Whose a tree move's publish is: the landing's own, or the move's.

Its own module, with nothing heavy at its top, because `land_ticket` opens the
block and `unpublished_trees`, which reads it, sits above the landing in the
import graph.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_LANDING: ContextVar[bool] = ContextVar("loregarden_landing_owns_its_publish", default=False)


@contextmanager
def landing_owns_its_publish() -> Iterator[None]:
    """Moves made inside are the landing's, which starts its tree's publish itself.

    A landing moves its tree more than once (the refresh from the base, then
    the land) and publishes when it is done (`tree_delivery.landed`), so a move
    checked mid-way would publish a tip the landing has not finished recording.
    No landing re-entered `landed_work_reaches_the_base` in December: each
    published within about ten seconds. One that ends without landing leaves
    its tree to the reconcile's repair, as it always has.
    """
    token = _LANDING.set(True)
    try:
        yield
    finally:
        _LANDING.reset(token)


def landing_in_progress() -> bool:
    """Whether the current move is made inside `landing_owns_its_publish`."""
    return _LANDING.get()
