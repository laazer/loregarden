"""Refuse a workspace on a temp-directory repo in the live database.

Verifying lg-milestone-that-779 and -929 left three workspaces in the live
database (`surface-ws`, `real929`, `real929b`) whose repos were throwaway
`tempfile` directories: a probe built its fixture there and wrote the rows
through whatever database the process resolved, which was the live one. They
stayed in every sweep over workspaces and in the server log
(lg-milestone-that-1319).

A temp directory is a test's or a probe's, never a project's, so the live
database refuses one. So is a cache directory, and so is no path at all:
`ws` and `other-tenant` reached the live database with `repo_path = ""`,
which resolves to loregarden's own root and so looked ready to the doctor,
and verifying lg-carry-product-1384 left `fc1384` on a repo under
`~/.cache`, where the nightly canary then ran against it. Any other database (each test's `isolated_db`, a `task
sandbox` copy, a seeded scenario) is a fixture's own, and takes whatever it
is given.

Registered on the `Workspace` mapper, like `workflow_pin_guard`, so the API,
the MCP tools, the CLI, the test factories and a raw ORM write all meet it and
a writer added later inherits it. An update is checked only when it sets
`repo_path`, so archiving one of these, which is the repair, is never refused.
"""

from __future__ import annotations

import os
import tempfile
from enum import StrEnum
from functools import cache
from pathlib import Path

from loregarden.config import settings
from loregarden.models.domain import Workspace
from loregarden.services.git.git_trees import main_working_tree
from sqlalchemy import event, inspect
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Mapper


class TempRepoInLiveDatabaseError(ValueError):
    """A workspace on a throwaway repo was written to the live database."""


class ThrowawayRepo(StrEnum):
    """Why a workspace's ``repo_path`` is a test's or a probe's, not a project's."""

    EMPTY = "no repo path"
    TEMP_DIRECTORY = "a temp directory"
    CACHE_DIRECTORY = "a cache directory"


@cache
def live_database_path() -> Path:
    """The primary checkout's own database: what every checkout of it shares.

    When git cannot say which checkout is primary, this checkout's own is taken.
    In the primary checkout that is still the live one; in a worktree whose git
    cannot be read, the guard then protects that worktree's database instead.
    """
    primary = main_working_tree(settings.repo_root) or settings.repo_root
    return (primary / "data" / "loregarden.db").resolve()


@cache
def _temp_roots() -> tuple[Path, ...]:
    return tuple({Path(tempfile.gettempdir()).resolve(), Path("/tmp").resolve()})


@cache
def _cache_roots() -> tuple[Path, ...]:
    home = Path.home()
    roots = {home / ".cache", home / "Library" / "Caches"}
    if xdg := os.environ.get("XDG_CACHE_HOME"):
        roots.add(Path(xdg))
    return tuple(root.resolve() for root in roots)


def writes_live_database(connection: Connection) -> bool:
    """Whether ``connection`` is to the primary checkout's live database."""
    database = connection.engine.url.database
    if not database or database == ":memory:":
        return False
    return Path(database).resolve() == live_database_path()


def is_temp_repo(repo_path: str) -> bool:
    """Whether ``repo_path`` is an absolute path inside a temp directory."""
    path = Path(repo_path).expanduser()
    if not path.is_absolute():
        return False
    resolved = path.resolve()
    return any(resolved.is_relative_to(root) for root in _temp_roots())


def _is_cache_repo(repo_path: str) -> bool:
    path = Path(repo_path).expanduser()
    if not path.is_absolute():
        return False
    resolved = path.resolve()
    return any(resolved.is_relative_to(root) for root in _cache_roots())


def throwaway_repo(repo_path: str) -> ThrowawayRepo | None:
    """Why ``repo_path`` is no project's checkout, or None when nothing says so.

    Whitespace counts as empty: it resolves to the process's own directory,
    exactly as "" does.
    """
    if not repo_path.strip():
        return ThrowawayRepo.EMPTY
    if is_temp_repo(repo_path):
        return ThrowawayRepo.TEMP_DIRECTORY
    if _is_cache_repo(repo_path):
        return ThrowawayRepo.CACHE_DIRECTORY
    return None


def _check(target: Workspace, connection: Connection) -> None:
    reason = throwaway_repo(target.repo_path)
    if reason is None or not writes_live_database(connection):
        return
    raise TempRepoInLiveDatabaseError(
        f"Refusing to write workspace {target.slug!r} on {target.repo_path!r} to the live "
        f"database {live_database_path()}: that is {reason.value}, which is a test's or a "
        "probe's. Give it its project's checkout, or point the process at its own database "
        "(LOREGARDEN_DATABASE_URL, the `isolated_db` fixture, or `task sandbox`)."
    )


@event.listens_for(Workspace, "before_insert")
def _guard_insert(_mapper: Mapper, connection: Connection, target: Workspace) -> None:
    _check(target, connection)


@event.listens_for(Workspace, "before_update")
def _guard_update(_mapper: Mapper, connection: Connection, target: Workspace) -> None:
    if inspect(target).attrs["repo_path"].history.has_changes():
        _check(target, connection)
