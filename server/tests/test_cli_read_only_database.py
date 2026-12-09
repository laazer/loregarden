"""A write the CLI cannot make because the database is read-only to it.

Inside Codex's `workspace-write` sandbox the CLI may read the database file but
not write it. Two blobert canary stages on 2026-12-08 fell back to the CLI
instead of their attached MCP tools, got a bare `OperationalError`, and blocked
as if loregarden were down. The errors here are real SQLite errors, raised by a
real connection opened read-only, so the classification is tested against what
SQLite actually reports rather than a hand-built message.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import pytest
from loregarden.cli import mcp_tools
from loregarden.mcp.tool_ids import McpTool
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError


def _raise_from(db: Path, statement: str) -> Callable[..., str]:
    """A stand-in for `execute_tool` that runs ``statement`` on a read-only connection."""

    def execute(*_args: object, **_kwargs: object) -> str:
        engine = create_engine(f"sqlite:///file:{db}?mode=ro&uri=true")
        try:
            with engine.begin() as connection:
                connection.execute(text(statement))
        finally:
            engine.dispose()
        return "{}"

    return execute


@pytest.fixture(name="database")
def database_fixture(tmp_path: Path) -> Path:
    db = tmp_path / "loregarden.db"
    engine = create_engine(f"sqlite:///{db}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE artifacts (id TEXT)"))
    engine.dispose()
    return db


def _write(database: Path, statement: str) -> str:
    with (
        patch.object(mcp_tools.db_session, "init_db"),
        patch.object(mcp_tools, "refuse_stale_write"),
        patch.object(mcp_tools, "execute_tool", _raise_from(database, statement)),
        patch.object(mcp_tools, "resolved_database_path", return_value=database),
    ):
        return mcp_tools._run_tool(
            McpTool.ATTACH_EVIDENCE,
            {},
            orchestrated=True,
            run_id="run_x",
            allow_stale=False,
        )


def test_a_read_only_database_names_the_mcp_tool_to_call_instead(database: Path) -> None:
    with pytest.raises(mcp_tools.ReadOnlyDatabaseError) as excinfo:
        _write(database, "INSERT INTO artifacts (id) VALUES ('a')")
    message = str(excinfo.value)
    assert f"mcp__loregarden__{McpTool.ATTACH_EVIDENCE}" in message
    assert str(database) in message
    assert "readonly database" in str(excinfo.value.__cause__), "the SQLite error rides along"


def test_any_other_database_error_is_raised_as_it_was(database: Path) -> None:
    """Only read-only gets the MCP answer: a missing table is a different defect."""
    with pytest.raises(OperationalError, match="no such table"):
        _write(database, "SELECT * FROM not_a_table")
