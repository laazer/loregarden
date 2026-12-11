"""Frozen migrations for workspaces, tickets, agent definitions and git settings.

Bodies of ids listed in `migrations.FROZEN_MIGRATIONS`, which stays the registry
and the order. Every id here has shipped: change none of them.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from uuid import uuid4

from loregarden.db.migration_utils import (
    add_columns_if_missing,
    index_exists,
    table_columns,
    table_exists,
)
from sqlalchemy import text
from sqlalchemy.engine import Connection

logger = logging.getLogger(__name__)


def m_workspace_workflow_override(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "workspaces",
        {
            "workflow_override_json": (
                "ALTER TABLE workspaces ADD COLUMN workflow_override_json "
                "TEXT NOT NULL DEFAULT '{}'"
            )
        },
    )


def m_ticket_columns(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "tickets",
        {
            "work_item_type": (
                "ALTER TABLE tickets ADD COLUMN work_item_type TEXT NOT NULL DEFAULT 'task'"
            ),
            "parent_ticket_id": "ALTER TABLE tickets ADD COLUMN parent_ticket_id TEXT",
            "cycle_id": "ALTER TABLE tickets ADD COLUMN cycle_id TEXT",
            "state_locked": (
                "ALTER TABLE tickets ADD COLUMN state_locked INTEGER NOT NULL DEFAULT 0"
            ),
            "triage_runtime_json": (
                "ALTER TABLE tickets ADD COLUMN triage_runtime_json TEXT NOT NULL DEFAULT '{}'"
            ),
            "workflow_disabled": (
                "ALTER TABLE tickets ADD COLUMN workflow_disabled INTEGER NOT NULL DEFAULT 0"
            ),
            "permission_allowlist_json": (
                "ALTER TABLE tickets ADD COLUMN permission_allowlist_json "
                "TEXT NOT NULL DEFAULT '[]'"
            ),
        },
    )


def m_workspace_runtime_columns(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "workspaces",
        {
            "orchestration_profile_slug": (
                "ALTER TABLE workspaces ADD COLUMN orchestration_profile_slug "
                "TEXT NOT NULL DEFAULT ''"
            ),
            "cli_adapter": "ALTER TABLE workspaces ADD COLUMN cli_adapter TEXT NOT NULL DEFAULT ''",
            "claude_model": (
                "ALTER TABLE workspaces ADD COLUMN claude_model TEXT NOT NULL DEFAULT ''"
            ),
            "cursor_model": (
                "ALTER TABLE workspaces ADD COLUMN cursor_model TEXT NOT NULL DEFAULT ''"
            ),
            "lmstudio_base_url": (
                "ALTER TABLE workspaces ADD COLUMN lmstudio_base_url TEXT NOT NULL DEFAULT ''"
            ),
            "lmstudio_model": (
                "ALTER TABLE workspaces ADD COLUMN lmstudio_model TEXT NOT NULL DEFAULT ''"
            ),
            "permission_allowlist_json": (
                "ALTER TABLE workspaces ADD COLUMN permission_allowlist_json "
                "TEXT NOT NULL DEFAULT '[]'"
            ),
        },
    )


def m_workspace_effort_columns(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "workspaces",
        {
            "claude_effort": (
                "ALTER TABLE workspaces ADD COLUMN claude_effort TEXT NOT NULL DEFAULT ''"
            ),
            "cursor_effort": (
                "ALTER TABLE workspaces ADD COLUMN cursor_effort TEXT NOT NULL DEFAULT ''"
            ),
            "lmstudio_effort": (
                "ALTER TABLE workspaces ADD COLUMN lmstudio_effort TEXT NOT NULL DEFAULT ''"
            ),
        },
    )


def m_workspace_opencode_columns(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "workspaces",
        {
            "opencode_model": (
                "ALTER TABLE workspaces ADD COLUMN opencode_model TEXT NOT NULL DEFAULT ''"
            ),
            "opencode_effort": (
                "ALTER TABLE workspaces ADD COLUMN opencode_effort TEXT NOT NULL DEFAULT ''"
            ),
        },
    )


def m_agent_model_columns(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "tickets",
        {
            "orchestration_runtime_json": (
                "ALTER TABLE tickets ADD COLUMN orchestration_runtime_json "
                "TEXT NOT NULL DEFAULT '{}'"
            ),
        },
    )
    add_columns_if_missing(
        conn,
        "studio_agents",
        {
            "default_model": (
                "ALTER TABLE studio_agents ADD COLUMN default_model TEXT NOT NULL DEFAULT ''"
            ),
        },
    )


def m_clear_classify_next_agent_backfill(conn: Connection) -> None:
    """Drop next_agent values that reconcile_workflow_state backfilled onto classify stages.

    reconcile_workflow_state used to copy a stage's static agent_id into
    ticket.next_agent for every stage type. On a classify stage that agent_id is
    only the route table's fallback, but resolve_classify_route reads next_agent
    back as a deliberate routing hint and returns before scoring any route --
    pinning the ticket to the fallback agent and making the other routes
    unreachable. The backfill is fixed in workflow_state.py, but tickets that
    already have the value persisted stay pinned, so clear it here and let the
    classifier score them again.

    Only clears where next_agent still equals the classify stage's static
    agent_id (the backfill's signature). A hint pointing anywhere else was set
    deliberately -- by a reject/rework route -- and is left alone.
    """
    for table in ("tickets", "workflow_instances", "workflow_templates"):
        if not table_exists(conn, table):
            return
    ticket_columns = table_columns(conn, "tickets")
    if not {"next_agent", "workflow_stage_key"} <= ticket_columns:
        return

    rows = conn.execute(
        text(
            """
            SELECT t.id, t.workflow_stage_key, t.next_agent, tpl.stages_json
            FROM tickets t
            JOIN workflow_instances inst ON inst.ticket_id = t.id
            JOIN workflow_templates tpl ON tpl.id = inst.template_id
            WHERE COALESCE(t.next_agent, '') != ''
              AND COALESCE(t.workflow_stage_key, '') != ''
            """
        )
    ).fetchall()

    stale: set[str] = set()
    for ticket_id, stage_key, next_agent, stages_json in rows:
        try:
            stages = json.loads(stages_json or "[]")
        except (TypeError, ValueError):
            # A ticket skipped here keeps its stale next_agent, which is the exact
            # bug this migration exists to clear — say so rather than move on.
            logger.warning(
                "stale-next_agent backfill: unreadable stages_json for ticket %s; left as-is",
                ticket_id,
                exc_info=True,
            )
            continue
        if not isinstance(stages, list):  # py-org: allow-isinstance - frozen migration body
            continue
        stage = next(
            (
                s
                for s in stages
                if isinstance(s, dict)  # py-org: allow-isinstance - frozen migration body
                and s.get("key") == stage_key
            ),
            None,
        )
        if not stage or stage.get("stage_type") != "classify":
            continue
        if next_agent == (stage.get("agent_id") or ""):
            stale.add(ticket_id)

    for ticket_id in stale:
        conn.execute(
            text("UPDATE tickets SET next_agent = '' WHERE id = :id"),
            {"id": ticket_id},
        )


# Ordered registry. Append new migrations here with the next id; never reorder or
# rewrite an id that may already be recorded in a deployed database.
def m_compatibility_posture(conn: Connection) -> None:
    """Two levels of storage give three levels of control: a ticket's own value, any
    ancestor's (milestones are tickets), else the workspace default. Blank = inherit.
    """
    add_columns_if_missing(
        conn,
        "workspaces",
        {
            "compatibility_posture": (
                "ALTER TABLE workspaces ADD COLUMN compatibility_posture "
                "TEXT NOT NULL DEFAULT 'internal'"
            )
        },
    )
    add_columns_if_missing(
        conn,
        "tickets",
        {
            "compatibility_posture": (
                "ALTER TABLE tickets ADD COLUMN compatibility_posture TEXT NOT NULL DEFAULT ''"
            )
        },
    )


def m_definition_versioning(conn: Connection) -> None:
    """Agents (studio_agents) and workflow templates become DB-authoritative and
    versioned. Adds a head `version` + `built_in` flag to each, append-only
    `*_versions` snapshot tables, and per-run/per-ticket version pins. Existing
    rows are backfilled to version 1 with a v1 snapshot so history is complete.
    """
    add_columns_if_missing(
        conn,
        "studio_agents",
        {
            "version": "ALTER TABLE studio_agents ADD COLUMN version INTEGER NOT NULL DEFAULT 1",
            "built_in": "ALTER TABLE studio_agents ADD COLUMN built_in INTEGER NOT NULL DEFAULT 0",
        },
    )
    add_columns_if_missing(
        conn,
        "workflow_templates",
        {
            "version": (
                "ALTER TABLE workflow_templates ADD COLUMN version INTEGER NOT NULL DEFAULT 1"
            ),
            "built_in": (
                "ALTER TABLE workflow_templates ADD COLUMN built_in INTEGER NOT NULL DEFAULT 0"
            ),
        },
    )
    add_columns_if_missing(
        conn,
        "agent_runs",
        {"agent_version": "ALTER TABLE agent_runs ADD COLUMN agent_version INTEGER"},
    )
    add_columns_if_missing(
        conn,
        "workflow_instances",
        {"template_version": "ALTER TABLE workflow_instances ADD COLUMN template_version INTEGER"},
    )

    if not table_exists(conn, "studio_agent_versions"):
        conn.execute(
            text(
                """
                CREATE TABLE studio_agent_versions (
                    id TEXT PRIMARY KEY,
                    agent_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    snapshot_json TEXT NOT NULL DEFAULT '{}',
                    created_by TEXT NOT NULL DEFAULT '',
                    change_note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    FOREIGN KEY(agent_id) REFERENCES studio_agents(id)
                )
                """
            )
        )
        conn.execute(
            text(
                "CREATE UNIQUE INDEX ix_studio_agent_versions_agent_version "
                "ON studio_agent_versions (agent_id, version)"
            )
        )
    if not table_exists(conn, "workflow_template_versions"):
        conn.execute(
            text(
                """
                CREATE TABLE workflow_template_versions (
                    id TEXT PRIMARY KEY,
                    template_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    snapshot_json TEXT NOT NULL DEFAULT '{}',
                    created_by TEXT NOT NULL DEFAULT '',
                    change_note TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL DEFAULT (datetime('now')),
                    FOREIGN KEY(template_id) REFERENCES workflow_templates(id)
                )
                """
            )
        )
        conn.execute(
            text(
                "CREATE UNIQUE INDEX ix_workflow_template_versions_template_version "
                "ON workflow_template_versions (template_id, version)"
            )
        )

    # Backfill a v1 snapshot for every pre-existing row so version history is
    # complete from the migration forward (mirrors _m_clear_classify... row work).
    # Guarded: an old-schema DB may not have these tables yet.
    agent_cols = [
        "slug",
        "name",
        "description",
        "role_body",
        "default_model",
        "timeout",
        "default_skill",
        "mcp_enabled",
        "mcp_tools_json",
        "gate_checks_json",
        "handoff_checks_json",
        "built_in",
    ]
    agent_rows = (
        conn.execute(text(f"SELECT id, {', '.join(agent_cols)} FROM studio_agents")).mappings()
        if table_exists(conn, "studio_agents")
        else []
    )
    for row in agent_rows:
        if conn.execute(
            text("SELECT 1 FROM studio_agent_versions WHERE agent_id=:aid AND version=1"),
            {"aid": row["id"]},
        ).fetchone():
            continue
        snapshot = {col: row[col] for col in agent_cols}
        conn.execute(
            text(
                # change_note is written explicitly rather than left to the column
                # DEFAULT: init_db runs SQLModel.create_all before migrations, so
                # these tables are usually created from the model, where the Python
                # default renders as NOT NULL with no DDL default. The CREATE TABLE
                # below is then a no-op and an omitted column violates NOT NULL.
                "INSERT INTO studio_agent_versions "
                "(id, agent_id, version, snapshot_json, created_by, change_note, created_at) "
                "VALUES (:id, :aid, 1, :snap, 'migration', '', :now)"
            ),
            {
                "id": str(uuid4()),
                "aid": row["id"],
                "snap": json.dumps(snapshot),
                "now": datetime.now(timezone.utc),
            },
        )

    tpl_cols = ["slug", "name", "description", "stages_json", "transitions_json", "source_path"]
    tpl_rows = (
        conn.execute(text(f"SELECT id, {', '.join(tpl_cols)} FROM workflow_templates")).mappings()
        if table_exists(conn, "workflow_templates")
        else []
    )
    for row in tpl_rows:
        built_in = 0 if str(row["source_path"] or "").startswith("studio:") else 1
        conn.execute(
            text("UPDATE workflow_templates SET built_in=:b WHERE id=:id"),
            {"b": built_in, "id": row["id"]},
        )
        if conn.execute(
            text("SELECT 1 FROM workflow_template_versions WHERE template_id=:tid AND version=1"),
            {"tid": row["id"]},
        ).fetchone():
            continue
        snapshot = {col: row[col] for col in tpl_cols}
        snapshot["built_in"] = built_in
        conn.execute(
            text(
                # Explicit change_note, same reason as the agent backfill above.
                "INSERT INTO workflow_template_versions "
                "(id, template_id, version, snapshot_json, created_by, change_note, created_at) "
                "VALUES (:id, :tid, 1, :snap, 'migration', '', :now)"
            ),
            {
                "id": str(uuid4()),
                "tid": row["id"],
                "snap": json.dumps(snapshot),
                "now": datetime.now(timezone.utc),
            },
        )


def m_ticket_enum_values(conn: Connection) -> None:
    """Rewrite ``tickets.state``/``tickets.workflow_stage_status`` from enum *names*
    to enum *values*.

    Both columns were plain ``Field`` declarations, so SQLAlchemy persisted the member
    name (``BLOCKED``), while every enum column beside them — ``tickets.work_item_type``,
    ``orchestration_runs.status`` — uses ``str_enum_column`` and persists the value
    (``blocked``). One table, two conventions: anything writing the obvious lowercase
    form out of band produced a row the ORM could not read back, and because the enum
    is resolved on load, a *single* such row raised LookupError on every SELECT over
    tickets — taking down each endpoint that lists them, not just that ticket's.

    Names are hardcoded rather than read off the enums so a later member rename cannot
    retroactively change what this migration does. The mapping is name -> value only,
    so rows already stored as values do not match and are left untouched.
    """
    if not table_exists(conn, "tickets"):
        return
    columns = table_columns(conn, "tickets")
    renames: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...] = (
        (
            "state",
            "UPDATE tickets SET state = :value WHERE state = :name",
            (
                ("BACKLOG", "backlog"),
                ("IN_PROGRESS", "in_progress"),
                ("BLOCKED", "blocked"),
                ("DONE", "done"),
                ("WONT_DO", "wont_do"),
            ),
        ),
        (
            "workflow_stage_status",
            "UPDATE tickets SET workflow_stage_status = :value WHERE workflow_stage_status = :name",
            (
                ("PENDING", "pending"),
                ("RUNNING", "running"),
                ("BLOCKED", "blocked"),
                ("AWAITING", "awaiting"),
                ("DONE", "done"),
                ("WONT_DO", "wont_do"),
            ),
        ),
    )
    for column, statement, pairs in renames:
        if column not in columns:
            continue
        for name, value in pairs:
            conn.execute(text(statement), {"name": name, "value": value})


def m_ticket_scope_reroute_agent(conn: Connection) -> None:
    """Pin for "run this sibling implementer next" when a scoped implementer is
    denied a write onto the other's subtree. Blank on every existing row — no
    reroute is in flight — so an empty-string default backfills correctly.
    """
    add_columns_if_missing(
        conn,
        "tickets",
        {
            "scope_reroute_agent": (
                "ALTER TABLE tickets ADD COLUMN scope_reroute_agent TEXT NOT NULL DEFAULT ''"
            )
        },
    )


def m_ticket_integration_review(conn: Connection) -> None:
    """Flag for a synthesized parent-level integration-review work item. False on
    every existing row — none were review items before this — so a 0 default
    backfills correctly. child_sort_key uses it to run these last among siblings.
    """
    add_columns_if_missing(
        conn,
        "tickets",
        {
            "is_integration_review": (
                "ALTER TABLE tickets ADD COLUMN is_integration_review INTEGER NOT NULL DEFAULT 0"
            )
        },
    )


def m_ticket_dependencies_table(conn: Connection) -> None:
    """Directed best-effort "waits for" edges between tickets (ticket_id depends
    on depends_on_ticket_id). Created empty; nothing to backfill."""
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS ticket_dependencies ("
            "id TEXT PRIMARY KEY, "
            "ticket_id TEXT NOT NULL, "
            "depends_on_ticket_id TEXT NOT NULL, "
            "created_at TEXT NOT NULL, "
            "created_by TEXT NOT NULL DEFAULT ''"
            ")"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ticket_dependencies_ticket_id "
            "ON ticket_dependencies (ticket_id)"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ticket_dependencies_depends_on "
            "ON ticket_dependencies (depends_on_ticket_id)"
        )
    )


def m_ticket_tags(conn: Connection) -> None:
    """Free-form ticket labels as a JSON array. Every existing ticket is untagged,
    so an empty-array default backfills correctly."""
    add_columns_if_missing(
        conn,
        "tickets",
        {"tags_json": "ALTER TABLE tickets ADD COLUMN tags_json TEXT NOT NULL DEFAULT '[]'"},
    )


def m_ticket_relations_table(conn: Connection) -> None:
    """Symmetric non-blocking "see also" edges between tickets, stored once per
    pair in canonical id order. Created empty; nothing to backfill."""
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS ticket_relations ("
            "id TEXT PRIMARY KEY, "
            "ticket_id TEXT NOT NULL, "
            "related_ticket_id TEXT NOT NULL, "
            "created_at TEXT NOT NULL, "
            "created_by TEXT NOT NULL DEFAULT ''"
            ")"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ticket_relations_ticket_id "
            "ON ticket_relations (ticket_id)"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ticket_relations_related_ticket_id "
            "ON ticket_relations (related_ticket_id)"
        )
    )
    conn.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_ticket_relations_pair "
            "ON ticket_relations (ticket_id, related_ticket_id)"
        )
    )


def m_git_automation(conn: Connection) -> None:
    """Columns for running a queued ticket in a worktree and landing its work.

    Three separate gaps closed together because they are one feature:

    * ``agent_runs.worktree_id`` — orchestration has always assigned this
      attribute after creating a worktree, but the column never existed, so
      SQLModel dropped it on flush and every worktree was orphaned the moment
      the run finished.
    * ``worktrees.branch`` / ``created_at`` / ``cleaned_at`` — the merge path
      guessed the branch from the worktree's directory name (which is named
      after the run and is not a ref), and two API handlers read timestamps
      that were never stored.
    * ``tickets.git_automation_json`` — per-ticket override of the workspace
      policy. Empty string, not an empty object, so "inherit" stays
      distinguishable from "explicitly everything off".

    The worktrees and conflict_reports tables predate this registry — they have
    only ever been created by ``SQLModel.metadata.create_all`` — so this is
    their first migration. ``add_columns_if_missing`` no-ops on a fresh
    database where create_all already produced the new shape.
    """
    add_columns_if_missing(
        conn,
        "agent_runs",
        {
            "worktree_id": "ALTER TABLE agent_runs ADD COLUMN worktree_id TEXT",
        },
    )
    add_columns_if_missing(
        conn,
        "worktrees",
        {
            "branch": "ALTER TABLE worktrees ADD COLUMN branch TEXT NOT NULL DEFAULT ''",
            "created_at": "ALTER TABLE worktrees ADD COLUMN created_at TEXT",
            "cleaned_at": "ALTER TABLE worktrees ADD COLUMN cleaned_at TEXT",
        },
    )
    add_columns_if_missing(
        conn,
        "conflict_reports",
        {
            "resolution_successful": (
                "ALTER TABLE conflict_reports ADD COLUMN resolution_successful "
                "BOOLEAN NOT NULL DEFAULT 0"
            ),
        },
    )
    add_columns_if_missing(
        conn,
        "tickets",
        {
            "git_automation_json": (
                "ALTER TABLE tickets ADD COLUMN git_automation_json TEXT NOT NULL DEFAULT ''"
            ),
        },
    )


def m_workspace_codex_model(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "workspaces",
        {
            "codex_model": (
                "ALTER TABLE workspaces ADD COLUMN codex_model TEXT NOT NULL DEFAULT ''"
            ),
        },
    )


def m_worktree_ticket_id(conn: Connection) -> None:
    """``worktrees.ticket_id`` — one worktree per ticket, reused by its stages.

    Worktrees have only ever been keyed by run, which is right for N competing
    attempts at one stage and wrong for a pipeline: each stage would get its
    own tree and never see the previous stage's work.
    """
    add_columns_if_missing(
        conn,
        "worktrees",
        {
            "ticket_id": "ALTER TABLE worktrees ADD COLUMN ticket_id TEXT",
        },
    )
    if table_exists(conn, "worktrees") and not index_exists(conn, "ix_worktrees_ticket_id"):
        conn.execute(text("CREATE INDEX ix_worktrees_ticket_id ON worktrees (ticket_id)"))
