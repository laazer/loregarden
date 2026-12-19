"""Fixture shared-library checkouts, and the real `@lore-eden/ui` tree.

Shared by the five `test_block_catalog_*` modules. A fixture kit is written to
disk rather than mocked because the unit under test IS a filesystem read: a
mocked `package.json` would prove the parser parses a dict.

The real-tree helper resolves `@lore-eden/ui` from the path the `lore-eden`
workspace row carries on this machine and SKIPS when it is not there. That skip
is a real coverage hole, not a pass: on a machine without the library checkout,
C1's and C3's real-tree arms are not asserted. It is declared here rather than
hidden inside each test so there is one place to read the limitation.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

#: Where the `lore-eden` workspace row points on this machine (plan ground
#: read, re-confirmed at this commit: `repo_path=/Users/jacobbrandt/workspace/lore-eden`).
#: The kit is the `ts/` subtree, which is where its own `package.json` lives.
REAL_KIT_ROOT = Path.home() / "workspace" / "lore-eden" / "ts"

#: The package name the real kit publishes, and the value `import_from` must carry.
REAL_PACKAGE_NAME = "@lore-eden/ui"

#: The entry every assertion about the real tree is anchored to: C4 names it,
#: and its docblock is the usage contract the ticket argues a one-line label
#: would not have replaced.
ANCHOR_EXPORT = "ConfirmDialog"
ANCHOR_MODULE_SUFFIX = "controls/dialog.tsx"


def real_kit_root() -> Path:
    """The real kit root, or skip with the reason it could not be read."""
    if not (REAL_KIT_ROOT / "package.json").is_file():
        pytest.skip(
            f"the @lore-eden/ui checkout is not on this machine at {REAL_KIT_ROOT}; "
            "C1's and C3's real-tree arms are NOT asserted in this run"
        )
    return REAL_KIT_ROOT


def write_kit(
    root: Path,
    *,
    package: dict | None = None,
    modules: dict[str, str] | None = None,
    name: str = "@fixture/ui",
    main: str | None = "src/index.ts",
) -> Path:
    """Write a shared-library checkout under `root` and return it.

    `package=None` builds one from `name`/`main`; `main=None` omits the key, so
    C6's "a package.json with no main" arm is expressible. Passing `package`
    explicitly overrides both, for the no-package.json arm's neighbours.
    """
    root.mkdir(parents=True, exist_ok=True)
    if package is None:
        package = {"name": name, "private": True, "type": "module"}
        if main is not None:
            package["main"] = main
    (root / "package.json").write_text(json.dumps(package, indent=2), encoding="utf-8")
    for relative, body in (modules or {}).items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    return root


#: A kit with every shape the criteria name: a nested `export *` chain (C1), a
#: named re-export (C1), a module with a `@covers` tag (C5 declared arm), one
#: with prose and no tag (C5 derived arm), one with NO docblock at all (C3), and
#: one declaring a prerequisite (C12).
STANDARD_MODULES = {
    "src/index.ts": (
        "/**\n * Fixture UI kit.\n */\n\n"
        "export * from './controls';\n"
        "export { SplitPane } from './components/SplitPane';\n"
    ),
    "src/controls/index.ts": (
        "export * from './dialog';\nexport * from './bare';\nexport * from './picker';\n"
    ),
    "src/controls/dialog.tsx": (
        "/**\n"
        " * A confirm step for an action that changes what other people will see.\n"
        " *\n"
        " * - **One click, one action.** While `busy`, every control is disabled.\n"
        " * - **A required reason is required.** Whitespace does not count.\n"
        " *\n"
        " * @covers confirm dialog, destructive action, required reason\n"
        " */\n\n"
        "export function ConfirmDialog() { return null; }\n"
    ),
    "src/controls/bare.tsx": "export const Thing = 1;\n",
    "src/controls/picker.tsx": (
        "/**\n"
        " * A colour picker over the theme's own swatches.\n"
        " *\n"
        " * Renders a numbered list of recent choices beneath the swatch grid.\n"
        " */\n\n"
        "export function ColourPicker() { return null; }\n"
    ),
    "src/components/SplitPane.tsx": (
        "/**\n"
        " * Two panes with a draggable seam between them.\n"
        " *\n"
        " * @covers split pane, resizable seam\n"
        " * @requires ThemeProvider\n"
        " */\n\n"
        "export function SplitPane() { return null; }\n"
    ),
}

#: The named exports `STANDARD_MODULES` reaches, by the module that exports them.
STANDARD_EXPECTED = {
    "ConfirmDialog": "src/controls/dialog.tsx",
    "Thing": "src/controls/bare.tsx",
    "ColourPicker": "src/controls/picker.tsx",
    "SplitPane": "src/components/SplitPane.tsx",
}


def standard_kit(root: Path) -> Path:
    return write_kit(root / "kit", modules=STANDARD_MODULES)


_EXPORT_NAME = re.compile(
    r"^export\s+(?:declare\s+)?(?:async\s+)?"
    r"(?:function|const|let|var|class|interface|type|enum)\s+([A-Za-z_$][\w$]*)",
    re.MULTILINE,
)
_EXPORT_LIST = re.compile(r"^export\s+(?:type\s+)?\{([^}]*)\}", re.MULTILINE)


def names_exported_by(module_path: Path) -> set[str]:
    """Every name `module_path` exports, read INDEPENDENTLY of the generator.

    C2's backstop is only a backstop if it does not share the generator's
    parser: a mis-parse shared by both would confirm itself. Deliberately
    simple and deliberately separate — it reads one file and never follows a
    re-export chain, which is why C2 asserts the entry's own module.
    """
    source = module_path.read_text(encoding="utf-8")
    found = set(_EXPORT_NAME.findall(source))
    for group in _EXPORT_LIST.findall(source):
        for piece in group.split(","):
            piece = piece.strip()
            if not piece:
                continue
            found.add(piece.split(" as ")[-1].strip())
    return found


# ---- import shims -------------------------------------------------------------------
#
# The five suites import nothing this ticket adds at module scope, on purpose.
# An `ImportError` at collection is a RED PHASE THAT SAYS NOTHING: pytest reports
# "cannot collect", every test in the file vanishes, and the implementer reads a
# traceback instead of a requirement. Resolved per-test instead, so each failure
# names the symbol the criterion asks for.

#: `covers_source` is a three-valued field, not a boolean: C5 asks which of
#: declared/derived was used, and C3 asks that a module with no docblock still
#: produce an entry saying the prose was absent. A boolean cannot say the third.
COVERS_DECLARED = "declared"
COVERS_DERIVED = "derived"
COVERS_ABSENT = "absent"

#: The workspace row the query resolves the library through (plan ground read).
LIBRARY_WORKSPACE_SLUG = "lore-eden"

#: The MCP tool name C9 asks for. Pinned by these tests as the contract; an
#: implementer who prefers another name renames it here and in `McpTool`
#: together — but it must be ONE name, because the prompt's control-plane tool
#: list is the only pointer an agent gets.
BLOCK_CATALOG_TOOL = "loregarden_list_blocks"


def _module(dotted: str, requirement: str):
    import importlib

    try:
        return importlib.import_module(dotted)
    except ImportError as exc:
        pytest.fail(f"lg-carry-product-897 {requirement} adds `{dotted}`: {exc}")


def catalog_module():
    """`loregarden.services.block_catalog` — R1's generator package."""
    return _module("loregarden.services.block_catalog", "R1")


def lookup_module():
    """`loregarden.services.block_catalog_lookup` — R2's basis-carrying query."""
    return _module("loregarden.services.block_catalog_lookup", "R2")


def symbol(module, name: str, requirement: str = ""):
    value = getattr(module, name, None)
    if value is None:
        pytest.fail(
            f"lg-carry-product-897 {requirement or 'R1'}: `{module.__name__}` must export "
            f"`{name}` — the spec names it, and these tests are its contract"
        )
    return value


def kit_subdir() -> str:
    """Where inside a workspace checkout the kit's own `package.json` lives.

    Read off the implementation when it exists, defaulting to the real
    library's own layout otherwise. TOLERANT on purpose: fixtures that lay out
    a checkout must not resolve the not-yet-written module, or the red phase
    reports ERROR AT SETUP and the assertion naming the requirement never runs.
    """
    import importlib

    try:
        module = importlib.import_module("loregarden.services.block_catalog_lookup")
    except ImportError:  # silent-ok: the module is what the red phase is waiting for
        return "ts"
    return getattr(module, "KIT_SUBDIR", "ts")
