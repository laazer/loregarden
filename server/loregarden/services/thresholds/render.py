"""One renderer for the generated block and the stated-provenance footnote (AC3, AC10).

Both come out of here, so a hand-written footnote cannot drift from the
registry and a test never has to shell out to the generator to find out whether
the committed block is current: the test renders with the same function the
script writes with, and compares. A test that ran the script would prove the
script is idempotent, not that the file in the tree is up to date.

The block is ONE markdown table, sorted by the file the constant lives in and
then by key — a fixed sort is what keeps the staleness diff readable, and "what
does this file enforce" is the comparison a reader makes. Each row carries the
live value, the provenance, the condition under which it may change, what must
be re-run after changing it, and what it cannot see.

A `NOT_EVALUATED` row prints the literal words `not evaluated`. Never an empty
cell, a dash or whitespace: those read as "no provenance needed", which undoes
the third value in silence.
"""

from __future__ import annotations

from pathlib import Path

from loregarden.models.domain.threshold_enums import ProvenanceKind, ResolutionOutcome
from loregarden.services.thresholds.documents import SOURCE_DOCS, ResolutionMode
from loregarden.services.thresholds.registry import NOT_EVALUATED_WORDS, THRESHOLDS
from loregarden.services.thresholds.resolve import resolve_row

BLOCK_BEGIN = "<!-- loregarden:thresholds:begin -->"
BLOCK_END = "<!-- loregarden:thresholds:end -->"

#: The generator, and the test that fails while its output is stale. Emitted by
#: the renderer rather than written by hand, so the shape is controlled here and
#: prose that merely mentions a script does not satisfy AC10.
GENERATOR_COMMAND = "python scripts/generate_threshold_docs.py"
STALE_TEST_ID = "server/tests/test_threshold_docs.py::test_generated_block_is_current"

_HEADING = "### Thresholds, generated from the registry"


def default_repo_root() -> Path:
    """The checkout this module was loaded from, found by what it holds.

    The registry's locators are paths in a loregarden checkout, so resolution
    always reads THIS tree — not the workspace a run happens to be against,
    whose files these paths do not describe.
    """
    here = Path(__file__).resolve()
    for candidate in here.parents:
        if (candidate / "lefthook.yml").is_file() or (candidate / ".git").exists():
            return candidate
    return here.parents[4]


def _cell(text: str) -> str:
    """A table cell: pipes escaped, newlines flattened, never blank."""
    flattened = " ".join(text.split()).replace("|", "\\|")
    return flattened or NOT_EVALUATED_WORDS


def _value_cell(repo_root: Path, spec) -> str:
    resolved = resolve_row(repo_root, spec)
    unit = f" {spec.unit}" if spec.unit else ""
    if resolved.outcome is ResolutionOutcome.UNENFORCED:
        return f"{spec.value_display} (no constant enforces it)"
    if resolved.outcome is ResolutionOutcome.RESOLVED and resolved.value_in_unit is not None:
        return f"{resolved.value_in_unit}{unit}"
    return f"locator does not resolve: {resolved.reason}"


def _sort_key(spec) -> tuple[str, str]:
    return (spec.where_the_constant_lives, spec.key)


def render_threshold_block(rows=THRESHOLDS, *, repo_root: Path | None = None) -> str:
    """The managed block: a header line, then one table, sorted and deterministic."""
    root = Path(repo_root) if repo_root is not None else default_repo_root()
    ordered = sorted(rows, key=_sort_key)
    resolving = 0
    unenforced = 0
    for spec in ordered:
        outcome = resolve_row(root, spec).outcome
        if outcome is ResolutionOutcome.RESOLVED:
            resolving += 1
        elif outcome is ResolutionOutcome.UNENFORCED:
            unenforced += 1
    # The provenance DISPOSITION, not the `cannot_see` cell that usually accompanies
    # it: AC6 is what makes NOT_EVALUATED a provenance value, so a row nobody
    # justified whose blind spot IS known must still count here. The two expressions
    # name the same rows in this tree today, which is exactly why the proxy was
    # invisible — and why counting the cell lets the honest third value hide a row.
    not_evaluated = sum(
        1 for spec in ordered if spec.provenance_kind is ProvenanceKind.NOT_EVALUATED
    )
    header = (
        f"{len(ordered)} registered rows: {resolving} read their live value out of the code, "
        f"{unenforced} are enforced by no constant, {not_evaluated} are not evaluated. "
        f"Re-run `{GENERATOR_COMMAND}` after editing a threshold; "
        f"`{STALE_TEST_ID}` fails otherwise, because a stale block tells an agent a number "
        "the code does not enforce."
    )
    lines = [
        _HEADING,
        "",
        header,
        "",
        "| Where it lives | Key | Value | Provenance | May change when | Re-run after | Cannot see |",
        "|---|---|---|---|---|---|---|",
    ]
    for spec in ordered:
        lines.append(
            "| "
            + " | ".join(
                (
                    _cell(f"`{spec.where_the_constant_lives}`"),
                    _cell(f"`{spec.key}`"),
                    _cell(_value_cell(root, spec)),
                    _cell(spec.provenance_display),
                    _cell(spec.change_condition),
                    _cell(f"`{spec.rerun_after}`"),
                    _cell(spec.cannot_see),
                )
            )
            + " |"
        )
    return "\n".join(lines)


def render_stated_provenance(rows=THRESHOLDS, *, repo_root: Path | None = None) -> str:
    """The footnote a document that is neither rendered nor generated carries.

    Same renderer as the block, so a hand-edited footnote fails the staleness
    check rather than quietly disagreeing with the registry.
    """
    root = Path(repo_root) if repo_root is not None else default_repo_root()
    ordered = sorted(rows, key=_sort_key)
    lines = [
        "Thresholds this document quotes, from the registry "
        f"(`{GENERATOR_COMMAND}` rewrites this; `{STALE_TEST_ID}` fails while it is stale):",
        "",
        "| Key | Quoted | Where it lives | Provenance |",
        "|---|---|---|---|",
    ]
    for spec in ordered:
        lines.append(
            "| "
            + " | ".join(
                (
                    _cell(f"`{spec.key}`"),
                    _cell(_value_cell(root, spec)),
                    _cell(f"`{spec.where_the_constant_lives}`"),
                    _cell(spec.provenance_display),
                )
            )
            + " |"
        )
    return "\n".join(lines)


def expected_block(spec_rows, row) -> str | None:
    """What `row`'s managed block must say, or None when it carries none."""
    if row.mode is ResolutionMode.GENERATED_BLOCK:
        return render_threshold_block(spec_rows)
    if row.mode is ResolutionMode.STATED_PROVENANCE:
        selected = (
            tuple(spec for spec in spec_rows if spec.key in row.keys) if row.keys else spec_rows
        )
        return render_stated_provenance(selected)
    return None


def block_of(text: str) -> str | None:
    """The managed block's inner text, or None when the markers are not a pair."""
    if text.count(BLOCK_BEGIN) != 1 or text.count(BLOCK_END) != 1:
        return None
    start = text.index(BLOCK_BEGIN) + len(BLOCK_BEGIN)
    end = text.index(BLOCK_END)
    if end < start:
        return None
    return text[start:end].strip()


def stale_documents(root: Path, *, docs=SOURCE_DOCS, thresholds=THRESHOLDS) -> tuple[str, ...]:
    """Every document whose managed block is missing, hand-edited or unreadable.

    "No markers found" is stale, not "nothing to compare": otherwise deleting
    the block is the way to make the check pass. Unreadable is stale for the
    same reason — a document nobody could read is not a document that is current.
    """
    stale: list[str] = []
    for row in docs:
        expected = expected_block(tuple(thresholds), row)
        if expected is None:
            continue
        try:
            text = (Path(root) / row.path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            stale.append(row.path)
            continue
        found = block_of(text)
        if found is None or found != expected.strip():
            stale.append(row.path)
    return tuple(stale)


__all__ = [
    "BLOCK_BEGIN",
    "BLOCK_END",
    "GENERATOR_COMMAND",
    "NOT_EVALUATED_WORDS",
    "STALE_TEST_ID",
    "block_of",
    "default_repo_root",
    "expected_block",
    "render_stated_provenance",
    "render_threshold_block",
    "stale_documents",
]
