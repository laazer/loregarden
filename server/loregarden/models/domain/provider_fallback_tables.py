"""One live row per (workspace, adapter): the provider is refusing work there, and why.

Workspace-scoped rather than an artifact, because an artifact belongs to one
ticket and this answer applies to every later dispatch in the workspace: a
provider out of quota for one ticket is out of quota for all of them. A row
stops applying when its `reset_at` passes, when a person clears it, or, for a
missing CLI only, when the binary resolves again (`services.provider_unavailability`).
"""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from loregarden.models.domain.enums import str_enum_column, utcnow
from loregarden.models.domain.provider_fallback_enums import ProviderUnavailableCause
from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel


class ProviderUnavailability(SQLModel, table=True):
    __tablename__ = "provider_unavailability"
    __table_args__ = (
        UniqueConstraint("workspace_id", "adapter", name="uq_provider_unavailability_adapter"),
    )

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", index=True)
    adapter: str
    cause: ProviderUnavailableCause = Field(
        sa_column=str_enum_column(ProviderUnavailableCause, ProviderUnavailableCause.USAGE_LIMIT),
    )
    #: When the provider said it would stop refusing; None when it named no time.
    reset_at: datetime | None = None
    #: What the provider said, trimmed, for the person reading the panel.
    detail: str = ""
    recorded_at: datetime = Field(default_factory=utcnow)
    #: The run that found it out; "" when a person marked it.
    recorded_run_id: str = ""
    #: Set by a person's clear, or by `provider_limit_release` when the provider is
    #: seen working again; a cleared row no longer applies.
    cleared_at: datetime | None = None
    #: Who cleared it. Kept with ``cleared_at`` None on a limit refused again soon
    #: after such a release, so it is not released on the same evidence twice.
    cleared_by: str = ""


__all__ = ["ProviderUnavailability"]
