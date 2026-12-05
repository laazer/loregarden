"""CalibrationRecord — a threshold that may claim correctness only with a record.

Three consumers share this type (lg-code-knowledge-1140): retrieval verdict
thresholds, learning_confidence.TRUST_THRESHOLD, and closed_decision's identity
temperature. The record type is defined once here so no consumer owns it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class FittedState(str, Enum):
    """Whether a threshold's rule was fitted on a labelled corpus."""

    FITTED = "fitted"
    UNFITTED_DECLARED = "unfitted-declared"
    ABSENT = "absent"


class OversizedSkip(str, Enum):
    """Why a kind yields no oversized candidates, when it yields none.

    An empty list is two different answers, and collapsing them hides the more
    interesting one. `NO_SAMPLE` is "we have not measured enough of this kind
    to compare anything"; `NO_COST_SIGNAL` is "we measured it and every figure
    we have is zero", which is a fact about the runs, not about the sample.
    """

    NO_SAMPLE = "no-sample"
    NO_COST_SIGNAL = "no-cost-signal"


@dataclass(frozen=True, slots=True)
class CalibrationRecord:
    """What was measured (or explicitly not), for a threshold a caller may read.

    `measured` holds counts / probe results when fitted, or a short declaration
    (`"not probed"`, `{}`) when the state is unfitted-declared. Callers must not
    invent a fitted record without both a chosen rule and its rejected baseline.
    """

    method: str
    fitted_state: FittedState
    fitted_on: str
    measured: Any
    version: str
