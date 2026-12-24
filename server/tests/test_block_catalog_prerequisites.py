"""C12: an entry whose prerequisites are missing is SKIPPED, with the behaviour stated.

Three outcomes have to stay apart here, and two of them are the ones a criterion
can be satisfied by accident:

- **resolved** — the entry applies;
- **skipped** — the entry exists and this context cannot use it, which is a
  real answer and must carry its reason;
- **unresolved** — the catalog has no such block at all, which is C11's hold.

The criterion forbids the two cheap readings — "not an error and not a silent
empty" — so every test states which of them it kills. A skip that is not
reported IS the silent empty: the caller sees a shorter set and no reason, and
the next agent concludes the block does not exist.
"""

from __future__ import annotations

import inspect
import re

import pytest
from block_catalog_fixtures import catalog_module, standard_kit, symbol

#: The fixture kit's one entry with a declared prerequisite
#: (`@requires ThemeProvider` on src/components/SplitPane.tsx).
GATED = "SplitPane"
GATED_PREREQUISITE = "ThemeProvider"
UNGATED = "ConfirmDialog"


def _resolve(names, entries, *, provided):
    return symbol(catalog_module(), "resolve_components", "R5")(names, entries, provided=provided)


def _entries(tmp_path):
    """The fixture kit's entries.

    A plain helper, not a pytest fixture: resolving the not-yet-written package
    inside a fixture turns every red-phase failure into an ERROR AT SETUP, which
    pytest reports without the assertion that names the requirement. The red
    phase has to read as "this behaviour is missing", not as "this suite is
    broken".
    """
    build = symbol(catalog_module(), "build_catalog", "R1")
    return build(standard_kit(tmp_path))


def _names(items) -> list[str]:
    return [getattr(item, "name", item) for item in items]


# ---- C12: the entry is absent from the set and present in the skips ------------------


def test_an_entry_whose_prerequisite_is_missing_is_skipped_with_its_reason(tmp_path):
    """C12, first clause, all three halves in one assertion set.

    KILLS the silent filter: `[e for e in entries if satisfied(e)]`. That line
    returns a correct-looking resolved set, raises nothing, and reports nothing
    — so a caller cannot tell "this context cannot use SplitPane" from "there is
    no SplitPane". The second reading is how the 41st modal gets written.
    """
    entries = _entries(tmp_path)
    resolution = _resolve([UNGATED, GATED], entries, provided=frozenset())

    assert GATED not in _names(resolution.resolved), (
        f"{GATED} needs {GATED_PREREQUISITE}, which this context does not provide"
    )
    skipped = {skip.name: skip.reason for skip in resolution.skipped}
    assert GATED in skipped, (
        f"{GATED} was dropped without a skip record; the resolved set got shorter and "
        f"nothing says why. skips={skipped}"
    )
    assert GATED_PREREQUISITE in skipped[GATED], (
        f"the skip must name the prerequisite that is missing; got {skipped[GATED]!r}"
    )


def test_the_entry_that_needs_nothing_is_still_resolved_beside_the_skip(tmp_path):
    """C12 — a skip is about ONE entry, not about the call.

    KILLS: an implementation that treats an unsatisfiable prerequisite as a
    failure of the whole resolution and returns an empty set. "Not a silent
    empty" means the answer still carries every entry that did apply.
    """
    entries = _entries(tmp_path)
    resolution = _resolve([UNGATED, GATED], entries, provided=frozenset())

    assert UNGATED in _names(resolution.resolved), (
        "one entry's missing prerequisite emptied the whole resolved set"
    )


def test_the_same_resolution_with_the_prerequisite_satisfied_returns_the_entry(tmp_path):
    """C12, second clause — "returns the entry with no skip".

    KILLS a constant in either direction: an implementation that always skips
    the gated entry, and one that never does. Neither of the two tests above
    catches those alone; comparing the two contexts is what catches both.
    """
    entries = _entries(tmp_path)
    resolution = _resolve([UNGATED, GATED], entries, provided=frozenset({GATED_PREREQUISITE}))

    assert GATED in _names(resolution.resolved), (
        f"{GATED_PREREQUISITE} is provided, so {GATED} applies"
    )
    assert resolution.skipped == () or _names(resolution.skipped) == [], (
        f"nothing is missing, so nothing is skipped; got {_names(resolution.skipped)}"
    )


def test_a_missing_prerequisite_raises_nothing(tmp_path):
    """C12, third clause — "not an error".

    KILLS: `raise ValueError(f"{name} needs {prereq}")`. An exception here
    reaches `missing_ux_answers` and becomes a hold on a design output that did
    nothing wrong — the surface simply does not have a provider that one
    candidate block wanted.
    """
    entries = _entries(tmp_path)
    resolution = _resolve([GATED], entries, provided=frozenset())

    assert resolution is not None
    assert _names(resolution.resolved) == []
    assert _names(resolution.skipped) == [GATED]


def test_a_skip_is_not_the_same_answer_as_an_unresolvable_name(tmp_path):
    """C12 against C11 — the two must not collapse into each other.

    A block that exists and cannot be used here, and a block that does not exist
    at all, lead to different acts: use something else, versus build it. An
    implementation that puts both in `skipped` (or both in `unresolved`) tells
    the agent to do the wrong one.
    """
    entries = _entries(tmp_path)
    resolution = _resolve([GATED, "NoSuchBlockAnywhere"], entries, provided=frozenset())

    assert _names(resolution.skipped) == [GATED]
    assert list(resolution.unresolved) == ["NoSuchBlockAnywhere"], (
        f"a name the catalog has no entry for is unresolved, not skipped; "
        f"skips={_names(resolution.skipped)} unresolved={list(resolution.unresolved)}"
    )


def test_an_entry_needing_several_prerequisites_names_the_ones_that_are_missing(tmp_path):
    """C12 — the reason has to be actionable, which means naming what to add.

    KILLS: a reason that names the first missing prerequisite only, or that
    names all declared ones including the satisfied ones. An operator reading
    "needs ThemeProvider, QueryProvider" when ThemeProvider is already there
    looks in the wrong place.
    """
    from block_catalog_fixtures import write_kit

    build = symbol(catalog_module(), "build_catalog", "R1")
    root = write_kit(
        tmp_path / "multi",
        modules={
            "src/index.ts": "export * from './grid';\n",
            "src/grid.tsx": (
                "/**\n * A data grid.\n *\n"
                " * @requires ThemeProvider\n"
                " * @requires QueryProvider\n */\n"
                "export function DataGrid() { return null; }\n"
            ),
        },
    )
    entries = build(root)

    resolution = _resolve(["DataGrid"], entries, provided=frozenset({"ThemeProvider"}))

    [skip] = resolution.skipped
    assert "QueryProvider" in skip.reason, f"the missing one must be named; got {skip.reason!r}"
    assert "ThemeProvider" not in skip.reason, (
        f"ThemeProvider is provided and must not be named as missing; got {skip.reason!r}"
    )


def test_an_entry_declaring_no_prerequisites_is_never_skipped(tmp_path):
    """C12's default, and the one that decides whether this feature is usable.

    KILLS: an implementation whose `provided` set is consulted for every entry,
    so an entry declaring nothing is compared against an empty context and
    skipped. 84 of the real kit's 99 modules declare no `@requires` at all; that
    bug silences almost the whole catalog while every test above still passes.
    """
    entries = _entries(tmp_path)
    resolution = _resolve([UNGATED, "Thing", "ColourPicker"], entries, provided=frozenset())

    assert set(_names(resolution.resolved)) == {UNGATED, "Thing", "ColourPicker"}
    assert _names(resolution.skipped) == []


def test_resolution_is_deterministic_and_preserves_the_order_it_was_asked_in(tmp_path):
    """A set-backed resolver answers in a different order each run, which makes the
    hold's message in C11 unstable and the diff of a recorded decision noise.
    """
    entries = _entries(tmp_path)
    first = _resolve([GATED, UNGATED, "Thing"], entries, provided=frozenset())
    second = _resolve([GATED, UNGATED, "Thing"], entries, provided=frozenset())

    assert _names(first.resolved) == _names(second.resolved)
    assert _names(first.resolved) == [UNGATED, "Thing"], (
        f"the resolved set must follow the order it was asked in; got {_names(first.resolved)}"
    )


@pytest.mark.parametrize("names", [[], [""], ["   "]], ids=["empty", "blank", "whitespace"])
def test_an_empty_or_blank_ask_resolves_to_nothing_without_raising(tmp_path, names):
    """Boundary: `standard_components` defaults to `[]`, and free text can hold a
    blank entry. Neither is an error, and neither is a skip.
    """
    entries = _entries(tmp_path)
    resolution = _resolve(names, entries, provided=frozenset())

    assert _names(resolution.resolved) == []
    assert _names(resolution.skipped) == []


def test_an_empty_catalog_makes_every_name_unresolved_and_skips_nothing():
    """Boundary: the catalog read fine and holds nothing.

    Distinct from C7's unreadable cases, which never reach the resolver. Pins
    that an empty corpus is not reported as a prerequisite problem.
    """
    resolution = _resolve([UNGATED], [], provided=frozenset())

    assert list(resolution.unresolved) == [UNGATED]
    assert _names(resolution.skipped) == []


# ---- C12: the reason is also recorded in a comment beside the code --------------------


def test_the_reason_a_missing_prerequisite_is_skipped_is_stated_beside_the_code():
    """C12's last clause, in the criterion's own words: "the reason is also
    recorded in a comment beside the code".

    Asserted rather than trusted, because it is the clause an implementer skips:
    the behaviour passes its tests and the comment is the only thing telling the
    NEXT reader that `skipped` is deliberate rather than a half-finished raise.
    """
    resolver = symbol(catalog_module(), "resolve_components", "R5")
    source = inspect.getsource(resolver)

    prose = "\n".join(
        [line for line in source.splitlines() if line.strip().startswith("#")]
        + [inspect.getdoc(resolver) or ""]
    ).lower()

    assert re.search(r"skip", prose), (
        "nothing beside `resolve_components` says why a missing prerequisite is skipped"
    )
    assert re.search(
        r"not an error|rather than (an )?(error|rais)|never rais|not a raise", prose
    ), (
        "the comment must say the skip is deliberate and not an error — otherwise the next "
        f"reader turns it into a raise. Got:\n{prose}"
    )
    assert re.search(r"empty|silent", prose), (
        "the comment must also say why the skip is reported rather than silently dropped"
    )
