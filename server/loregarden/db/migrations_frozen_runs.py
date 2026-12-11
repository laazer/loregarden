"""Frozen migrations for runs, approvals, orchestrations, triage and the queue.

Bodies of ids listed in `migrations.FROZEN_MIGRATIONS`, which stays the registry
and the order. Every id here has shipped: change none of them.
"""

from __future__ import annotations

from loregarden.db.migration_utils import (
    add_columns_if_missing,
    relax_not_null,
    table_columns,
    table_exists,
)
from sqlalchemy import text
from sqlalchemy.engine import Connection


def m_approval_columns(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "approvals",
        {
            "run_id": "ALTER TABLE approvals ADD COLUMN run_id TEXT",
            "kind": ("ALTER TABLE approvals ADD COLUMN kind TEXT NOT NULL DEFAULT 'workflow_gate'"),
            "permission_request_id": (
                "ALTER TABLE approvals ADD COLUMN permission_request_id TEXT NOT NULL DEFAULT ''"
            ),
            "tool_name": "ALTER TABLE approvals ADD COLUMN tool_name TEXT NOT NULL DEFAULT ''",
            "tool_input_json": (
                "ALTER TABLE approvals ADD COLUMN tool_input_json TEXT NOT NULL DEFAULT '{}'"
            ),
            "cli_adapter": "ALTER TABLE approvals ADD COLUMN cli_adapter TEXT NOT NULL DEFAULT ''",
            "cli_session_id": (
                "ALTER TABLE approvals ADD COLUMN cli_session_id TEXT NOT NULL DEFAULT ''"
            ),
            "response_json": (
                "ALTER TABLE approvals ADD COLUMN response_json TEXT NOT NULL DEFAULT '{}'"
            ),
        },
    )


def m_agent_run_orchestration_id(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "agent_runs",
        {"orchestration_run_id": "ALTER TABLE agent_runs ADD COLUMN orchestration_run_id TEXT"},
    )


def m_agent_run_auto_approve(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "agent_runs",
        {
            "auto_approve": "ALTER TABLE agent_runs ADD COLUMN auto_approve INTEGER NOT NULL DEFAULT 0"
        },
    )


def m_orchestration_run_columns(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "orchestration_runs",
        {
            "auto_approve": (
                "ALTER TABLE orchestration_runs ADD COLUMN auto_approve INTEGER NOT NULL DEFAULT 0"
            ),
            "stop_at_stage_key": (
                "ALTER TABLE orchestration_runs ADD COLUMN stop_at_stage_key "
                "TEXT NOT NULL DEFAULT ''"
            ),
        },
    )


def m_triage_messages_table(conn: Connection) -> None:
    if table_exists(conn, "triage_messages"):
        return
    conn.execute(
        text(
            """
            CREATE TABLE triage_messages (
                id TEXT PRIMARY KEY,
                ticket_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(ticket_id) REFERENCES tickets(id)
            )
            """
        )
    )
    conn.execute(text("CREATE INDEX ix_triage_messages_ticket_id ON triage_messages (ticket_id)"))


def m_branch_triage_messages(conn: Connection) -> None:
    if table_exists(conn, "branch_triage_messages"):
        return
    conn.execute(
        text(
            """
            CREATE TABLE branch_triage_messages (
                id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL,
                branch TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY(workspace_id) REFERENCES workspaces(id)
            )
            """
        )
    )
    conn.execute(
        text(
            "CREATE INDEX ix_branch_triage_messages_workspace_branch "
            "ON branch_triage_messages (workspace_id, branch)"
        )
    )


def m_queued_run_failure_columns(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "queued_runs",
        {
            "failure_reason": (
                "ALTER TABLE queued_runs ADD COLUMN failure_reason TEXT NOT NULL DEFAULT ''"
            ),
            "last_failed_at": "ALTER TABLE queued_runs ADD COLUMN last_failed_at TEXT",
        },
    )


def m_triage_message_run_id(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "triage_messages",
        {
            "run_id": "ALTER TABLE triage_messages ADD COLUMN run_id TEXT",
        },
    )


def m_agent_run_timeout_override(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "agent_runs",
        {
            "timeout_override_seconds": (
                "ALTER TABLE agent_runs ADD COLUMN timeout_override_seconds INTEGER"
            ),
        },
    )


def m_approval_checklist(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "approvals",
        {
            "checklist_json": "ALTER TABLE approvals ADD COLUMN checklist_json TEXT NOT NULL DEFAULT '[]'",
        },
    )


def m_branch_triage_message_status(conn: Connection) -> None:
    """Branch triage turns run in the background, so a message row carries its own
    lifecycle. Existing rows predate async execution and are all settled: default
    'complete' backfills them correctly.
    """
    add_columns_if_missing(
        conn,
        "branch_triage_messages",
        {
            "status": (
                "ALTER TABLE branch_triage_messages ADD COLUMN status "
                "TEXT NOT NULL DEFAULT 'complete'"
            )
        },
    )


def m_agent_run_changed_paths(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "agent_runs",
        {
            "changed_paths_json": (
                "ALTER TABLE agent_runs ADD COLUMN changed_paths_json TEXT NOT NULL DEFAULT '[]'"
            )
        },
    )


def m_artifact_evidence(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "artifacts",
        {
            "evidence_kind": (
                "ALTER TABLE artifacts ADD COLUMN evidence_kind TEXT NOT NULL DEFAULT ''"
            ),
            "commit_sha": "ALTER TABLE artifacts ADD COLUMN commit_sha TEXT NOT NULL DEFAULT ''",
        },
    )


def m_run_messages_table(conn: Connection) -> None:
    """Queue for operator messages sent to a run already in flight."""
    if table_exists(conn, "run_messages"):
        return
    conn.execute(
        text(
            """
            CREATE TABLE run_messages (
                id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                ticket_id TEXT NOT NULL,
                content TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                delivered_at TEXT,
                FOREIGN KEY(run_id) REFERENCES agent_runs(id),
                FOREIGN KEY(ticket_id) REFERENCES tickets(id)
            )
            """
        )
    )
    # The bridge polls undelivered messages for one run on every loop pass.
    conn.execute(text("CREATE INDEX ix_run_messages_run_id ON run_messages (run_id)"))


def m_queued_run_created_at(conn: Connection) -> None:
    """Add ``created_at`` to ``queued_runs``.

    SQLite forbids a non-constant default (``datetime('now')``) on
    ``ALTER TABLE ... ADD COLUMN``, so add the column nullable and backfill
    existing rows; new rows get their timestamp from the model default.
    """
    if not table_exists(conn, "queued_runs"):
        return
    if "created_at" in table_columns(conn, "queued_runs"):
        return
    add_columns_if_missing(
        conn,
        "queued_runs",
        {"created_at": "ALTER TABLE queued_runs ADD COLUMN created_at TEXT"},
    )
    conn.execute(
        text("UPDATE queued_runs SET created_at = datetime('now') WHERE created_at IS NULL")
    )


def m_approval_auto_resolution_audit(conn: Connection) -> None:
    """Add ``resolved_by``/``resolving_orchestration_run_id`` to ``approvals``.

    Ticket 164: auto_approve-mode gate resolutions must still create an
    Approval row, distinguishable from a human sign-off — absence of a row
    must never be the record of an auto-approval.
    """
    if not table_exists(conn, "approvals"):
        return
    add_columns_if_missing(
        conn,
        "approvals",
        {
            "resolved_by": "ALTER TABLE approvals ADD COLUMN resolved_by TEXT NOT NULL DEFAULT ''",
            "resolving_orchestration_run_id": (
                "ALTER TABLE approvals ADD COLUMN resolving_orchestration_run_id TEXT"
            ),
        },
    )


def m_agent_run_handoff_liveness(conn: Connection) -> None:
    """Add ``handoff_accepted_at``/``handoff_pid`` to ``agent_runs``.

    Terminal-handoff runs are created RUNNING with no supervising process, so
    nothing could ever prove one was alive — a never-pasted command left a
    phantom active run that blocked triage chat and the self-improve restart
    watcher until the next server reload. The pasted command now checks in with
    its shell pid; these columns record that check-in for the stale-run reaper.
    """
    if not table_exists(conn, "agent_runs"):
        return
    add_columns_if_missing(
        conn,
        "agent_runs",
        {
            "handoff_accepted_at": "ALTER TABLE agent_runs ADD COLUMN handoff_accepted_at TEXT",
            "handoff_pid": "ALTER TABLE agent_runs ADD COLUMN handoff_pid INTEGER",
        },
    )


def m_run_approval_event_enum_values(conn: Connection) -> None:
    """Finish what 0042 started: the last three columns that stored enum *names*.

    ``agent_runs.status``, ``approvals.status`` and ``domain_events.type`` were the
    remaining plain ``Field`` declarations, so the schema still had two conventions
    and a reader still could not tell which one a given column used. That ambiguity
    is the bug — 0042 fixed the two columns that happened to break first.

    ``agent_runs.status`` is the one that mattered: it is the column an operator or
    agent is most likely to correct by hand ("mark this stuck run failed"), and one
    unreadable row would fail every SELECT over runs.

    Note ``EventType`` values are PascalCase, so this is a rename rather than a
    case-fold. As in 0042 the pairs are hardcoded, and the mapping is name -> value
    only, so already-converted rows do not match and re-running is a no-op. The loop
    is duplicated from 0042 rather than shared, because an applied migration's code
    should not change under it.
    """
    renames: tuple[tuple[str, str, str, tuple[tuple[str, str], ...]], ...] = (
        (
            "agent_runs",
            "status",
            "UPDATE agent_runs SET status = :value WHERE status = :name",
            (
                ("QUEUED", "queued"),
                ("RUNNING", "running"),
                ("AWAITING_PERMISSION", "awaiting_permission"),
                ("SUCCEEDED", "succeeded"),
                ("FAILED", "failed"),
                ("CANCELLED", "cancelled"),
            ),
        ),
        (
            "approvals",
            "status",
            "UPDATE approvals SET status = :value WHERE status = :name",
            (
                ("PENDING", "pending"),
                ("APPROVED", "approved"),
                ("REJECTED", "rejected"),
            ),
        ),
        (
            "domain_events",
            "type",
            "UPDATE domain_events SET type = :value WHERE type = :name",
            (
                ("TICKET_CREATED", "TicketCreated"),
                ("TICKET_STATE_CHANGED", "TicketStateChanged"),
                ("WORKFLOW_STARTED", "WorkflowStarted"),
                ("STAGE_STARTED", "StageStarted"),
                ("STAGE_COMPLETED", "StageCompleted"),
                ("AGENT_RUN_STARTED", "AgentRunStarted"),
                ("AGENT_RUN_COMPLETED", "AgentRunCompleted"),
                ("ORCHESTRATION_RUN_STARTED", "OrchestrationRunStarted"),
                ("ORCHESTRATION_RUN_COMPLETED", "OrchestrationRunCompleted"),
                ("ARTIFACT_CREATED", "ArtifactCreated"),
                ("APPROVAL_REQUESTED", "ApprovalRequested"),
                ("APPROVAL_RESOLVED", "ApprovalResolved"),
            ),
        ),
    )
    for table, column, statement, pairs in renames:
        if not table_exists(conn, table) or column not in table_columns(conn, table):
            continue
        for name, value in pairs:
            conn.execute(text(statement), {"name": name, "value": value})


def m_run_cancel_requested(conn: Connection) -> None:
    """Cooperative cancel flag for in-flight agent and orchestration runs.

    Runs execute on fire-and-forget daemon threads with no process registry, so
    the API can only set a DB flag that the executor/orchestrator polls — the
    same shape as run steering. Nullable TEXT timestamps match handoff_accepted_at.
    """
    add_columns_if_missing(
        conn,
        "agent_runs",
        {
            "cancel_requested_at": "ALTER TABLE agent_runs ADD COLUMN cancel_requested_at TEXT",
        },
    )
    add_columns_if_missing(
        conn,
        "orchestration_runs",
        {
            "cancel_requested_at": (
                "ALTER TABLE orchestration_runs ADD COLUMN cancel_requested_at TEXT"
            ),
        },
    )


def m_workspace_scoped_runs_and_approvals(conn: Connection) -> None:
    """Let a run and its approvals exist without a ticket.

    Home Baxter chat is workspace-scoped: there is no work item to hang its run
    or its permission prompts on, but it still needs both so its tool calls go
    through the same approval inbox every other agent uses.
    """
    relax_not_null(conn, "agent_runs", "ticket_id")
    relax_not_null(conn, "approvals", "ticket_id")


def m_branch_triage_message_run(conn: Connection) -> None:
    """Link each background branch-chat assistant turn to its AgentRun."""
    add_columns_if_missing(
        conn,
        "branch_triage_messages",
        {
            "run_id": (
                "ALTER TABLE branch_triage_messages ADD COLUMN run_id TEXT "
                "REFERENCES agent_runs(id)"
            ),
        },
    )
    if table_exists(conn, "branch_triage_messages"):
        conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_branch_triage_messages_run_id "
                "ON branch_triage_messages (run_id)"
            )
        )


def m_run_log_lines_table(conn: Connection) -> None:
    """Append-only storage for run log lines.

    Created empty and deliberately not backfilled: existing log artifacts keep
    their lines in `content_json` and the reader still understands that shape,
    so old runs render exactly as before. Backfilling would mean rewriting
    every historical log row — the very write this ticket exists to stop.
    """
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS run_log_lines ("
            "id TEXT PRIMARY KEY, "
            "run_id TEXT NOT NULL, "
            "seq INTEGER NOT NULL, "
            "time TEXT NOT NULL DEFAULT '', "
            "tag TEXT NOT NULL DEFAULT '', "
            "text TEXT NOT NULL DEFAULT '', "
            "created_at TEXT NOT NULL"
            ")"
        )
    )
    conn.execute(
        text("CREATE INDEX IF NOT EXISTS ix_run_log_lines_run_seq ON run_log_lines (run_id, seq)")
    )


def m_orchestration_idempotency_key(conn: Connection) -> None:
    """A caller-supplied key so an ambiguous start can be retried safely.

    Partial unique index: the column is empty for every existing row and for
    every caller that does not ask for the guarantee, so a plain UNIQUE would
    reject the second such run. Scoped to (ticket_id, key) rather than the key
    alone — a key is only meaningful about the ticket its caller was starting.
    """
    # Guarded, because a migration runs against schemas older than itself: a
    # database built up to an earlier id has no `orchestration_runs` yet, and an
    # unguarded index creation raises "no such table" and takes every
    # schema-building test with it.
    if not table_exists(conn, "orchestration_runs"):
        return
    add_columns_if_missing(
        conn,
        "orchestration_runs",
        {
            "idempotency_key": (
                "ALTER TABLE orchestration_runs ADD COLUMN idempotency_key TEXT NOT NULL DEFAULT ''"
            )
        },
    )
    conn.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ux_orchestration_runs_idempotency "
            "ON orchestration_runs (ticket_id, idempotency_key) "
            "WHERE idempotency_key != ''"
        )
    )
