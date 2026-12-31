"""How long a claim says it needs its capacity for, and how far past that it is.

A caller may state it when it reserves. When it does not, the longest of the
last runs of the same work stands in: the longest, not their mean, because half
of all runs pass the mean and a mark on half of them says nothing. A claim held
for a run's lifetime has no length to pass, so it gets none.

The figure is fixed when the claim is made. Re-reading the history later would
move the goalposts under a run already past them. It limits nothing: a job past
its time is shown as such and goes on (`time_extension` is about limits).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from math import ceil

from loregarden.models.domain import CapacityPool, DockerLease, DockerLeaseStatus
from loregarden.services.capacity.capacity_label import label_words
from loregarden.services.capacity.docker_ledger import as_utc
from loregarden.services.capacity.hold_history import observed_hold_times
from sqlmodel import Session

#: How far past its longest recent run a job goes before it is marked, whichever is
#: longer. Replayed on 2026-12-30, 56 of the last 368 jobs with a history passed
#: theirs, half of them by about a minute or less. A stated time has no margin:
#: someone chose it.
_HISTORY_MARGIN_SECONDS = 120
_HISTORY_MARGIN_SHARE = 0.1

_DURATION = re.compile(r"(?:(?P<h>\d+)h)?(?:(?P<m>\d+)m)?(?:(?P<s>\d+)s?)?")


@dataclass(frozen=True)
class ExpectedTime:
    seconds: int | None = None
    from_history: bool = False


def parse_duration(text: str) -> int:
    """Seconds in "45m", "1h30m", "90s" or "2700". Raises ValueError on anything else, or 0."""
    match = _DURATION.fullmatch(text.strip())
    seconds = (
        sum(int(match[unit] or 0) * size for unit, size in (("h", 3600), ("m", 60), ("s", 1)))
        if match
        else 0
    )
    if seconds <= 0:
        raise ValueError(f"{text!r} is not a time above zero; write it like 45m, 1h30m or 2700")
    return seconds


def expected_time(
    session: Session, *, pool: CapacityPool, label: str, stated: int | None, standing: bool
) -> ExpectedTime:
    """What was stated, else the longest of the recent runs like it, else nothing."""
    if stated is not None:
        if stated <= 0:
            raise ValueError(f"expected_seconds must be above zero, not {stated}")
        return ExpectedTime(seconds=stated)
    words = label_words(label)
    if standing or not words:
        return ExpectedTime()
    longest = observed_hold_times(session, mentioning=words[0]).longest_recent(pool, label)
    if longest is None:
        return ExpectedTime()
    return ExpectedTime(seconds=ceil(longest), from_history=True)


def expected_payload(lease: DockerLease, *, now: datetime) -> dict:
    """The board's fields: the time, where it came from, and how far past it a holder is."""
    expected = lease.expected_seconds
    granted_at = as_utc(lease.granted_at)
    over = 0
    if (
        expected is not None
        and granted_at is not None
        and lease.status is not DockerLeaseStatus.WAITING
    ):
        over = int((now - granted_at).total_seconds()) - expected
        if lease.expected_from_history and over <= max(
            _HISTORY_MARGIN_SECONDS, expected * _HISTORY_MARGIN_SHARE
        ):
            over = 0
    return {
        "expected_seconds": expected,
        "expected_from_history": lease.expected_from_history,
        "over_expected_seconds": over if over > 0 else None,
    }
