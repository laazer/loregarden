"""The break pass: assertions that kill a mutation the rest of the suite lets live.

Every test here names the weakness it exposes. Each one was found by taking an
assertion the first pass made and asking what the smallest wrong implementation
that still satisfies it would be:

- "at least one test file is listed" survives listing exactly one of six;
- "all three files got some excerpt" survives allocating in any order at all;
- "the pinned file has an outline" survives an outline built for the first
  pinned file only;
- "the block names the symbol map as a source" survives a brief whose
  definitions all came from grep and whose prose says otherwise;
- "`*.md` appears in the grep's argv" survives a pathspec that *includes* it;
- "no noise path reaches the block" survives an exclusion applied to the grep
  alone, while the symbol map's own rows walk the same noise in by the map door.

Nothing here changes expected behaviour. Where a rule of requirement VL turned
out to be unreachable as written, it is recorded in the stage artifact rather
than asserted.
"""

from __future__ import annotations

import re

import pytest
from loregarden.config import settings
from loregarden.models.domain.symbol_map_enums import Freshness, SymbolKind
from loregarden.services.symbol_map import build_symbol_map, map_status
from tests.verified_locations_repos import (
    ALPHA,
    ASSIGNED,
    ASSIGNED_SYMBOL,
    BETA,
    BETA_TEST_FILE,
    GAMMA,
    NOISE_PATHS,
    SUBSTRING_PATH,
    SUBSTRING_SYMBOL,
    TEST_FILES,
    brief,
)

pytest_plugins = ["tests.verified_locations_repos"]

#: One rendered excerpt line of a fixture file: six-wide number, `| `, and the
#: 60-character filler. The allocator's unit, so a budget that admits exactly
#: one of these is how "which file went first" becomes observable.
EXCERPT_LINE_CHARS = 6 + 2 + 60 + 1

OUTLINE_ROW = re.compile(
    rf"^[ \t]*\d+ {{2}}({'|'.join(kind.value for kind in SymbolKind)}) {{2}}(\S+)[ \t]*$",
    re.MULTILINE,
)


@pytest.fixture(name="mapped")
def mapped_fixture(session, workspace, vl_repo):
    build_symbol_map(session, workspace.id, vl_repo)
    assert map_status(session, workspace.id, vl_repo).freshness is Freshness.MATCHES
    return vl_repo


@pytest.fixture(name="generous_block")
def generous_block_fixture(monkeypatch):
    monkeypatch.setattr(settings, "verified_locations_block_chars", 500_000)


def _symbol_section(block: str, name: str) -> str:
    """The lines the block spends on *name*, up to the next symbol's own line.

    Needed because R4 says test files are listed PER PINNED SYMBOL: an
    assertion over the whole block cannot tell a per-symbol list from one pooled
    list printed under whichever symbol came first.
    """
    lines = block.splitlines()
    starts = [i for i, line in enumerate(lines) if re.match(r"^- `[^`]+` — ", line)]
    for index, start in enumerate(starts):
        if re.match(rf"^- `{re.escape(name)}` — ", lines[start]):
            end = starts[index + 1] if index + 1 < len(starts) else len(lines)
            return "\n".join(lines[start:end])
    raise AssertionError(f"the block never names `{name}`:\n{block}")


# --------------------------------------------------------------------------
# Criterion 7 / R4 — the cap is a cap, and the list is per symbol.
# --------------------------------------------------------------------------


def test_the_test_file_list_is_filled_to_the_cap_and_says_what_it_held_back(
    session, workspace, mapped
):
    """Weakness: `>= 1 and <= 5` is satisfied by listing exactly one of six.

    Six files in the tree reference `alpha_handler`, so the cap is the binding
    constraint and the list must be five long — and must say that a sixth
    exists, or the implementer reads five as the whole set.
    """
    body = brief(session, workspace, mapped, description="Change `alpha_handler`.")

    listed = [path for path in TEST_FILES if path in body]
    assert len(listed) == 5, listed
    assert re.search(r"\b1\b[^\n]{0,60}(more|cap)", body), (
        "five of six were listed and the sixth was not accounted for"
    )


def test_each_symbol_lists_its_own_test_files_and_not_another_symbols(
    session, workspace, mapped, generous_block
):
    """Weakness: one pooled list, printed under every symbol, passes every
    assertion the first pass makes about one symbol in isolation."""
    body = brief(
        session,
        workspace,
        mapped,
        description="Change `alpha_handler` and `beta_handler`.",
    )

    alpha = _symbol_section(body, "alpha_handler")
    beta = _symbol_section(body, "beta_handler")

    assert BETA_TEST_FILE in beta, beta
    assert BETA_TEST_FILE not in alpha, alpha
    assert any(path in alpha for path in TEST_FILES), alpha
    assert not any(path in beta for path in TEST_FILES), beta


# --------------------------------------------------------------------------
# Criterion 3 / R5 — an outline for EACH pinned file.
# --------------------------------------------------------------------------


def test_every_pinned_file_carries_its_own_outline_not_only_the_first(
    session, workspace, mapped, generous_block
):
    """Weakness: criterion 3 says "each pinned file", and a test that pins one
    file cannot tell `for path in pinned` from `pinned[0]`."""
    body = brief(
        session,
        workspace,
        mapped,
        description="Change `alpha_handler`, `beta_handler` and `gamma_handler`.",
    )

    named = {name for _, name in OUTLINE_ROW.findall(body)}
    for symbol in ("alpha_handler", "beta_handler", "gamma_handler"):
        assert any(symbol in name for name in named), f"no outline row for {symbol}: {named}"


# --------------------------------------------------------------------------
# Criterion 4 / R6 — round-robin IN RANK ORDER.
# --------------------------------------------------------------------------


def test_when_the_budget_fits_one_line_it_goes_to_the_top_ranked_file(
    session, workspace, mapped, monkeypatch, generous_block
):
    """Weakness: "every file got some excerpt" is satisfied by walking the
    pinned files in any order — alphabetical, dict order, reversed. R6 says
    round-robin *in rank order*, and the only way to see the order from outside
    is a budget that cannot reach the second file.

    The three names are written in reverse rank order on purpose: `gamma_handler`
    is named first, so it ranks first, and a brief that started from `alpha.py`
    because the path sorts first would spend the line there.

    The one-line budget is MEASURED off a generous run rather than computed from
    the fixture's own line width: the rendered width of an excerpt line is the
    implementation's choice, and a hand-computed figure would make this test a
    test of that choice. Measured here it holds whatever prefix is rendered.
    """
    named = "Change `gamma_handler`, then `beta_handler`, then `alpha_handler`."

    generous = brief(session, workspace, mapped, description=named, external_id="vl-rank-wide")
    rendered = [line for line in generous.splitlines() if "def gamma_handler():" in line]
    assert len(rendered) == 1, rendered
    one_line = len(rendered[0]) + 1

    monkeypatch.setattr(settings, "verified_locations_excerpt_total_chars", one_line)
    monkeypatch.setattr(settings, "verified_locations_excerpt_per_file_chars", 4000)
    body = brief(session, workspace, mapped, description=named, external_id="vl-rank-thin")

    assert "def gamma_handler():" in body, "the top-ranked file got no excerpt at all"
    assert "def beta_handler():" not in body
    assert "def alpha_handler():" not in body


# --------------------------------------------------------------------------
# Criterion 1 / R1 — resolved candidates rank before unresolved ones.
# --------------------------------------------------------------------------


def test_an_unresolved_name_ranks_after_every_resolved_one(session, workspace, mapped):
    """Weakness: the first pass asserts the definition-count and first-appearance
    tie-breaks, both of which a sort on first appearance alone satisfies when the
    text order happens to agree. R1's FIRST key is "resolves to a definition",
    and an unresolved name named first is the case that separates them."""
    body = brief(
        session,
        workspace,
        mapped,
        description="Change `zzz_absent_symbol`, then `alpha_handler`.",
    )

    assert body.index("alpha_handler") < body.index("zzz_absent_symbol"), body


# --------------------------------------------------------------------------
# Criterion 11 / R3 — the pathspec excludes, and it excludes both doors.
# --------------------------------------------------------------------------


def test_the_pathspec_arguments_exclude_rather_than_select(session, workspace, vl_repo, git_spy):
    """Weakness: asserting `"*.md" in " ".join(argv)` passes for a pathspec that
    *selects* documentation. The exclusion has to be git's own exclude form, so
    this asserts the magic prefix is attached to each glob and tree."""
    brief(session, workspace, vl_repo, description="Change `alpha_handler`.")

    assert git_spy.greps, "no grep was run"
    for call in git_spy.greps:
        specs = call.args[call.args.index("--") + 1 :]
        assert specs, call.args
        for spec in specs:
            assert spec.startswith((":(exclude)", ":!", ":^")), (
                f"{spec} selects paths instead of excluding them: {call.args}"
            )


def test_the_map_door_refuses_the_same_noise_the_grep_door_does(session, workspace, mapped):
    """Weakness: R3's exclusions asserted only in grep-only mode. In MATCHES
    mode definitions come from the symbol map, which never goes through git, and
    `node_modules/alpha_pkg/index.ts` really does define `alpha_handler` — so a
    pathspec is no protection there, and the noise pin arrives with an outline
    and an excerpt attached."""
    body = brief(session, workspace, mapped, description="Change `alpha_handler`.")

    assert f"{ALPHA}:" in body, "the control pin is missing, so the absence below proves nothing"
    assert [path for path in NOISE_PATHS if path in body] == []


# --------------------------------------------------------------------------
# Criterion 9 / R2 — MATCHES really reads the map.
# --------------------------------------------------------------------------


def test_a_definition_only_the_map_can_see_is_pinned_under_matches(session, workspace, mapped):
    """Weakness: criterion 9's MATCHES arm is asserted by the brief naming the
    map as a source, which is prose. A brief that ran the anchored grep in both
    modes and printed "from the symbol map" passes it.

    `assigned_handler` is a module-level assignment: `python_ast` records it as
    a `CONSTANT`, and R2's anchored predicate matches `def`/`class` only. A pin
    for it can have come from the map and from nowhere else.
    """
    body = brief(session, workspace, mapped, description=f"Change `{ASSIGNED_SYMBOL}`.")

    assert f"{ASSIGNED}:1" in body, body


def test_grep_only_mode_does_not_invent_a_pin_the_predicate_cannot_see(session, workspace, vl_repo):
    """The other half: in grep-only mode the same symbol has no anchored
    definition, so it must be reported as unpinned rather than guessed at from a
    bare text hit. A usage is not a definition."""
    body = brief(session, workspace, vl_repo, description=f"Change `{ASSIGNED_SYMBOL}`.")

    assert ASSIGNED_SYMBOL in body
    assert f"{ASSIGNED}:1" not in body, "a text hit became a definition pin"


# --------------------------------------------------------------------------
# Whole-word matching.
# --------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["mapped", "grep_only"])
def test_a_longer_identifier_containing_the_candidate_is_never_pinned(
    session, workspace, vl_repo, mode, request
):
    """Weakness: `-F` without `-w` matches `alpha_handler_v2` for
    `alpha_handler`, and a brief that pins it sends the implementer to a file
    the ticket never named. Checked in both modes: the usage grep and the
    anchored predicate are two different invocations and only one carries `-w`."""
    if mode == "mapped":
        request.getfixturevalue("mapped")

    body = brief(session, workspace, vl_repo, description="Change `alpha_handler`.")

    assert f"{ALPHA}:" in body, "the control pin is missing"
    assert SUBSTRING_PATH not in body, f"{SUBSTRING_SYMBOL} was matched as {ALPHA}'s symbol"


# --------------------------------------------------------------------------
# Criterion 5 / R6 — the block states the budget it was GIVEN.
# --------------------------------------------------------------------------


def test_the_block_states_the_block_budget_it_was_given_not_the_default(
    session, workspace, mapped, monkeypatch
):
    """Weakness: the first pass asserts the excerpt total appears in the text,
    which a hardcoded sentence quoting A5's defaults satisfies on every run
    where the defaults are in force. Criterion 5 is about the block cap, and a
    figure that does not follow the setting is a figure the implementer cannot
    trust."""
    monkeypatch.setattr(settings, "verified_locations_block_chars", 31_337)

    body = brief(session, workspace, mapped, description="Change `alpha_handler`.")

    assert re.search(r"31[,_ ]?337", body), body
    assert "16000" not in body and "16,000" not in body


def test_the_excerpt_totals_in_the_text_follow_the_settings(
    session, workspace, mapped, monkeypatch, generous_block
):
    """The same weakness for R6's two excerpt figures."""
    monkeypatch.setattr(settings, "verified_locations_excerpt_total_chars", 2222)
    monkeypatch.setattr(settings, "verified_locations_excerpt_per_file_chars", 777)

    body = brief(session, workspace, mapped, description="Change `alpha_handler`.")

    assert "2222" in body or "2,222" in body, body
    assert "777" in body, body


# --------------------------------------------------------------------------
# Determinism under a reordering that must not matter.
# --------------------------------------------------------------------------


def test_two_tickets_naming_the_same_symbols_in_the_same_order_agree(
    session, workspace, mapped, generous_block
):
    """Weakness: the first pass's determinism test calls the adapter twice with
    one ticket, so anything cached on the ticket or the run satisfies it. These
    are two different tickets with the same text."""
    text = "Change `alpha_handler`, `beta_handler` and `gamma_handler`."

    first = brief(session, workspace, mapped, description=text, external_id="vl-det-a")
    second = brief(session, workspace, mapped, description=text, external_id="vl-det-b")

    assert f"{BETA}:" in first and f"{GAMMA}:" in first
    assert first == second
