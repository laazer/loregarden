"""The three estimate sizes calibration maps to expected cycles.

Deliberately **not** a column on `tickets`. Estimates stay the existing
``estimate_low_cycles``/``estimate_high_cycles`` int pair (`piece_model`); a
size is a *reading* of that pair against what finished work of the same kind
actually cost, computed on read by `services.cycle_calibration`. A stored size
would be a second answer to "how big is this", drifting from the first the day
the kind's history moves.

Its own module rather than ``enums.py`` for the reason ``work_kinds.py`` is.
"""

from __future__ import annotations

from enum import StrEnum


class EstimateSize(StrEnum):
    """A tercile of one `WorkKind`'s finished pieces' cycle distribution."""

    SMALL = "small"
    MEDIUM = "medium"
    LARGE = "large"


#: Low to high, which is the order `calibration_for_kind` reports its bands in
#: and the order the terciles are cut in. Declared once so no caller re-sorts a
#: StrEnum alphabetically and gets large, medium, small.
ESTIMATE_SIZES: tuple[EstimateSize, ...] = (
    EstimateSize.SMALL,
    EstimateSize.MEDIUM,
    EstimateSize.LARGE,
)

__all__ = ["ESTIMATE_SIZES", "EstimateSize"]
