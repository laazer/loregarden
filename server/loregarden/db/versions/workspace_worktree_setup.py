"""A workspace's own worktree setup steps: one column.

See `services.worktree_environment`. "[]" means no override: a fresh ticket
tree is provisioned from the lockfiles it tracks, as every workspace is by
default. The statement guards itself, so the migration is a no-op on a
database that already has the column.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261210_workspace_worktree_setup", after="20261210_drop_dead_feature_tables")
def m_workspace_worktree_setup(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "workspaces",
        {
            "worktree_setup_json": (
                "ALTER TABLE workspaces ADD COLUMN worktree_setup_json VARCHAR "
                "NOT NULL DEFAULT '[]'"
            ),
        },
    )
