"""A read from a build whose model is ahead of the database says so.

`refuse_stale_write` diagnoses one direction — a build OLDER than the database,
for writes. The other direction had no counterpart: a worktree off an
integration branch carrying an unlanded additive migration reads the live
database through `open_db_for_read`, which migrates nothing (it must not), so
the first statement selecting the new column died on a raw `OperationalError`
naming one column. Observed on lg-carry-product-3309: every `mcp call` from
`loregarden/lg-carry-product-825`'s worktree failed with
`no such column: tickets.source_ref`, read-only tools included, which
contradicts the "reads work from any checkout" sentence the docs carry at four
sites.

What is pinned here: the diagnosis fires only for a build that is genuinely
ahead AND a statement that names schema the database lacks; any other
`OperationalError` still propagates untouched; and a read whose statement
succeeds is not refused, because a read touching no unapplied column works.
"""

from __future__ import annotations

import sqlite3
from unittest.mock import MagicMock, patch

import pytest
from loregarden.cli import mcp_tools
from loregarden.cli.mcp_tools import (  # type: ignore[attr-defined]
    BuildAheadOfDatabaseError,
    _names_missing_schema,
)
from loregarden.db.shared_database_guard import UnshippedMigrationError
from loregarden.mcp.tool_ids import McpTool
from sqlalchemy.exc import OperationalError

READ = McpTool.GET_TICKET

#: The migrations the worktree build carries and the live database lacks.
PENDING = ["ticket_source_ref", "0141_later_still", "0142_later_again", "0143_and_one_more"]


def _operational(message: str, code: int = sqlite3.SQLITE_ERROR) -> OperationalError:
    """An `OperationalError` wrapping the sqlite3 error SQLite would raise."""
    orig = sqlite3.OperationalError(message)
    orig.sqlite_errorcode = code
    orig.sqlite_errorname = "SQLITE_ERROR"
    return OperationalError("SELECT tickets.source_ref FROM tickets", {}, orig)


def _read_tool(raises: OperationalError | None, pending: list[str]) -> str:
    """Run `_run_tool` for a read-only tool with a patched database and tool call."""
    with (
        patch.object(mcp_tools, "refuse_primary_checkout_write"),
        patch.object(mcp_tools.db_session, "open_db_for_read", return_value=pending),
        patch.object(mcp_tools.db_session, "init_db") as write_open,
        patch.object(mcp_tools, "Session") as session_factory,
        patch.object(mcp_tools, "orchestration_scheduler"),
        patch.object(mcp_tools, "refuse_stale_write"),
        patch.object(mcp_tools, "execute_tool", side_effect=raises, return_value="{}") as execute,
    ):
        session_factory.return_value.__enter__.return_value = MagicMock()
        result = mcp_tools._run_tool(READ, {}, orchestrated=False, run_id="", allow_stale=False)
    write_open.assert_not_called()
    assert execute.call_count == 1
    return result


def test_a_read_that_dies_on_missing_schema_names_the_migrations_and_the_remedy() -> None:
    """The failure this ticket was filed for: the operator is told the build is
    ahead, which migrations it carries, that this is expected from a worktree,
    and the two ways to make the read."""
    with pytest.raises(BuildAheadOfDatabaseError) as excinfo:
        _read_tool(_operational("no such column: tickets.source_ref"), PENDING)
    said = str(excinfo.value)
    assert "ticket_source_ref" in said
    assert f"carries {len(PENDING)} migration(s)" in said
    assert ", …" in said, "more than three pending ids are elided, not dropped silently"
    assert "no such column: tickets.source_ref" in said, "the driver's own words are kept"
    assert "expected from a worktree" in said
    assert f"mcp__loregarden__{READ}" in said
    assert "data/cli-main-build" in said


def test_a_missing_table_is_the_same_diagnosis() -> None:
    """A branch that adds a model, not only a column: `create_all` is refused in
    the shared database too, so the read fails on the table instead."""
    with pytest.raises(BuildAheadOfDatabaseError):
        _read_tool(_operational("no such table: initiative_members"), PENDING)


def test_a_build_level_with_the_database_lets_the_original_error_through() -> None:
    """No pending migration means the build is not ahead, so whatever the
    statement error is, it is not this one and must not be dressed as it."""
    with pytest.raises(OperationalError) as excinfo:
        _read_tool(_operational("no such column: tickets.source_ref"), [])
    assert not isinstance(excinfo.value, BuildAheadOfDatabaseError)


def test_an_unrelated_operational_error_still_propagates() -> None:
    """A locked database from a build that happens to be ahead is still a locked
    database: the diagnosis is for schema, and claiming otherwise would send the
    operator to a remedy that cannot work."""
    locked = _operational("database is locked", code=sqlite3.SQLITE_BUSY)
    with pytest.raises(OperationalError) as excinfo:
        _read_tool(locked, PENDING)
    assert not isinstance(excinfo.value, BuildAheadOfDatabaseError)


def test_a_read_that_succeeds_from_a_build_ahead_is_not_refused() -> None:
    """Deliberately not a refusal: a read touching no unapplied column works,
    and refusing every read from an integration-branch worktree would take away
    more than the confusion costs."""
    assert _read_tool(None, PENDING) == "{}"


@pytest.mark.parametrize(
    ("message", "code", "expected"),
    [
        ("no such column: tickets.source_ref", sqlite3.SQLITE_ERROR, True),
        ("no such table: initiative_members", sqlite3.SQLITE_ERROR, True),
        ("database is locked", sqlite3.SQLITE_BUSY, False),
        ("attempt to write a readonly database", sqlite3.SQLITE_READONLY, False),
        ('near "SELCT": syntax error', sqlite3.SQLITE_ERROR, False),
    ],
)
def test_the_predicate_separates_missing_schema_from_every_other_statement_error(
    message: str, code: int, expected: bool
) -> None:
    """`SQLITE_ERROR` covers a syntax error too, so the primary code alone is
    not the answer; the message is what separates them."""
    assert _names_missing_schema(_operational(message, code=code)) is expected


def test_the_remedy_path_survives_a_repository_git_cannot_read() -> None:
    """`primary_checkout` raises when git cannot say which repository a checkout
    belongs to. Raising inside the message would replace the diagnosis with an
    unrelated error and lose the failure it explains, so the remedy degrades to
    a placeholder instead."""
    with patch.object(
        mcp_tools, "primary_checkout", side_effect=UnshippedMigrationError("pruned worktree")
    ):
        with pytest.raises(BuildAheadOfDatabaseError) as excinfo:
            _read_tool(_operational("no such column: tickets.source_ref"), PENDING)
    assert "<the primary checkout>/data/cli-main-build" in str(excinfo.value)
