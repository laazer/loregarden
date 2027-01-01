"""One parse per source text per test process, shared by the source censuses.

Dozens of tests assert something about every module in the package (every
writer of a column is guarded, every dispatcher asks the check, no module
resolves a base branch of its own) by parsing the whole tree. One full parse
of `loregarden/` costs about 2s of CPU on a quiet machine (several times that
under a loaded pre-push), and each of those tests paid it again.
A worker parses each module once and every census after the first reads the
cached tree.

A cache filled on first use bills the whole parse to whichever census runs
first in a worker, inside its call, which the per-test ceiling times
(`slow_test_ceiling.py`): `test_every_lane_hold_re_arms_its_stage` read 3.4-5.2s
on main's CI runs against a 5s ceiling, depending on whether it went first. So
a census of the package asks for the `package_trees` fixture, and the parse is
paid once per worker in session setup, which the ceiling does not time because
it belongs to no one test. The census's own time is then its analysis.

The cache is keyed on the source text, not the path, so a file edited between
two reads is parsed afresh, and a temporary module a test writes never aliases
the real one. The trees are shared: a caller must not mutate one (no
`NodeTransformer`, no attributes stamped onto nodes). Parse a private copy with
`ast.parse` when a test needs to.

A census that drives a hook script over the real tree cannot call
`parse_source`: the script parses each file itself, through its own
`parse_python_source`. `trees_reused_by` lets that script read the trees this
worker already holds, without adding to them.
"""

from __future__ import annotations

import ast
import gc
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from unittest import mock

import loregarden
import pytest
from tests.package_tree_lock import shared as package_tree_shared

#: The package every census of `package_trees` reads.
PACKAGE = Path(loregarden.__file__).resolve().parent

#: Every tree this worker has parsed, by its source text. A dict rather than a
#: `functools.cache`, so `reusing_trees` can look a text up without parsing it.
_TREES: dict[str, ast.Module] = {}

#: Path → source text captured when `package_trees` parsed. None until that
#: fixture runs, so a worker that never requested it does not check drift.
_SNAPSHOT: dict[Path, str] | None = None

#: Repo root: `PACKAGE` is `{repo}/server/loregarden`.
_REPO_ROOT = PACKAGE.parent.parent

_REWRITE_CENSUS = "{path}: the source text changed after session setup"
_ADD_CENSUS = "{path}: added after session setup"
_REMOVE_CENSUS = "{path}: removed after session setup"


@dataclass(frozen=True)
class PackageDrift:
    """Live `server/loregarden/**/*.py` versus the snapshot taken at parse."""

    changed: tuple[str, ...]
    added: tuple[str, ...]
    removed: tuple[str, ...]

    def empty(self) -> bool:
        return not (self.changed or self.added or self.removed)

    def path_count(self) -> int:
        return len(self.changed) + len(self.added) + len(self.removed)


def _parse(source: str) -> ast.Module:
    tree = _TREES.get(source)
    if tree is not None:
        return tree
    # A parse allocates a node per token and holds no cycles, yet each burst of
    # allocations sets off collector passes over the whole heap: with the
    # collector paused, a full parse of the package takes under half the time.
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        tree = ast.parse(source)
    finally:
        if was_enabled:
            gc.enable()
    _TREES[source] = tree
    return tree


def reusing_trees(
    parse: Callable[[str, Path], ast.Module],
) -> Callable[[str, Path], ast.Module]:
    """``parse``, answered from a tree this worker already holds for the same text.

    Any other text goes to ``parse`` and is not kept. The package's ~1,100
    modules are the trees the censuses share (about 250 MB per worker); the
    test files would add about 400 MB more that no census shares.

    A cached tree is what ``parse`` would return for that text: only a text
    that parsed is cached, so a text ``parse`` refuses (a NUL byte, a syntax
    error) always reaches it.
    """

    def parse_reusing(source: str, path: Path) -> ast.Module:
        tree = _TREES.get(source)
        return parse(source, path) if tree is None else tree

    return parse_reusing


@contextmanager
def trees_reused_by(gate: ModuleType) -> Iterator[None]:
    """While open, the hook script ``gate`` parses through `reusing_trees`.

    The patch goes on the script's own `parse_python_source` binding, not
    `precommit_git_diff`'s: several tests load a fresh copy of that module,
    and a script keeps the function it imported.
    """
    reusing = reusing_trees(gate.parse_python_source)
    with mock.patch.object(gate, "parse_python_source", reusing):
        yield


def parse_source(source: str, filename: str = "<unknown>") -> ast.Module:
    """The (shared, read-only) tree of ``source``.

    ``filename`` only names the file in a `SyntaxError`; a failed parse is not
    cached, so the second `ast.parse` raises with the name attached.
    """
    try:
        return _parse(source)
    except SyntaxError:
        return ast.parse(source, filename=filename)


def parse_path(path: Path) -> ast.Module:
    """The (shared, read-only) tree of the module at ``path``."""
    return parse_source(path.read_text(encoding="utf-8"), str(path))


def repo_relative_posix(path: Path) -> str:
    """Repo-relative POSIX path under `server/loregarden/`."""
    return path.resolve().relative_to(_REPO_ROOT).as_posix()


def compare_live_package_to_snapshot() -> PackageDrift | None:
    """Drift of the live package against the parse snapshot, or None if unparsed.

    mtime-only is not drift: a path whose text still matches is unchanged.
    """
    snapshot = _SNAPSHOT
    if snapshot is None:
        return None
    with package_tree_shared():
        held = {path.resolve(): text for path, text in snapshot.items()}
        live_paths = {path.resolve() for path in PACKAGE.rglob("*.py")}
        held_paths = set(held)
        changed: list[str] = []
        for path in sorted(live_paths & held_paths):
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                changed.append(repo_relative_posix(path))
                continue
            if text != held[path]:
                changed.append(repo_relative_posix(path))
        added = tuple(repo_relative_posix(path) for path in sorted(live_paths - held_paths))
        removed = tuple(repo_relative_posix(path) for path in sorted(held_paths - live_paths))
        return PackageDrift(tuple(changed), added, removed)


def census_drift_message(drift: PackageDrift) -> str:
    """Census assertion: rewrite lines, then added, then removed."""
    lines = [_REWRITE_CENSUS.format(path=path) for path in drift.changed]
    lines.extend(_ADD_CENSUS.format(path=path) for path in drift.added)
    lines.extend(_REMOVE_CENSUS.format(path=path) for path in drift.removed)
    return "\n".join(lines)


@pytest.fixture(name="package_trees", scope="session")
def _package_trees() -> dict[Path, ast.Module]:
    """Every module of the package, parsed into the shared cache before any census runs."""
    global _SNAPSHOT
    snapshot: dict[Path, str] = {}
    trees: dict[Path, ast.Module] = {}
    with package_tree_shared():
        for path in sorted(PACKAGE.rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            snapshot[path] = text
            trees[path] = parse_source(text, str(path))
    _SNAPSHOT = snapshot
    return trees
