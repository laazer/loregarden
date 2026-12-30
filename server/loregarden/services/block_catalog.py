"""The blocks the shared UI library publishes, read from the library's own export map.

`lor-what-new-67` exists because this tree holds 40-odd hand-written modals.
Forty agents each solved a solved problem, and nothing told any of them it was
solved. A library alone does not close that gap: `@lore-eden/ui` already has an
export map a consumer can pin, which is not the same as a catalog an agent can
query.

**The inventory is generated, never hand-maintained.** A hand-written catalog
drifts and then confidently denies that a block exists — the same denial, with a
file in this repository to blame it on. So `build_catalog` resolves the entry
files from the kit's own `package.json` and walks the `export *` chain behind
each: a block added to the library appears here with no edit. `"main"` names the
entry while it is source. Once it names build output, `"exports"` is the list of
what a consumer can import, and each entry is read from the source it was built
from (`_entry_points`).

**Nothing is filtered out, and an unreadable root is never an empty list.** The
two silent failures available to a generator over a filesystem are dropping what
it could not parse and answering `[]` for a tree it could not open, and both read
downstream as "there is no such block". A module with no docblock still yields an
entry, saying its prose was absent; an unreadable root raises `CatalogUnreadable`
naming the reason. `services/block_catalog_lookup.py` is the one place that
catches it, and turns it into a reported failure carrying a `RetrievalBasis`.

**The parser is deliberately textual, and reads source only.** A bundle keeps
neither the docblocks nor one file per block, and a checkout may not be built; a
regex over the source's `export` lines is what is available. It is kept narrow, and
`server/tests/block_catalog_fixtures.names_exported_by` re-reads the same tree
with a *separate* regex so a mis-parse cannot confirm itself.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, BeforeValidator, Field, ValidationError

#: `covers_source` is three-valued, not a boolean: a declaration, a derivation,
#: or no prose to derive from. A boolean cannot say the third, and the third is
#: the one C3 exists for — 15 of the real kit's 99 modules carry no docblock.
COVERS_DECLARED = "declared"
COVERS_DERIVED = "derived"
COVERS_ABSENT = "absent"

#: What a design output writes instead of a component name when it looked and
#: found nothing that applied. The prior art's whole mechanism is that the model
#: "writes only what no part here does", which an agent can only say if saying it
#: is allowed. The reason after the colon is what makes it an answer rather than
#: the cheapest way past a check.
NONE_APPLIED_PREFIX = "none applied:"

#: The docblock tags the library may write. Both are OPTIONAL and honoured if
#: present, which is how lore-eden can take a declaration back with no change
#: here. No module in the real kit carries `@requires` today.
COVERS_TAG = "covers"
REQUIRES_TAG = "requires"

#: Where a `./x` specifier may resolve to, in this order. A directory barrel
#: (`./controls` -> `controls/index.ts`) and a file (`./components/SplitPane`
#: -> `components/SplitPane.tsx`) are both ordinary in this kit.
_SPECIFIER_SUFFIXES = (".ts", ".tsx", "/index.ts", "/index.tsx")

#: A leading `/** … */`, and only a leading one. A docblock further down the
#: file documents a symbol, not the module.
_DOCBLOCK = re.compile(r"\A\s*/\*\*(.*?)\*/", re.DOTALL)

#: A `package.json` target that is build output rather than source. Walking one
#: finds no `export` lines, so it reads as a library that publishes nothing.
_BUILT_SUFFIXES = frozenset({".js", ".cjs", ".mjs"})

_EXPORT_STAR = re.compile(r"^export\s+\*\s+from\s+['\"]([^'\"]+)['\"]", re.MULTILINE)

#: `export function X`, `export const X`, `export type X`, … — the declaration
#: forms. Mirrors the fixtures' independent reader on purpose: C2 compares the
#: two, and a shape only one of them knows is a disagreement about nothing.
#:
#: PUBLIC because `.lefthook/scripts/ts_duplicate_block_check.py` grades a
#: consuming repository's own declarations with it. That gate must answer from
#: this reader and no other — a second pattern for one argument is a hole, and
#: the two diverge on exactly the exports that matter.
EXPORT_NAME = re.compile(
    r"^export\s+(?:declare\s+)?(?:async\s+)?"
    r"(?:function|const|let|var|class|interface|type|enum)\s+([A-Za-z_$][\w$]*)",
    re.MULTILINE,
)

#: `export { A, B as C }`, with or without a `from`. `[^}]*` spans newlines, so
#: a multi-line brace list is one match.
_EXPORT_LIST = re.compile(
    r"^export\s+(?:type\s+)?\{([^}]*)\}(?:\s*from\s*['\"]([^'\"]+)['\"])?",
    re.MULTILINE,
)

_WORD = re.compile(r"[A-Za-z][A-Za-z'-]*")

#: Words that carry no capability. Deliberately short: a long stop list is a
#: second vocabulary to maintain, and a term too generic to narrow on costs a
#: false hit, which `@covers` is the library's own remedy for.
_NOT_A_CAPABILITY = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "between",
        "by",
        "for",
        "from",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "one",
        "or",
        "other",
        "own",
        "that",
        "the",
        "their",
        "them",
        "there",
        "this",
        "to",
        "two",
        "what",
        "when",
        "which",
        "while",
        "will",
        "with",
    }
)


class CatalogUnreadable(Exception):
    """The library tree could not be read, and the reason is in the message.

    One exception type, raised for every unreadable root, because
    `block_catalog_lookup` builds its "never raises" contract by catching it.
    A bare `FileNotFoundError` or `JSONDecodeError` escaping instead walks
    straight through that handler and out of the MCP tool as a transport error,
    which an agent reads as "this tool is broken" and stops asking.
    """


def _as_conditions(value: object) -> object:
    """`"./x.js"` is npm's short form of `{"default": "./x.js"}`."""
    return {"default": value} if type(value) is str else value


class _ExportTarget(BaseModel):
    """The conditions one `"exports"` entry names a file under; `types` is not read."""

    import_: str = Field(default="", alias="import")
    default: str = ""
    require: str = ""

    def file(self) -> str:
        return self.import_ or self.default or self.require


class _KitManifest(BaseModel):
    """The fields of the kit's `package.json` that say what a consumer can import."""

    name: str = ""
    main: str = ""
    exports: dict[str, Annotated[_ExportTarget, BeforeValidator(_as_conditions)]] = Field(
        default_factory=dict
    )

    def import_targets(self) -> dict[str, str]:
        """Subpath to the file an `import` of it loads; `"main"` alone when none is listed."""
        if not self.exports:
            return {".": self.main}
        return {subpath: target.file() for subpath, target in self.exports.items()}


@dataclass(frozen=True)
class BlockEntry:
    """One block the library publishes, named completely enough to import.

    `module` and `import_from` are the two fields an implementer needs to
    actually write the import. An entry an agent cannot import is this ticket's
    own defect in a different costume: it costs a build instead of a search.
    """

    key: str
    name: str
    kind: str
    module: str
    what_it_is: str
    covers: tuple[str, ...]
    covers_source: str
    usage: str
    prerequisites: tuple[str, ...]
    import_from: str

    def as_dict(self) -> dict[str, object]:
        """JSON-ready: the MCP envelope `json.dumps` this with no encoder."""
        return {
            "key": self.key,
            "name": self.name,
            "kind": self.kind,
            "module": self.module,
            "what_it_is": self.what_it_is,
            "covers": list(self.covers),
            "covers_source": self.covers_source,
            "usage": self.usage,
            "prerequisites": list(self.prerequisites),
            "import_from": self.import_from,
        }


@dataclass(frozen=True)
class ComponentSkip:
    """One entry this context cannot use, and the prerequisites it is missing."""

    name: str
    reason: str


@dataclass(frozen=True)
class ComponentResolution:
    """What a surface's named component set resolved to, in three answers.

    The three must stay apart, because they lead to different acts: use it,
    use something else, or build it. `skipped` and `unresolved` collapsed
    together tell an agent to do the wrong one.
    """

    resolved: tuple[BlockEntry, ...]
    skipped: tuple[ComponentSkip, ...]
    unresolved: tuple[str, ...]


def build_catalog(kit_root: Path | str) -> list[BlockEntry]:
    """Every named export reachable from ``kit_root``'s own export map.

    Raises `CatalogUnreadable`, naming the root and the reason, for a root with
    no `package.json`, a `package.json` with no `"main"`, a `"main"` pointing at
    a file that is not there, a built entry whose source is not there, entry
    files that export nothing, a root that is not a directory, and a
    `package.json` that is not JSON. It returns an empty list for none of them:
    an empty catalog from a root nobody could read reads as "the library
    provides nothing", which is the confident denial this module exists against.
    """
    root = Path(kit_root)
    if not root.is_dir():
        raise CatalogUnreadable(
            f"{root} is not a directory, so the shared library's export map could not be read"
        )
    manifest = root / "package.json"
    if not manifest.is_file():
        raise CatalogUnreadable(f"{root} has no package.json, so there is no export map to read")
    try:
        package = _KitManifest.model_validate_json(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError, ValidationError) as exc:
        raise CatalogUnreadable(f"{root}'s package.json could not be read: {exc}") from exc

    package_name = package.name.strip() or root.name
    # One docblock read per MODULE, not per export: the real kit reaches 432
    # names across 99 modules, and a read per name is 333 rereads of files the
    # walk has already opened.
    read_once: dict[Path, tuple[str, dict[str, tuple[str, ...]]]] = {}
    entries: dict[str, BlockEntry] = {}
    for import_from, source in _entry_points(root, package, package_name):
        # Walked apart, because two subpaths may export one name for two blocks.
        defined: dict[str, Path] = {}
        _walk(source, defined, set())
        for name, module in defined.items():
            if module not in read_once:
                read_once[module] = _docblock(module)
            entry = _entry_for(
                name, module, root=root, import_from=import_from, read=read_once[module]
            )
            entries.setdefault(entry.key, entry)
    if not entries:
        raise CatalogUnreadable(
            f"{root}'s entry files export no names, so its package.json does not lead to the "
            "library's source"
        )
    return list(entries.values())


def _entry_points(root: Path, package: _KitManifest, package_name: str) -> list[tuple[str, Path]]:
    """Each import specifier the kit offers, with the source file behind it.

    A built `"main"` covers only the package root: `@lore-eden/ui` moved to
    `./dist/index.cjs` on 2026-12-22 and publishes every area but tokens and
    theme from its own subpath, so `import { ConfirmDialog } from
    "@lore-eden/ui"` is an import that does not resolve.
    """
    main = package.main.strip()
    if not main:
        raise CatalogUnreadable(
            f'{root}\'s package.json declares no "main", so the entry file is unknown — '
            "the conventional src/index.ts is a guess, and a guess here denies every block "
            "behind the real entry point"
        )
    if Path(main).suffix not in _BUILT_SUFFIXES:
        entry = root / main
        if not entry.is_file():
            raise CatalogUnreadable(
                f'{root}\'s package.json names "main": {main!r}, and {entry} is not there'
            )
        return [(package_name, entry)]

    return [
        (package_name + subpath.removeprefix("."), _source_of(root, target))
        for subpath, target in package.import_targets().items()
        if Path(target).suffix in _BUILT_SUFFIXES
    ]


def _source_of(root: Path, built: str) -> Path:
    """The source `built` was compiled from: `dist/panes.js` -> `src/panes/index.ts`.

    Checked rather than assumed: a layout this does not know raises, so a moved
    source tree is a reported failure and never a shorter catalog.
    """
    base = root / "src" / Path(*Path(built).parts[1:]).with_suffix("")
    for suffix in _SPECIFIER_SUFFIXES:
        candidate = Path(f"{base}{suffix}")
        if candidate.is_file():
            return candidate
    raise CatalogUnreadable(
        f"{root}'s package.json exports {built!r}, which is build output, and no source for it "
        f"is at {base}"
    )


def resolve_components(
    names: Iterable[str],
    entries: Sequence[BlockEntry],
    *,
    provided: frozenset[str],
) -> ComponentResolution:
    """Resolve ``names`` against ``entries``, given the providers ``provided``.

    The one resolver of a surface's component set. A second one — an inlined
    `if name not in {e.name for e in entries}` at a call site — answers the same
    question without this one's two distinctions, so the criteria would be met
    by two pieces of code that disagree.

    An entry whose declared `@requires` this context does not provide is
    SKIPPED, and the skip is REPORTED. Both halves are deliberate:

    - it is skipped rather than raised, because a surface that simply has no
      provider one candidate block wanted did nothing wrong, and an error here
      reaches `missing_ux_answers` as a hold on an honest design output;
    - it is reported rather than silently dropped, because a silent filter hands
      back a shorter set and no reason — and a caller cannot tell "this context
      cannot use SplitPane" from "there is no SplitPane". The second reading is
      how the 41st modal gets written, so the skip never collapses into an
      unresolved name and never into a quiet empty.

    A blank name and an explicit `NONE_APPLIED_PREFIX` finding resolve to
    nothing in all three lists: neither names a block, and neither is a failure
    to resolve one.
    """
    by_name = {entry.name: entry for entry in entries}
    resolved: list[BlockEntry] = []
    skipped: list[ComponentSkip] = []
    unresolved: list[str] = []
    for raw in names:
        name = str(raw).strip()
        if not name or none_applied_reason(name) is not None:
            continue
        entry = by_name.get(name)
        if entry is None:
            unresolved.append(name)
            continue
        missing = [need for need in entry.prerequisites if need not in provided]
        if missing:
            skipped.append(
                ComponentSkip(
                    name=name,
                    reason=(
                        f"{name} requires {', '.join(missing)}, which this context does not "
                        "provide; it is skipped rather than refused, and named here rather "
                        "than dropped"
                    ),
                )
            )
            continue
        resolved.append(entry)
    return ComponentResolution(
        resolved=tuple(resolved), skipped=tuple(skipped), unresolved=tuple(unresolved)
    )


def none_applied_reason(name: str) -> str | None:
    """The reason in an explicit none-applied entry, or None when it is not one.

    `""` is a real answer here and means the sentinel carried no reason at all —
    distinct from None, which means the text names a component.
    """
    text = str(name).strip()
    if not text.lower().startswith(NONE_APPLIED_PREFIX):
        return None
    return text[len(NONE_APPLIED_PREFIX) :].strip()


def _walk(module: Path, defined: dict[str, Path], seen: set[Path]) -> None:
    """Attribute every name reachable from ``module`` to the file that defines it.

    `seen` is by resolved path, so a diamond in the barrel graph terminates.

    A module the walk cannot read raises `CatalogUnreadable` rather than being
    passed over: skipping it would drop every block behind it as "no such
    block", which is the silent filter this module exists against. The adapter
    turns the raise into a reported failure, so the operator learns the kit
    directory is unreadable instead of learning that the library is empty.
    """
    resolved = module.resolve()
    if resolved in seen:
        return
    seen.add(resolved)
    try:
        source = module.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CatalogUnreadable(f"{module} could not be read: {exc}") from exc

    for name in EXPORT_NAME.findall(source):
        defined.setdefault(name, module)

    _walk_export_lists(module, source, defined, seen)

    for specifier in _EXPORT_STAR.findall(source):
        target = _resolve_specifier(module, specifier)
        if target is not None:
            _walk(target, defined, seen)


def _walk_export_lists(
    module: Path, source: str, defined: dict[str, Path], seen: set[Path]
) -> None:
    """Attribute every name in ``module``'s `export { … }` lines to its file.

    Split out of `_walk` so that function's own branching (the recursion guard,
    the read, the two other export forms) stays legible on its own; this is one
    of its three forms, not a separate walk.
    """
    for group, specifier in _EXPORT_LIST.findall(source):
        pieces = [piece.strip() for piece in group.split(",")]
        local_and_alias = [
            (piece.split(" as ")[0].strip(), piece.split(" as ")[-1].strip())
            for piece in pieces
            if piece
        ]
        if not specifier:
            for _, alias in local_and_alias:
                defined.setdefault(alias, module)
            continue
        target = _resolve_specifier(module, specifier)
        if target is not None:
            _walk(target, defined, seen)
        for local, alias in local_and_alias:
            # A RENAMED re-export is attributed to the re-exporting file, which
            # is the only module that exports the alias at all. Attributing it
            # to the target would name a module that does not export the name,
            # which is the unresolvable entry C2 refuses.
            if alias != local or alias not in defined:
                defined.setdefault(alias, module)


def _resolve_specifier(from_file: Path, specifier: str) -> Path | None:
    """Where ``specifier`` points from ``from_file``, or None when nothing is there.

    None rather than a raise: a specifier into `node_modules` or a path this
    checkout does not carry is the library's business, and the names the
    re-export line itself states are still entries.
    """
    if not specifier.startswith("."):
        return None
    base = from_file.parent / specifier
    for suffix in _SPECIFIER_SUFFIXES:
        candidate = Path(f"{base}{suffix}")
        if candidate.is_file():
            return candidate
    return base if base.is_file() else None


def _entry_for(
    name: str,
    module: Path,
    *,
    root: Path,
    import_from: str,
    read: tuple[str, dict[str, tuple[str, ...]]],
) -> BlockEntry:
    try:
        relative = module.resolve().relative_to(root.resolve()).as_posix()
    except ValueError as exc:
        # The export chain can leave the kit: a `../../outside/secret` specifier,
        # or a symlink out of the kit subdirectory. That is a kit this generator
        # cannot describe, and it is reported as one — `CatalogUnreadable` is the
        # single exception this module's docstring promises, so a bare
        # `ValueError` would escape every adapter's catch. The module is NAMED and
        # nothing of its contents is quoted: a path outside the kit is still the
        # library's business, not this reply's.
        raise CatalogUnreadable(
            f"{module} is outside the kit root {root}, so the export chain leaves the "
            f"library this catalog describes: {exc}"
        ) from exc
    prose, tags = read
    paragraphs = [block for block in prose.split("\n\n") if block.strip()]
    what_it_is = paragraphs[0].strip() if paragraphs else ""
    usage = "\n\n".join(block.strip() for block in paragraphs[1:])

    declared = tuple(tags.get(COVERS_TAG, ()))
    if declared:
        # A declaration REPLACES the derivation rather than joining it, which is
        # what lets the library take a capability back with no change here.
        covers, covers_source = declared, COVERS_DECLARED
    elif what_it_is:
        covers, covers_source = _derived_covers(what_it_is), COVERS_DERIVED
    else:
        # No prose at all: the entry still exists and says so. "derived" here
        # would claim terms were derived from prose that does not exist.
        covers, covers_source = (), COVERS_ABSENT

    return BlockEntry(
        key=f"{relative}::{name}",
        name=name,
        kind="export",
        module=relative,
        what_it_is=what_it_is,
        covers=covers,
        covers_source=covers_source,
        usage=usage,
        prerequisites=tuple(tags.get(REQUIRES_TAG, ())),
        import_from=import_from,
    )


def _docblock(module: Path) -> tuple[str, dict[str, tuple[str, ...]]]:
    """``module``'s leading docblock as (prose, tags), or ("", {}) when it has none.

    A docblock that is not the expected shape is prose, not a reason to omit the
    block: the export is the fact and the comment is the commentary, so nothing
    here can refuse an entry.
    """
    try:
        source = module.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CatalogUnreadable(f"{module} could not be read: {exc}") from exc
    found = _DOCBLOCK.search(source)
    if found is None:
        return "", {}

    prose_lines: list[str] = []
    tags: dict[str, list[str]] = {}
    for raw in found.group(1).splitlines():
        line = re.sub(r"^\s*\*\s?", "", raw).rstrip()
        tag = re.match(r"@([A-Za-z]+)\s*(.*)$", line.strip())
        if tag is not None:
            tags.setdefault(tag.group(1).lower(), []).extend(
                value.strip() for value in tag.group(2).split(",") if value.strip()
            )
            continue
        prose_lines.append(line)
    return "\n".join(prose_lines).strip(), {name: tuple(values) for name, values in tags.items()}


def _derived_covers(what_it_is: str) -> tuple[str, ...]:
    """Capability terms derived from the summary sentence.

    Derived from `what_it_is` and not from `usage`: the summary is the
    capability claim, and the usage contract is about *how* to use the block
    rather than *what* it does — terms from it narrow on the wrong question.
    Single words, never stems: C8 turns on 'numbers' not matching 'numbered'.
    """
    terms: list[str] = []
    for word in _WORD.findall(what_it_is.lower()):
        if len(word) > 2 and word not in _NOT_A_CAPABILITY and word not in terms:
            terms.append(word)
    return tuple(terms)


#: Where inside a lore-eden checkout the kit's own `package.json` lives. The library
#: publishes `@lore-eden/ui` from `ts/`; the repository root above it holds no
#: export map, so joining this is what makes the workspace row resolve to one.
KIT_SUBDIR = "ts"


def blocks_covering_name(entries: Sequence[BlockEntry], name: str) -> list[str]:
    """The entries that cover the ground ``name`` names, by whole word.

    The resolution universe for a component name a consuming repository records.
    `name not in {entry.name for entry in entries}` is the obvious test and it is
    the wrong question: `standard_components` records "the platform components
    this surface is built from", and a consuming repository's platform is its
    OWN component set — `client/src/components/ui` here, which
    `client/package.json` sources from no shared library at all. Measured
    read-only on the control-plane database 2026-12-15: 310 of 354 recorded
    names resolve to no entry in the real 440-entry catalog, so that test holds
    55 of the 59 stored operate rows and tells each of them to name an entry that
    will never exist. `ModalShell` IS the correct answer, and "none applied: …"
    beside a component that plainly applied is a lie `publish_tree` then reads.

    So the question this answers is the one the ticket is actually about: does
    the shared library already publish something that does this? An empty answer
    means the library covers none of this ground, which is the honest reading of
    a platform component the kit does not carry; a non-empty one means a block
    exists and the record should say which, or why none applied.

    The name is split on its own case boundaries first, because `covers` is
    prose terms ("confirm dialog") and a component name is one token
    ("DeleteTicketConfirmModal") — unsplit, nothing would ever cover anything.
    Word boundaries throughout, never substrings: C8's rule holds here too.

    **Only DECLARED coverage counts here, never derived.** Derived terms are
    single words lifted off a summary sentence, which is the right vocabulary for
    an agent narrowing a search and the wrong one for refusing a stage: measured
    against the real 440-entry kit (all 420 described entries derived, none
    declared, 2026-12-15), `Input` is "covered" by `Button` and `StatusChip` by
    `Field`, because each summary happens to use the word. A false "it already
    exists" costs the time to read the wrong block AND still ends in writing the
    right one — `_derived_covers` says so itself — and here it also costs a
    NEEDS_REWORK the agent cannot answer truthfully. A declared `@covers` is the
    library's own claim that it satisfies that capability, and C5 exists so the
    library can take such a claim back with no change here; the same tag is how
    it makes one.
    """
    words = " ".join(_name_words(name))
    if not words:
        return []
    claimed = [entry for entry in entries if entry.covers_source == COVERS_DECLARED]
    return [entry.name for entry in narrow_by_covers(claimed, words)]


def _name_words(name: str) -> list[str]:
    """``name``'s own words, split on case boundaries and separators.

    "DeleteTicketConfirmModal" -> delete, ticket, confirm, modal. Acronym runs
    stay whole ("IconURLField" -> icon, url, field), because a run of capitals is
    one word and splitting it per letter would match on single letters.
    """
    pieces = re.findall(r"[A-Z]+(?![a-z])|[A-Z][a-z]+|[a-z]+|[0-9]+", str(name))
    return [piece.lower() for piece in pieces]


def narrow_by_covers(entries: list[BlockEntry], query: str) -> list[BlockEntry]:
    """``entries`` whose `covers` share a whole word with ``query``.

    By WORD and never by substring, and never by stem: "page numbers" must not
    match an entry covering "numbered list", because a false 'it already exists'
    costs the time to read the wrong block AND still ends in writing the right
    one. By word and not by exact string either — an agent asking for a "dialog"
    must find the entry covering "confirm dialog".
    """
    asked = {word.lower() for word in _WORD.findall(query)}
    if not asked:
        return list(entries)
    return [entry for entry in entries if asked & _covered_words(entry)]


def _covered_words(entry: BlockEntry) -> set[str]:
    return {word.lower() for term in entry.covers for word in _WORD.findall(term)}
