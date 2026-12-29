from loregarden.services.agent_scope import crossed_paths, is_path_in_scope, layout_has_scopes


def test_is_path_in_scope():
    assert is_path_in_scope("server/loregarden/main.py", ("server",)) is True
    assert is_path_in_scope("server", ("server",)) is True
    assert is_path_in_scope("client/src/App.tsx", ("server",)) is False
    # A sibling directory that merely starts with the same prefix string
    # must not be treated as in-scope (e.g. "server2" vs "server").
    assert is_path_in_scope("server2/main.py", ("server",)) is False


def test_crossed_paths_names_the_owner_of_each_file():
    changed = ["server/a.py", "client/b.tsx", "docs/c.md", "clientele/d.ts"]
    assert crossed_paths("backend_implementer", changed) == {
        "frontend_implementer": ["client/b.tsx"]
    }
    assert crossed_paths("frontend_implementer", changed) == {
        "backend_implementer": ["server/a.py"]
    }
    assert crossed_paths("planner", changed) == {}


def test_fixtures_the_backend_regenerates_are_not_a_crossing():
    fixture = "client/src/test/fixtures/prod-shape/studio-agents.json"
    assert crossed_paths("backend_implementer", [fixture]) == {}


def test_a_layout_missing_either_tree_has_no_scopes(tmp_path):
    (tmp_path / "server").mkdir()
    assert not layout_has_scopes(tmp_path)
    (tmp_path / "client").mkdir()
    assert layout_has_scopes(tmp_path)
