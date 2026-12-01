"""AC8/AC9 — closed-label-set decision from one-token logprobs (pure readout).

Never parses generated text. ImportError until closed_decision + decision_enums
+ calibration consumers land.
"""

from __future__ import annotations

import math

import pytest


def _closed():
    from loregarden.services import closed_decision as module

    return module


def _enums():
    from loregarden.models.domain import decision_enums as module

    return module


# --- AC8 CalibrationRecord consumers ----------------------------------------


def test_fitted_state_has_exactly_three_members():
    """AC8 — FittedState = fitted | unfitted-declared | absent."""
    from loregarden.models.domain.calibration import FittedState

    assert {m.value for m in FittedState} == {
        "fitted",
        "unfitted-declared",
        "absent",
    }


def test_learning_confidence_trust_threshold_carries_unfitted_calibration_record():
    """AC8 — TRUST_THRESHOLD accompanied by unfitted CalibrationRecord."""
    from loregarden.models.domain.calibration import FittedState
    from loregarden.services import learning_confidence as lc

    assert lc.TRUST_THRESHOLD == 0.5
    assert hasattr(lc, "TRUST_THRESHOLD_CALIBRATION")
    cal = lc.TRUST_THRESHOLD_CALIBRATION
    assert cal.fitted_state is FittedState.UNFITTED_DECLARED


def test_learning_confidence_describe_sentence_unchanged_with_record_attached():
    """AC8 — describe() prompt sentence unchanged when the record is attached.

    Weakness killed: rewriting describe() to mention calibration and breaking
    briefing copy no criterion asked to change.
    """
    from datetime import datetime, timezone

    from loregarden.models.domain import LearningOutcomeRung
    from loregarden.services.learning_confidence import (
        UNOBSERVED,
        Observation,
        describe,
        score,
    )

    assert describe(UNOBSERVED) == "no observed outcomes yet"
    obs = [
        Observation(
            rung=LearningOutcomeRung.CLEAN_PASS,
            observed_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
        for _ in range(3)
    ]
    conf = score(obs)
    text = describe(conf)
    assert text.startswith("confidence ")
    assert "observed" in text
    assert "trusted" in text or "unproven" in text
    # No calibration digression leaked into the sentence.
    assert "fitted" not in text
    assert "calibration" not in text


def test_closed_decision_calibration_is_identity_temperature_until_fitted():
    """AC8 — closed_decision record method string verbatim; measured probe or not probed."""
    mod = _closed()
    cal = mod.CALIBRATION
    assert cal.method == "identity until a temperature is fitted on held-out stage outcomes"
    assert cal.measured in ("not probed",) or isinstance(cal.measured, dict)
    if isinstance(cal.measured, dict):
        assert "probe" in cal.measured or cal.measured.get("result") == "not probed"
    from loregarden.models.domain.calibration import FittedState

    assert cal.fitted_state is FittedState.UNFITTED_DECLARED


# --- AC9 shapes + readout ----------------------------------------------------


def test_decision_shapes_are_binary_score_and_choice():
    """AC9 — decision_enums provide BINARY / SCORE / CHOICE."""
    enums = _enums()
    assert {m.name for m in enums.DecisionShape} == {"BINARY", "SCORE", "CHOICE"}


def test_codebook_asserted_well_formed_at_import():
    """AC9 — malformed codebook fails at import, not at call time."""
    mod = _closed()
    # The module's default / registered codebooks are well-formed.
    assert mod.CODEBOOKS
    for name, book in mod.CODEBOOKS.items():
        assert book.labels, name
        assert len(set(book.labels)) == len(book.labels), name


def test_read_distribution_refuses_off_label_mass_rather_than_renormalising():
    """AC9 — OFF_LABEL_MASS refused; never renormalise think-token mass.

    Weakness killed: dropping off-label tokens and renormalising the rest to 1,
    which turns a think-token first decode into a fake confident distribution.
    """
    mod = _closed()
    enums = _enums()
    book = mod.Codebook(shape=enums.DecisionShape.BINARY, labels=("yes", "no"))
    # Mass on an off-label token (e.g. a think token).
    logprobs = {"yes": -0.5, "<think>": -0.1, "no": -2.0}
    result = mod.read_distribution(book, logprobs)
    assert result.status.name == "UNAVAILABLE"
    assert result.reason.name == "OFF_LABEL_MASS"
    assert result.probabilities is None or result.probabilities == {}


def test_every_allowed_answer_gets_a_probability_summing_to_one():
    """AC9 — every allowed label gets a probability; they sum to 1."""
    mod = _closed()
    enums = _enums()
    book = mod.Codebook(shape=enums.DecisionShape.CHOICE, labels=("a", "b", "c"))
    logprobs = {"a": -0.2, "b": -1.0, "c": -2.0}
    result = mod.read_distribution(book, logprobs)
    assert result.status.name == "OK"
    assert set(result.probabilities) == {"a", "b", "c"}
    assert math.isclose(sum(result.probabilities.values()), 1.0, rel_tol=1e-9)


def test_score_expected_level_is_computed_in_python():
    """AC9 — SCORE expected level computed in Python, not parsed from text.

    Weakness killed: reading message.content for '3' instead of E[level].
    """
    mod = _closed()
    enums = _enums()
    book = mod.Codebook(
        shape=enums.DecisionShape.SCORE,
        labels=("1", "2", "3", "4", "5"),
    )
    # Degenerate: all mass on "4".
    logprobs = {"4": 0.0}
    result = mod.read_distribution(book, logprobs)
    assert result.status.name == "OK"
    assert result.expected_level == pytest.approx(4.0)
    assert result.chosen_text is None or result.chosen_text != "parsed"


def test_unavailable_reasons_are_the_closed_set():
    """AC9 — UNAVAILABLE reasons: BACKEND_UNREACHABLE, LOGPROBS_UNSUPPORTED, OFF_LABEL_MASS."""
    enums = _enums()
    assert {m.name for m in enums.UnavailableReason} >= {
        "BACKEND_UNREACHABLE",
        "LOGPROBS_UNSUPPORTED",
        "OFF_LABEL_MASS",
    }


def test_calibrated_flag_is_false_while_identity_temperature_holds():
    """AC9 risk — uncalibrated softmax must not read as authority.

    Weakness killed: calibrated=True with identity temperature 1.0.
    """
    mod = _closed()
    enums = _enums()
    book = mod.Codebook(shape=enums.DecisionShape.BINARY, labels=("yes", "no"))
    result = mod.read_distribution(book, {"yes": 0.0, "no": -1.0})
    assert result.calibrated is False


def test_missing_allowed_label_still_gets_a_probability_slot():
    """AC9 break — every allowed answer gets a probability, including zero-mass ones.

    Weakness killed: only returning labels present in top_logprobs, so a missing
    option is absent from the dict and callers treat absence as impossibility.
    """
    mod = _closed()
    enums = _enums()
    book = mod.Codebook(shape=enums.DecisionShape.CHOICE, labels=("a", "b", "c"))
    result = mod.read_distribution(book, {"a": 0.0, "b": -1.0})  # c absent from logprobs
    assert result.status.name == "OK"
    assert "c" in result.probabilities
    assert result.probabilities["c"] >= 0.0
    assert math.isclose(sum(result.probabilities.values()), 1.0, rel_tol=1e-9)


def test_no_bare_threshold_without_a_calibration_record_on_closed_decision():
    """AC8 — no bare temperature / threshold constant without its CalibrationRecord."""
    mod = _closed()
    assert hasattr(mod, "CALIBRATION")
    assert hasattr(mod, "IDENTITY_TEMPERATURE")
    assert mod.IDENTITY_TEMPERATURE == 1.0
    assert mod.CALIBRATION is not None
