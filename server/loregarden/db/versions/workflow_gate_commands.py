"""Workflow-level gate commands: one column on each side of a publish.

`studio_workflows.gate_commands_json` is the draft's list and
`workflow_templates.gate_commands_json` the published one. They run on every
handoff of that workflow, between the workspace's own transition commands and
the stage's (`gate_runner.collect_gate_commands`), so a stage added later is
covered without being edited. "[]" means none, which is every row today. The
statements guard themselves, so a second run is a no-op.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261210_workflow_gate_commands", after="20261210_workspace_worktree_setup")
def m_workflow_gate_commands(conn: Connection) -> None:
    for table in ("studio_workflows", "workflow_templates"):
        add_columns_if_missing(
            conn,
            table,
            {
                "gate_commands_json": (
                    f"ALTER TABLE {table} ADD COLUMN gate_commands_json VARCHAR "
                    "NOT NULL DEFAULT '[]'"
                ),
            },
        )
