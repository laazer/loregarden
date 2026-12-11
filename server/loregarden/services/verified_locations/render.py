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

from loregarden.models.domain.symbol_map_enums import Freshness
from loregarden.services.verified_locations.brief import (
    MAX_OUTLINE_SYMBOLS,
    MAX_TEST_FILES,
    Brief,
    Outline,
    SymbolReport,
)
from loregarden.services.verified_locations.candidates import MAX_CANDIDATES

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

_TEST_WORDING = "already exercise it — extend these rather than starting a parallel suite"


def _budget_line(brief: Brief, block_chars: int) -> str:
    return (
        f"- Budget: this block is capped at {block_chars} chars; the excerpts below share "
        f"{brief.total_chars} chars in total, at most {brief.per_file_chars} per file."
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


def _outline(outline: Outline) -> list[str]:
    header = (
        f"{outline.path} — {len(outline.rows) + outline.dropped} symbols, {len(outline.rows)} shown"
    )
    if outline.dropped:
        header += f", {outline.dropped} dropped by the {MAX_OUTLINE_SYMBOLS}-symbol cap"
    rows = [f"{line}  {kind}  {name}" for line, kind, name in outline.rows]
    return [header, *rows, ""]


def render(brief: Brief, *, block_chars: int) -> str:
    """The block body. Never empty: a brief that found nothing says that."""
    lines = [HINT_FRAMING, "", *_computation(brief, block_chars), ""]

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

    if brief.outlines:
        lines += ["### Symbol outlines of the pinned files", ""]
        for outline in brief.outlines:
            lines += _outline(outline)

    if brief.allocation.excerpts or brief.allocation.unreadable:
        lines += ["### Excerpts of the pinned files, windowed on the pinned line", ""]
        for excerpt in brief.allocation.excerpts:
            header = (
                f"{excerpt.path} — lines {excerpt.first_line}-{excerpt.last_line} of "
                f"{excerpt.file_lines}, windowed on line {excerpt.pinned_line}"
            )
            if excerpt.dropped_lines:
                header += f"; {excerpt.dropped_lines} lines dropped to stay inside the budget"
            lines += [header, excerpt.body, ""]
        for path, problem in brief.allocation.unreadable:
            lines.append(f"{path} — pinned, but this process could not read it: {problem}")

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
