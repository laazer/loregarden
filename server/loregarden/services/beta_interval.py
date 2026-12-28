"""Exact central credible intervals for a Beta posterior (lg-verdict-outcome-137).

scipy is not a dependency here, so the regularized incomplete beta and its
inverse are computed rather than looked up: a Lentz continued fraction for
`I_x(a, b)` and a bracketed bisection for its inverse. Both are deterministic
and converge to the tolerance below, which is three orders tighter than the
1e-5 the pinned quantiles are asserted to.

**Why not the normal approximation.** `learning_confidence.lower_bound` is a
one-sided normal bound on the same posterior, and reusing it here was the trap:
for an agent with 0 not-clean runs out of 1 it gives a 74pp interval where the
exact quantiles give 85.3pp, and it runs off the end of the scale at the other
edge. That 85pp width is the whole reason the client's `MIN_RUNS_FOR_RATE` fade
could be deleted — the evidence draws the fade, instead of a step at ten runs.

Two pinned values, computed outside this module: `Beta(0.5, 1.5)` q0.975 =
0.853254, and `Beta(133.5, 163.5)` = (0.393380, 0.506255).

Everything works in log space (`math.lgamma`), because `exp(lgamma(a + b))`
alone underflows well before the sample sizes this is asked about — at 300
against 300 the shape parameters sum to 601, and an unguarded factor there
returns zero, which silently turns the bisection into a return of its own
bracket.
"""

from __future__ import annotations

import math

#: Jeffreys prior on the not-clean rate: Beta(0.5, 0.5), the reference prior
#: for a binomial proportion. Half an observation each way, so one clean run
#: cannot assert certainty and the interval stays bounded at both edges.
JEFFREYS = 0.5
#: Central 95%: the mass left outside each tail.
TAIL = 0.025
#: Bisection tolerance, and the iteration cap that bounds it. 80 halvings of
#: [0, 1] reach 2^-80, so the cap is a guard against a non-finite bracket
#: rather than the thing that stops the loop.
_TOLERANCE = 1e-12
_MAX_STEPS = 200
#: Continued-fraction limits for `_betainc`. 300 terms is far beyond what the
#: sample sizes here need; `_TINY` keeps a zero denominator from dividing.
_MAX_TERMS = 300
_TINY = 1e-30


def credible_interval(not_clean: int, clean: int) -> tuple[float, float]:
    """The central 95% interval for the not-clean rate under a Jeffreys prior.

    `Beta(not_clean + 0.5, clean + 0.5)`, at its exact 2.5th and 97.5th
    quantiles. Both counts must not both be zero: with nothing observed there
    is no posterior to report, and the caller prints "not graded yet" rather
    than an interval over the prior alone.
    """
    alpha = not_clean + JEFFREYS
    beta = clean + JEFFREYS
    return beta_quantile(TAIL, alpha, beta), beta_quantile(1.0 - TAIL, alpha, beta)


def beta_quantile(probability: float, alpha: float, beta: float) -> float:
    """The `probability` quantile of `Beta(alpha, beta)`, by bisection on its CDF.

    Bisection rather than Newton on purpose: the CDF is monotone on [0, 1], so
    bisection cannot leave the bracket or diverge at the edges, where this is
    asked about most (an agent whose single run was clean sits at alpha = 0.5).
    """
    low, high = 0.0, 1.0
    for _ in range(_MAX_STEPS):
        middle = (low + high) / 2.0
        if high - low < _TOLERANCE:
            break
        if betainc(middle, alpha, beta) < probability:
            low = middle
        else:
            high = middle
    return (low + high) / 2.0


def betainc(x: float, alpha: float, beta: float) -> float:
    """The regularized incomplete beta function `I_x(alpha, beta)`.

    Numerical Recipes' continued fraction, evaluated by the modified Lentz
    method, with the standard reflection `I_x(a, b) = 1 - I_(1-x)(b, a)` for
    `x` above the fraction's fast-converging region.
    """
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    log_front = (
        math.lgamma(alpha + beta)
        - math.lgamma(alpha)
        - math.lgamma(beta)
        + alpha * math.log(x)
        + beta * math.log1p(-x)
    )
    if x < (alpha + 1.0) / (alpha + beta + 2.0):
        return math.exp(log_front) * _fraction(x, alpha, beta) / alpha
    return 1.0 - math.exp(log_front) * _fraction(1.0 - x, beta, alpha) / beta


def _fraction(x: float, alpha: float, beta: float) -> float:
    """The continued fraction behind `betainc`, by modified Lentz."""
    total = alpha + beta
    c = 1.0
    d = 1.0 - total * x / (alpha + 1.0)
    if abs(d) < _TINY:
        d = _TINY
    d = 1.0 / d
    result = d
    for term in range(1, _MAX_TERMS + 1):
        # The fraction's terms alternate in form, two per level `m`: the even
        # one first, then the odd. Collapsing both into one loop body (rather
        # than two half-steps per iteration, as the reference prints it) keeps
        # the convergence test on every term instead of every other one.
        m = (term + 1) // 2
        if term % 2:
            numerator = m * (beta - m) * x / ((alpha + 2.0 * m - 1.0) * (alpha + 2.0 * m))
        else:
            numerator = (
                -(alpha + m) * (total + m) * x / ((alpha + 2.0 * m) * (alpha + 2.0 * m + 1.0))
            )
        d = 1.0 + numerator * d
        if abs(d) < _TINY:
            d = _TINY
        d = 1.0 / d
        c = 1.0 + numerator / c
        if abs(c) < _TINY:
            c = _TINY
        step = d * c
        result *= step
        if abs(step - 1.0) < _TOLERANCE:
            break
    return result
