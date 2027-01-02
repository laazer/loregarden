"""A census that asks for `package_trees` reads trees parsed before its call began."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import pytest
from tests import source_ast
from tests.package_tree_lock import shared as package_tree_shared
from tests.package_tree_scratch import scratch_modules

_REWRITE_MARK = "\n# package-tree-drift pin\n"
_ADD_NAME = "_package_tree_drift_add.py"
_REWRITE_NAME = "_package_tree_drift_rewrite.py"
_REMOVE_NAME = "_package_tree_drift_remove.py"


def _repo_relative(path: Path) -> str:
    return path.resolve().relative_to(source_ast.PACKAGE.parent.parent).as_posix()


def _restore_trees(held: dict[str, ast.Module]) -> None:
    source_ast._TREES.clear()
    source_ast._TREES.update(held)


@contextmanager
def _as_if_parsed(
    package_trees: dict[Path, ast.Module], *names: str, adds: bool = False
) -> Iterator[tuple[Path, ...]]:
    """Throwaway modules, held as though session setup had parsed them.

    Never a real module: see `package_tree_scratch`. ``adds`` also yields the
    path of one the pin writes itself, which nothing has parsed.
    """
    assert source_ast._SNAPSHOT is not None
    held_trees = dict(source_ast._TREES)
    with scratch_modules(*names, absent=(_ADD_NAME,) if adds else ()) as paths:
        parsed = paths[: len(names)]
        texts = {path: path.read_text(encoding="utf-8") for path in parsed}
        trees = {path: source_ast.parse_path(path) for path in parsed}
        try:
            with (
                mock.patch.dict(source_ast._SNAPSHOT, texts),
                mock.patch.dict(package_trees, trees),
            ):
                yield paths
        finally:
            _restore_trees(held_trees)


def _census_failure(package_trees) -> str:
    with pytest.raises(AssertionError) as caught:
        test_a_census_after_package_trees_parses_nothing_in_its_call(package_trees)
    return str(caught.value)


def test_a_census_after_package_trees_parses_nothing_in_its_call(package_trees):
    """The parse is session setup, which the per-test ceiling does not time; a
    census's own call then only reads the shared trees, whatever ran first."""
    with package_tree_shared():
        drift = source_ast.compare_live_package_to_snapshot()
        assert drift is not None
        assert drift.empty(), source_ast.census_drift_message(drift)
        paths = sorted(source_ast.PACKAGE.rglob("*.py"))
        assert sorted(package_trees) == paths
        held = len(source_ast._TREES)
        for path in paths:
            assert source_ast.parse_path(path) is package_trees[path]
        assert len(source_ast._TREES) == held


@pytest.mark.xdist_group("package_tree_live_drift")
def test_a_rewrite_fails_the_census_with_the_d4_sentence(package_trees):
    """AC1: a mid-run rewrite names the path and the cause, not two ast.Module reprs."""
    with _as_if_parsed(package_trees, _REWRITE_NAME) as (path,):
        relative = _repo_relative(path)
        path.write_text(path.read_text(encoding="utf-8") + _REWRITE_MARK, encoding="utf-8")
        message = _census_failure(package_trees)
    assert f"{relative}: the source text changed after session setup" in message
    assert "ast.Module" not in message
    test_a_census_after_package_trees_parses_nothing_in_its_call(package_trees)


@pytest.mark.xdist_group("package_tree_live_drift")
def test_an_add_fails_the_census_before_the_path_list_assert(package_trees):
    """AC2: an added path is named as added, not as a bare path-list mismatch."""
    with _as_if_parsed(package_trees, adds=True) as (added,):
        relative = _repo_relative(added)
        added.write_text("# added after session setup\n", encoding="utf-8")
        message = _census_failure(package_trees)
    assert f"{relative}: added after session setup" in message
    assert "the source text changed after session setup" not in message
    assert "ast.Module" not in message
    test_a_census_after_package_trees_parses_nothing_in_its_call(package_trees)


@pytest.mark.xdist_group("package_tree_live_drift")
def test_a_remove_fails_the_census_before_the_path_list_assert(package_trees):
    """AC2: a removed path is named as removed, not as a bare path-list mismatch."""
    with _as_if_parsed(package_trees, _REMOVE_NAME) as (path,):
        relative = _repo_relative(path)
        path.unlink()
        message = _census_failure(package_trees)
    assert f"{relative}: removed after session setup" in message
    assert "the source text changed after session setup" not in message
    test_a_census_after_package_trees_parses_nothing_in_its_call(package_trees)


@pytest.mark.xdist_group("package_tree_live_drift")
def test_mixed_drift_lists_rewrite_then_add_then_remove(package_trees):
    """Break: reporting only the first drifted path, or calling an add a rewrite."""
    with _as_if_parsed(package_trees, _REWRITE_NAME, _REMOVE_NAME, adds=True) as paths:
        rewritten, removed, added = paths
        rewritten.write_text(
            rewritten.read_text(encoding="utf-8") + _REWRITE_MARK, encoding="utf-8"
        )
        added.write_text("# added after session setup\n", encoding="utf-8")
        removed.unlink()
        message = _census_failure(package_trees)
    rewrite_line = f"{_repo_relative(rewritten)}: the source text changed after session setup"
    add_line = f"{_repo_relative(added)}: added after session setup"
    remove_line = f"{_repo_relative(removed)}: removed after session setup"
    assert rewrite_line in message
    assert add_line in message
    assert remove_line in message
    assert message.index(rewrite_line) < message.index(add_line) < message.index(remove_line)


@pytest.mark.xdist_group("package_tree_live_drift")
def test_mtime_only_is_not_census_drift(package_trees):
    """mtime-only is not drift: the identity census still holds."""
    with _as_if_parsed(package_trees, _REWRITE_NAME) as (path,):
        path.touch()
        test_a_census_after_package_trees_parses_nothing_in_its_call(package_trees)


def test_a_stable_tree_census_still_asserts_identity_after_the_drift_check(package_trees):
    """AC8: path-list, parse_path identity, and _TREES size still run on a stable tree."""
    test_a_census_after_package_trees_parses_nothing_in_its_call(package_trees)


def test_a_reused_parse_answers_a_held_text_with_its_tree(package_trees):
    """The hook script gets the very tree the censuses share, and its own parse
    is not called for it."""
    path = next(iter(package_trees))
    unused = mock.Mock(side_effect=AssertionError("parsed a text the worker holds"))

    tree = source_ast.reusing_trees(unused)(path.read_text(encoding="utf-8"), path)

    assert tree is package_trees[path]


def test_a_reused_parse_passes_any_other_text_through_and_keeps_none_of_it():
    """A text the worker does not hold goes to the script's parse, so its
    refusals (a NUL byte, a syntax error) still reach the census, and the
    tree is not kept: the test files are ~400 MB that no census shares."""
    source = "value = 'held by no census in this worker'\n"
    sentinel = ast.Module(body=[], type_ignores=[])
    parse = mock.Mock(return_value=sentinel)
    held = len(source_ast._TREES)

    tree = source_ast.reusing_trees(parse)(source, Path("x.py"))

    assert tree is sentinel
    parse.assert_called_once_with(source, Path("x.py"))
    assert len(source_ast._TREES) == held
