"""Default-off, non-steering closed-decision shadow beside classify DEFAULT.

Keyword classify remains the authority. When enabled and the basis is DEFAULT,
this records a DecisionResult without changing the dispatched agent
(lg-code-knowledge-1140 AC10).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from loregarden.config import settings
from loregarden.models.domain import Ticket, WorkflowStageDef
from loregarden.models.domain.decision_enums import (
    DecisionShape,
    DecisionStatus,
    UnavailableReason,
)
from loregarden.models.domain.enums import ClassifyBasis
from loregarden.services.closed_decision import Codebook, DecisionResult
from loregarden.services.decision_backend import LmStudioBackend
from loregarden.services.studio_routing import classify_decision

logger = logging.getLogger(__name__)


class _ShadowDecision(Protocol):
    agent: str
    basis: ClassifyBasis


class _ShadowBackend(Protocol):
    def decide(self, book: Codebook, *, prompt: str) -> DecisionResult: ...


@dataclass(frozen=True, slots=True)
class _AgentDecision:
    """Adapter so tests can pass a SimpleNamespace with `.agent` / `.basis`."""

    agent: str
    basis: ClassifyBasis


def maybe_shadow(
    decision: _ShadowDecision,
    *,
    backend: _ShadowBackend,
    enabled: bool,
    route_labels: Sequence[str],
    prompt: str = "choose one route label",
) -> DecisionResult | None:
    """Record a closed decision beside DEFAULT; never mutate ``decision.agent``."""
    if not enabled:
        return None
    if decision.basis is not ClassifyBasis.DEFAULT:
        return None
    labels = tuple(route_labels)
    if not labels:
        return None
    book = Codebook(shape=DecisionShape.CHOICE, labels=labels)
    try:
        return backend.decide(book, prompt=prompt)
    except Exception as exc:  # noqa: BLE001 - shadow must not steer; any backend raise → UNAVAILABLE, dispatch continues
        logger.warning("classify_shadow backend failed; dispatch continues: %s", exc)
        return DecisionResult(
            status=DecisionStatus.UNAVAILABLE,
            reason=UnavailableReason.BACKEND_ERROR,
            probabilities=None,
            calibrated=False,
            chosen_text=str(exc),
            chosen_from_content=False,
        )


def shadow_after_resolve(
    ticket: Ticket, stage_def: WorkflowStageDef, chosen_agent: str
) -> DecisionResult | None:
    """Orchestration hook: one call site; no steering; default-off via Settings."""
    if not settings.classify_shadow_decision:
        return None
    decision = classify_decision(ticket, stage_def)
    if decision is None:
        return None
    route_labels = tuple(
        route.agent_id for route in (stage_def.classify_routes or []) if route.agent_id
    )
    if not route_labels:
        route_labels = (chosen_agent,)
    shadowed = _AgentDecision(agent=chosen_agent, basis=decision.basis)
    backend = LmStudioBackend(
        base_url=settings.lmstudio_base_url,
        model=settings.lmstudio_model or "local",
    )
    return maybe_shadow(
        shadowed,
        backend=backend,
        enabled=True,
        route_labels=route_labels,
    )
