"""AC3 — thresholds live with their CalibrationRecord, or delivery is WITHHELD.

Pins the committed benchmark harness and the drift reproduction of recorded
numbers. ImportError until `testing/retrieval_benchmark.py` and the calibration
record on `retrieval_verdict` land.
"""

from __future__ import annotations


def _benchmark():
    from loregarden.testing import retrieval_benchmark as module

    return module


def _verdict():
    from loregarden.services import retrieval_verdict as module

    return module


def test_calibration_record_type_lives_in_models_domain_calibration():
    """AC3/AC8 — CalibrationRecord + FittedState defined once in calibration.py."""
    from loregarden.models.domain.calibration import CalibrationRecord, FittedState

    assert {m.value for m in FittedState} == {
        "fitted",
        "unfitted-declared",
        "absent",
    }
    record = CalibrationRecord(
        method="our measurement on committed snapshot",
        fitted_state=FittedState.UNFITTED_DECLARED,
        fitted_on="",
        measured={},
        version="test",
    )
    assert record.fitted_state is FittedState.UNFITTED_DECLARED


def test_thresholds_and_carve_out_sit_beside_calibration_record_on_policy_module():
    """AC3 — constants, carve-out, and record live together on retrieval_verdict."""
    mod = _verdict()
    assert hasattr(mod, "ABSOLUTE_FLOOR")
    assert hasattr(mod, "MARGIN_THRESHOLD")
    assert hasattr(mod, "NAMED_IDENTIFIER_CARVE_OUT")
    assert hasattr(mod, "CALIBRATION")
    from loregarden.models.domain.calibration import CalibrationRecord

    assert isinstance(mod.CALIBRATION, CalibrationRecord)


def test_benchmark_has_at_least_thirty_labelled_queries_including_hard_negatives():
    """AC3 — committed snapshot ≥30 labelled queries including hard negatives."""
    bench = _benchmark()
    queries = bench.load_labelled_queries()
    assert len(queries) >= 30
    hard_negatives = [q for q in queries if q.label == "hard_negative"]
    assert hard_negatives, "benchmark must include hard negatives"


def test_benchmark_records_chosen_rule_and_margin_only_baseline_or_declares_unfitted():
    """AC3 — fit records both rules' measured counts, or fitted_state=unfitted-declared.

    Weakness killed: shipping fitted=true with only the chosen rule's numbers and
    no rejected margin-only baseline (the intentic failure mode).
    """
    bench = _benchmark()
    mod = _verdict()
    outcome = bench.fit_or_declare(mod)
    cal = outcome.calibration
    assert cal.method  # labels our measurement, not a borrowed recomputation
    assert "our" in cal.method.lower() or "measurement" in cal.method.lower()
    if cal.fitted_state.value == "fitted":
        assert "chosen_rule" in cal.measured or "floor_and_margin" in cal.measured
        assert "margin_only_baseline" in cal.measured
        assert outcome.corpus_sha
        assert cal.fitted_on
    else:
        assert cal.fitted_state.value == "unfitted-declared"
        # Every answer WITHHELD under the shipped record.
        decision = mod.decide(
            top=mod.Ordering(
                kind="distinct_term_overlap",
                value=99,
                not_a_confidence=mod.Ordering.NOT_A_CONFIDENCE,
            ),
            runner_up=None,
            coverage=1.0,
            calibration=cal,
        )
        assert decision.verdict.name == "WITHHELD"


def test_drift_rerun_reproduces_recorded_calibration_numbers():
    """AC3 — drift test re-runs the harness and asserts recorded numbers match.

    Weakness killed: a hand-edited measured dict that no longer matches the
    snapshot, silently drifting thresholds away from evidence.
    """
    bench = _benchmark()
    mod = _verdict()
    recorded = mod.CALIBRATION.measured
    fresh = bench.run_counts(mod)
    assert fresh == recorded


def test_baseline_equal_to_chosen_rule_forces_unfitted():
    """AC3 edge — if margin-only ≡ new rule on the corpus, declare unfitted.

    Weakness killed: recording fitted with identical baselines so the floor
    looks like an improvement it never made.
    """
    bench = _benchmark()
    # Force the equality path if the harness exposes it; otherwise the shipped
    # calibration must already satisfy the invariant.
    if hasattr(bench, "assert_baseline_diverges_or_unfitted"):
        bench.assert_baseline_diverges_or_unfitted(_verdict())
    else:
        cal = _verdict().CALIBRATION
        if cal.fitted_state.value == "fitted":
            chosen = cal.measured.get("floor_and_margin") or cal.measured.get("chosen_rule")
            baseline = cal.measured["margin_only_baseline"]
            assert chosen != baseline
