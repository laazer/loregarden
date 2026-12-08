"""Tell a stage which sibling tickets claim the files it is touching.

The warning goes in the prompt rather than a hook, so every adapter sees it:
hooks reach only the Claude CLI, and about one run in eight is on another.
It is short on purpose: a few siblings and a few paths each, because this
block is sent to every stage of every ticket that overlaps.

Three things reach the agent, and only when they hold. The siblings, when any
were found. The caveats, each beside the condition that makes the aggregate
something other than a result. And, where the comparison could not be made at
all, that it could not: this module used to return `""` for that, which the
agent could not tell from "nobody claims these files" — and on a third of
tickets (123 of 339 operative plans, read-only 2026-12-07) that silence was
the answer.
"""

from __future__ import annotations

from loregarden.models.domain import Ticket
from loregarden.models.domain.path_claim_enums import ClaimOutcome, PathClaimSource
from loregarden.services.path_claims import (
    OverlapRead,
    SiblingOverlap,
    describe_drops,
    sibling_overlaps,
)
from sqlmodel import Session

HEADING = "## Sibling tickets claiming the same files"
MAX_SIBLINGS = 6
MAX_PATHS_PER_SIBLING = 4

_INTRO = (
    "These open tickets land on the same integration branch as this one, and claim "
    "files this ticket also touches. Overlapping edits conflict when the second of "
    "you lands."
)
_GUIDANCE = (
    "In these files, keep your diff to what this ticket needs: no reformatting, "
    "reordering or renames nobody asked for, and do not edit the sibling's work. "
    "Where new code could reasonably live in a new function or module, put it there. "
    "Before changing a file here that your plan did not name, declare it with "
    "`loregarden_claim_paths` so the siblings are warned too."
)
_UNAVAILABLE_GUIDANCE = (
    "So nothing here can say whether an open ticket in the same landing tree is "
    "about to write the files you are. Declare the files you are about to change "
    "with `loregarden_claim_paths` before you edit them: that warns any sibling and "
    "orders the two of you, which is what this check would have done."
)
#: A planned claim is a prediction, so an overlap resting only on planned
#: claims on both sides is a prediction compared against a prediction.
_NOISE_FLOOR = (
    "rest on planned claims only, which are predictions: a planned-only overlap is "
    "a prediction compared against a prediction, not a collision anyone has seen"
)
#: Said of a sibling that claimed nothing for a reason that is not a failure.
_NO_CLAIMS_YET = "they have not reached a plan that names files"

#: How far a plan's file list falls short of what its runs then change, measured
#: read-only over the tickets with both a plan naming files and runs with
#: recorded changed paths (2026-11-24, n=126; planned paths actually changed
#: median 100% / mean 81%, paths changed that no plan named median 3 / mean 38).
#: Planned is a prediction and observed is a fact, so an overlap computed from
#: planned claims alone understates the collision by this much. Nothing
#: re-derives it: re-measure rather than trust it.
PLANNED_UNDERSTATES_OBSERVED = (
    "planned and observed claims are not the same evidence: over 126 live tickets a "
    "plan's file list missed a median of 3 files (mean 38) its runs then changed, so "
    "an overlap computed from planned claims alone understates it"
)


def build_sibling_claims_context(session: Session, ticket: Ticket) -> str:
    """The block body, or "" when the comparison ran and found nothing.

    `""` means one thing only: every side was read and no open sibling claims a
    file this ticket claims. A comparison that could not be made says so, in
    its first line, and names the cause the result carried.
    """
    read = sibling_overlaps(session, ticket)
    if read.outcome is ClaimOutcome.UNAVAILABLE:
        return _unavailable(read)
    if read.outcome is ClaimOutcome.EMPTY:
        return ""
    lines = [_INTRO, ""]
    lines += [_describe(overlap) for overlap in read.overlaps[:MAX_SIBLINGS]]
    if len(read.overlaps) > MAX_SIBLINGS:
        lines.append(f"- and {len(read.overlaps) - MAX_SIBLINGS} more sibling tickets")
    caveats = _caveats(read)
    if caveats:
        lines += ["", *caveats]
    lines += ["", _GUIDANCE]
    return "\n".join(lines)


def _unavailable(read: OverlapRead) -> str:
    """The block for a comparison that could not be made, naming its cause."""
    return "\n".join(
        [
            f"The sibling file-claim check for this ticket is **unavailable**: "
            f"{describe_drops(read.drops)}.",
            "",
            _UNAVAILABLE_GUIDANCE,
        ]
    )


def _caveats(read: OverlapRead) -> list[str]:
    """The conditions under which the list above is not a result, when they hold.

    Each line appears only while its condition does. A caveat printed beside
    every answer is read as boilerplate, and then so is the answer.
    """
    lines: list[str] = []
    predicted = sum(
        1
        for overlap in read.overlaps
        if all(claim.source is PathClaimSource.PLANNED for claim in overlap.shared)
    )
    if predicted:
        lines.append(f"- {predicted} of these {len(read.overlaps)} overlaps {_NOISE_FLOOR}.")
    silent = read.siblings_contributing_no_claims
    if silent and read.siblings_considered:
        why = describe_drops(read.drops) or _NO_CLAIMS_YET
        lines.append(
            f"- {silent} of the {read.siblings_considered} open siblings checked claim no "
            f"files yet ({why}), so an overlap with them cannot be ruled out."
        )
    if any(claim.source is PathClaimSource.PLANNED for o in read.overlaps for claim in o.shared):
        lines.append(f"- {PLANNED_UNDERSTATES_OBSERVED}.")
    return lines


def _describe(overlap: SiblingOverlap) -> str:
    sibling = overlap.sibling
    where = sibling.workflow_stage_key or sibling.state.value
    parts = [
        f"{verb} {_paths([c.path for c in overlap.shared if c.source is source])}"
        for source, verb in (
            (PathClaimSource.OBSERVED, "has changed"),
            (PathClaimSource.DECLARED, "is about to change"),
            (PathClaimSource.PLANNED, "plans to change"),
        )
        if any(c.source is source for c in overlap.shared)
    ]
    return f"- {sibling.external_id} ({where}): {'; '.join(parts)}"


def _paths(paths: list[str]) -> str:
    shown = ", ".join(f"`{p}`" for p in paths[:MAX_PATHS_PER_SIBLING])
    extra = len(paths) - MAX_PATHS_PER_SIBLING
    return f"{shown} and {extra} more" if extra > 0 else shown
