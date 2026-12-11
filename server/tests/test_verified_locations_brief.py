"""What the verified-locations brief contains: criteria 1-5, 7 and 12 of VL.

The block is a computed brief injected into an implementer's prompt. Every
assertion here is on the rendered body the adapter returns, because that body
is the whole product — an agent reads it and nothing else.

Two things are deliberately NOT asserted by prose match: the headings the
implementer chooses for each section, and the sentences around the figures the
spec pins. What is pinned verbatim is only what requirement VL states as a
literal: R7's two opening sentences, R2's unconfirmed-definition phrase, and
R5's `<line>  <kind>  <qualified_name>` outline shape.
"""

from __future__ import annotations

import re

import pytest
from loregarden.config import settings
from loregarden.models.domain.symbol_map_enums import SymbolKind
from loregarden.services.symbol_map import build_symbol_map
from tests.verified_locations_repos import (
    ALPHA,
    BETA,
    CAP_NAMES,
    GAMMA,
    HEADING,
    PRIOR_ART_HEADING,
    REJECTED_PATHS,
    TEST_BODY_TOKEN,
    TEST_FILES,
    WIDE_SYMBOL_COUNT,
    brief,
    build_verified_locations_context,
    ticket_and_run,
    token_chars,
)

pytest_plugins = ["tests.verified_locations_repos"]

#: R7, verbatim. Whitespace is normalised before the comparison so the
#: implementer may wrap the paragraph; the words and punctuation may not move.
HINT_FRAMING = (
    "These pins are starting points, not instructions. The correct layer for this "
    "change may be somewhere else entirely — a caller, a base class, a configuration "
    "site — and changing only the files pinned here is how a fix lands at the wrong "
    "layer."
)

#: R5's outline row: `<line>  <kind>  <qualified_name>`, two spaces between.
#: The kind is held to `SymbolKind`'s own values so an excerpt line can never
#: be miscounted as an outline row, and so "carries no outline" is a real
#: assertion rather than a hopeful one.
KINDS = "|".join(kind.value for kind in SymbolKind)
OUTLINE_ROW = re.compile(rf"^[ \t]*(\d+) {{2}}({KINDS}) {{2}}(\S+)[ \t]*$", re.MULTILINE)


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _pins(block: str, path: str) -> list[int]:
    """Every `path:line` pin the block carries for *path*."""
    return [int(m) for m in re.findall(rf"{re.escape(path)}:(\d+)", block)]


def _outline_rows(block: str, of_symbol: str) -> list[tuple[int, str, str]]:
    """The outline rows naming *of_symbol*'s family.

    Matched on a substring: `outline_for` hands back qualified names
    (`pkg.wide.wide_00`), so a prefix match would find nothing and every
    assertion built on it would be vacuous.
    """
    return [
        (int(line), kind, name)
        for line, kind, name in OUTLINE_ROW.findall(block)
        if of_symbol in name
    ]


@pytest.fixture(name="generous_block")
def generous_block_fixture(monkeypatch):
    """The outer block cap lifted, so these tests measure the excerpt budget.

    R6 has two budgets. The outer one is applied by `titled_block` at injection
    and is asserted in `test_verified_locations_prompt.py`; a test about the
    excerpt allocation that left it at its default would be measuring whichever
    bit it happens to cut.
    """
    monkeypatch.setattr(settings, "verified_locations_block_chars", 500_000)


@pytest.fixture(name="mapped")
def mapped_fixture(session, workspace, vl_repo):
    """A built symbol map for this checkout: `map_status().freshness` is MATCHES."""
    build_symbol_map(session, workspace.id, vl_repo)
    return vl_repo


def _budget(monkeypatch, *, total: int, per_file: int) -> None:
    monkeypatch.setattr(settings, "verified_locations_excerpt_total_chars", total)
    monkeypatch.setattr(settings, "verified_locations_excerpt_per_file_chars", per_file)


# --------------------------------------------------------------------------
# Criterion 12 / R7 — the hint framing.
# --------------------------------------------------------------------------


def test_the_heading_is_the_one_the_spec_names():
    assert HEADING == "## Verified locations (computed, not asserted)"


def test_the_block_opens_with_the_two_verbatim_hint_sentences(session, workspace, vl_repo):
    """Criterion 12. Asserted as a literal, and asserted to come FIRST.

    The milestone's parent names the failure this guards: autodev-studio's
    headline result was a *narrower* fix than its baseline's, and pins read as a
    directive are why. A brief that carries this paragraph at the bottom, after
    twelve pins, has already been read as a directive.
    """
    body = brief(session, workspace, vl_repo, description="Change `alpha_handler`.")

    assert _flat(body).startswith(_flat(HINT_FRAMING))


# --------------------------------------------------------------------------
# Criterion 1 / R1 — pins, and their order.
# --------------------------------------------------------------------------


def test_a_resolved_symbol_gets_a_definition_pin_at_its_real_line(session, workspace, mapped):
    """Criterion 1. One `path:line` per resolved symbol, and the line is right."""
    body = brief(session, workspace, mapped, description="Change `alpha_handler`.")

    expected = (mapped / ALPHA).read_text().splitlines().index("def alpha_handler():") + 1
    assert expected in _pins(body, ALPHA), _pins(body, ALPHA)


def test_candidates_are_taken_from_the_title_the_description_and_the_criteria(
    session, workspace, mapped, generous_block
):
    """Criterion 1 with R1's source text. A brief that reads only the
    description still pins one of the three and looks healthy."""
    body = brief(
        session,
        workspace,
        mapped,
        title="Rework `alpha_handler`",
        description="And `beta_handler` with it.",
        criteria=("`gamma_handler` keeps working.",),
    )

    assert _pins(body, ALPHA) and _pins(body, BETA) and _pins(body, GAMMA)


def test_pins_are_ordered_by_definition_count_then_first_appearance(
    session, workspace, mapped, generous_block
):
    """Criterion 1's rank order, with text order deliberately against it.

    `multi_sited` is named first and has two definition sites, so it must rank
    last; `solo_late` is named before `solo_early`, so it must rank first. A
    brief that simply emitted candidates in the order it found them passes any
    test whose text order already matches the ranking.
    """
    body = brief(
        session,
        workspace,
        mapped,
        description="Touch `multi_sited`, then `solo_late`, then `solo_early`.",
    )

    order = [body.index(name) for name in ("solo_late", "solo_early", "multi_sited")]
    assert order == sorted(order)


def test_a_prompt_for_a_symbol_with_two_definition_sites_pins_both(
    session, workspace, mapped, generous_block
):
    """A pin per definition site. Collapsing to the first site is the quiet
    version of sending the implementer to the wrong one of two."""
    body = brief(session, workspace, mapped, description="Touch `multi_sited`.")

    assert _pins(body, "pkg/multi_a.py") and _pins(body, "pkg/multi_b.py")


# --------------------------------------------------------------------------
# Criterion 2 / R1 — rejections, the cap, and unresolved names.
# --------------------------------------------------------------------------


def test_the_prior_art_section_and_everything_after_it_is_cut(
    session, workspace, mapped, generous_block
):
    """Criterion 2. Measured basis: that boilerplate makes three MCP tool names
    the most frequent backticked tokens in the whole corpus."""
    body = brief(
        session,
        workspace,
        mapped,
        description=(
            "Change `alpha_handler`.\n\n"
            f"{PRIOR_ART_HEADING}, 2026-10-14\n\n"
            "Read it with `prior_art_symbol` and `beta_handler`.\n"
        ),
    )

    assert _pins(body, ALPHA)
    assert REJECTED_PATHS["prior-art section cut"] not in body
    assert BETA not in body, "a symbol named only below the cut must not be pinned"


@pytest.mark.parametrize(
    ("rule", "token"),
    [
        ("loregarden_ prefix", "loregarden_read_artifact"),
        ("stopword set", "finding"),
        ("stopword set", "work"),
        ("stopword set", "filter"),
        ("under three characters", "ab"),
    ],
)
def test_a_rejected_candidate_pins_nothing(session, workspace, mapped, rule, token):
    """Criterion 2, one rule per case, each with a file only a failed rejection
    could reach: every one of these tokens has a real definition in the tree."""
    body = brief(session, workspace, mapped, description=f"Change `{token}` and `alpha_handler`.")

    assert _pins(body, ALPHA), "the control candidate must still resolve"
    assert REJECTED_PATHS[rule] not in body


def test_a_token_matching_a_candidate_paths_own_name_is_not_a_second_candidate(
    session, workspace, mapped
):
    """Criterion 2's basename rule, under the only reading that does anything.

    Read literally ("equal to the basename of a candidate path") the rule is
    vacuous: a basename carries its extension, and no token matching
    `[A-Za-z_][A-Za-z0-9_]*` can equal `dup_stem.py`. The rule's stated reason —
    "the path already carries it" — only holds for the stem, so that is what is
    asserted: the path is pinned, and the bare token does not pin it a second
    time. Reported to spec as an ambiguity.
    """
    body = brief(session, workspace, mapped, description="Change `pkg/dup_stem.py` and `dup_stem`.")

    assert len(_pins(body, REJECTED_PATHS["path basename"])) == 1


def test_survivors_are_capped_at_twelve(session, workspace, mapped, generous_block):
    """Criterion 2's cap, which covers the measured p90 of 11. Fifteen names,
    each resolving, each in a file of its own so the survivors can be counted."""
    named = " ".join(f"`{name}`" for name in CAP_NAMES)
    body = brief(session, workspace, mapped, description=f"Change {named}.")

    pinned = {name for name in CAP_NAMES if _pins(body, f"pkg/{name}.py")}
    assert len(pinned) == 12


def test_an_unresolved_name_is_listed_with_its_suggestions_not_dropped(session, workspace, mapped):
    """Criterion 2's second half. Dropping it silently is indistinguishable
    from the symbol having been found, which is the defect this brief exists to
    avoid one layer up."""
    body = brief(session, workspace, mapped, description="Change `alpha_handlr`.")

    assert "alpha_handlr" in body
    assert "alpha_handler" in body, "suggest_names knows the real name; the brief must say it"


def test_an_unresolved_name_is_listed_even_with_no_map_to_suggest_from(session, workspace, vl_repo):
    """The same, in grep-only mode, where `suggest_names` has no partition to
    read. Having no alternatives to offer is not a reason to say nothing."""
    body = brief(session, workspace, vl_repo, description="Change `zzz_absent_symbol`.")

    assert "zzz_absent_symbol" in body


# --------------------------------------------------------------------------
# Criterion 3 / R5 — outlines.
# --------------------------------------------------------------------------


def test_each_pinned_file_carries_an_outline_in_the_pinned_row_shape(session, workspace, mapped):
    """Criterion 3. The row shape is pinned because it is what the implementer
    reads; a free-form outline is a different artifact."""
    body = brief(session, workspace, mapped, description="Change `wide_00`.")

    rows = _outline_rows(body, "wide_")
    assert rows, "pkg/wide.py is pinned, so its outline must be present"
    assert rows == sorted(rows, key=lambda row: row[0]), "one line per symbol, in line order"
    # R5 says `<qualified_name>`, and `outline_for` returns one
    # (`pkg.wide.wide_00`). Rendering the bare `name` loses which class or
    # module a method belongs to, which is the half of a row that locates it.
    assert any("." in name for _, _, name in rows), rows[:3]


def test_an_outline_past_forty_symbols_is_cut_and_says_how_many_it_dropped(
    session, workspace, mapped
):
    """Criterion 3's cap. The count is the part that matters: a silent cut at
    forty tells the implementer the file has forty symbols."""
    body = brief(session, workspace, mapped, description="Change `wide_00`.")

    rows = _outline_rows(body, "wide_")
    dropped = WIDE_SYMBOL_COUNT - 40
    assert len(rows) == 40
    assert re.search(rf"{dropped}\D{{0,60}}(dropped|more|not shown|omitted)", body, re.I)


# --------------------------------------------------------------------------
# Criterion 4 / R6 — excerpts and their budget.
# --------------------------------------------------------------------------


def test_each_pinned_file_is_excerpted_around_its_pinned_line(session, workspace, mapped):
    """Criterion 4 with A4: the window is centred on the pinned line, so the
    definition itself has to be inside it."""
    body = brief(session, workspace, mapped, description="Change `alpha_handler`.")

    assert "def alpha_handler():" in body
    assert "ALPHAFILL" in body, "the window shows the lines around the pin, not the pin alone"


def test_the_excerpt_budget_is_shared_round_robin_so_one_file_cannot_take_it_all(
    session, workspace, mapped, monkeypatch, generous_block
):
    """Criterion 4. Three files of ~7,400 chars each against a 1,500-char total:
    an allocator that walked the files in order would spend everything on the
    first, and every per-file assertion would still pass."""
    _budget(monkeypatch, total=1500, per_file=4000)

    body = brief(
        session,
        workspace,
        mapped,
        description="Change `alpha_handler`, `beta_handler` and `gamma_handler`.",
    )

    spent = {token: token_chars(body, token) for token in ("ALPHAFILL", "BETAFILL", "GAMMAFILL")}
    assert all(chars > 0 for chars in spent.values()), spent
    assert sum(spent.values()) <= 1500 + 3 * 61


def test_no_file_exceeds_the_per_file_character_budget(
    session, workspace, mapped, monkeypatch, generous_block
):
    """Criterion 4's per-file cap, with the total left wide enough that only the
    per-file cap can bite."""
    _budget(monkeypatch, total=9000, per_file=1200)

    body = brief(
        session,
        workspace,
        mapped,
        description="Change `alpha_handler`, `beta_handler` and `gamma_handler`.",
    )

    for token in ("ALPHAFILL", "BETAFILL", "GAMMAFILL"):
        assert token_chars(body, token) <= 1200 + 61, token


def test_the_defaults_hold_both_excerpt_budgets(session, workspace, mapped, generous_block):
    """A5's defaults, exercised rather than only declared: three files larger
    than the total, read with nothing overridden."""
    body = brief(
        session,
        workspace,
        mapped,
        description="Change `alpha_handler`, `beta_handler` and `gamma_handler`.",
    )

    spent = {token: token_chars(body, token) for token in ("ALPHAFILL", "BETAFILL", "GAMMAFILL")}
    assert all(0 < chars <= 4000 + 61 for chars in spent.values()), spent
    assert sum(spent.values()) <= 9000 + 3 * 61


def test_the_block_states_its_excerpt_budget_and_what_it_dropped(
    session, workspace, mapped, monkeypatch, generous_block
):
    """Criterion 5's second half. The cut is reported in the agent's own text:
    a figure only a log carries is a figure the agent cannot act on."""
    _budget(monkeypatch, total=1500, per_file=600)

    body = brief(
        session,
        workspace,
        mapped,
        description="Change `alpha_handler`, `beta_handler` and `gamma_handler`.",
    )

    assert re.search(r"1[,_ ]?500", body), "the brief states the budget it was given"
    assert re.search(r"(dropped|truncat|cut|not shown|omitted)", body, re.I)


# --------------------------------------------------------------------------
# Criterion 7 / R4 — test files.
# --------------------------------------------------------------------------


def test_the_existing_test_files_for_a_pinned_symbol_are_listed(session, workspace, mapped):
    """Criterion 7, with all six of R4's path shapes present in the tree."""
    body = brief(session, workspace, mapped, description="Change `alpha_handler`.")

    assert sum(path in body for path in TEST_FILES) >= 1
    assert re.search(r"extend", body, re.I), "R4: the wording points at extending these"


def test_at_most_five_test_files_are_listed_for_one_symbol(session, workspace, mapped):
    """Criterion 7's cap. Six files in the tree reference `alpha_handler`."""
    body = brief(session, workspace, mapped, description="Change `alpha_handler`.")

    assert sum(path in body for path in TEST_FILES) <= 5


def test_test_files_are_names_only_and_spend_none_of_the_excerpt_budget(session, workspace, mapped):
    """Criterion 7. Every fixture test file carries a token that appears nowhere
    else, so an excerpted test body is visible from outside."""
    body = brief(session, workspace, mapped, description="Change `alpha_handler`.")

    assert any(path in body for path in TEST_FILES), (
        "nothing was listed, so the absence below proves nothing"
    )
    assert TEST_BODY_TOKEN not in body


# --------------------------------------------------------------------------
# Determinism.
# --------------------------------------------------------------------------


def test_the_same_ticket_and_tree_produce_the_same_block(session, workspace, mapped):
    """Same input, same result: the rank order R1 specifies is total, and a
    brief that reorders between two runs of one stage is not a brief anyone can
    reason about."""
    ticket, run = ticket_and_run(
        session, workspace, description="Change `alpha_handler` and `beta_handler`."
    )

    first = build_verified_locations_context(session, ticket, workspace, mapped, run)
    second = build_verified_locations_context(session, ticket, workspace, mapped, run)

    assert _pins(first, ALPHA), "an empty block is trivially reproducible"
    assert first == second


def test_git_seam_imports_run_git_from_its_current_module_path():
    """services/git_* moved into services/git/ (#1285); git_seam.py still
    imports the pre-move path and the whole server fails to boot on import."""
    import loregarden.services.git.git_subprocess as git_subprocess_module
    import loregarden.services.verified_locations.git_seam as git_seam

    assert git_seam.run_git is git_subprocess_module.run_git


# --------------------------------------------------------------------------
# Security — a backticked path is ticket text, not a path this brief may read.
# --------------------------------------------------------------------------


@pytest.fixture(name="outside_secret")
def outside_secret_fixture(tmp_path):
    """A file with a readable extension that sits OUTSIDE the checkout.

    Built in a fixture, not a test body, so a setup failure cannot wear the
    shape of a passing security assertion. `vl_repo` is `tmp_path / "vl"`, so
    `tmp_path` is one level above the repository root.
    """
    secret = tmp_path / "outside_secret.py"
    secret.write_text('TOKEN = "vl-outside-the-checkout-7f3a"\n', encoding="utf-8")
    return secret


def test_a_backticked_path_outside_the_checkout_is_neither_pinned_nor_read(
    session, workspace, mapped, outside_secret, generous_block
):
    """A ticket's text is untrusted input. `_PATH` admits `.` and `/`, so
    `../outside_secret.py` and `/abs/path.py` are both valid path candidates,
    and `_resolve` pins any candidate for which `(repo_root / name).is_file()`
    is true — which `pathlib` answers for an absolute path by discarding
    `repo_root` entirely. `excerpts.allocate` then reads the file and the
    brief carries its contents into the implementer's prompt.
    """
    body = brief(
        session,
        workspace,
        mapped,
        description=(
            f"Change `alpha_handler`, see `../{outside_secret.name}` and `{outside_secret}`."
        ),
    )

    assert _pins(body, ALPHA), "an empty brief would make the assertions below vacuous"
    assert "vl-outside-the-checkout-7f3a" not in body, (
        "the contents of a file outside the checkout reached the prompt"
    )
    assert not _pins(body, f"../{outside_secret.name}")
    assert not _pins(body, str(outside_secret))
