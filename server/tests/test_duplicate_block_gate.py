"""lg-carry-product-3360 — the gate that reports a newly declared component the kit already ships.

`lor-what-new-67` records 40-odd hand-written modals; this tree holds 32
`*Modal.tsx` under `client/src/components`, seven of them confirm dialogs
`@lore-eden/ui`'s `ConfirmDialog` covers. Forty agents each solved a solved
problem and nothing told any of them it was solved. This is the gate that tells
them, and these tests are its contract.

**The live tree is silent by design.** `lore-eden/ts` declares zero `@covers`
tags and `blocks_covering_name` counts declared coverage only, so the real kit
covers no name at all. Every coverage assertion here therefore runs against a
FIXTURE kit that declares `@covers` — spec A3. A later stage must not read a
quiet live tree as the matcher failing, and must not "fix" it with a
derived-coverage fallback: lg-carry-product-897 measured that producing `Input`
"covered by" `Button`.

**Names this module pins as the contract.** The checker does not exist yet, so
these tests name what it must expose: `.lefthook/scripts/ts_duplicate_block_check.py`
with `catalog_entries`, `resolve_kit_root`, `pop_kit_flag`, `WAIVER_MARKER` and
`MIN_WAIVER_REASON_CHARS`, and the two symbols it imports rather than
re-implements. An implementer who prefers other names renames them here and in
the checker together — but there must be one set, because the structural half of
AC8 reads the checker's own source.

Nothing is imported from the checker at module scope: an `ImportError` at
collection is a red phase that says nothing, because pytest reports "cannot
collect" and every requirement in the file vanishes behind a traceback.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from block_catalog_fixtures import LIBRARY_WORKSPACE_SLUG, kit_subdir, write_kit
from loregarden.models.domain import Workspace
from loregarden.services.block_catalog import blocks_covering_name, build_catalog
from loregarden.services.block_catalog_lookup import look_up_blocks
from sqlmodel import Session
from tests.repo_paths import OWN_CHECKOUT_ROOT

_SCRIPTS = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts"
_CHECKER_PATH = _SCRIPTS / "ts_duplicate_block_check.py"

_EX_UNAVAILABLE = 69

#: The shared kit this gate is about, as a `package.json` dependency name.
KIT_PACKAGE = "@lore-eden/ui"

#: The seven confirm dialogs the spec artifact censuses in `client/src/components`
#: (32 `*Modal.tsx` there, 47 tree-wide) that `ConfirmDialog` covers. AC1 is the
#: CLASS criterion over this enumeration: a test that asserts one of them passes a
#: gate that stops at its first finding, so all seven are declared in ONE run.
CENSUSED_CONFIRM_MODALS = (
    "DeleteTicketConfirmModal",
    "DeleteViewConfirmModal",
    "BranchDeleteConfirmModal",
    "BranchCheckoutConfirmModal",
    "ConfirmRunStageModal",
    "ImportTicketsConfirmModal",
    "RejectApprovalModal",
)

#: The fixture kit's covering entry and the package it publishes from.
FIXTURE_ENTRY = "ConfirmDialog"
FIXTURE_PACKAGE = "@fixture/ui"

#: `RejectApprovalModal`'s words are reject/approval/modal, and
#: `blocks_covering_name` matches by whole word — so the real kit's own
#: confirm-dialog vocabulary ("confirm dialog, destructive action, required
#: reason") covers six of the seven censused names and NOT the seventh. The
#: fixture kit declares `approval` as well, which is what makes AC1's class
#: assertion reachable at all. Recorded here because it is also the shape the
#: follow-up `lore-eden` ticket has to declare for the live tree to fire.
FIXTURE_COVERS = "confirm dialog, destructive action, required reason, approval"

FIXTURE_MODULES = {
    "src/index.ts": "/**\n * Fixture UI kit.\n */\n\nexport * from './controls';\n",
    "src/controls/index.ts": "export * from './dialog';\nexport * from './pane';\n",
    "src/controls/dialog.tsx": (
        "/**\n"
        " * A confirm step for an action that changes what other people will see.\n"
        " *\n"
        f" * @covers {FIXTURE_COVERS}\n"
        " */\n\n"
        f"export function {FIXTURE_ENTRY}() {{ return null; }}\n"
    ),
    "src/controls/pane.tsx": (
        "/**\n"
        " * Two panes with a draggable seam between them.\n"
        " *\n"
        " * @covers split pane, resizable seam\n"
        " */\n\n"
        "export function SplitPane() { return null; }\n"
    ),
}

#: A newly declared component whose words (hive/canvas/overlay) share none with
#: anything the fixture kit covers. The negative control that kills the mutant
#: "report every newly declared component".
UNCOVERED_COMPONENT = "HiveCanvasOverlay"


# --------------------------------------------------------------------------- #
# Harness
# --------------------------------------------------------------------------- #


def require_checker() -> Path:
    """The checker's path, or a failure naming the requirement that adds it.

    Called before any fixture work that READS the checker, so the red phase
    reports the requirement rather than a `FileNotFoundError` at setup — a
    collection-time or setup-time crash is a red phase that says nothing.
    """
    if not _CHECKER_PATH.is_file():
        pytest.fail(
            f"lg-carry-product-3360 R1 adds `{_CHECKER_PATH.relative_to(OWN_CHECKOUT_ROOT)}`; "
            "it is not there"
        )
    return _CHECKER_PATH


def checker():
    """The checker module, or a failure naming the requirement that adds it."""
    require_checker()
    spec = importlib.util.spec_from_file_location("ts_duplicate_block_check", _CHECKER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def symbol(name: str, requirement: str):
    value = getattr(checker(), name, None)
    if value is None:
        pytest.fail(
            f"lg-carry-product-3360 {requirement}: the checker must expose `{name}` — "
            "these tests are its contract"
        )
    return value


def _env(**overrides: str) -> dict[str, str]:
    """A clean environment: no inherited GIT_DIR, no inherited kit override.

    `LOREGARDEN_BLOCK_KIT` is unset rather than left alone, because a machine
    that happens to export it would resolve every run here to the real kit —
    which declares zero `@covers` and would turn every coverage assertion into a
    silent pass.
    """
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("GIT_DIR", "GIT_WORK_TREE", "LOREGARDEN_BLOCK_KIT")
    }
    env.update(overrides)
    return env


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=_env()
    ).stdout


def _write(repo: Path, rel: str, text: str) -> Path:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _declaration(name: str, *, waiver: str = "", above: str = "") -> str:
    """One component module whose declaration line `above` sits DIRECTLY above.

    The declaration is `export function Name({` — the form all seven censused
    modals use in this tree (`client/src/components/RejectApprovalModal.tsx:…`).

    `above` goes between the imports and the declaration, not at the top of the
    file: `gate_waivers.cjs` scopes a waiver to the comment block DIRECTLY above
    the flagged span, so a block placed above the imports is the file-scoped
    waiver `test_a_waiver_outside_the_comment_block_above_does_not_suppress_the_finding`
    asserts does NOT suppress.
    """
    tail = f"  // {waiver}" if waiver else ""
    return (
        "import React from 'react';\n"
        "\n"
        f"{above}"
        f"export function {name}({{ open }}: {{ open: boolean }}) {{{tail}\n"
        "  return open ? <div /> : null;\n"
        "}\n"
    )


def _kit(tmp_path: Path, *, name: str = FIXTURE_PACKAGE) -> Path:
    """A fixture shared-library checkout whose `ConfirmDialog` declares `@covers`."""
    return write_kit(tmp_path / "fixture-kit", modules=FIXTURE_MODULES, name=name)


def _declares(package_json: dict | None = None, *, field: str = "dependencies") -> str:
    if package_json is None:
        package_json = {"name": "app", field: {KIT_PACKAGE: "^1.0.0"}}
    return json.dumps(package_json, indent=2) + "\n"


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A committed repo on main holding one pre-existing confirm modal.

    The pre-existing file is what AC3's negative arm edits: the 32 modals
    already in `client/src/components` must not block every commit that touches
    one.
    """
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main", ".")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    _write(root, "package.json", json.dumps({"name": "app", "dependencies": {}}, indent=2) + "\n")
    _write(
        root,
        "client/src/components/DeleteTicketConfirmModal.tsx",
        _declaration("DeleteTicketConfirmModal"),
    )
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    return root


def _declare_the_census(repo: Path) -> None:
    """All seven censused names, each on a declaration line this change ADDS.

    Under `dialogs/` rather than beside the `repo` fixture's pre-existing
    `DeleteTicketConfirmModal.tsx`: rewriting that file with the same body leaves
    its declaration line out of the added-line set, which is exactly what AC3
    requires the gate to ignore, so the seventh name would be missing for the
    right reason. The subject here is seven declarations in ONE run.
    """
    for name in CENSUSED_CONFIRM_MODALS:
        _write(repo, f"client/src/components/dialogs/{name}.tsx", _declaration(name))
    _stage(repo)


def _run(repo: Path, kit: Path | None, *extra: str, env: dict[str, str] | None = None):
    """The gate, at the scope the orchestration transition gate uses."""
    args = [sys.executable, str(_CHECKER_PATH), "--repo", str(repo), "--scope", "worktree"]
    if kit is not None:
        args += ["--kit", str(kit)]
    return subprocess.run(
        [*args, *extra],
        capture_output=True,
        text=True,
        cwd=repo,
        env=env if env is not None else _env(),
        check=False,
    )


_EXAMINED_RE = re.compile(r"examined\s+(\d+)\s+file\(s\)")


def _examined(result) -> int | None:
    """The count the gate announced, or None when it announced nothing.

    None is the failure the inherited learning names: a gate that exits 0 having
    said nothing about what it read is indistinguishable from one that never ran,
    and `workspace-gates.sh` turns it into `no verdict` rather than a pass.
    """
    match = _EXAMINED_RE.search(result.stdout)
    return int(match.group(1)) if match else None


#: ` - client/src/components/X.tsx:3: …` — the `path:line:` AC2 requires, split off
#: from what the gate actually SAID about that span.
_FINDING_RE = re.compile(r"^\s*-\s+\S+?:\d+:\s*(?P<said>.*)$")


def _reported(result) -> set[str]:
    """Which component names the run named, read off what it said about each span.

    The `path:line:` prefix is stripped first, because a file's PATH carries a
    component name too: `DeleteTicketConfirmModal.tsx` whose declaration this
    change renames is reported for the new name at the old path, and a search
    over the raw stdout reads the old name back out of the filename and calls it
    a finding the gate never made.
    """
    names = (*CENSUSED_CONFIRM_MODALS, UNCOVERED_COMPONENT)
    reported: set[str] = set()
    for line in result.stdout.splitlines():
        match = _FINDING_RE.match(line)
        said = match.group("said") if match else line
        reported |= {name for name in names if name in said}
    return reported


def _stage(repo: Path) -> None:
    """Stage everything, so `--scope worktree` (git diff HEAD) sees it as added lines."""
    _git(repo, "add", "-A")


# --------------------------------------------------------------------------- #
# AC1 — every newly declared component the catalog covers, not only one
# --------------------------------------------------------------------------- #


def test_every_censused_confirm_modal_name_is_reported_in_one_run(repo: Path, tmp_path: Path):
    """AC1. The class, in one run — `lor-what-new-67`'s 40-odd modals measured here.

    All seven are declared in a SINGLE invocation on purpose. Seven separate
    runs would pass a gate that reports its first finding and stops, which is
    the mutation this criterion exists to refuse ("not only one instance").
    """
    _declare_the_census(repo)

    result = _run(repo, _kit(tmp_path))

    assert _reported(result) == set(CENSUSED_CONFIRM_MODALS), result.stdout
    assert _examined(result) == len(CENSUSED_CONFIRM_MODALS), result.stdout


def test_a_newly_declared_component_the_kit_does_not_cover_is_not_reported(
    repo: Path, tmp_path: Path
):
    """AC1, the negative control. A gate that reports every new component passes
    the test above and fails this one; without it `blocks_covering_name` is
    never actually consulted."""
    _write(
        repo,
        f"client/src/components/{UNCOVERED_COMPONENT}.tsx",
        _declaration(UNCOVERED_COMPONENT),
    )
    _stage(repo)

    result = _run(repo, _kit(tmp_path))

    assert _reported(result) == set(), result.stdout
    assert result.returncode == 0, result.stdout
    assert _examined(result) == 1, result.stdout


def test_an_arrow_function_component_declaration_is_reported(repo: Path, tmp_path: Path):
    """AC1. `export const Name = (…) => …` is the other declaration form this
    tree uses; a gate that reads only `export function` is blind to half of it."""
    _write(
        repo,
        "client/src/components/BranchDeleteConfirmModal.tsx",
        "export const BranchDeleteConfirmModal = () => null;\n",
    )
    _stage(repo)

    result = _run(repo, _kit(tmp_path))

    assert "BranchDeleteConfirmModal" in result.stdout, result.stdout


# --------------------------------------------------------------------------- #
# AC2 — the finding says what to use instead
# --------------------------------------------------------------------------- #


def test_the_finding_names_the_covering_entry_and_its_import_path(repo: Path, tmp_path: Path):
    """AC2. A finding that names only the duplicate costs the reader the search
    this gate exists to save: the entry AND the package it is imported from."""
    _write(
        repo,
        "client/src/components/DeleteViewConfirmModal.tsx",
        _declaration("DeleteViewConfirmModal"),
    )
    _stage(repo)

    result = _run(repo, _kit(tmp_path))

    line = next(
        (line for line in result.stdout.splitlines() if "DeleteViewConfirmModal" in line), ""
    )
    assert FIXTURE_ENTRY in line, result.stdout
    assert FIXTURE_PACKAGE in line, result.stdout


def test_the_finding_names_the_file_and_the_declaration_line(repo: Path, tmp_path: Path):
    """AC2. `path:line:` — and the line is the DECLARATION's, not line 1.

    The declaration here sits on line 3 (two lines of import and blank above
    it), so a gate that hardcodes `:1` or reports the file alone fails."""
    rel = "client/src/components/ConfirmRunStageModal.tsx"
    source = _declaration("ConfirmRunStageModal")
    _write(repo, rel, source)
    _stage(repo)
    expected = next(
        i for i, line in enumerate(source.splitlines(), start=1) if "export function" in line
    )

    result = _run(repo, _kit(tmp_path))

    assert f"{rel}:{expected}" in result.stdout, (expected, result.stdout)


# --------------------------------------------------------------------------- #
# AC3 — scoped to a declaration line this run added
# --------------------------------------------------------------------------- #


def test_editing_the_body_of_an_existing_component_yields_no_candidates(repo: Path, tmp_path: Path):
    """AC3. The 32 modals already here must not block every commit touching one.

    The declaration line is untouched; only the body changes."""
    rel = "client/src/components/DeleteTicketConfirmModal.tsx"
    (repo / rel).write_text(
        _declaration("DeleteTicketConfirmModal").replace(
            "return open ? <div /> : null;", "return open ? <section /> : null;"
        ),
        encoding="utf-8",
    )
    _stage(repo)

    result = _run(repo, _kit(tmp_path))

    assert _reported(result) == set(), result.stdout
    assert result.returncode == 0, result.stdout
    assert _examined(result) == 1, "the file was still examined; it simply had no candidate"


def test_a_component_newly_declared_in_an_existing_file_is_reported(repo: Path, tmp_path: Path):
    """AC3, the positive arm. File-level `--diff-filter=A` cannot see this: the
    file is modified, and the new declaration is inside it."""
    rel = "client/src/components/DeleteTicketConfirmModal.tsx"
    (repo / rel).write_text(
        _declaration("DeleteTicketConfirmModal")
        + "\n"
        + "export function ImportTicketsConfirmModal() { return null; }\n",
        encoding="utf-8",
    )
    _stage(repo)

    result = _run(repo, _kit(tmp_path))

    assert _reported(result) == {"ImportTicketsConfirmModal"}, result.stdout
    assert result.returncode == 0, result.stdout


def test_a_renamed_declaration_line_yields_the_new_name_and_not_the_old(repo: Path, tmp_path: Path):
    """AC3, the renamed half. The DECLARATION line is what is renamed, so it is
    in the added-line set; the old name left the tree and must not be named."""
    rel = "client/src/components/DeleteTicketConfirmModal.tsx"
    (repo / rel).write_text(
        _declaration("DeleteTicketConfirmModal").replace(
            "DeleteTicketConfirmModal", "BranchCheckoutConfirmModal"
        ),
        encoding="utf-8",
    )
    _stage(repo)

    result = _run(repo, _kit(tmp_path))

    assert _reported(result) == {"BranchCheckoutConfirmModal"}, result.stdout


def test_a_pure_file_rename_adds_no_declaration_line_and_reports_nothing(
    repo: Path, tmp_path: Path
):
    """AC3's leading clause. git reports a 100%-similar move as `R100` with no
    hunks at all, so the declaration line is not in the added set and the
    component is not newly declared. A gate that whitelists renamed PATHS instead
    reports every modal anyone moves."""
    (repo / "client" / "src" / "components" / "dialogs").mkdir(parents=True)
    _git(
        repo,
        "mv",
        "client/src/components/DeleteTicketConfirmModal.tsx",
        "client/src/components/dialogs/DeleteTicketConfirmModal.tsx",
    )
    assert "R100" in _git(repo, "diff", "--raw", "-M", "HEAD"), "the premise: git calls it R100"

    result = _run(repo, _kit(tmp_path))

    assert _reported(result) == set(), result.stdout
    assert result.returncode == 0, result.stdout


# --------------------------------------------------------------------------- #
# AC4 — the two arms: actionable here, or reported only
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("field", ["dependencies", "devDependencies", "peerDependencies"])
@pytest.mark.parametrize("manifest", ["package.json", "client/package.json"])
def test_a_repo_that_declares_the_kit_fails_naming_the_entry_and_the_file(
    repo: Path, tmp_path: Path, field: str, manifest: str
):
    """AC4, the failing arm. All three dependency fields and a nested manifest:
    `client/package.json` is where loregarden would take the dependency, and a
    gate that reads only the root one is off in exactly that case."""
    _write(repo, manifest, _declares(field=field))
    _write(
        repo,
        "client/src/components/DeleteViewConfirmModal.tsx",
        _declaration("DeleteViewConfirmModal"),
    )
    _stage(repo)

    result = _run(repo, _kit(tmp_path))

    assert result.returncode != 0, result.stdout
    assert result.returncode != _EX_UNAVAILABLE, "a readable catalog is not an unavailable gate"
    assert KIT_PACKAGE in result.stdout, result.stdout
    assert manifest in result.stdout, result.stdout
    assert "DeleteViewConfirmModal" in result.stdout, result.stdout


def test_a_repo_that_declares_it_nowhere_reports_on_stdout_and_exits_zero(
    repo: Path, tmp_path: Path
):
    """AC4, the report-only arm — the one loregarden's own commits exercise, since
    neither its root nor its client manifest declares the kit. A gate that blocks a
    commit on a finding nothing here could act on is a gate everyone waives."""
    _write(
        repo,
        "client/src/components/DeleteViewConfirmModal.tsx",
        _declaration("DeleteViewConfirmModal"),
    )
    _stage(repo)

    result = _run(repo, _kit(tmp_path))

    assert result.returncode == 0, result.stdout
    assert "DeleteViewConfirmModal" in result.stdout, "exit 0 must not mean silence"
    assert FIXTURE_ENTRY in result.stdout, result.stdout


def test_a_node_modules_manifest_does_not_make_the_finding_actionable(repo: Path, tmp_path: Path):
    """AC4. `node_modules` is full of manifests that depend on everything. Reading
    them turns the report-only arm into the failing arm in every installed repo."""
    _write(repo, "client/node_modules/some-dep/package.json", _declares())
    _write(
        repo,
        "client/src/components/DeleteViewConfirmModal.tsx",
        _declaration("DeleteViewConfirmModal"),
    )
    _stage(repo)

    result = _run(repo, _kit(tmp_path))

    assert result.returncode == 0, result.stdout
    assert "DeleteViewConfirmModal" in result.stdout, result.stdout


def test_a_nested_checkouts_manifest_does_not_make_the_finding_actionable(
    repo: Path, tmp_path: Path
):
    """A worktree under `.claude/worktrees` is another branch's tree. Its manifest
    declaring the kit says nothing about whether THIS checkout can import it."""
    _write(repo, ".gitignore", ".claude/worktrees/\n")
    _write(repo, ".claude/worktrees/copy/.git", "gitdir: /nonexistent\n")
    _write(repo, ".claude/worktrees/copy/client/package.json", _declares())
    _write(
        repo,
        "client/src/components/DeleteViewConfirmModal.tsx",
        _declaration("DeleteViewConfirmModal"),
    )
    _stage(repo)

    result = _run(repo, _kit(tmp_path))

    assert result.returncode == 0, result.stdout
    assert "DeleteViewConfirmModal" in result.stdout, result.stdout


def test_a_manifest_that_is_not_json_is_reported_rather_than_swallowed(repo: Path, tmp_path: Path):
    """Spec A4. An unparseable manifest is treated as "does not declare the kit",
    and SAYS so: a bare `except` here is the silent failure the repo's own rule
    refuses, and it silently downgrades the failing arm to report-only."""
    _write(repo, "client/package.json", "{ not json ,,,")
    _write(
        repo,
        "client/src/components/DeleteViewConfirmModal.tsx",
        _declaration("DeleteViewConfirmModal"),
    )
    _stage(repo)

    result = _run(repo, _kit(tmp_path))

    assert result.returncode == 0, result.stdout
    assert "client/package.json" in result.stdout, "the manifest it could not read is named"


@pytest.mark.parametrize("hazard", ["symlink_outside_the_repo", "not_a_regular_file"])
def test_a_manifest_the_gate_cannot_safely_read_decides_no_arm_and_still_returns(
    repo: Path, tmp_path: Path, hazard: str
):
    """AC4/AC6. The manifest walk reads working-tree files, so it answers to the
    same guard every other read in this directory does (`read_source_text`):
    a path inside the repository whose target is outside it is not a file this
    repository declares anything in, and a non-regular file is not a file at all.

    Both hazards are the ONE root cause — `Path.read_text()` on an rglob hit,
    with no resolve/boundary/regular-file check — so both arms are asserted here
    and a fix that guards only one of them still fails.

    `not_a_regular_file` is a FIFO: `read_text` on it blocks forever, so the gate
    never prints its verdict and never exits, and the commit or the CI job hangs
    with no output at all. A symlink to `/dev/zero` is the same defect allocating
    instead of blocking.
    """
    outside = tmp_path / "outside" / "package.json"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_text(_declares(), encoding="utf-8")

    manifest = repo / "client" / "package.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    if hazard == "symlink_outside_the_repo":
        manifest.symlink_to(outside)
    else:
        os.mkfifo(manifest)

    _write(
        repo,
        "client/src/components/DeleteViewConfirmModal.tsx",
        _declaration("DeleteViewConfirmModal"),
    )
    _stage(repo)

    args = [
        sys.executable,
        str(_CHECKER_PATH),
        "--repo",
        str(repo),
        "--scope",
        "worktree",
        "--kit",
        str(_kit(tmp_path)),
    ]
    try:
        result = subprocess.run(
            args, capture_output=True, text=True, cwd=repo, env=_env(), check=False, timeout=20
        )
    except subprocess.TimeoutExpired:
        pytest.fail(
            f"the gate never returned on a {hazard} `client/package.json`: it read a "
            "working-tree file without `read_source_text`'s regular-file check, so the "
            "commit and the CI job block forever with no verdict printed"
        )

    assert _examined(result) is not None, (
        f"the scope preamble's count must survive every path: {result.stdout!r}"
    )
    assert result.returncode == 0, (
        "a manifest this gate could not safely read declares nothing, so it must not "
        f"decide the failing arm: {result.stdout}"
    )
    assert "client/package.json" in result.stdout, (
        f"the manifest it refused to read is named, not swallowed: {result.stdout!r}"
    )


# --------------------------------------------------------------------------- #
# AC5 — the dependency arm is evaluated first and decides severity
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("declares", "expected_code"),
    [(True, _EX_UNAVAILABLE), (False, 0)],
    ids=["declares-the-kit", "declares-it-nowhere"],
)
def test_the_dependency_arm_decides_severity_when_the_catalog_is_unreadable(
    repo: Path, tmp_path: Path, declares: bool, expected_code: int
):
    """AC5. `lefthook.yml:329-340` runs this dispatcher as `ci-gates`, where 69
    fails the job and no `lore-eden` checkout exists. Without the precedence,
    every PR that adds one `.tsx` reddens CI."""
    if declares:
        _write(repo, "client/package.json", _declares())
    _write(
        repo,
        "client/src/components/DeleteViewConfirmModal.tsx",
        _declaration("DeleteViewConfirmModal"),
    )
    _stage(repo)

    result = _run(repo, tmp_path / "nowhere")

    assert result.returncode == expected_code, result.stdout + result.stderr
    assert "nowhere" in result.stdout, "the reason names the root it could not read"


def test_the_unreadable_catalog_arm_says_no_verdict_and_never_exits_zero(
    repo: Path, tmp_path: Path
):
    """AC6. 69 is `EX_UNAVAILABLE`, which `gate_runner` reads as
    `GateOutcome.UNAVAILABLE` and routes to a person. Exit 0 here would report a
    pass over a catalog nobody read."""
    _write(repo, "client/package.json", _declares())
    _write(
        repo,
        "client/src/components/DeleteViewConfirmModal.tsx",
        _declaration("DeleteViewConfirmModal"),
    )
    _stage(repo)

    result = _run(repo, tmp_path / "nowhere")

    assert result.returncode == _EX_UNAVAILABLE, result.stdout + result.stderr
    assert "no verdict" in result.stdout, result.stdout


def test_the_report_only_arm_names_the_catalog_it_could_not_read(repo: Path, tmp_path: Path):
    """AC5's exit-0 arm must still say why it has no answer. Exit 0 means two
    different things in this gate ("reported, not actionable" and "clean"), so a
    silent 0 is the one output that cannot be told apart from a pass."""
    _write(
        repo,
        "client/src/components/DeleteViewConfirmModal.tsx",
        _declaration("DeleteViewConfirmModal"),
    )
    _stage(repo)

    result = _run(repo, tmp_path / "nowhere")

    assert result.returncode == 0, result.stdout
    assert KIT_PACKAGE in result.stdout, "it says nothing here could import the kit"


# --------------------------------------------------------------------------- #
# AC6 — the scope preamble runs before the catalog is read
# --------------------------------------------------------------------------- #


def test_the_examined_line_is_printed_before_the_catalog_is_read(repo: Path, tmp_path: Path):
    """AC6, as an ORDERING. `resolve_gate_scope` prints the count itself
    (`precommit_git_diff.py:1186`), so reading the catalog first and raising puts
    the 69 on a run that never said what it examined. The ordering is the fix."""
    _write(repo, "client/package.json", _declares())
    _write(
        repo,
        "client/src/components/DeleteViewConfirmModal.tsx",
        _declaration("DeleteViewConfirmModal"),
    )
    _stage(repo)

    result = _run(repo, tmp_path / "nowhere")

    lines = result.stdout.splitlines()
    examined_at = next(i for i, text in enumerate(lines) if _EXAMINED_RE.search(text))
    verdict_at = next(i for i, text in enumerate(lines) if "no verdict" in text)
    assert examined_at < verdict_at, result.stdout
    assert _examined(result) == 1, result.stdout


def test_the_examined_line_is_printed_on_the_zero_candidate_path(repo: Path, tmp_path: Path):
    """AC6. "no findings" and "no input" must be different outputs. A `.tsx` with
    no new declaration is the former; the count is what says so."""
    _write(repo, "client/src/components/notes.tsx", "export const helperCount = 2;\n")
    _stage(repo)

    result = _run(repo, _kit(tmp_path))

    assert _examined(result) == 1, result.stdout
    assert result.returncode == 0, result.stdout


def test_the_examined_line_counts_both_ts_and_tsx_files(repo: Path, tmp_path: Path):
    """AC6. `workspace-gates.sh` hands a `ts`-tagged gate both suffixes, and
    `test_gate_verdict_lines.py` fails any dispatched gate that reports a zero
    count on a branch that changed `client/src/base.ts`."""
    _write(repo, "client/src/base.ts", "export const x = 1;\n")
    _write(repo, "client/src/components/Panel.tsx", "export const panelGap = 4;\n")
    _stage(repo)

    result = _run(repo, _kit(tmp_path))

    assert _examined(result) == 2, result.stdout


def test_a_run_with_no_graded_files_at_all_still_announces_its_count(repo: Path, tmp_path: Path):
    """AC6. A Python-only diff: zero files, still a verdict line, and no kit
    checkout needed — the catalog is read lazily, only when a candidate exists."""
    _write(repo, "server/thing.py", "x = 1\n")
    _stage(repo)

    result = _run(repo, tmp_path / "nowhere")

    assert _examined(result) == 0, result.stdout
    assert result.returncode == 0, result.stdout


# --------------------------------------------------------------------------- #
# AC7 — the `block-ok:` waiver, and a waiver too thin to be a decision
# --------------------------------------------------------------------------- #


def test_a_substantive_reason_on_the_declaration_line_suppresses_the_finding(
    repo: Path, tmp_path: Path
):
    """AC7. The genuinely-right case: the kit's block does not fit, said in
    writing. `ts_theme_check.cjs` is the precedent for a waiver on the span."""
    marker = symbol("WAIVER_MARKER", "R4")
    _write(
        repo,
        "client/src/components/DeleteViewConfirmModal.tsx",
        _declaration(
            "DeleteViewConfirmModal",
            waiver=f"{marker} ConfirmDialog has no async-validation slot",
        ),
    )
    _stage(repo)

    result = _run(repo, _kit(tmp_path))

    assert _reported(result) == set(), result.stdout
    assert result.returncode == 0, result.stdout


def test_a_substantive_reason_in_the_comment_block_above_suppresses_the_finding(
    repo: Path, tmp_path: Path
):
    """AC7. `gate_waivers.cjs` walks up the comment block above the flagged span,
    because a reason long enough to be checked rarely fits on the line."""
    marker = symbol("WAIVER_MARKER", "R4")
    _write(
        repo,
        "client/src/components/DeleteViewConfirmModal.tsx",
        _declaration(
            "DeleteViewConfirmModal",
            above=(
                "// This dialog validates against the server before it closes, and\n"
                f"// {marker} ConfirmDialog cannot hold an async validation step\n"
            ),
        ),
    )
    _stage(repo)

    result = _run(repo, _kit(tmp_path))

    assert _reported(result) == set(), result.stdout
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize("reason", ["", "nope"], ids=["no-reason", "four-chars"])
@pytest.mark.parametrize("declares", [True, False], ids=["dependency-arm", "report-only-arm"])
def test_a_thin_waiver_is_itself_a_finding_that_exits_one_in_both_arms(
    repo: Path, tmp_path: Path, reason: str, declares: bool
):
    """AC7 / spec A6. Writing a reason needs no dependency on the kit, so the
    finding is actionable in EVERY repository — which is why the report-only arm's
    exit 0 does not cover it. `md_report_check.py` already treats its own thin
    waiver this way (`MIN_WAIVER_REASON_CHARS = 12`)."""
    marker = symbol("WAIVER_MARKER", "R4")
    assert symbol("MIN_WAIVER_REASON_CHARS", "R4") == 12, "the floor gate_waivers.cjs:10 sets"
    if declares:
        _write(repo, "client/package.json", _declares())
    rel = "client/src/components/DeleteViewConfirmModal.tsx"
    source = _declaration("DeleteViewConfirmModal", waiver=f"{marker} {reason}".rstrip())
    _write(repo, rel, source)
    _stage(repo)
    expected = next(i for i, line in enumerate(source.splitlines(), start=1) if marker in line)

    result = _run(repo, _kit(tmp_path))

    assert result.returncode == 1, result.stdout
    assert f"{rel}:{expected}" in result.stdout, (expected, result.stdout)
    assert marker in result.stdout, result.stdout


def test_a_thin_waiver_is_a_finding_even_where_the_kit_covers_nothing(repo: Path, tmp_path: Path):
    """AC7, pushed. The marker is a claim someone thought about the case; an
    unexamined claim is the finding whether or not the catalog had an answer.
    Without this, a gate that only checks waivers on names it already reported
    lets `// block-ok:` sit on anything."""
    marker = symbol("WAIVER_MARKER", "R4")
    _write(
        repo,
        f"client/src/components/{UNCOVERED_COMPONENT}.tsx",
        _declaration(UNCOVERED_COMPONENT, waiver=f"{marker}"),
    )
    _stage(repo)

    result = _run(repo, _kit(tmp_path))

    assert result.returncode == 1, result.stdout
    assert marker in result.stdout, result.stdout


# --------------------------------------------------------------------------- #
# AC8 — one parser of the export map
# --------------------------------------------------------------------------- #


def test_the_checker_imports_the_shipped_generator_and_resolver(repo: Path):
    """AC8. The gate and the block-catalog MCP tool must answer from one code
    path. Identity, not equality: a copy that agrees today diverges on the next
    change to either, and they diverge on exactly the exports that matter."""
    del repo
    assert symbol("build_catalog", "R2") is build_catalog
    assert symbol("blocks_covering_name", "R2") is blocks_covering_name


def test_the_gate_and_the_block_catalog_tool_resolve_the_same_entry_keys(
    db_session: Session, tmp_path: Path
):
    """AC8, the behavioural half: one tree, two callers, the same entry keys."""
    library = tmp_path / "lore-eden"
    subdir = kit_subdir()
    kit = library / subdir if subdir else library
    write_kit(kit, modules=FIXTURE_MODULES, name=FIXTURE_PACKAGE)
    db_session.add(Workspace(slug=LIBRARY_WORKSPACE_SLUG, name="lore-eden", repo_path=str(library)))
    db_session.commit()

    from_gate = {entry.key for entry in symbol("catalog_entries", "R2")(kit)}
    reply = look_up_blocks(db_session)

    assert reply["reason"] == "", reply["reason"]
    assert from_gate == {entry.key for entry in reply["entries"]}
    assert FIXTURE_ENTRY in {entry.name for entry in reply["entries"]}


def _dotted(node: ast.expr) -> str:
    """`re.compile` for an `ast.Attribute` chain, the bare name for an `ast.Name`."""
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    return node.id if isinstance(node, ast.Name) else ""


def test_the_checker_defines_no_second_reader_of_its_own():
    """AC8, the structural half. A behavioural equality test alone passes a
    second parser that happens to agree today; this is what makes the criterion
    hold tomorrow. Any regex literal in the checker that mentions `export` is a
    reader it wrote rather than imported."""
    source = _CHECKER_PATH.read_text(encoding="utf-8") if _CHECKER_PATH.is_file() else ""
    if not source:
        pytest.fail(f"lg-carry-product-3360 R1 adds `{_CHECKER_PATH.name}`; it is not there")
    patterns = [
        arg.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and _dotted(node.func) in ("re.compile", "compile")
        for arg in node.args[:1]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
    ]
    offenders = [pattern for pattern in patterns if "export" in pattern.lower()]
    assert offenders == [], (
        f"the checker compiles its own export/declaration pattern {offenders}; import "
        "block_catalog's reader instead — two parsers for one argument is a hole, and "
        "they diverge on exactly the exports that matter"
    )


# --------------------------------------------------------------------------- #
# AC11 — resolving the kit, including from a ticket worktree
# --------------------------------------------------------------------------- #


def test_the_kit_flag_is_popped_before_the_shared_parser(repo: Path):
    """AC11 / plan R7. `parse_gate_argv` keeps only args ending in its suffix, so
    an un-popped `--kit` and its value vanish in silence and the gate falls back
    to convention: a flag that looks accepted and does nothing."""
    del repo
    rest, kit = symbol("pop_kit_flag", "R6")(
        ["--kit", "/k", "--repo", "/r", "--scope", "worktree", "a.tsx"]
    )

    assert kit == "/k"
    assert "--kit" not in rest and "/k" not in rest
    assert rest == ["--repo", "/r", "--scope", "worktree", "a.tsx"]


def test_a_kit_flag_pointing_nowhere_changes_the_verdict(repo: Path, tmp_path: Path):
    """AC11. The flag is proven by the verdict moving, in both directions: a
    silently dropped `--kit` would fall back to the real kit, which declares zero
    `@covers` and reports nothing — indistinguishable from "the flag worked"
    unless the pointing-nowhere arm is asserted too."""
    _write(
        repo,
        "client/src/components/DeleteViewConfirmModal.tsx",
        _declaration("DeleteViewConfirmModal"),
    )
    _stage(repo)

    covered = _run(repo, _kit(tmp_path))
    nowhere = _run(repo, tmp_path / "not-a-directory")

    assert "DeleteViewConfirmModal" in covered.stdout, covered.stdout
    assert "DeleteViewConfirmModal" not in nowhere.stdout, nowhere.stdout
    assert "not-a-directory" in nowhere.stdout, nowhere.stdout


def test_the_env_var_resolves_the_kit_when_no_flag_is_given(repo: Path, tmp_path: Path):
    """AC11, step 2. `$LOREGARDEN_BLOCK_KIT` exists so the kit can be pointed
    somewhere else without touching the gate."""
    kit = _kit(tmp_path)
    _write(
        repo,
        "client/src/components/DeleteViewConfirmModal.tsx",
        _declaration("DeleteViewConfirmModal"),
    )
    _stage(repo)

    result = _run(repo, None, env=_env(LOREGARDEN_BLOCK_KIT=str(kit)))

    assert "DeleteViewConfirmModal" in result.stdout, result.stdout
    assert FIXTURE_ENTRY in result.stdout, result.stdout


def test_the_resolution_order_prefers_the_flag_over_the_env_var(repo: Path, tmp_path: Path):
    """AC11. Order, not merely presence: with both set the flag wins, which is
    what makes a one-off override predictable on a machine that exports the var."""
    del repo
    flag = _kit(tmp_path)
    other = write_kit(tmp_path / "other-kit", modules=FIXTURE_MODULES, name="@other/ui")

    resolved = symbol("resolve_kit_root", "R6")(
        str(flag), environ={"LOREGARDEN_BLOCK_KIT": str(other)}
    )

    assert Path(resolved).resolve() == flag.resolve()


def test_the_kit_resolves_from_a_ticket_worktree_via_the_git_common_dir(tmp_path: Path):
    """AC11, step 4 — plan R2, the risk that makes the gate unavailable in every
    orchestrated run's pre-commit.

    A linked worktree runs the WORKTREE's own copy of the script, whose checkout
    sibling (`<worktree>/../lore-eden/ts`) is not there, while
    `git rev-parse --path-format=absolute --git-common-dir` still points at the
    primary checkout, whose sibling is the real kit. Laid out exactly that way:
    nothing beside the worktree, the kit beside the primary.
    """
    require_checker()
    workspace = tmp_path / "workspace"
    primary = workspace / "loregarden"
    (primary / ".lefthook" / "scripts").mkdir(parents=True)
    primary.joinpath("package.json").write_text('{"name": "app"}\n', encoding="utf-8")
    _git(primary, "init", "-q", "-b", "main", ".")
    _git(primary, "config", "user.email", "t@example.com")
    _git(primary, "config", "user.name", "t")
    _git(primary, "commit", "-q", "--allow-empty", "-m", "base")
    write_kit(workspace / "lore-eden" / (kit_subdir() or "."), modules=FIXTURE_MODULES)

    worktree = workspace / ".worktrees" / "ticket-x"
    _git(primary, "worktree", "add", "-q", "-b", "ticket-x", str(worktree))
    scripts = worktree / ".lefthook" / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    for name in (
        _CHECKER_PATH.name,
        "checkout_walk.py",
        "precommit_git_diff.py",
        "gate_python_guard.py",
    ):
        (scripts / name).write_bytes((_SCRIPTS / name).read_bytes())
    _write(
        worktree,
        "client/src/components/DeleteViewConfirmModal.tsx",
        _declaration("DeleteViewConfirmModal"),
    )
    _git(worktree, "add", "-A")

    result = subprocess.run(
        [
            sys.executable,
            str(scripts / _CHECKER_PATH.name),
            "--repo",
            str(worktree),
            "--scope",
            "worktree",
        ],
        capture_output=True,
        text=True,
        cwd=worktree,
        env=_env(),
        check=False,
    )

    assert "DeleteViewConfirmModal" in result.stdout, result.stdout + result.stderr
    assert FIXTURE_ENTRY in result.stdout, result.stdout


# --------------------------------------------------------------------------- #
# Determinism
# --------------------------------------------------------------------------- #


def test_the_same_run_twice_produces_identical_output(repo: Path, tmp_path: Path):
    """A gate whose finding ORDER moves between runs cannot be diffed, and its
    output cannot be asserted on by anything downstream."""
    kit = _kit(tmp_path)
    _declare_the_census(repo)

    first = _run(repo, kit)
    second = _run(repo, kit)

    assert _reported(first) == set(CENSUSED_CONFIRM_MODALS), first.stdout
    assert first.stdout == second.stdout
    assert first.returncode == second.returncode


def test_a_waiver_outside_the_comment_block_above_does_not_suppress_the_finding(
    repo: Path, tmp_path: Path
):
    """AC7 pins the waiver's scope to `gate_waivers.cjs`'s contract: the flagged
    span, or the comment block DIRECTLY above it (`startOf` walks up only while
    the previous line is still comment). A reason written elsewhere in the file —
    a module docblock, an unrelated comment — waives the span it was written for
    and nothing else. Scoped to the whole file instead, one reason written once
    turns the gate off for every component that file ever declares, including
    ones a later change adds, which is the waived-everywhere gate this ticket
    exists against.
    """
    marker = symbol("WAIVER_MARKER", "R4")
    _write(
        repo,
        "client/src/components/DeleteViewConfirmModal.tsx",
        f"/**\n * Hive overlay helpers.\n *\n * {marker} SplitPane has no draggable seam here\n */\n"
        "\n"
        "import React from 'react';\n"
        "\n"
        "export function DeleteViewConfirmModal({ open }: { open: boolean }) {\n"
        "  return open ? <div /> : null;\n"
        "}\n",
    )
    _stage(repo)

    result = _run(repo, _kit(tmp_path))

    assert "DeleteViewConfirmModal" in _reported(result), result.stdout
