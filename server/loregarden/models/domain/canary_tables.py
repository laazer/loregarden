"""One row per workspace per night: the canary's tickets, its outcome and its cost.

The row outlives the tickets it names: a passing canary's tickets are purged
(`services.canary_purge`), and this row is then the only record that the night
ran and what it spent. So the ticket columns are plain ids, not foreign keys —
the purge follows foreign keys, and one here would delete the record of itself.

The same row is the canary's mark: the landing, merge-queue and publish writers
refuse a ticket one of these rows names (`services.canary_guard`). It is written
inside each ticket's creating transaction (`TicketService.create_ticket`'s
``on_insert``), so no reader ever sees a canary ticket without it.
"""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from loregarden.models.domain.canary_enums import CanaryFailurePoint, CanaryStatus
from loregarden.models.domain.enums import str_enum_column, utcnow
from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel


class WorkspaceCanaryRun(SQLModel, table=True):
    __tablename__ = "workspace_canary_runs"
    __table_args__ = (UniqueConstraint("workspace_id", "night", name="uq_workspace_canary_night"),)

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id", index=True)
    #: The UTC date the night is named for (`YYYY-MM-DD`); one canary per night.
    night: str
    status: CanaryStatus = Field(
        default=CanaryStatus.RUNNING,
        sa_column=str_enum_column(CanaryStatus, CanaryStatus.RUNNING, index=True),
    )
    failed_at: CanaryFailurePoint = Field(
        default=CanaryFailurePoint.NONE,
        sa_column=str_enum_column(CanaryFailurePoint, CanaryFailurePoint.NONE),
    )
    #: The workflow stage it stopped at, when `failed_at` is STAGE or TIMEOUT.
    failed_stage: str = ""
    #: Why, in the words of whatever stopped it (the block, the gap, the refusal);
    #: on a pass, the person's gate it stopped at, when it stopped short of done.
    cause: str = ""
    #: The parentless milestone the canary hangs off.
    canary_root_ticket_id: str = Field(default="", index=True)
    #: The feature that runs the workflow.
    canary_ticket_id: str = Field(default="", index=True)
    canary_ticket_external_id: str = ""
    #: Cost, recorded when it finishes (`run_token_usage.ticket_usage`).
    runs: int = 0
    measured_runs: int = 0
    #: None when no run reported a figure: unmeasured, not free.
    total_tokens: int | None = None
    wall_seconds: float | None = None
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime | None = None
    #: When a passing canary's tickets, worktree and branches were removed.
    purged_at: datetime | None = None
    #: Why the last purge attempt did not finish; it is retried every pass.
    purge_error: str = ""
    #: What the night's canary exercised (`canary_fingerprint`), as a JSON object
    #: of component digests; "" when it could not be read, or on a row written
    #: before fingerprints, and such a row is never a reason to skip.
    input_fingerprint: str = ""
    #: What a person needs to diagnose a failure once its tickets are purged:
    #: the ticket's state and block, and its last runs' reasons, bounded
    #: (`canary_diagnosis.MAX_DIAGNOSIS_CHARS`). Written before the purge.
    diagnosis: str = ""
    #: Times the canary was restarted after stopping on infrastructure; at most
    #: one (`canary_transient`).
    transient_retries: int = 0


class CanarySettings(SQLModel, table=True):
    """The operator's switch for nightly canaries on every workspace. One row, keyed `default`.

    Absent until someone flips the switch in Settings: `services.canary_settings`
    reads a missing row as `settings.nightly_canary_enabled`, so a fresh database
    needs no seed and the environment variable still decides until then.
    """

    __tablename__ = "canary_settings"

    id: str = Field(default="default", primary_key=True)
    enabled: bool
    updated_at: datetime = Field(default_factory=utcnow)


__all__ = ["CanarySettings", "WorkspaceCanaryRun"]
