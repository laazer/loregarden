"""Nearest-rank percentile over a small in-memory sample.

The run-duration and stage-attempt reports each typed their own copy; one home
keeps them computing the same tail.
"""

from __future__ import annotations

from typing import TypeVar

_Number = TypeVar("_Number", int, float)


def nearest_rank_percentile(values: list[_Number], fraction: float) -> _Number | None:
    """Nearest-rank percentile. None for an empty sample, rather than 0 — a
    stage nobody has run has no p95, and 0 would read as "instant"."""
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, int(len(ordered) * fraction))
    return ordered[index]
