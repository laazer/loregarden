"""One provider's activity broken down by name, and each name's share of it.

The share is `None` over a zero grand total, and `cached_share` keeps it `None`
when `usage_service` reads it back from the cache.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from loregarden.services.rates import rate


@dataclass
class UsageBreakdownItem:
    name: str
    amount: float
    unit: str
    #: `None` when nothing was counted: a share over a zero grand total is not
    #: 0% of the activity, there is no share to report. Never coerced to a
    #: number on the way out or on the way back from the cache.
    share_percent: float | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "amount": round(self.amount, 2),
            "unit": self.unit,
            "share_percent": (None if self.share_percent is None else round(self.share_percent, 1)),
        }


def share_percent(amount: float, grand_total: float) -> float | None:
    """`amount` as a percentage of `grand_total`, or `None` when nothing was counted.

    `services.rates.rate` owns the zero-denominator guard; this scales its
    fraction to the percentage the breakdown reports. `places` is set well past
    the one place `as_dict` displays, so the rounding here is only the guard's
    and not a second truncation of a real share.
    """
    fraction = rate(amount, grand_total, places=10)
    return None if fraction is None else fraction * 100


def cached_share(value: Any) -> float | None:
    """A cached `share_percent`, keeping not-applicable not-applicable.

    Absent and `null` are the same fact — the second is what the producer
    writes now, the first is every row cached before it did.
    """
    return None if value is None else float(value)
