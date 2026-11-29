"""A census that asks for `package_trees` reads trees parsed before its call began."""

from __future__ import annotations

from tests import source_ast


def test_a_census_after_package_trees_parses_nothing_in_its_call(package_trees):
    """The parse is session setup, which the per-test ceiling does not time; a
    census's own call then only reads the shared trees, whatever ran first."""
    paths = sorted(source_ast.PACKAGE.rglob("*.py"))
    assert sorted(package_trees) == paths
    misses = source_ast._parse.cache_info().misses
    for path in paths:
        assert source_ast.parse_path(path) is package_trees[path]
    assert source_ast._parse.cache_info().misses == misses
