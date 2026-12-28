"""Whether a recalled claim may be graded against the checkout in front of us.

Both recall paths reach the same question and must answer it in the same
words. The pull path (`mcp/memory_tools.py::_annotate_search`) answers it for
a tool reply; the push path (`agents/inherited_wisdom.py::_groundings`)
answers it for the briefing every stage prompt carries. `claim_verdicts`
resolves every anchor against ONE checkout's partition and knows nothing
about scope — that is correct, and it is why the partition sits outside it
and the sentence lives here rather than in either caller.
"""

from __future__ import annotations

from loregarden.models.domain.symbol_map_claims import ClaimGrounding
from loregarden.models.domain.symbol_map_enums import GroundingVerdict


def foreign_claim_reason(slug: str) -> str:
    """Why a hit from another workspace carries no verdict from this checkout.

    Names the workspace, because a reader told only "unverifiable" cannot go
    and look. `MISSING` is the answer this replaces and it is the worst
    verdict there is (`symbol_map_enums`): it asserts the code a claim
    describes was DELETED, when the truth is that the code is in another
    repository.

    One spelling, shared by both paths. The sentence is prose a reader acts
    on rather than a key anything compares, so two copies that drift by a
    word leave the next reader unable to tell whether the difference means
    anything.
    """
    return (
        f"this claim belongs to workspace {slug}, so its anchors name symbols in that "
        "workspace's checkout rather than this one; grading them here would assert a "
        "deletion nobody observed"
    )


def foreign_claim_grounding(slug: str) -> ClaimGrounding:
    """The verdict a claim from another workspace gets: UNVERIFIABLE, with why.

    No `checks`: there is no anchor this checkout resolved, and inventing one
    would put a symbol name from another tree in front of a reader as though
    this tree had been asked about it. `UNVERIFIABLE` renders nothing
    (`inherited_wisdom._SILENT`), so the reason is read by whoever asks the
    record rather than by the prompt.
    """
    return ClaimGrounding(
        verdict=GroundingVerdict.UNVERIFIABLE,
        checks=(),
        reason=foreign_claim_reason(slug),
    )
