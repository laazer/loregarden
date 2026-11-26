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
from loregarden.models.domain.threshold_enums import ProvenanceKind
from loregarden.services.thresholds.registry import THRESHOLDS
from loregarden.services.thresholds.render import (
    NOT_EVALUATED_WORDS,
    render_stated_provenance,
    render_threshold_block,
)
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
