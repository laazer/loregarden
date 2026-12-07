"""Ranking for the composer's `@` reference picker."""

from unittest import mock

import pytest
from loregarden.config import settings
from loregarden.models.domain import Workspace
from loregarden.services import path_search
from loregarden.services.path_search import search_workspace_paths


@pytest.fixture
def search_repo(tmp_path, monkeypatch):
    repo = tmp_path / "loregarden"
    (repo / "client" / "src" / "components").mkdir(parents=True)
    (repo / "client" / "src" / "components" / "AppActionBar.tsx").write_text("x", encoding="utf-8")
    (repo / "client" / "src" / "components" / "CopilotDock.tsx").write_text("x", encoding="utf-8")
    (repo / "server" / "loregarden").mkdir(parents=True)
    (repo / "server" / "loregarden" / "main.py").write_text("x", encoding="utf-8")
    (repo / "node_modules" / "junk").mkdir(parents=True)
    (repo / "node_modules" / "junk" / "AppActionBar.tsx").write_text("x", encoding="utf-8")
    (repo / ".hidden").write_text("x", encoding="utf-8")
    (repo / ".cache").mkdir()
    (repo / ".cache" / "hidden_inside.txt").write_text("x", encoding="utf-8")
    (repo / "README.md").write_text("x", encoding="utf-8")
    monkeypatch.setattr("loregarden.config.settings.repo_root", repo.resolve())
    monkeypatch.setattr(settings, "browse_root", str(tmp_path))
    return repo


@pytest.fixture
def search_workspace(search_repo):
    return Workspace(slug="demo", name="Demo", repo_path=".")


def test_empty_query_returns_top_level_dirs_first(search_workspace):
    results = search_workspace_paths(search_workspace, "")
    assert [entry["name"] for entry in results] == ["client", "server", "README.md"]


def test_subsequence_match_finds_nested_file(search_workspace):
    results = search_workspace_paths(search_workspace, "appact")
    assert results[0]["repo_path"] == "client/src/components/AppActionBar.tsx"
    assert results[0]["kind"] == "file"


def test_blocked_and_hidden_paths_are_never_offered(search_workspace):
    paths = {entry["repo_path"] for entry in search_workspace_paths(search_workspace, "a")}
    assert not any(path.startswith("node_modules") for path in paths)
    # A query each hidden name matches, so leaving them out is the filter's doing.
    hidden = {entry["repo_path"] for entry in search_workspace_paths(search_workspace, "hidden")}
    assert hidden == set()


def test_the_walk_stops_once_it_has_scanned_its_cap(search_workspace, search_repo):
    real_walk = path_search.os.walk
    visited: list[str] = []

    def counting_walk(root):
        for step in real_walk(root):
            visited.append(step[0])
            yield step

    with (
        mock.patch.object(path_search, "MAX_SCANNED_ENTRIES", 2),
        mock.patch.object(path_search.os, "walk", counting_walk),
    ):
        results = search_workspace_paths(search_workspace, "x", limit=50)

    assert visited == [str(search_repo.resolve())], "the top level alone fills the cap"
    assert len(results) <= 2


def test_directories_are_matchable(search_workspace):
    results = search_workspace_paths(search_workspace, "components")
    assert results[0]["repo_path"] == "client/src/components"
    assert results[0]["kind"] == "directory"


def test_limit_is_capped_and_respected(search_workspace):
    assert len(search_workspace_paths(search_workspace, "", limit=2)) == 2


@pytest.mark.parametrize(
    ("haystack", "needle", "span"),
    [
        ("appactionbar.tsx", "acb", 10),
        ("xaxbxc", "abc", 5),
        ("abc", "", 0),
        ("abc", "abd", None),
        ("", "a", None),
    ],
)
def test_a_subsequence_spans_from_its_first_character_to_its_last(haystack, needle, span):
    assert path_search._subsequence_span(haystack, needle) == span


def test_a_scattered_query_still_finds_the_file_by_subsequence(search_workspace):
    results = search_workspace_paths(search_workspace, "acb")
    assert results[0]["repo_path"] == "client/src/components/AppActionBar.tsx"
