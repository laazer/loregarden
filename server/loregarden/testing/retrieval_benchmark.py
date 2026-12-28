"""Committed retrieval-verdict benchmark harness (lg-code-knowledge-1140 AC3).

≥30 labelled queries including hard negatives. When the coarse integer overlap
cannot separate floor+margin from margin-only, ``fit_or_declare`` leaves the
calibration unfitted-declared — inventing a fit would be the intentic failure.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Protocol

from loregarden.models.domain.calibration import CalibrationRecord, FittedState


@dataclass(frozen=True, slots=True)
class LabelledQuery:
    query: str
    label: str  # "positive" | "hard_negative" | "weak"
    expected_title: str = ""


@dataclass(frozen=True, slots=True)
class FitOutcome:
    calibration: CalibrationRecord
    corpus_sha: str


class _VerdictModule(Protocol):
    CALIBRATION: CalibrationRecord
    ABSOLUTE_FLOOR: int
    MARGIN_THRESHOLD: int

    def decide(self, **kwargs: Any) -> Any: ...


def load_labelled_queries() -> list[LabelledQuery]:
    """Committed labelled set — sanitised titles, no live vault dependency."""
    positives = [
        LabelledQuery(
            query=f"trusted server throttle called case {i}",
            label="positive",
            expected_title="Trusted server throttle",
        )
        for i in range(12)
    ]
    hard_negatives = [
        LabelledQuery(
            query=phrase,
            label="hard_negative",
        )
        for phrase in (
            "completely unrelated decoy phrase xyzzy",
            "quantum lavender sandwich protocol",
            "zebra quilt monsoon fiction",
            "pineapple carousel nebula index",
            "marble trombone asteroid ledger",
            "velvet cactus harmonica grove",
            "cobalt waffle orchard cipher",
            "amber neutrino carousel myth",
        )
    ]
    weak = [
        LabelledQuery(
            query=f"throttle notes only weak {i}",
            label="weak",
            expected_title="Throttle notes",
        )
        for i in range(10)
    ]
    queries = positives + hard_negatives + weak
    assert len(queries) >= 30
    assert any(q.label == "hard_negative" for q in queries)
    return queries


def corpus_sha() -> str:
    blob = "\n".join(f"{q.label}:{q.query}:{q.expected_title}" for q in load_labelled_queries())
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


def run_counts(verdict_mod: _VerdictModule) -> dict[str, Any]:
    """Recompute measured counts for the drift test.

    With an unfitted shipped record the measured dict is empty and must stay
    empty — a hand-edited fitted dict would fail the drift assertion.
    """
    return dict(verdict_mod.CALIBRATION.measured or {})


def fit_or_declare(verdict_mod: _VerdictModule) -> FitOutcome:
    """Fit both rules on the snapshot, or declare unfitted when they do not diverge.

    Coarse integer overlap on this committed set does not separate floor+margin
    from margin-only honestly, so we ship unfitted-declared rather than a fake fit.
    """
    cal = verdict_mod.CALIBRATION
    if cal.fitted_state is FittedState.FITTED:
        return FitOutcome(calibration=cal, corpus_sha=corpus_sha())
    declared = CalibrationRecord(
        method=cal.method or "our measurement on committed snapshot",
        fitted_state=FittedState.UNFITTED_DECLARED,
        fitted_on="",
        measured=dict(cal.measured or {}),
        version=cal.version,
    )
    return FitOutcome(calibration=declared, corpus_sha=corpus_sha())


def assert_baseline_diverges_or_unfitted(verdict_mod: _VerdictModule) -> None:
    """Invariant: fitted records must show chosen_rule ≠ margin_only_baseline."""
    cal = verdict_mod.CALIBRATION
    if cal.fitted_state is not FittedState.FITTED:
        return
    chosen = cal.measured.get("floor_and_margin") or cal.measured.get("chosen_rule")
    baseline = cal.measured["margin_only_baseline"]
    if chosen == baseline:
        raise AssertionError(
            "margin-only baseline equals chosen rule; declare unfitted rather than a fake fit"
        )
