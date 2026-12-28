"""What a grounding read ANSWERS: one claim's verdict and its anchors'.

Split out of `services/symbol_map/grounding.py`, which computes these and
needs a database session and the symbol-map tables to do it. The answers
themselves need neither, and two readers of a verdict carry no session:
`agents/inherited_wisdom` deliberately opens no database, and
`services/memory_claim_scope` decides a verdict for a claim that belongs to
another checkout, which is a decision made without reading any map at all.
"""

from __future__ import annotations

from dataclasses import dataclass

from loregarden.models.domain.symbol_map_enums import GroundingVerdict


@dataclass(frozen=True)
class GroundingCheck:
    """One anchor's verdict. Frozen: a read path must not rewrite it."""

    verdict: GroundingVerdict
    qualified_name: str
    #: `path:line` for GROUNDED and MOVED, "" otherwise.
    location: str
    #: Non-empty exactly when the verdict is UNVERIFIABLE. A reason on a
    #: decided verdict would read as a caveat on a fact.
    reason: str


@dataclass(frozen=True)
class ClaimGrounding:
    """One claim's verdict, and every anchor's behind it."""

    verdict: GroundingVerdict
    checks: tuple[GroundingCheck, ...]
    reason: str
