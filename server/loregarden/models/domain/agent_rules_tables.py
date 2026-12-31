"""Stored agent-rule records. Break counts are computed on read, never stored.

Split out of `tables.py`, which is against its size cap.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import uuid4

from loregarden.models.domain.enums import str_enum_column, utcnow
from sqlalchemy import Index
from sqlmodel import Field, SQLModel


class AgentRuleSourceKind(StrEnum):
    """Where a stored rule was filled from."""

    ROLE_BODY = "role_body"
    EVERY_AGENT_EMBED = "every_agent_embed"
    CHECKOUT_FILE = "checkout_file"
    GUARD = "guard"
    FOLDER_LIMIT = "folder_limit"
    GATE_CHECK = "gate_check"
    HANDOFF_CHECK = "handoff_check"


class AgentRule(SQLModel, table=True):
    """One rule an agent has: its text, what stops it, and an optional matcher."""

    __tablename__ = "agent_rules"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    every_agent: bool = Field(default=False, index=True)
    agent_slug: str = Field(default="", index=True)
    source_kind: AgentRuleSourceKind = Field(
        sa_column=str_enum_column(AgentRuleSourceKind, index=True)
    )
    text: str
    stopped_by: str
    matcher_json: str | None = None
    reviewer_only: bool = False
    guard_key: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class RuleCheckKind(StrEnum):
    """What a check compares a run with."""

    FILES = "files"
    COMMANDS = "commands"
    REQUIRED_TOOL = "required_tool"


class RuleBreakAction(StrEnum):
    """What happens when a run breaks a check."""

    SEND_BACK = "send_back"
    REFUSE = "refuse"
    """Commands only: refused before it runs."""
    ASK = "ask"
    RECORD = "record"


class AgentRuleCheck(SQLModel, table=True):
    """The check an operator put on a rule. Off keeps the definition.

    A rule has one check for every agent, or one for each agent that set its own.
    """

    __tablename__ = "agent_rule_checks"
    __table_args__ = (
        Index("uq_agent_rule_checks_rule_agent", "rule_id", "agent_slug", unique=True),
    )

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    rule_id: str = Field(foreign_key="agent_rules.id")
    #: "" is every agent, those added later included.
    agent_slug: str = Field(default="", index=True)
    kind: RuleCheckKind = Field(sa_column=str_enum_column(RuleCheckKind))
    patterns_json: str
    exceptions_json: str = "[]"
    on_break: RuleBreakAction = Field(sa_column=str_enum_column(RuleBreakAction))
    enabled: bool = True
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class AgentRunRuleChecks(SQLModel, table=True):
    """The checks that were on when a run started. A run with none has no row.

    Kept apart from the checks themselves, so an edit applies from the next run.
    """

    __tablename__ = "agent_run_rule_checks"

    run_id: str = Field(primary_key=True, foreign_key="agent_runs.id")
    checks_json: str
    #: Changed files this run put back as they were, found when it ended: undoing
    #: an earlier run's change is a change, and not a break.
    restored_paths_json: str = "[]"
    #: The run passed and a check sent its work back, so its pass does not stand.
    sent_back: bool = False
    #: The run's pass was judged and stands, or a person accepted it. What an
    #: earlier run of the stage left changed is settled as of this one.
    stood: bool = False
