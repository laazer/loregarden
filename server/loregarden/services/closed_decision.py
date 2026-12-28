"""Closed-label-set decision from one-token logprobs — never parsed text.

Pure readout: a codebook of caller-supplied labels, a temperature (identity
until fitted), and a distribution that refuses off-label mass rather than
renormalising it away (lg-code-knowledge-1140 AC9).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

from loregarden.models.domain.calibration import CalibrationRecord, FittedState
from loregarden.models.domain.decision_enums import (
    DecisionShape,
    DecisionStatus,
    UnavailableReason,
)

IDENTITY_TEMPERATURE = 1.0

CALIBRATION = CalibrationRecord(
    method="identity until a temperature is fitted on held-out stage outcomes",
    fitted_state=FittedState.UNFITTED_DECLARED,
    fitted_on="",
    measured="not probed",
    version="closed-decision-v1-unfitted",
)


@dataclass(frozen=True, slots=True)
class Codebook:
    """Caller-supplied labels for one closed decision shape."""

    shape: DecisionShape
    labels: tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.labels:
            raise ValueError("Codebook.labels must be non-empty")
        if len(set(self.labels)) != len(self.labels):
            raise ValueError("Codebook.labels must be unique")
        if self.shape is DecisionShape.SCORE:
            for label in self.labels:
                int(label)  # SCORE labels are numeric levels


@dataclass(frozen=True, slots=True)
class DecisionResult:
    status: DecisionStatus
    reason: UnavailableReason | None = None
    probabilities: dict[str, float] | None = None
    expected_level: float | None = None
    calibrated: bool = False
    chosen_text: str | None = None
    chosen_label: str | None = None
    chosen_from_content: bool = False


def _assert_codebooks_well_formed(books: Mapping[str, Codebook]) -> dict[str, Codebook]:
    if not books:
        raise AssertionError("closed_decision.CODEBOOKS must be non-empty at import")
    for name, book in books.items():
        assert book.labels, name
        assert len(set(book.labels)) == len(book.labels), name
    return dict(books)


CODEBOOKS: dict[str, Codebook] = _assert_codebooks_well_formed(
    {
        "binary_yes_no": Codebook(shape=DecisionShape.BINARY, labels=("yes", "no")),
        "score_1_5": Codebook(shape=DecisionShape.SCORE, labels=("1", "2", "3", "4", "5")),
    }
)


def read_distribution(
    book: Codebook,
    logprobs: Mapping[str, float],
    *,
    temperature: float = IDENTITY_TEMPERATURE,
) -> DecisionResult:
    """Softmax over allowed labels; refuse OFF_LABEL_MASS rather than renormalise."""
    off_label = [token for token in logprobs if token not in book.labels]
    if off_label:
        return DecisionResult(
            status=DecisionStatus.UNAVAILABLE,
            reason=UnavailableReason.OFF_LABEL_MASS,
            probabilities=None,
            calibrated=False,
        )

    # Every allowed label gets a slot — missing logprob → -inf → probability 0.
    temp = temperature if temperature > 0 else IDENTITY_TEMPERATURE
    scores = {
        label: (logprobs[label] / temp) if label in logprobs else float("-inf")
        for label in book.labels
    }
    finite = [s for s in scores.values() if math.isfinite(s)]
    if not finite:
        # Degenerate: no mass on any allowed label.
        probs = dict.fromkeys(book.labels, 0.0)
        # Leave sum 0? Spec wants sum to 1 when OK. Treat as uniform only if
        # we had labels — but that would be a fake. Prefer UNAVAILABLE.
        return DecisionResult(
            status=DecisionStatus.UNAVAILABLE,
            reason=UnavailableReason.OFF_LABEL_MASS,
            probabilities=None,
            calibrated=False,
        )

    max_score = max(finite)
    exps = {
        label: (math.exp(score - max_score) if math.isfinite(score) else 0.0)
        for label, score in scores.items()
    }
    total = math.fsum(exps.values())
    probs = {label: (exps[label] / total if total else 0.0) for label in book.labels}

    expected: float | None = None
    if book.shape is DecisionShape.SCORE:
        expected = math.fsum(probs[label] * int(label) for label in book.labels)

    chosen = max(probs, key=probs.get) if probs else None
    return DecisionResult(
        status=DecisionStatus.OK,
        reason=None,
        probabilities=probs,
        expected_level=expected,
        calibrated=False,  # identity temperature is not a fitted calibration
        chosen_text=None,
        chosen_label=chosen,
        chosen_from_content=False,
    )
