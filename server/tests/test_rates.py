"""One zero-denominator rate helper, reused rather than re-spelled.

Ticket lg-code-knowledge-1335, AC1. `services/gate_eval._rate` was already
correct — `round(n/d, 4) if d else None` — and four other sites spelled the
same guard wrong, two as `0` and one as `1.0`. AC1 extracts the right one into
`services/rates.py` and deletes the private copy.

Red until `loregarden.services.rates` exists: this module is a collection
error before the implement stage, which is the honest colour for a contract
nothing satisfies yet.

The three assertions AC1 names (`rate(0, 0) is None`, `rate(3, 0) is None`,
`rate(1, 3) == 0.3333`) do not on their own distinguish the right
implementation from several wrong ones, so each test below says which wrong
one it exists to kill.
"""

from __future__ import annotations

import ast

import pytest
from loregarden.services.rates import rate
from tests.import_scan import imported_names
from tests.repo_paths import OWN_CHECKOUT_ROOT

_SERVICES = OWN_CHECKOUT_ROOT / "server" / "loregarden" / "services"
_RATES = _SERVICES / "rates.py"
_GATE_EVAL = _SERVICES / "gates" / "gate_eval.py"


# --------------------------------------------------------------------------
# The helper's own behaviour.
# --------------------------------------------------------------------------


@pytest.mark.parametrize("numerator", [0, 1, 3, 601])
def test_a_zero_denominator_is_not_applicable_whatever_the_numerator(numerator: int):
    """AC1. `None`, never `0.0` and never `1.0`.

    Both wrong spellings this ticket is fixing are reachable from a zero
    denominator with a zero numerator (`0 / 0` "is obviously 0") and from a
    zero denominator with a positive one (`freshness.py:179` chose `1.0`), so
    the numerator is varied rather than fixed at 0.
    """
    assert rate(numerator, 0) is None


def test_zero_over_zero_is_not_the_float_zero():
    """Kills the mutant that returns `0.0` for the undefined case.

    `0.0 is None` is False, but so is `0.0 == None` — stated explicitly
    because a reviewer reading only the parametrized test above could believe
    a truthiness check (`assert not rate(0, 0)`) would have caught it. It
    would not: `not 0.0` is True.
    """
    answer = rate(0, 0)
    assert answer is None
    assert answer is not False
    assert not isinstance(answer, float)  # py-org: allow-isinstance - the type IS the claim


def test_a_rate_over_a_real_denominator_is_rounded_to_four_places():
    """AC1's third named assertion, plus the rounding it implies."""
    assert rate(1, 3) == 0.3333
    # `round(0.666…, 4)` rather than a truncation: 0.6666 would be the
    # signature of a `int(x * 10000) / 10000` mutant.
    assert rate(2, 3) == 0.6667


def test_a_whole_rate_is_the_float_one_and_an_empty_one_is_the_float_zero():
    """Kills the mutant that confuses "no denominator" with "no numerator".

    `rate(0, 4)` is a measured zero — four things happened and none succeeded —
    and must stay `0.0`. A helper that returned `None` whenever the result was
    falsy would pass every test above and erase a real failure rate.
    """
    assert rate(0, 4) == 0.0
    assert rate(4, 4) == 1.0


def test_the_places_argument_changes_the_rounding():
    """Kills the mutant that accepts `places` and ignores it.

    `places` is keyword-only in the signature AC1 names, so a caller cannot
    pass it positionally by accident; that is asserted too.
    """
    assert rate(1, 3, places=2) == 0.33
    assert rate(2, 3, places=1) == 0.7
    assert rate(1, 3, places=0) == 0.0
    with pytest.raises(TypeError):
        rate(1, 3, 2)  # type: ignore[misc]


def test_the_default_is_four_places():
    """The default is part of the contract, not an implementation detail: four
    call sites rely on it to keep their recorded numbers unchanged."""
    assert rate(1, 7) == rate(1, 7, places=4) == 0.1429


# --------------------------------------------------------------------------
# AC1's second half: the helper is pure, and the private copy is gone.
# --------------------------------------------------------------------------


def test_the_module_imports_nothing_from_loregarden():
    """AC1. `services/rates.py` is pure.

    Four callers in three layers (an API router, a service, the symbol map's
    freshness oracle) reach it, and a helper that imported a model or a session
    would put a cycle between them. Read statically rather than by inspecting
    `sys.modules`, which would pass on a module imported earlier by something
    else in the same test session.
    """
    imported = imported_names(_RATES.read_text(encoding="utf-8"))
    reaching_in = sorted(
        name for name in imported if name == "loregarden" or name.startswith("loregarden.")
    )
    assert not reaching_in, (
        f"services/rates.py is specified pure so every layer can call it; it imports {reaching_in}"
    )


def test_gate_eval_no_longer_carries_its_own_rate_helper():
    """AC1. `_rate` is deleted, not left as a wrapper.

    A wrapper is the failure mode this asserts against: it would satisfy "the
    call sites call `rate()`" transitively while leaving a second name for the
    same guard that the next contributor copies.
    """
    tree = ast.parse(_GATE_EVAL.read_text(encoding="utf-8"), filename="gate_eval.py")
    defined = {
        node.name
        for node in ast.walk(tree)
        # py-org: allow-isinstance - ast node dispatch, as tests/import_scan.py does
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert "_rate" not in defined


def test_every_rate_in_score_comes_from_the_shared_helper():
    """AC1. The call sites in `score()` call `rate()`.

    Derived from the function's own body rather than from a hand-written count
    of six, so a seventh rate added to the scorecard cannot be spelled by hand
    and still pass.
    """
    source = _GATE_EVAL.read_text(encoding="utf-8")
    tree = ast.parse(source, filename="gate_eval.py")
    assert "loregarden.services.rates" in imported_names(source)

    (score,) = [
        node
        for node in ast.walk(tree)
        # py-org: allow-isinstance - ast node dispatch
        if isinstance(node, ast.FunctionDef) and node.name == "score"
    ]
    called = {
        node.func.id
        for node in ast.walk(score)
        # py-org: allow-isinstance - ast node dispatch
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "rate" in called
    assert "_rate" not in called

    # And no division written out longhand inside it: the whole point of the
    # extraction is that a fifth wrong spelling cannot be added here.
    divisions = [
        node
        for node in ast.walk(score)
        # py-org: allow-isinstance - ast node dispatch
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)
    ]
    assert not divisions, (
        "score() divides by hand; every rate it reports goes through rates.rate so the "
        "zero-denominator guard has one spelling"
    )
