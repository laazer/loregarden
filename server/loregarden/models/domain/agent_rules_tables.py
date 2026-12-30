"""Stored agent-rule records. Break counts are computed on read, never stored.

Split out of `tables.py`, which is against its size cap.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import uuid4

from loregarden.models.domain.enums import str_enum_column, utcnow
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
