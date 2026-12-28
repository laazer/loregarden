"""The cycle figures a ticket payload carries, and why one can be absent.

`CyclesUnknown` lives here rather than in `services.cycle_accounting` because
`PieceCyclesView.reason` is typed by it and a model may not import a service.
The service re-exports it, which is the name the tests and callers use.

The shape exists once for three surfaces — the ticket page's detail, and both
MCP ticket projections — because those two projections have already drifted
once (`acceptance_criteria` went missing from one of them). One model and one
builder is what makes "they agree" structural instead of remembered.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel


class CyclesUnknown(StrEnum):
    """Why a piece has no cycle figure at all.

    Distinct from a figure of ``0.0``, which is a real measurement: a piece
    nobody has run has honestly made zero trips. "There was nothing to
    attempt" is a different fact, and collapsing the two is the defect
    `run_token_usage` was written to avoid.
    """

    #: The piece's resolved workflow names no stage with an agent, so there is
    #: no divisor. Also what a ticket with no resolvable workflow reports —
    #: `workflow_disabled`, no workspace (an initiative), or no template.
    NO_ATTEMPTABLE_STAGES = "no_attemptable_stages"


class PieceCyclesView(BaseModel):
    """One piece's cycles, its subtree's, and the diagnostic beside them."""

    #: Counted attempts over attemptable stages. ``None`` only with a `reason`;
    #: ``0.0`` for a piece that exists and has made no trip. Never rounded —
    #: rounding is presentation, and a sum over an initiative's pieces would
    #: otherwise accumulate the error into its appetite comparison.
    cycles: float | None
    attempts: int
    attemptable_stages: int
    reason: CyclesUnknown | None = None
    #: A diagnostic, never a budget, and ``None`` whenever any counted attempt
    #: has no measured usage — which is the common case (235 of the 742 live
    #: pieces with runs). A surface renders it as "—" and sorts it last.
    tokens_per_cycle: float | None = None
    #: This piece and everything under it. A parent's own trips and its
    #: subtree's are two different numbers, so both are reported.
    subtree_cycles: float = 0.0
    subtree_piece_count: int = 0
    #: Pieces in the subtree with no figure, reported beside the sum rather
    #: than folded into it as zero.
    subtree_unknown_pieces: int = 0


__all__ = ["CyclesUnknown", "PieceCyclesView"]
