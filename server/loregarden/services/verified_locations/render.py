"""Turn a `Brief` into the prose an implementer reads.

The two opening sentences are the point of the whole block (R7). The milestone's
parent names the failure they guard: autodev-studio's headline benchmark result
was a *narrower* fix than its baseline's, and pins read as a directive are why.
They come first, before any pin, because a paragraph of caveats printed after
twelve `path:line` pins has already been read as a directive.

Only `### ` headings are used. The block's own title is a `## ` heading supplied
by `titled_block`, and a second-level heading inside the body would make the
block look like two blocks to anything that splits a prompt on `\\n## `.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from loregarden.models.domain.symbol_map_enums import Freshness
from loregarden.services.verified_locations.brief import (
    MAX_OUTLINE_SYMBOLS,
    MAX_TEST_FILES,
    Brief,
    Outline,
    SymbolReport,
)
from loregarden.services.verified_locations.candidates import MAX_CANDIDATES
from loregarden.services.verified_locations.excerpts import Allocation

#: R7, verbatim. A test asserts these as literals, and asserts they come first.
HINT_FRAMING = (
    "These pins are starting points, not instructions. The correct layer for this "
    "change may be somewhere else entirely — a caller, a base class, a configuration "
    "site — and changing only the files pinned here is how a fix lands at the wrong "
    "layer."
)

_MATCHES_SOURCES = (
    "- Sources: definition sites come from this workspace's symbol map "
    "(`definitions_for`), each one re-read in the working copy before it was pinned; "
    "usage sites and the test files come from one live `git grep` over this checkout."
)

_GREP_ONLY_SOURCES = (
    "- Sources: **grep only**. The symbol map's freshness is `{freshness}`, so its line "
    "numbers describe another commit and nothing here was taken from it. Files behind: "
    "{files_behind}. Definition sites came from a line-anchored `git grep` over the live "
    "tree alone, and this mode carries no symbol outline."
)

#: A markdown heading at the start of a line, any depth. `titled_block` cuts at
#: a heading boundary, and this brief's own sections are all `###` — which is
#: why the depth matters here.
_HEADING = re.compile(r"^#{1,6} .*$", re.MULTILINE)

_TEST_WORDING = "already exercise it — extend these rather than starting a parallel suite"


def _budget_line(brief: Brief, block_chars: int) -> str:
    return (
        f"- Budget: this block is capped at {block_chars} chars; the excerpts below share "
        f"{brief.total_chars} chars in total, at most {brief.per_file_chars} per file."
    )


def _cut_point(body: str, cap: int) -> int:
    """Where the outer cut will fall in *body*, mirrored from `titled_block`.

    `prompt_blocks._cut_at_section` is what actually cuts, and this package may
    not import `loregarden.agents`, so its rule is mirrored rather than called:
    the last markdown heading at or before the cap, else a hard cut at the cap.
    Mirrored and not guessed — a notice naming the wrong sections would be
    worse than no notice.
    """
    if len(body) <= cap:
        return len(body)
    window = body[:cap]
    boundaries = [match.start() for match in _HEADING.finditer(window)]
    return boundaries[-1] if boundaries else cap


def _cut_notice(body: str, cap: int) -> str:
    """The line that tells the agent, in its own text, that it was cut.

    R6: "the cut is reported in the agent's own text, not only in a log". The
    log and the `Prompt truncated` artifact reach the operator afterwards; they
    do not reach the agent reading this block, which would otherwise see a
    budget line promising excerpts that the cut removed.
    """
    if len(body) <= cap:
        return ""
    cut_at = _cut_point(body, cap)
    lost = [
        title
        for match in _HEADING.finditer(body)
        if match.start() >= cut_at and (title := body[match.start() : match.end()].strip())
    ]
    named = ", ".join(title.lstrip("# ") for title in lost) if lost else "the text below"
    return (
        f"**{len(body) - cut_at} of {len(body)} chars were dropped to the block cap "
        f"of {cap}.** Dropped: {named}. Any budget stated below describes the whole "
        f"brief, not the part that reached you; localize those files yourself."
    )


def _computation(brief: Brief, block_chars: int) -> list[str]:
    lines = ["### How these locations were computed", ""]
    if brief.freshness is Freshness.MATCHES:
        lines.append(_MATCHES_SOURCES)
    else:
        lines.append(
            _GREP_ONLY_SOURCES.format(
                freshness=brief.freshness.value, files_behind=brief.files_behind
            )
        )
    lines.append(_budget_line(brief, block_chars))
    lines.append(
        "- A `git grep` exit code of 1 means the pattern matched nothing, which is an "
        "answer; an exit code above 1 is a failure and this block would say so instead."
    )
    if brief.rejected_tokens:
        lines.append(
            f"- {brief.rejected_tokens} backticked token(s) in the ticket were not looked up: "
            "control-plane tool names, Python keywords and builtins, workflow vocabulary, "
            "tokens under three characters, and the bare stem of a path already named."
        )
    return lines


def _symbol(report: SymbolReport) -> list[str]:
    lines: list[str] = []
    if report.pins:
        where = ", ".join(f"{pin.path}:{pin.line}" for pin in report.pins)
        kind = "path named by the ticket" if report.is_path else "definition"
        lines.append(f"- `{report.name}` — {kind}: {where}")
    else:
        lines.append(f"- `{report.name}` — no definition this block is willing to pin.")
    for note in report.unconfirmed:
        lines.append(f"  - {note}; it is reported rather than pinned.")
    if report.suggestions:
        closest = ", ".join(f"`{name}`" for name in report.suggestions)
        lines.append(f"  - closest names the map does know: {closest}")
    elif not report.pins and not report.is_path:
        lines.append("  - the map had no close alternative to offer for it either.")
    if report.test_files:
        extra = report.test_files_found - len(report.test_files)
        more = f" (and {extra} more, past the {MAX_TEST_FILES}-file cap)" if extra > 0 else ""
        listed = ", ".join(report.test_files)
        lines.append(f"  - test files that {_TEST_WORDING}: {listed}{more}")
    if report.usage_paths:
        extra = report.usage_paths_found - len(report.usage_paths)
        more = f", and {extra} more file(s)" if extra > 0 else ""
        listed = ", ".join(f"{path} ({count} hit(s))" for path, count in report.usage_paths)
        lines.append(f"  - also mentioned in: {listed}{more}")
    return lines


def _outline(outline: Outline, held_back: int, block_chars: int) -> list[str]:
    total = len(outline.rows) + outline.dropped + held_back
    header = f"{outline.path} — {total} symbols, {len(outline.rows)} shown"
    if outline.dropped:
        header += f", {outline.dropped} dropped by the {MAX_OUTLINE_SYMBOLS}-symbol cap"
    if held_back:
        header += f", {held_back} held back to fit the {block_chars}-char block"
    rows = [f"{line}  {kind}  {name}" for line, kind, name in outline.rows]
    return [header, *rows, ""]


@dataclass(frozen=True)
class _Fit:
    """What `_fit` held back so the body fits the block, and nothing else.

    Every count here is printed in the body: a section shrunk to fit says by
    how much, or the agent reads a short outline as a short file.
    """

    outline_held_back: tuple[int, ...] = ()
    excerpts_held_back: tuple[str, ...] = ()


def _fitted(brief: Brief, keep_rows: int, keep_excerpts: int) -> tuple[Brief, _Fit]:
    """*brief* with each outline cut to *keep_rows* and the first *keep_excerpts* excerpts."""
    outlines = tuple(replace(outline, rows=outline.rows[:keep_rows]) for outline in brief.outlines)
    held_rows = tuple(
        len(outline.rows) - len(kept.rows)
        for outline, kept in zip(brief.outlines, outlines, strict=True)
    )
    excerpts = brief.allocation.excerpts
    held_excerpts = tuple(excerpt.path for excerpt in excerpts[keep_excerpts:])
    allocation = Allocation(
        excerpts=excerpts[:keep_excerpts], unreadable=brief.allocation.unreadable
    )
    fitted = replace(brief, outlines=outlines, allocation=allocation)
    return fitted, _Fit(outline_held_back=held_rows, excerpts_held_back=held_excerpts)


def _fit(brief: Brief, block_chars: int) -> tuple[Brief, _Fit]:
    """Shrink the sections nothing else budgets until the body fits *block_chars*.

    The excerpts have their own budget and the pins are the point of the block;
    the outlines had none, and at twelve pinned files of forty rows each they
    were most of a 35,000-char body. Because they sit between the pins and the
    excerpts, the outer cut — which keeps whole sections from the top — dropped
    the outlines *and* the budgeted excerpts below them, every time.

    So the outlines give way first: every file keeps the same number of rows,
    the largest number that fits. If no rows fit, whole excerpts go next, from
    the lowest-ranked file up. Pins are never shrunk here; when they alone
    exceed the block, `titled_block` makes the cut and `render` says so.
    """
    full_rows = max((len(outline.rows) for outline in brief.outlines), default=0)
    all_excerpts = len(brief.allocation.excerpts)

    def fits(keep_rows: int, keep_excerpts: int) -> bool:
        fitted, fit = _fitted(brief, keep_rows, keep_excerpts)
        return len(_compose(fitted, block_chars, fit=fit)) <= block_chars

    if fits(full_rows, all_excerpts):
        return brief, _Fit()
    if fits(0, all_excerpts):
        low, high = 0, full_rows  # fits(low) holds, fits(high) does not
        while high - low > 1:
            middle = (low + high) // 2
            if fits(middle, all_excerpts):
                low = middle
            else:
                high = middle
        return _fitted(brief, low, all_excerpts)
    keep = all_excerpts
    while keep > 0 and not fits(0, keep):
        keep -= 1
    return _fitted(brief, 0, keep)


def render(brief: Brief, *, block_chars: int) -> str:
    """The block body, which says so when it does not fit.

    Never empty: a brief that found nothing says that.

    The body is deliberately NOT sliced to `block_chars` here. `_fit` shrinks
    the outlines, then drops whole excerpts, and the body says by how much; a
    body that still does not fit is left whole for `titled_block`, which owns
    the cut — it is what records the `PromptTruncation` the operator reads,
    and a pre-slice in this module is the defect lg-workflow-integrity-91 was
    filed for. What this function owes is the other half of R6: the agent must
    be told in its own text that a cut happened, which means the notice has to
    sit in the first section, above the cut, rather than at the end where the
    cut would remove it.
    """
    brief, fit = _fit(brief, block_chars)
    body = _compose(brief, block_chars, fit=fit)
    if len(body) <= block_chars:
        return body
    # The notice's own length moves the cut, so settle it. Two passes is
    # normally enough; the bound stops a pathological oscillation rather than
    # an expected one.
    notice = _cut_notice(body, block_chars)
    for _ in range(3):
        body = _compose(brief, block_chars, notice, fit=fit)
        settled = _cut_notice(body, block_chars)
        if settled == notice:
            return body
        notice = settled
    return _compose(brief, block_chars, notice, fit=fit)


def _outlines_section(brief: Brief, block_chars: int, fit: _Fit) -> list[str]:
    if not brief.outlines:
        return []
    lines = ["### Symbol outlines of the pinned files", ""]
    held = fit.outline_held_back or (0,) * len(brief.outlines)
    for outline, held_back in zip(brief.outlines, held, strict=True):
        lines += _outline(outline, held_back, block_chars)
    return lines


def _excerpts_section(brief: Brief, block_chars: int, fit: _Fit) -> list[str]:
    allocation = brief.allocation
    if not (allocation.excerpts or allocation.unreadable or fit.excerpts_held_back):
        return []
    lines = ["### Excerpts of the pinned files, windowed on the pinned line", ""]
    for excerpt in allocation.excerpts:
        header = (
            f"{excerpt.path} — lines {excerpt.first_line}-{excerpt.last_line} of "
            f"{excerpt.file_lines}, windowed on line {excerpt.pinned_line}"
        )
        if excerpt.dropped_lines:
            header += f"; {excerpt.dropped_lines} lines dropped to stay inside the budget"
        lines += [header, excerpt.body, ""]
    for path, problem in allocation.unreadable:
        lines.append(f"{path} — pinned, but this process could not read it: {problem}")
    if fit.excerpts_held_back:
        held = ", ".join(fit.excerpts_held_back)
        lines.append(
            f"Not excerpted, held back to fit the {block_chars}-char block: {held}. "
            "Read those files yourself."
        )
    return lines


def _compose(
    brief: Brief, block_chars: int, cut_notice: str = "", *, fit: _Fit | None = None
) -> str:
    """The body, with *cut_notice* in its preamble when there is one.

    The notice sits ABOVE the first heading, not inside the first section: the
    outer cut drops whole sections, the first one included, so a notice in
    `_computation` is exactly what a tight cap removes. It goes after the two
    verbatim sentences, which criterion 12 requires the block to open with.
    """
    preamble = [HINT_FRAMING, "", cut_notice, ""] if cut_notice else [HINT_FRAMING, ""]
    lines = [*preamble, *_computation(brief, block_chars), ""]

    lines += ["### Pinned locations", ""]
    if brief.symbols:
        for report in brief.symbols:
            lines += _symbol(report)
    else:
        lines.append(
            "- The ticket's text backticks no token this block could look up, so there is "
            "nothing to pin. That is a statement about the ticket's wording, not about the tree."
        )
    if brief.dropped_candidates:
        dropped = ", ".join(f"`{name}`" for name in brief.dropped_candidates)
        lines.append(f"- Dropped by the {MAX_CANDIDATES}-candidate cap, in rank order: {dropped}.")
    lines.append("")

    fit = fit or _Fit()
    lines += _outlines_section(brief, block_chars, fit)
    lines += _excerpts_section(brief, block_chars, fit)

    return "\n".join(lines).rstrip() + "\n"


def failure(reason: str) -> str:
    """The block for a brief that could not be built, naming why.

    Never `""`. An empty block is indistinguishable from "nothing to pin", which
    is the exact defect sibling lg-code-knowledge-1113 exists to forbid and what
    `sibling_claims_context` was rewritten to stop doing.
    """
    return "\n".join(
        [
            HINT_FRAMING,
            "",
            "### This brief could not be built",
            "",
            "Normally this block carries computed `path:line` definition pins, a symbol "
            "outline of each pinned file, the test files that already exercise each pinned "
            "symbol, and budgeted excerpts. It failed instead, so none of that is below and "
            "you must localize this change yourself.",
            "",
            f"- The failure: {reason}",
            "- Treat this as no information either way: it says nothing about whether the "
            "symbols the ticket names exist in this tree.",
        ]
    )
