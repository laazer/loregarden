"""C1-C6: the inventory is generated from the library, and hides nothing.

The defect this ticket exists against is a confident denial — an agent told
"no such block" and writing the 41st modal. Every assertion here is pointed at
one of the three ways a generator produces that denial:

1. it reads a path somebody typed instead of the library's own export map, so a
   block added to the library never appears (C1);
2. it drops what it could not parse, so a real block is silently absent (C2, C3);
3. it answers `[]` for a tree it could not read at all, which reads as "nothing
   exists" (C6).

Every test states the implementation it kills. The expensive failures here are
all SILENT ones, so most assertions are about what is still present rather than
about what is refused.
"""

from __future__ import annotations

import pytest
from block_catalog_fixtures import (
    ANCHOR_EXPORT,
    COVERS_ABSENT,
    COVERS_DECLARED,
    COVERS_DERIVED,
    REAL_PACKAGE_NAME,
    STANDARD_EXPECTED,
    STANDARD_MODULES,
    catalog_module,
    names_exported_by,
    real_kit_root,
    standard_kit,
    symbol,
    write_kit,
)


def _build(root):
    module = catalog_module()
    return symbol(module, "build_catalog", "R1")(root)


def _unreadable():
    return symbol(catalog_module(), "CatalogUnreadable", "R1")


def _by_name(entries) -> dict:
    return {entry.name: entry for entry in entries}


# ---- C1: generated from the export map, not from a path somebody typed ---------------


def test_the_entry_file_is_read_from_package_json_main(tmp_path):
    """C1 — a kit whose `main` is not `src/index.ts` is still read correctly.

    KILLS: `kit_root / "src" / "index.ts"`, which passes every test written
    against the real kit and returns nothing for a library that moves its entry
    point. The fixture's `main` is `lib/entry.ts` and its `src/index.ts` is a
    DECOY exporting a name that must not appear: an implementation that reads
    the conventional path returns `Decoy` and misses `Moved`.
    """
    root = write_kit(
        tmp_path / "moved",
        main="lib/entry.ts",
        modules={
            "lib/entry.ts": "export * from './moved';\n",
            "lib/moved.tsx": "/**\n * A moved block.\n */\nexport function Moved() {}\n",
            "src/index.ts": "export * from './decoy';\n",
            "src/decoy.tsx": "export function Decoy() {}\n",
        },
    )

    names = {entry.name for entry in _build(root)}

    assert "Moved" in names, f"`main` points at lib/entry.ts; got {sorted(names)}"
    assert "Decoy" not in names, (
        "src/index.ts was read even though `main` names lib/entry.ts — the entry "
        "path is hardcoded, so a library that moves its export map goes dark"
    )


def test_the_export_star_chain_is_followed_through_nested_index_files(tmp_path):
    """C1 — "one entry per named export reachable through the export * chain".

    KILLS: an implementation that reads only the entry file's own exports. The
    real kit's entry file declares no component at all — all 432 exports are
    behind `export *` — so a one-level read returns three names and denies the
    other 429.
    """
    entries = _build(standard_kit(tmp_path))

    found = _by_name(entries)
    for name, module_path in STANDARD_EXPECTED.items():
        assert name in found, (
            f"{name} is reachable from the entry file through the export * chain; "
            f"got {sorted(found)}"
        )
        assert found[name].module.endswith(module_path.split("/")[-1]), (
            f"{name}'s module is {found[name].module!r}, not {module_path!r}"
        )


def test_a_named_re_export_beside_the_chain_is_an_entry_too(tmp_path):
    """C1 — the real entry file carries 3 named re-exports beside its `export *`
    lines, and those are blocks an agent can use like any other.

    KILLS: a parser that handles `export * from` and skips `export { X } from`.
    """
    entries = _build(standard_kit(tmp_path))

    assert "SplitPane" in _by_name(entries), (
        "SplitPane is re-exported by name from the entry file; a parser that reads "
        "only `export *` lines denies every named re-export"
    )


def test_a_block_added_to_the_library_appears_with_no_edit_here(tmp_path):
    """C1's own sentence — "so a block added to the library appears with no
    separate edit" — asserted as a before/after on the same root.

    KILLS: any hand-maintained list, including one seeded from the real tree.
    This is the whole point of the criterion and the only test that states it
    as a change rather than as a snapshot.
    """
    root = standard_kit(tmp_path)
    before = {entry.name for entry in _build(root)}

    (root / "src" / "controls" / "toast.tsx").write_text(
        "/**\n * A transient notice that does not take focus.\n */\n"
        "export function Toast() { return null; }\n",
        encoding="utf-8",
    )
    (root / "src" / "controls" / "index.ts").write_text(
        STANDARD_MODULES["src/controls/index.ts"] + "export * from './toast';\n",
        encoding="utf-8",
    )
    after = {entry.name for entry in _build(root)}

    assert after - before == {"Toast"}, (
        f"adding one module to the library should add exactly one entry; "
        f"before={len(before)} after={len(after)} delta={sorted(after - before)}"
    )


@pytest.mark.parametrize("field", ["key", "name", "kind", "module", "import_from"])
def test_every_entry_names_itself_completely(tmp_path, field):
    """C1 — the fields that make an entry actionable are never empty.

    KILLS: an entry whose `module` or `import_from` is "" — the two fields an
    implementer needs to actually write the import. An entry an agent cannot
    import is the same denial in a different costume.
    """
    entries = _build(standard_kit(tmp_path))

    assert entries, "an empty catalog satisfies every for-loop below without asserting anything"
    for entry in entries:
        assert getattr(entry, field), f"{entry.name}'s {field} is empty"


def test_import_from_is_the_package_the_library_publishes(tmp_path):
    """C1 — `import_from` comes from `package.json`'s own `name`.

    KILLS: a hardcoded `"@lore-eden/ui"`, which is right today and wrong for the
    fixture, for a rename, and for the second kit this path is meant to outlive.
    """
    root = write_kit(
        tmp_path / "renamed",
        name="@elsewhere/parts",
        modules={"src/index.ts": "export * from './p';\n", "src/p.tsx": "export const P = 1;\n"},
    )

    assert {entry.import_from for entry in _build(root)} == {"@elsewhere/parts"}


def test_the_real_library_tree_is_read_and_the_anchor_block_is_in_it():
    """C1 — asserted against the real `@lore-eden/ui` tree, as the criterion says.

    Deliberately NOT a count. The criterion's parenthetical says "21 export *
    lines"; this checkout's entry file has 17 (plus 3 named re-exports, which is
    right), and 88 across the whole tree. Pinning any of those numbers would
    make the suite fail on the library's next commit while telling nobody
    anything about whether an agent can find a block. The behaviour is that the
    anchor resolves; see the stage artifact for the count discrepancy.
    """
    kit = real_kit_root()
    entries = _build(kit)

    found = _by_name(entries)
    assert ANCHOR_EXPORT in found, (
        f"{ANCHOR_EXPORT} is exported by the real kit through controls/; "
        f"the generator returned {len(entries)} entries without it"
    )
    assert ANCHOR_EXPORT in names_exported_by(kit / found[ANCHOR_EXPORT].module)
    assert found[ANCHOR_EXPORT].import_from == f"{REAL_PACKAGE_NAME}/controls"


def _built_kit(root, exports, modules):
    return write_kit(
        root,
        package={"name": "@fixture/ui", "main": "./dist/index.cjs", "exports": exports},
        modules=modules,
    )


def test_a_built_kit_is_read_from_source_and_named_by_its_subpath(tmp_path):
    """The shape the real kit took on 2026-12-22, with no `dist/` on disk.

    KILLS: walking `"main"` as source, which refuses an unbuilt checkout and
    answers [] for a built one; and an `import_from` naming the package root for
    a block only a subpath exports.
    """
    root = _built_kit(
        tmp_path / "kit",
        {
            ".": {"import": "./dist/index.js", "require": "./dist/index.cjs"},
            "./controls": {"import": "./dist/controls.js"},
            "./panes": "./dist/panes.js",
            "./controls.css": "./dist/controls.css",
        },
        {
            "src/index.ts": "export const Token = 1;\n",
            "src/controls/index.ts": "export * from './dialog';\n",
            "src/controls/dialog.tsx": "export function ConfirmDialog() { return null; }\n",
            "src/panes/index.ts": "export function SplitPane() { return null; }\n",
        },
    )

    assert {entry.name: entry.import_from for entry in _build(root)} == {
        "Token": "@fixture/ui",
        "ConfirmDialog": "@fixture/ui/controls",
        "SplitPane": "@fixture/ui/panes",
    }


def test_two_subpaths_exporting_one_name_both_appear(tmp_path):
    root = _built_kit(
        tmp_path / "kit",
        {"./chat": "./dist/chat.js", "./panes": "./dist/panes.js"},
        {
            "src/chat/index.ts": "export const Header = 1;\n",
            "src/panes/index.ts": "export const Header = 2;\n",
        },
    )

    assert sorted((entry.name, entry.import_from) for entry in _build(root)) == [
        ("Header", "@fixture/ui/chat"),
        ("Header", "@fixture/ui/panes"),
    ]


# ---- C2: every entry is resolvable, checked with a SECOND parser ---------------------


def test_every_entry_the_fixture_kit_yields_is_exported_by_the_module_it_names(tmp_path):
    """C2 — zero unresolvable entries, checked by re-reading the tree independently.

    KILLS: a parser that mangles a name (an `export { x as y }` rename read as
    `x`, a type-only export counted as a value). Such an entry sends an
    implementer to an import that does not exist, which is worse than the denial
    this ticket is about: it costs a build instead of a search.

    The re-read uses `names_exported_by`, a separate regex in the test fixtures.
    A backstop that shares the generator's parser confirms its own mistakes.
    """
    root = standard_kit(tmp_path)
    entries = _build(root)

    unresolvable = [
        (entry.name, entry.module)
        for entry in entries
        if entry.name not in names_exported_by(root / entry.module)
    ]

    assert entries, (
        "zero entries makes 'zero unresolvable entries' trivially true — a generator that "
        "returns nothing passes this criterion without resolving anything"
    )
    assert unresolvable == [], f"entries naming a module that does not export them: {unresolvable}"


def test_every_entry_the_real_library_yields_is_exported_by_the_module_it_names():
    """C2 against the real tree — the arm that actually exercises the hard shapes.

    The fixture holds the shapes this stage thought of. 99 real modules hold the
    ones it did not: generics, overloads, `export type`, re-export renames.
    """
    root = real_kit_root()
    entries = _build(root)

    unresolvable = [
        (entry.name, entry.module)
        for entry in entries
        if entry.name not in names_exported_by(root / entry.module)
    ]

    assert len(entries) > 100, (
        "the real kit exports 432 names across 99 modules; a generator returning fewer than "
        f"a hundred has lost most of the library, and got {len(entries)}. Asserted as a floor "
        "rather than an exact count: the count is lore-eden's to change"
    )
    assert unresolvable == [], (
        f"{len(unresolvable)} entries name a module that does not export them, "
        f"e.g. {unresolvable[:5]}"
    )


# ---- C3: nothing is silently filtered out -------------------------------------------


def test_a_module_with_no_docblock_still_produces_an_entry(tmp_path):
    """C3 — the single most dangerous silent filter available to this generator.

    KILLS: `if not docblock: continue`. That line is the natural shape of the
    code (no prose, nothing to say about it) and it makes the catalog deny 15 of
    the real kit's 99 modules — and deny them the way this ticket's whole thesis
    is about: as "there is no such block", not as "that one carries no prose".
    """
    entries = _by_name(_build(standard_kit(tmp_path)))

    assert "Thing" in entries, (
        "src/controls/bare.tsx exports Thing and carries no docblock; it was dropped, "
        "which is the silent filter C3 forbids"
    )
    bare = entries["Thing"]
    assert bare.what_it_is == "", f"no docblock, so no prose: got {bare.what_it_is!r}"
    assert bare.usage == "", f"no docblock, so no usage contract: got {bare.usage!r}"
    assert bare.covers_source == COVERS_ABSENT, (
        f"covers_source must say the prose was absent, not {bare.covers_source!r} — "
        "'derived' here would claim terms were derived from prose that does not exist"
    )


def test_the_real_tree_returns_entries_for_its_docblock_less_modules():
    """C3's real-tree arm: 15 of the real kit's 99 modules carry no leading
    docblock (counted at this commit), and every one of them still appears.

    Asserted as "at least one entry says the prose was absent" rather than as
    "exactly 15": the count is the library's to change, the behaviour is ours.
    """
    absent = [e for e in _build(real_kit_root()) if e.covers_source == COVERS_ABSENT]

    assert absent, (
        "15 of the real kit's 99 modules carry no leading docblock, so some entry "
        "must report its prose as absent; none did, which means they were filtered out"
    )


def test_no_entry_is_dropped_for_being_unparseable_prose(tmp_path):
    """C3, widened: a docblock that is not the expected shape is prose, not a reason
    to omit the block.

    KILLS: a `try: parse(); except: continue` that turns an odd comment into a
    denial. The export is the fact; the prose is the commentary.
    """
    root = write_kit(
        tmp_path / "odd",
        modules={
            "src/index.ts": "export * from './odd';\n",
            "src/odd.tsx": "/** */\n/* not a docblock */\nexport const Odd = 1;\n",
        },
    )

    assert "Odd" in _by_name(_build(root))


# ---- C4: usage is a contract, not a label -------------------------------------------


def test_usage_carries_the_rules_the_docblock_states(tmp_path):
    """C4 — `usage` is derived from the docblock and holds its RULES.

    KILLS: `usage = first_line_of(docblock)`, which passes a test asserting only
    that `usage` is non-empty. The prior art's argument is that a one-line entry
    would not have prevented a single one of the 40-odd modals, so a first-line
    implementation satisfies the field and not the criterion.
    """
    entry = _by_name(_build(standard_kit(tmp_path)))["ConfirmDialog"]

    assert "busy" in entry.usage, f"the busy rule is in the docblock, not in usage: {entry.usage!r}"
    assert "required reason" in entry.usage.lower(), (
        f"the required-reason rule is in the docblock, not in usage: {entry.usage!r}"
    )


def test_the_real_confirm_dialog_carries_both_rules_its_docblock_states():
    """C4 as the criterion words it, against `controls/dialog.tsx`'s real docblock."""
    entry = _by_name(_build(real_kit_root()))[ANCHOR_EXPORT]

    usage = entry.usage.lower()
    assert "busy" in usage and "disabled" in usage, (
        "the busy-disables-everything rule is stated at controls/dialog.tsx:12-15 and "
        f"must reach `usage`; got {entry.usage!r}"
    )
    assert "required reason" in usage, (
        "the required-reason rule is stated at controls/dialog.tsx:16-18 and must reach "
        f"`usage`; got {entry.usage!r}"
    )


def test_usage_and_what_it_is_are_not_the_same_string(tmp_path):
    """C4 — `usage` says how to use it; `what_it_is` says what it is.

    KILLS: `usage = what_it_is`, which carries the field and answers neither
    question. A reader looking for the contract gets the summary.
    """
    entry = _by_name(_build(standard_kit(tmp_path)))["ConfirmDialog"]

    assert entry.what_it_is, "a module with a docblock has prose to summarise"
    assert entry.usage != entry.what_it_is, (
        "usage duplicates what_it_is, so the entry carries one answer under two names"
    )


# ---- C5: a declaration wins over a derivation, and the entry says which ---------------


def test_a_covers_tag_wins_and_is_recorded_as_declared(tmp_path):
    """C5, declared arm — the library can take the declaration back at any time
    with no loregarden change, which is the whole reason the tag is honoured.
    """
    entry = _by_name(_build(standard_kit(tmp_path)))["ConfirmDialog"]

    assert entry.covers_source == COVERS_DECLARED, entry.covers_source
    assert set(entry.covers) == {"confirm dialog", "destructive action", "required reason"}, (
        f"the @covers tag names three capabilities; got {entry.covers}"
    )


def test_derived_terms_are_used_where_no_tag_exists_and_are_recorded_as_derived(tmp_path):
    """C5, derived arm — asserted as a DIFFERENT source, not merely as non-empty.

    KILLS: an implementation that always reports `derived` (or always
    `declared`). With only one arm asserted, a constant passes.
    """
    entries = _by_name(_build(standard_kit(tmp_path)))

    picker = entries["ColourPicker"]
    assert picker.covers_source == COVERS_DERIVED, picker.covers_source
    assert picker.covers, "prose exists, so terms are derivable from it"
    assert entries["ConfirmDialog"].covers_source == COVERS_DECLARED, (
        "the two arms report the same source, so covers_source is a constant"
    )


def test_a_tag_added_to_the_library_replaces_the_derived_terms(tmp_path):
    """C5 as a change on one module: tagging it must REPLACE the derivation, not
    append to it.

    KILLS: `covers = derived + declared`, which reports `declared` and still
    carries the terms the library just withdrew — so the library cannot in fact
    take the declaration back.
    """
    root = standard_kit(tmp_path)
    derived = set(_by_name(_build(root))["ColourPicker"].covers)

    (root / "src" / "controls" / "picker.tsx").write_text(
        "/**\n * A colour picker over the theme's own swatches.\n *\n"
        " * Renders a numbered list of recent choices beneath the swatch grid.\n *\n"
        " * @covers colour picker\n */\n\nexport function ColourPicker() { return null; }\n",
        encoding="utf-8",
    )
    tagged = _by_name(_build(root))["ColourPicker"]

    assert tagged.covers_source == COVERS_DECLARED
    assert set(tagged.covers) == {"colour picker"}, (
        f"the declaration must replace the derivation; got {tagged.covers} "
        f"(derived was {sorted(derived)})"
    )


# ---- C6: an unreadable root raises, and never answers [] -----------------------------


@pytest.mark.parametrize(
    ("case", "names_in_reason"),
    [
        pytest.param("missing_package_json", "package.json", id="no-package-json"),
        pytest.param("no_main", "main", id="package-json-with-no-main"),
        pytest.param("main_not_there", "main", id="main-points-at-nothing"),
    ],
)
def test_an_unreadable_root_raises_with_the_reason_named(tmp_path, case, names_in_reason):
    """C6 — each of three roots raises `CatalogUnreadable` naming its reason.

    KILLS: `return []`. This is the ticket's own defect pointed at its own
    generator: an empty catalog from a root nobody could read reads as "the
    library provides nothing", which is precisely the confident denial that
    produced 40 modals. Nothing downstream can tell the two apart from a list.
    """
    root = tmp_path / case
    root.mkdir()
    if case == "missing_package_json":
        (root / "src").mkdir()
    elif case == "no_main":
        write_kit(root, main=None, modules={"src/index.ts": "export const A = 1;\n"})
    else:
        write_kit(root, main="src/index.ts")

    with pytest.raises(_unreadable()) as raised:
        _build(root)

    message = str(raised.value)
    assert names_in_reason in message, f"the refusal must name what was wrong; got {message!r}"
    assert str(root) in message or root.name in message, (
        f"the refusal must name the root it could not read; got {message!r}"
    )


def test_a_built_export_with_no_source_raises_naming_it(tmp_path):
    root = _built_kit(tmp_path / "kit", {"./panes": "./dist/panes.js"}, {})

    with pytest.raises(_unreadable(), match="dist/panes.js"):
        _build(root)


def test_entry_files_that_export_nothing_raise_rather_than_answer_empty(tmp_path):
    root = write_kit(tmp_path / "kit", modules={"src/index.ts": "import './app.css';\n"})

    with pytest.raises(_unreadable(), match="export no names"):
        _build(root)


def test_a_root_that_is_not_a_directory_at_all_raises_rather_than_returning_empty(tmp_path):
    """C6's neighbour, and the one an implementation reaches first in production:
    a workspace row whose `repo_path` points at a file or at nothing.

    KILLS: a bare `Path.glob` on a missing root, which yields nothing and returns
    `[]` without raising anything at all.
    """
    missing = tmp_path / "not-there"

    with pytest.raises(_unreadable()):
        _build(missing)


def test_the_refusal_is_one_exception_type_and_not_a_bare_oserror(tmp_path):
    """C6 — `CatalogUnreadable` is what R2 catches, so every root must raise IT.

    KILLS: letting `FileNotFoundError` or `JSONDecodeError` escape. R2's contract
    is "never raises", built by catching this one type; an escaping OSError walks
    straight through it and out of the MCP tool as a transport error, which C9
    forbids by name.
    """
    unreadable = _unreadable()
    root = tmp_path / "corrupt"
    root.mkdir()
    (root / "package.json").write_text("{not json at all", encoding="utf-8")

    with pytest.raises(unreadable):
        _build(root)

    assert issubclass(unreadable, Exception), "CatalogUnreadable must be an exception type"


def test_an_export_chain_that_leaves_the_kit_raises_the_one_promised_type(tmp_path):
    """C6 — a module the chain reaches outside the kit root is reported, not a bare raise.

    KILLS: `module.resolve().relative_to(root.resolve())` with no catch. A
    relative `../..` specifier, or a symlink out of the kit subdirectory, is a
    real shape in a monorepo, and it made `_entry_for` raise a bare `ValueError`
    — a type this module's docstring does not promise, so R2's total catch is the
    only thing between it and a transport error out of the MCP tool, and C6's
    "naming the reason" is unmet because nothing names the module.
    """
    unreadable = _unreadable()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.ts").write_text("export const Secret = 1;\n", encoding="utf-8")
    root = write_kit(
        tmp_path / "kit",
        modules={"src/index.ts": "export * from '../../outside/secret';\n"},
    )

    with pytest.raises(unreadable) as raised:
        _build(root)

    assert "secret.ts" in str(raised.value), (
        f"the refusal must name the module that left the kit; got {str(raised.value)!r}"
    )
