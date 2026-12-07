"""AC10 — classify shadow is default-off and non-steering.

Keyword classify remains the authority. Shadow only records beside DEFAULT.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from loregarden.config import Settings
from loregarden.models.domain.enums import ClassifyBasis


def _shadow():
    from loregarden.services import classify_shadow as module

    return module


def test_classify_shadow_decision_setting_defaults_false():
    """AC10 — Settings.classify_shadow_decision defaults false."""
    s = Settings()
    assert hasattr(s, "classify_shadow_decision")
    assert s.classify_shadow_decision is False


def test_shadow_decision_never_changes_the_dispatched_agent():
    """AC10 — chosen_agent identical whether backend answers the opposite route.

    Weakness killed: shadow overwriting ClassifyDecision.agent / chosen_agent
    when the model prefers another route.
    """
    mod = _shadow()
    decision = SimpleNamespace(
        agent="backend_implementer",
        basis=ClassifyBasis.DEFAULT,
        reason="no route earned the choice",
    )
    opposite = SimpleNamespace(
        status=SimpleNamespace(name="OK"),
        probabilities={"frontend_implementer": 0.9, "backend_implementer": 0.1},
        chosen_label="frontend_implementer",
        reason=None,
    )
    backend = MagicMock()
    backend.decide.return_value = opposite
    before = decision.agent
    recorded = mod.maybe_shadow(
        decision,
        backend=backend,
        enabled=True,
        route_labels=("backend_implementer", "frontend_implementer"),
    )
    assert decision.agent == before == "backend_implementer"
    assert recorded is not None
    assert recorded.probabilities["frontend_implementer"] > recorded.probabilities.get(
        "backend_implementer", 0
    )


def test_shadow_backend_failure_is_recorded_and_dispatch_continues():
    """AC10 — failure → warning + UNAVAILABLE record; dispatch continues.

    Weakness killed: raising out of shadow and aborting classify dispatch.
    """
    mod = _shadow()
    decision = SimpleNamespace(
        agent="backend_implementer",
        basis=ClassifyBasis.DEFAULT,
        reason="no route earned the choice",
    )
    backend = MagicMock()
    backend.decide.side_effect = RuntimeError("boom")
    with patch.object(mod, "logger") as logger:
        recorded = mod.maybe_shadow(
            decision,
            backend=backend,
            enabled=True,
            route_labels=("backend_implementer", "frontend_implementer"),
        )
    assert decision.agent == "backend_implementer"
    assert recorded.status.name == "UNAVAILABLE"
    assert logger.warning.called


def test_shadow_skipped_when_basis_is_not_default():
    """AC10 — shadow only when ClassifyBasis.DEFAULT.

    Weakness killed: shadowing CONTENT/PIN decisions and recording noise beside
    an already-earned route.
    """
    mod = _shadow()
    decision = SimpleNamespace(
        agent="backend_implementer",
        basis=ClassifyBasis.CONTENT,
        reason="specialty hit",
    )
    backend = MagicMock()
    recorded = mod.maybe_shadow(
        decision,
        backend=backend,
        enabled=True,
        route_labels=("backend_implementer",),
    )
    assert recorded is None
    backend.decide.assert_not_called()


def test_shadow_skipped_when_setting_disabled():
    """AC10 — default-off: enabled=False makes no backend call."""
    mod = _shadow()
    decision = SimpleNamespace(
        agent="backend_implementer",
        basis=ClassifyBasis.DEFAULT,
        reason="no route earned the choice",
    )
    backend = MagicMock()
    recorded = mod.maybe_shadow(
        decision,
        backend=backend,
        enabled=False,
        route_labels=("backend_implementer",),
    )
    assert recorded is None
    backend.decide.assert_not_called()
