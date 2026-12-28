"""Shared prompt-block helpers.

One convention for every prompt this control plane builds. Stage runs and chat
rails both assemble a prompt from ordered blocks; keeping the block shape here
is what lets a chat surface render `## Agent Role` the same way a stage does,
rather than growing a second dialect of the same idea.

Three output lists are threaded through the assembly for the same reason:
`truncations` for a cap that bit, `unresolved` for a placeholder that resolved
to nothing, and `produced` (`ProducedValue`) for a value a producer computed
that the final prompt never carried. The third exists because it is the only
one of the three that leaves no mark in the text — the agent is handed a prompt
that reads as complete — so nothing but a declaration made before the join can
tell afterwards that it was lost.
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


@dataclass(frozen=True)
class ProducedValue:
    """A value a producer computed for this prompt, and the token that proves it arrived.

    The third thing that can remove content from a prompt, beside a cap that
    bites and a placeholder that resolves to nothing — and the only one that
    leaves no mark. A cut shortens the text; an unresolved placeholder leaves
    `[unresolved threshold KEY]` where a number belonged; a value a producer
    computed and the prompt never carried leaves a prompt that reads as
    complete. So the producer declares what it intended the prompt to carry,
    and `unconsumed_producer_values` checks that producer's own region of the
    final string for it.

    `token` is what is looked for, and `scope` is the heading the producer's
    text lands under — the token counts as arrived only inside that heading's
    own region of the prompt. Asking "is this token anywhere in the prompt?"
    reads a proxy for the condition twice over: a title-keyed check finds the
    ticket's own description quoting the title, and an id-keyed check finds the
    same description quoting the id, because this repository's `Prior art —
    moved to a document` convention writes `Artifact id <uuid>` into it
    (lg-carry-product-3439). The region asks the condition itself: *is my text
    in my block?*
    """

    producer: str
    label: str
    token: str
    scope: str

    def describe(self) -> str:
        return f"{self.producer} — {self.label}"


#: A top-level prompt block heading at the start of a line. Deliberately a
#: line-anchored regex and not a `"## "` substring search: `"## "` IS a
#: substring of `"### "`, so a substring scan would end a block's region at its
#: own first document section and report every document the agent did receive.
_BLOCK_HEADING_LINE = re.compile(r"^## ", re.MULTILINE)


def _scope_region(prompt: str, scope: str) -> str:
    """The slice of `prompt` running from `scope`'s own line to the next `## `.

    `""` when the prompt does not carry that heading at a line start: a producer
    whose block is not in the prompt delivered none of its values, so every one
    of them is unconsumed.
    """
    if not scope:
        return ""
    heading = re.search(rf"^{re.escape(scope)}$", prompt, re.MULTILINE)
    if heading is None:
        return ""
    following = _BLOCK_HEADING_LINE.search(prompt, heading.end())
    return prompt[heading.end() : following.start()] if following else prompt[heading.end() :]


def unconsumed_producer_values(prompt: str, produced: list[ProducedValue]) -> list[ProducedValue]:
    """The entries of `produced` whose token is absent from their own region, in order.

    Run on the final prompt, after the last `resolve_placeholders` pass — that
    is the only point at which the prompt is the string the agent receives. The
    *window* inside that string is per value, never per run: a check that took
    the first entry's scope and applied it to the rest would report a second
    producer's delivered value as a loss the moment a second producer registers.
    """
    regions: dict[str, str] = {}
    unconsumed: list[ProducedValue] = []
    for value in produced:
        if value.scope not in regions:
            regions[value.scope] = _scope_region(prompt, value.scope)
        if value.token not in regions[value.scope]:
            unconsumed.append(value)
    return unconsumed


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
