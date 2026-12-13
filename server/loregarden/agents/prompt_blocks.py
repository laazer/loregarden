"""Shared prompt-block helpers.

One convention for every prompt this control plane builds. Stage runs and chat
rails both assemble a prompt from ordered blocks; keeping the block shape here
is what lets a chat surface render `## Agent Role` the same way a stage does,
rather than growing a second dialect of the same idea.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from loregarden.services.thresholds.interpolate import UnresolvedThreshold, resolve_into

logger = logging.getLogger(__name__)

#: Heading the agent's configured role body is rendered under, on every surface.
AGENT_ROLE_HEADING = "## Agent Role"

#: Ceiling on a role body pasted into a prompt. A role is identity, not a
#: document; past this the operator has put something in the wrong field and the
#: rest of the prompt is what gets squeezed out.
ROLE_BODY_CAP = 12000


@dataclass(frozen=True)
class PromptTruncation:
    """A prompt block that did not fit, and by how much.

    Collected rather than raised: a prompt that is slightly too long should
    still run. What must not happen is it running *silently*, which is what
    `body[:cap]` did — the gatekeeper agent once lost its entire approve/reject
    contract mid-word at "## Cor" and nothing anywhere said so
    (lg-workflow-integrity-91).
    """

    title: str
    cap: int
    original_length: int
    kept_length: int

    @property
    def dropped(self) -> int:
        return self.original_length - self.kept_length

    def describe(self) -> str:
        return (
            f"{self.title}: {self.original_length} chars exceeds its {self.cap} cap; "
            f"kept {self.kept_length}, dropped {self.dropped}"
        )


#: A markdown heading at the start of a line, any depth. Matched at a line
#: start rather than after a literal "\n" so a heading on the body's own first
#: line is seen too (and then skipped as a seam).
_HEADING_LINE = re.compile(r"^#{1,6} ", re.MULTILINE)


def _cut_at_section(body: str, cap: int) -> str:
    """`body` shortened to at most `cap`, at a section boundary where possible.

    A mid-word cut is how this defect stayed invisible: the prompt still looked
    like prose, so nothing read as broken. Cutting at the last markdown heading
    before the cap means the agent receives whole sections and the seam is
    legible — and a body whose first section already exceeds the cap falls back
    to a hard cut, because half a section is still better than none.

    A heading of ANY depth is a boundary. This searched only `\n## ` and `\n# `,
    which match no `###` heading — `"\n### "` has `#` where `"\n## "` needs a
    space — so for every block whose sections are `###` the boundary was never
    found and the fallback hard cut ran every time. Seven context builders
    render `###` bodies (`group_context`, `inherited_wisdom`, `plan_context`,
    `stage_context`, `stage_digest`, `verify_context`,
    `verified_locations_context`), so the guarantee this function advertises,
    and that `prompt_reports` repeats to the operator, did not hold for any of
    them.
    """
    if len(body) <= cap:
        return body
    window = body[:cap]
    boundaries = [match.start() for match in _HEADING_LINE.finditer(window)]
    # A heading at offset 0 is the body's own first line, not a seam to cut at.
    usable = [start for start in boundaries if start > 0]
    if usable:
        return body[: usable[-1]]
    return window


#: What a judge stage reads in place of a diff, appended to the ticket's own
#: declaration. It rides inside that body rather than in a block of its own,
#: because `titled_block` renders nothing for an empty one and that is what
#: keeps it off every ticket whose branch is simply expected to change.
_NO_DIFF_EVIDENCE = (
    "There is no diff to read, so what this stage reads in its place is the ticket's "
    "settled criteria ledger and the artifact revisions its criteria name. Judge the "
    "declaration above against them: the agent that declared it is not the agent judging "
    "it, and a code ticket whose implementer would rather declare an empty branch than "
    "produce one is caught here or nowhere."
)


def no_diff_body(no_diff_reason: str) -> str:
    """A declared-empty branch's reason plus the evidence it offers, or "" for the rest.

    Two strings for one block, because the reason is the ticket's and the
    sentence after it is the same for every such ticket.
    """
    if not no_diff_reason:
        return ""
    return f"{no_diff_reason}\n\n{_NO_DIFF_EVIDENCE}"


def titled_block(
    title: str,
    body: str,
    *,
    cap: int = 0,
    truncations: list[PromptTruncation] | None = None,
    unresolved: list[UnresolvedThreshold] | None = None,
) -> list[str]:
    """A titled prompt block, or nothing when the body is empty.

    The leading blank line lives here so callers only declare order.

    Pass `truncations` to be told when `cap` actually bites. Without it a cut is
    still made at a section boundary and still logged, but the caller has no way
    to report it — which is why the executor passes a list.

    Threshold placeholders are resolved HERE, before `cap` is measured or
    applied. Resolving after the cut would halve a placeholder in exactly the
    long bodies the cap exists for, and the cut's own notice would then report a
    length the agent never received. `unresolved` is the same shape as
    `truncations`, for the same reason.
    """
    if not body:
        return []
    body = resolve_into(body, unresolved)
    if not cap or len(body) <= cap:
        return ["", title, body]

    kept = _cut_at_section(body, cap)
    record = PromptTruncation(
        title=title, cap=cap, original_length=len(body), kept_length=len(kept)
    )
    logger.warning("Prompt block truncated — %s", record.describe())
    if truncations is not None:
        truncations.append(record)
    return ["", title, kept]


def raw_block(body: str, *, unresolved: list[UnresolvedThreshold] | None = None) -> list[str]:
    """An untitled prompt block that supplies its own headings.

    Resolves placeholders too: wiring only `titled_block` would leave every
    common-asset module that supplies its own headings unresolved, and the
    braces would reach the agent raw.
    """
    return ["", resolve_into(body, unresolved)] if body else []
