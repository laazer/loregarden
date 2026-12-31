"""What a finished run did, small enough to read for every run at once."""

from __future__ import annotations

from enum import StrEnum

from loregarden.models.domain.enums import str_enum_column
from loregarden.models.domain.tables import AgentRun
from sqlalchemy import Index
from sqlmodel import Field, SQLModel, col


class BackgroundWork(StrEnum):
    """What a run's last word on its background commands was."""

    UNREPORTED = "unreported"
    ENDED = "ended"
    RUNNING = "running"


class AgentRunDigest(SQLModel, table=True):
    """The facts Agent Studio's rules are judged on, read once from a run's transcript.

    Facts, not verdicts: a rule or a check can change at any time and is judged
    against these. The one verdict kept is each built-in guard's, beside the
    fingerprint of the guard that gave it (`agent_rules.guard_judging`), so a
    changed guard is judged again instead of believed.

    A run with no readable row is not measured. It is never a run that broke nothing.
    """

    __tablename__ = "agent_run_digests"

    run_id: str = Field(primary_key=True, foreign_key="agent_runs.id", ondelete="CASCADE")
    #: `run_digest.DIGEST_VERSION` when written. Another version is read again.
    digest_version: int
    #: The run left no transcript.
    empty: bool
    has_report: bool
    #: An operator's check refused one of its commands.
    stopped_by_check: bool
    background: BackgroundWork = Field(sa_column=str_enum_column(BackgroundWork))
    written_json: str
    guards_json: str
    #: Last on purpose: SQLite reaches a column by reading past the ones before it,
    #: and this is nearly all of the row.
    commands_json: str


#: Every `AgentRun` column a Rules read needs. `agent_runs.stdout` is stored ahead of
#: most of them, so reading one from the table walks the whole transcript first: 3 s
#: over 12,061 runs on 2026-12-30, and nothing from here.
Index(
    "ix_agent_runs_rule_reads",
    col(AgentRun.agent_id),
    col(AgentRun.status),
    col(AgentRun.id),
    col(AgentRun.stage_key),
    col(AgentRun.start_repo_path),
    col(AgentRun.started_at),
    col(AgentRun.finished_at),
    col(AgentRun.changed_paths_recorded_at),
    col(AgentRun.changed_paths_json),
    col(AgentRun.run_code),
    col(AgentRun.ticket_id),
)
