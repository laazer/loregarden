"""One spelling of the zero-denominator guard.

A rate over a denominator of zero is not 0% and not 100% — nothing was
measured, so there is no rate. Four sites in this tree spelled that guard
wrong (two as `0`, one as `1.0`) while `gate_eval._rate` had it right, so the
right one lives here and the private copy is gone.

Pure by contract: an API router, a usage service and the symbol map's
freshness oracle all call it, and a helper that imported a model or a session
would put a cycle between them. Nothing from `loregarden` is imported here,
and `tests/test_rates.py` asserts that statically.
"""

from __future__ import annotations


def rate(numerator: float, denominator: float, *, places: int = 4) -> float | None:
    """`numerator / denominator`, rounded, or `None` when there is no denominator.

    The parameters are typed `float` rather than the `int` the criterion spells,
    because `usage_service`'s share is a ratio of token totals that
    `transcript_token_index.scan_tokens_by_model` returns as floats. `int` is
    inside mypy's numeric tower, so every count-based caller type-checks
    unchanged and no stated behaviour moves.

    `None` means not-applicable and is never to be coerced at a boundary: a
    caller that renders it as `0` reintroduces the defect one layer down. A
    measured zero (`rate(0, 4)`) stays `0.0` — "four ran and none succeeded"
    is a fact, and must not collapse into "nothing ran".
    """
    if not denominator:
        return None
    return round(numerator / denominator, places)
