"""Nested pytest suite for package-tree drift pins.

The outer suite does not collect this module: the filename is not `test_*.py`.
A pin names this file on a nested pytest command line so `package_trees` still
loads from `tests/conftest.py`. Drift happens inside the nested test, after the
session fixture has parsed, and is left in place until the outer pin restores
the live tree — restoring here would hide the session check.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from tests import source_ast

_ACTION = "LOREGARDEN_DRIFT_PIN_ACTION"
_REWRITE = "LOREGARDEN_DRIFT_PIN_REWRITE"
_REWRITE_TOO = "LOREGARDEN_DRIFT_PIN_REWRITE_TOO"
_ADD = "LOREGARDEN_DRIFT_PIN_ADD"
_REMOVE = "LOREGARDEN_DRIFT_PIN_REMOVE"
_SKIP_PACKAGE = "LOREGARDEN_DRIFT_PIN_SKIP_PACKAGE"


def _rewrite(path: Path) -> None:
    path.write_text(
        path.read_text(encoding="utf-8") + "\n# package-tree-drift pin\n", encoding="utf-8"
    )


def test_nested_suite_can_pass_without_the_package_fixture():
    """A worker that never asked for package_trees must still be able to pass."""
    assert True


def test_nested_suite_requests_package_trees_unless_skipped(request):
    if os.environ.get(_SKIP_PACKAGE) == "1":
        pytest.skip("this nested run is the no-package_trees pin")
    trees = request.getfixturevalue("package_trees")
    assert trees
    action = os.environ.get(_ACTION, "")
    if action in {"rewrite", "mixed"}:
        _rewrite(Path(os.environ[_REWRITE]))
        extra = os.environ.get(_REWRITE_TOO)
        if extra:
            _rewrite(Path(extra))
    if action in {"add", "mixed"}:
        Path(os.environ[_ADD]).write_text("# added after session setup\n", encoding="utf-8")
    if action in {"remove", "mixed"}:
        Path(os.environ[_REMOVE]).unlink()
    if action == "mtime":
        path = Path(os.environ[_REWRITE])
        path.touch()
    # Touching the cache the way a census does: a rewrite must not be restored
    # by this process, and parse_path of a rewritten file is allowed to miss.
    if action == "rewrite":
        source_ast.parse_path(Path(os.environ[_REWRITE]))
