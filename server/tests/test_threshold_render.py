"""One renderer for the generated block and the stated-provenance footnote.

AC9 and AC12 clause (h) turn on one sentence: a `NOT_EVALUATED` row prints the
literal words `not evaluated`, never an empty cell, a dash or whitespace. An
empty cell reads as 'no provenance needed' and silently undoes AC4, which is
the failure this ticket is about in the first place.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from loregarden.models.domain.threshold_enums import ProvenanceKind, ResolutionOutcome
from loregarden.services.thresholds.registry import THRESHOLDS
from loregarden.services.thresholds.render import (
    NOT_EVALUATED_WORDS,
    render_stated_provenance,
    render_threshold_block,
)
from loregarden.services.thresholds.resolve import resolve_row
from tests.repo_paths import REPO_ROOT
from tests.threshold_fixtures import python_const, spec

REPO = Path(REPO_ROOT)

#: Everything that reads as "nothing here". AC9 forbids every one of them.
_READS_AS_EMPTY = frozenset({"", "-", "--", "—", "–", ".", "n/a", "na", "tbd", "none", "?"})


def _cells(block: str) -> list[str]:
    cells: list[str] = []
    for line in block.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|") or re.fullmatch(r"\|[\s|:-]+\|", stripped):
            continue
        cells.extend(part.strip() for part in stripped.strip("|").split("|"))
    return cells


def _not_evaluated_row(tmp_path: Path):
    locator = python_const(tmp_path, "mod.py", "CAP", "7")
    return spec(
        "CAP",
        locator,
        unit="rows",
        value_display="7",
        provenance_kind=ProvenanceKind.NOT_EVALUATED,
        reason="",
        source_url="",
        cannot_see=NOT_EVALUATED_WORDS,
    )


def test_not_evaluated_prints_the_literal_words(tmp_path):
    block = render_threshold_block((_not_evaluated_row(tmp_path),), repo_root=tmp_path)
    assert block.lower().count(NOT_EVALUATED_WORDS) >= 2, block


def test_not_evaluated_is_never_an_empty_cell_a_dash_or_whitespace(tmp_path):
    """AC12 clause (h), asserted over every cell rather than over the two the
    test author happened to look at."""
    block = render_threshold_block((_not_evaluated_row(tmp_path),), repo_root=tmp_path)
    blank = [cell for cell in _cells(block) if cell.strip().lower() in _READS_AS_EMPTY]
    assert blank == [], f"cells that read as 'nothing here': {blank!r}\n{block}"


def test_the_live_block_has_no_cell_that_reads_as_empty():
    """The same guard over the real registry, so a row added later cannot ship
    a blank cell."""
    block = render_threshold_block(THRESHOLDS, repo_root=REPO)
    blank = [cell for cell in _cells(block) if cell.strip().lower() in _READS_AS_EMPTY]
    assert blank == [], f"cells that read as 'nothing here': {blank!r}"


def test_every_row_appears_in_the_block():
    """Weakness: a renderer that drops a row (a filter, a `break`, a cap) makes
    the block look healthy by publishing less of it."""
    block = render_threshold_block(THRESHOLDS, repo_root=REPO)
    missing = [spec_row.key for spec_row in THRESHOLDS if spec_row.key not in block]
    assert missing == [], missing


def test_the_block_is_one_table_sorted_by_document_then_key():
    """AC12 clause (g): one markdown table, sorted, so the staleness test's diff
    stays readable."""
    block = render_threshold_block(THRESHOLDS, repo_root=REPO)
    separators = [
        line for line in block.splitlines() if re.fullmatch(r"\|[\s|:-]+\|", line.strip())
    ]
    assert len(separators) == 1, f"{len(separators)} tables in one block"

    rows = [
        tuple(part.strip() for part in line.strip().strip("|").split("|"))
        for line in block.splitlines()
        if line.strip().startswith("|")
    ]
    body = rows[2:]
    keyed = [(row[0], row[1]) for row in body]
    assert keyed == sorted(keyed), keyed


def test_the_block_is_deterministic():
    assert render_threshold_block(THRESHOLDS, repo_root=REPO) == render_threshold_block(
        THRESHOLDS, repo_root=REPO
    )


def test_rendering_an_empty_registry_is_a_visible_zero_not_an_empty_string(tmp_path):
    """A zero may be the detector: an empty block is indistinguishable from a
    generator that never ran, and the staleness test would then pass on it."""
    block = render_threshold_block((), repo_root=tmp_path)
    assert block.strip()
    assert "0" in block


def test_a_row_whose_locator_no_longer_resolves_renders_the_failure(tmp_path):
    """Weakness: rendering a blank value cell for an unresolvable locator turns
    a drift finding into a cosmetic gap in a table nobody reads twice."""
    row = spec("GONE", "python:mod.py:GONE", unit="rows", value_display="7")
    block = render_threshold_block((row,), repo_root=tmp_path)
    assert "GONE" in block
    blank = [cell for cell in _cells(block) if cell.strip().lower() in _READS_AS_EMPTY]
    assert blank == []


@pytest.mark.parametrize("field", ["change_condition", "rerun_after", "cannot_see"])
def test_the_block_states_each_required_clause(field: str):
    """AC8/AC9: the block states, per row, the change condition, the rerun, and
    what the threshold cannot see."""
    block = render_threshold_block(THRESHOLDS, repo_root=REPO)
    for row in THRESHOLDS:
        assert getattr(row, field) in block, (row.key, field)


def test_the_footnote_and_the_block_come_from_the_same_renderer(tmp_path):
    """AC3: the footnote is RENDERED BY THE SAME RENDERER, so a hand-written one
    cannot drift from the registry."""
    row = _not_evaluated_row(tmp_path)
    footnote = render_stated_provenance((row,), repo_root=tmp_path)
    assert row.key in footnote
    assert row.where_the_constant_lives in footnote
    assert NOT_EVALUATED_WORDS in footnote.lower()
    assert render_stated_provenance((row,), repo_root=tmp_path) == footnote


# --- AC5(ii): the header's REGISTRY counts are asserted, not just the file text ---
#
# `test_threshold_docs.py::test_generated_block_is_current` compares the file to
# the renderer's output, so it proves the file matches the renderer and never
# that the renderer counted correctly. Every number in the header was therefore
# asserted by nothing — which is this ticket's own defect class, one step up.
# These recompute the header's counts over `THRESHOLDS` independently of the
# renderer, per AC5's restatement.

#: Each header count, by the shortest phrase that distinguishes it. Narrow on
#: purpose: a count the header stops publishing must fail here rather than be
#: skipped, which is what AC4's rule asks of this surface.
_HEADER_COUNTS = {
    "total": r"(\d+) registered rows",
    "resolving": r"(\d+) read their live value",
    "unenforced": r"(\d+) are enforced by no constant",
    "not_evaluated": r"(\d+) are not evaluated",
}


def _header_counts(block: str) -> dict[str, int]:
    """The four counts the header publishes, parsed out of it."""
    counts: dict[str, int] = {}
    for name, pattern in _HEADER_COUNTS.items():
        found = re.search(pattern, block)
        assert found is not None, f"the header publishes no {name} count: {block.splitlines()[:4]}"
        counts[name] = int(found.group(1))
    return counts


def _recount(rows, root: Path) -> dict[str, int]:
    """The same four counts, computed over the rows without the renderer.

    `resolve_row` is the resolver, not the renderer: the point of AC5's test is
    that the header's arithmetic is checked by something other than the function
    that produced it.
    """
    outcomes = [resolve_row(root, row).outcome for row in rows]
    return {
        "total": len(tuple(rows)),
        "resolving": sum(1 for outcome in outcomes if outcome is ResolutionOutcome.RESOLVED),
        "unenforced": sum(1 for outcome in outcomes if outcome is ResolutionOutcome.UNENFORCED),
        "not_evaluated": sum(
            1 for row in rows if row.provenance_kind is ProvenanceKind.NOT_EVALUATED
        ),
    }


def test_the_header_counts_match_the_registry():
    """AC5(ii): the block header's registry counts, recomputed over THRESHOLDS
    independently of the renderer that printed them."""
    block = render_threshold_block(THRESHOLDS, repo_root=REPO)
    assert _header_counts(block) == _recount(THRESHOLDS, REPO)


def test_the_header_counts_are_arithmetic_not_the_live_tree_s_numbers(tmp_path):
    """Kills the mutant that hardcodes the live tree's header, or prints the row
    count in all four places: a fixture registry whose four counts are all
    different and none of them equal to the live registry's."""
    rows = (
        spec("RESOLVES", python_const(tmp_path, "a.py", "RESOLVES", "7"), value_display="7"),
        spec("NO_CONSTANT_A", "none:nothing in this tree enforces it"),
        spec("NO_CONSTANT_B", "none:nor this one"),
        spec(
            "UNJUSTIFIED_A",
            python_const(tmp_path, "b.py", "UNJUSTIFIED_A", "1"),
            value_display="1",
            provenance_kind=ProvenanceKind.NOT_EVALUATED,
            reason="",
            source_url="",
            cannot_see=NOT_EVALUATED_WORDS,
        ),
        spec(
            "UNJUSTIFIED_B",
            python_const(tmp_path, "c.py", "UNJUSTIFIED_B", "2"),
            value_display="2",
            provenance_kind=ProvenanceKind.NOT_EVALUATED,
            reason="",
            source_url="",
            cannot_see=NOT_EVALUATED_WORDS,
        ),
        spec(
            "UNJUSTIFIED_C",
            python_const(tmp_path, "d.py", "UNJUSTIFIED_C", "3"),
            value_display="3",
            provenance_kind=ProvenanceKind.NOT_EVALUATED,
            reason="",
            source_url="",
            cannot_see=NOT_EVALUATED_WORDS,
        ),
    )
    block = render_threshold_block(rows, repo_root=tmp_path)
    assert _header_counts(block) == {
        "total": 6,
        "resolving": 4,
        "unenforced": 2,
        "not_evaluated": 3,
    }


def test_the_not_evaluated_count_is_the_provenance_not_the_cannot_see_cell(tmp_path):
    """Kills the proxy mutant. `cannot_see == 'not evaluated'` and
    `provenance_kind is NOT_EVALUATED` name the same seven rows in this tree, so
    counting either passes today. They are not the same fact: AC6 makes
    NOT_EVALUATED a provenance value, and a row nobody justified whose blind spot
    IS known would be counted as justified by the proxy — the honest third value
    used as a hiding place, which is what AC4 exists to stop."""
    rows = (
        spec(
            "UNJUSTIFIED_BUT_UNDERSTOOD",
            python_const(tmp_path, "a.py", "UNJUSTIFIED_BUT_UNDERSTOOD", "11"),
            value_display="11",
            provenance_kind=ProvenanceKind.NOT_EVALUATED,
            reason="",
            source_url="",
            cannot_see="whether text at this size is text anyone needs to read",
        ),
    )
    block = render_threshold_block(rows, repo_root=tmp_path)
    assert _header_counts(block)["not_evaluated"] == 1, block


def test_the_header_prints_a_zero_not_evaluated_count_beside_the_resolving_count(tmp_path):
    """AC5/AC4: neither publishing place ever prints a resolving count without
    its not-evaluated count beside it. Kills the mutant that drops the clause
    when it is zero, which would make 'nothing checked this' read as absent
    rather than as a measured zero."""
    rows = (spec("RESOLVES", python_const(tmp_path, "a.py", "RESOLVES", "7"), value_display="7"),)
    counts = _header_counts(render_threshold_block(rows, repo_root=tmp_path))
    assert counts == {"total": 1, "resolving": 1, "unenforced": 0, "not_evaluated": 0}
