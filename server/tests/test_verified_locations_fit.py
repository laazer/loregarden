"""The verified-locations body fits its block before `titled_block` has to cut it.

Measured on the live database: from 2026-12-11, 58 implementer runs had this
block cut, 25-35k chars against a 16,000 cap, keeping 7-10k. The outlines had
no budget (twelve files at forty rows each) and sat between the pins and the
budgeted excerpts, so the section-boundary cut dropped both.

These tests drive `render` with a `Brief` of that shape built in memory, because
the property is about arithmetic on the sections, not about the symbol map.
"""

from __future__ import annotations

import re

import pytest
from loregarden.models.domain.symbol_map_enums import Freshness
from loregarden.services.verified_locations.brief import Brief, Outline, Pin, SymbolReport
from loregarden.services.verified_locations.excerpts import Allocation, Excerpt
from loregarden.services.verified_locations.render import render

BLOCK = 16_000
FILES = 12


def _path(n: int) -> str:
    return f"server/loregarden/services/some_long_module_name_{n:02d}.py"


def _excerpt(n: int, chars: int) -> Excerpt:
    line = f"{n:02d}| " + "x" * 70
    lines = max(1, chars // (len(line) + 1))
    return Excerpt(
        path=_path(n),
        pinned_line=100,
        first_line=100,
        last_line=99 + lines,
        file_lines=900,
        body="\n".join(f"EXCERPT{n:02d} {line}" for _ in range(lines)),
    )


def _brief(*, excerpt_chars: int = 500, rows: int = 40) -> Brief:
    symbols = tuple(
        SymbolReport(
            name=f"symbol_{n:02d}",
            is_path=False,
            pins=(Pin(_path(n), 100),),
            unconfirmed=(),
            suggestions=(),
            test_files=(f"server/tests/test_module_{n:02d}.py",),
            test_files_found=1,
            usage_paths=(),
            usage_paths_found=0,
        )
        for n in range(FILES)
    )
    outlines = tuple(
        Outline(
            path=_path(n),
            rows=tuple(
                (10 * r, "function", f"loregarden.services.module_{n:02d}.function_name_{r:02d}")
                for r in range(rows)
            ),
            dropped=7,
        )
        for n in range(FILES)
    )
    return Brief(
        freshness=Freshness.MATCHES,
        files_behind=0,
        symbols=symbols,
        dropped_candidates=(),
        rejected_tokens=0,
        outlines=outlines,
        allocation=Allocation(
            excerpts=tuple(_excerpt(n, excerpt_chars) for n in range(FILES)), unreadable=()
        ),
        total_chars=9000,
        per_file_chars=4000,
        usage_searched=True,
    )


def _outline_rows(body: str) -> int:
    return len(re.findall(r"^\d+  function  \S+$", body, re.MULTILINE))


def test_the_production_shaped_brief_overflowed_before_the_fit():
    """The control: without the fit this brief is past the cap, so the tests
    below are about a body that would have been cut, not one that fit anyway."""
    body = render(_brief(), block_chars=500_000)

    assert len(body) > 2 * BLOCK
    assert _outline_rows(body) == FILES * 40


def test_outlines_give_way_so_every_pin_and_excerpt_reaches_the_agent():
    body = render(_brief(), block_chars=BLOCK)

    assert len(body) <= BLOCK, "a body over the cap is cut by titled_block"
    assert "dropped to the block cap" not in body
    for n in range(FILES):
        assert f"{_path(n)}:100" in body, f"pin {n} lost"
        assert f"EXCERPT{n:02d}" in body, f"excerpt {n} lost"
    shown = _outline_rows(body)
    assert 0 < shown < FILES * 40
    assert shown % FILES == 0, "every file keeps the same number of rows"


def test_each_shrunk_outline_says_how_many_rows_it_held_back():
    body = render(_brief(), block_chars=BLOCK)

    shown = _outline_rows(body) // FILES
    held = 40 - shown
    headers = re.findall(
        rf"^.* — 47 symbols, {shown} shown, 7 dropped by the 40-symbol cap, "
        rf"{held} held back to fit the {BLOCK}-char block$",
        body,
        re.MULTILINE,
    )
    assert len(headers) == FILES


def test_the_most_rows_that_fit_are_kept():
    """One more row per file must not fit, or the fit threw away room."""
    body = render(_brief(), block_chars=BLOCK)
    shown = _outline_rows(body) // FILES

    larger = render(_brief(), block_chars=len(body) + FILES * 70)
    assert _outline_rows(larger) // FILES > shown


def test_excerpts_go_lowest_ranked_first_once_no_outline_row_fits():
    body = render(_brief(excerpt_chars=1500), block_chars=BLOCK)

    assert len(body) <= BLOCK
    assert _outline_rows(body) == 0
    kept = [n for n in range(FILES) if f"EXCERPT{n:02d}" in body]
    assert kept == list(range(len(kept))), "the top-ranked excerpts are the ones kept"
    assert 0 < len(kept) < FILES
    held = [_path(n) for n in range(len(kept), FILES)]
    assert f"held back to fit the {BLOCK}-char block: {', '.join(held)}" in body


@pytest.mark.parametrize("cap", [600, 2_000])
def test_pins_alone_over_the_cap_are_left_for_titled_block_and_say_so(cap):
    """The fit never shrinks pins: past this point `titled_block` cuts, and the
    body's own notice names what went."""
    body = render(_brief(), block_chars=cap)

    assert len(body) > cap
    assert "dropped to the block cap" in body


def test_a_brief_that_fits_is_unchanged():
    small = _brief(excerpt_chars=200, rows=3)

    body = render(small, block_chars=BLOCK)

    assert "held back" not in body
    assert _outline_rows(body) == FILES * 3
