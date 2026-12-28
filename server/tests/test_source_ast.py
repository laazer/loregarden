"""A census that asks for `package_trees` reads trees parsed before its call began."""

from __future__ import annotations

import ast
from pathlib import Path
from unittest import mock

from tests import source_ast


def test_a_census_after_package_trees_parses_nothing_in_its_call(package_trees):
    """The parse is session setup, which the per-test ceiling does not time; a
    census's own call then only reads the shared trees, whatever ran first."""
    paths = sorted(source_ast.PACKAGE.rglob("*.py"))
    assert sorted(package_trees) == paths
    held = len(source_ast._TREES)
    for path in paths:
        assert source_ast.parse_path(path) is package_trees[path]
    assert len(source_ast._TREES) == held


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
