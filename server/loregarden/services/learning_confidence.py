"""Confidence in a learning, from how the runs it was surfaced into ended (178).

A Beta posterior over "surfacing this learning goes with a run that holds up".
Every settled `learning_applications` row is one observation, graded by its
ladder rung into fractional success and failure evidence, and the posterior is
the prior plus the sum of that evidence.

Why a Beta posterior and not a running multiplier. The rejected prior art
nudged a score up or down by a factor per self-reported outcome, which made the
answer depend on the order events arrived in and let one report swing a fresh
lesson as far as fifty. A sum is commutative — shuffle the events and the
posterior is identical, which a test pins — and the Beta's width is the sample
size: one clean pass and fifty clean passes have similar means and very
different lower bounds.

Rung → evidence. Each observation carries one unit of evidence split between
success and failure:

    ============================  =======  =======
    rung                          success  failure
    ============================  =======  =======
    clean_pass                    1.00     0.00
    passed_after_autofix          0.75     0.25
    rerouted                      0.25     0.75
    blocked                       0.00     1.00
    ============================  =======  =======

A mechanical fixer clearing a gate means the work mostly held; a reroute means
it went back for another agent turn without needing a person; a block needed a
person. Cancelled runs are settled with no rung and contribute nothing.

Two ideas borrowed from graphify's reflect pass, both deterministic and LLM-free:

- **Corroboration gate.** One save cannot mint a trusted lesson. `trusted`
  requires the one-sided 95% lower bound to clear 0.5, which a single clean pass
  on the uniform prior cannot do; it takes three. The posterior is
  the continuous form of "promotion needs distinct results", and distinctness is
  enforced upstream by the one-row-per-(run, learning) constraint.
- **A fresh negative outweighs an old positive — by events, not by a clock.**
  Success evidence observed *before* the learning's most recent negative outcome
  (rerouted or blocked) counts at `SUPERSEDED_SUCCESS_WEIGHT`. Failure evidence
  is never discounted, and successes after the latest negative count in full,
  so a learning can recover by holding up again. Time-based decay was rejected
  deliberately: codebase facts are invalidated by events, not by curves, and
  nothing here weakens a learning merely because it is old.

"Before" compares recorded timestamps, not arrival order: the observations are
sorted inside `score`, so shuffling them changes nothing (a test pins this).
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from loregarden.models.domain import LearningOutcomeRung
from loregarden.models.domain.calibration import CalibrationRecord, FittedState

PRIOR_SUCCESS = 1.0
PRIOR_FAILURE = 1.0
#: Weight of a success recorded before the learning's latest negative outcome.
SUPERSEDED_SUCCESS_WEIGHT = 0.5
#: Rungs that count as a negative outcome for the rule above.
NEGATIVE_RUNGS = frozenset({LearningOutcomeRung.REROUTED, LearningOutcomeRung.BLOCKED})
#: One-sided 95% normal quantile, for the lower bound.
_Z = 1.645
TRUST_THRESHOLD = 0.5
#: Declared unfitted — no held-out fit exists for this threshold. describe() is
#: unchanged; the record rides beside the constant so no bare threshold remains
#: (lg-code-knowledge-1140 AC8).
TRUST_THRESHOLD_CALIBRATION = CalibrationRecord(
    method="learning-confidence Wilson lower bound; no held-out fit",
    fitted_state=FittedState.UNFITTED_DECLARED,
    fitted_on="",
    measured={},
    version="learning-confidence-trust-v1-unfitted",
)

RUNG_EVIDENCE: dict[LearningOutcomeRung, tuple[float, float]] = {
    LearningOutcomeRung.CLEAN_PASS: (1.0, 0.0),
    LearningOutcomeRung.PASSED_AFTER_AUTOFIX: (0.75, 0.25),
    LearningOutcomeRung.REROUTED: (0.25, 0.75),
    LearningOutcomeRung.BLOCKED: (0.0, 1.0),
}


@dataclass(frozen=True, slots=True)
class Observation:
    rung: LearningOutcomeRung
    observed_at: datetime


@dataclass(frozen=True, slots=True)
class LearningConfidence:
    """The posterior, and what it rests on.

    `observations` is the raw count of settled runs with a rung. It is kept
    apart from the weighted evidence so "never observed" (0) cannot be mistaken
    for "observed long ago" (decayed to near the prior).
    """

    alpha: float
    beta: float
    observations: int

    @property
    def mean(self) -> float:
        return self.alpha / (self.alpha + self.beta)

    @property
    def lower_bound(self) -> float:
        total = self.alpha + self.beta
        variance = (self.alpha * self.beta) / (total * total * (total + 1.0))
        return max(0.0, self.mean - _Z * math.sqrt(variance))

    @property
    def trusted(self) -> bool:
        return self.lower_bound >= TRUST_THRESHOLD


UNOBSERVED = LearningConfidence(alpha=PRIOR_SUCCESS, beta=PRIOR_FAILURE, observations=0)


def score(observations: Iterable[Observation]) -> LearningConfidence:
    """Fold observations into a posterior. Order-independent by construction.

    `math.fsum`, not `+=`: floating-point addition is not associative, so a
    running sum over shuffled input differs in the last bits. `fsum` is
    correctly rounded, which makes the result exactly independent of order.
    """
    observed = list(observations)
    latest_negative = max(
        (obs.observed_at for obs in observed if obs.rung in NEGATIVE_RUNGS), default=None
    )
    successes: list[float] = [PRIOR_SUCCESS]
    failures: list[float] = [PRIOR_FAILURE]
    for obs in observed:
        success, failure = RUNG_EVIDENCE[obs.rung]
        before_negative = latest_negative is not None and obs.observed_at < latest_negative
        successes.append(success * (SUPERSEDED_SUCCESS_WEIGHT if before_negative else 1.0))
        failures.append(failure)
    return LearningConfidence(
        alpha=math.fsum(successes), beta=math.fsum(failures), observations=len(observed)
    )


def describe(confidence: LearningConfidence) -> str:
    """The annotation a briefing carries for one learning."""
    if confidence.observations == 0:
        return "no observed outcomes yet"
    runs = "run" if confidence.observations == 1 else "runs"
    verdict = "trusted" if confidence.trusted else "unproven"
    return (
        f"confidence {confidence.mean:.2f} over {confidence.observations} observed {runs}, "
        f"{verdict}"
    )
