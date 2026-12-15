"""The isolated database is the *target*, not only the engine.

`isolated_db` binds every module-global engine at a per-test SQLite file. That
alone leaves `settings.database_url` naming `data/loregarden.db`, which is what
every path answer is derived from — `resolved_database_path()`, the disk-usage
store, `local_instances`, and the primary-checkout write guard, which refuses a
write whose target IS the live control-plane database. In a worktree the guard's
other half (the code root being the primary checkout) is false, so the mismatch
hides; in CI the checkout IS the primary, so the same test turns red on the one
machine that gates a landing.
"""

from __future__ import annotations

from pathlib import Path

from loregarden.cli import mcp_tools
from loregarden.config import DEFAULT_DATABASE_URL, resolved_database_path
from loregarden.services.path_resolve import resolve_sqlite_path


def test_the_resolved_database_path_is_this_tests_own_file(tmp_path: Path) -> None:
    resolved = resolved_database_path()
    # This test's own file, in a directory of its own, and not under `tmp_path`:
    # `isolated_db` keeps it out of `tmp_path` so tests that enumerate `tmp_path`
    # answer for what they put there, and keeps its parent to itself because every
    # path answer treats that parent as the control plane's data directory.
    assert resolved.name == "pytest.db"
    assert resolved.parent.name.startswith("pytest-db")
    assert tmp_path not in resolved.parents


def test_the_live_control_plane_database_is_never_a_tests_target() -> None:
    live = resolve_sqlite_path(DEFAULT_DATABASE_URL, mcp_tools.CODE_ROOT.resolve())
    assert resolved_database_path() != live


def test_the_write_guard_passes_even_where_the_code_root_is_the_primary(monkeypatch) -> None:
    """The half CI supplies, with the half a test supplies: still not a refusal."""
    monkeypatch.setattr(mcp_tools, "primary_checkout", lambda _root: mcp_tools.CODE_ROOT.resolve())
    mcp_tools.refuse_primary_checkout_write("loregarden_update_ticket")
