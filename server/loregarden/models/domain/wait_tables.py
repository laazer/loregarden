"""The `ticket_waits` table: what a parked ticket is waiting for, and when to look again.

`TicketState.PARKED` says a person owes this work and the subtree should carry
on without it. Until this table it said nothing else: the reason lived in the
description, if anywhere, and nothing could wake the ticket on the day it was
waiting for (lg-living-map-3460). A wait is a row beside the state rather than
more states, because the kinds below are reasons, not moves, and the state
machine stays the four open states it was.

At most one wait is open per ticket (`ix_ticket_waits_open_ticket`). A
settled wait stays, as the record of how long the ticket waited and what ended it.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import uuid4

from loregarden.models.domain.enums import str_enum_column, utcnow
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Index, text
from sqlmodel import Field, SQLModel

#: The reason on a wait nobody wrote: one backfilled for a ticket parked before
#: waits were kept, by the migration or by the invariant that catches the rest.
UNRECORDED_WAIT_REASON = (
    "Not recorded: parked before loregarden kept a reason. "
    "Edit this wait to say what the ticket is waiting for."
)


class WaitKind(StrEnum):
    """What a parked ticket waits for: the operator's grouping on the Waiting page."""

    #: A day: nothing to do before it (a measurement window, a release).
    DATE = "date"
    #: Another ticket finishing.
    TICKET = "ticket"
    #: A person: an authorization, a decision, hands on hardware.
    PERSON = "person"
    #: Something outside loregarden: another project, a vendor, an upstream fix.
    EXTERNAL = "external"


class WaitSettlement(StrEnum):
    """How a wait ended."""

    #: Its wake date passed and the sweep returned the ticket (lg-living-map-3461).
    WOKEN = "woken"
    #: The ticket it waited for finished, or the pull request merged.
    REACHED = "reached"
    #: The ticket left `parked` some other way, or the wait was replaced.
    CLEARED = "cleared"


class AwaitedPullRequestState(StrEnum):
    """What GitHub last said of the pull request a wait names."""

    #: The wait names a branch, and no pull request has been opened from it since.
    NOT_OPENED = "not_opened"
    OPEN = "open"
    MERGED = "merged"
    #: Closed without merging: it will not arrive, so a person has to decide.
    CLOSED = "closed"
    #: GitHub could not be asked; `pr_detail` says why.
    UNREADABLE = "unreadable"


class ParkWait(BaseModel):
    """What a writer says when it parks a ticket. The reason is required; the rest is optional.

    `waits_for_ticket_id` is a resolved id, never an external id: the edge
    resolves it before it gets here.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: WaitKind
    reason: str
    wake_at: datetime | None = None
    waits_for_ticket_id: str | None = None
    #: Canonical text of a `PullRequestRef`: ``owner/repo#91`` or ``owner/repo@branch``.
    waits_for_pr: str | None = None


class TicketWait(SQLModel, table=True):
    """One wait on one ticket; open while `settled_at` is null."""

    __tablename__ = "ticket_waits"
    __table_args__ = (
        Index(
            "ix_ticket_waits_open_ticket",
            "ticket_id",
            unique=True,
            sqlite_where=text("settled_at IS NULL"),
        ),
        Index("ix_ticket_waits_open_wake_at", "wake_at", sqlite_where=text("settled_at IS NULL")),
    )

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    ticket_id: str = Field(foreign_key="tickets.id", index=True)
    kind: WaitKind = Field(sa_column=str_enum_column(WaitKind))
    reason: str
    wake_at: datetime | None = None
    waits_for_ticket_id: str | None = Field(default=None, foreign_key="tickets.id", index=True)
    #: The pull request it waits for (`services.awaited_pull_requests`); the
    #: `pr_` columns are what GitHub last said, null until it was first asked.
    waits_for_pr: str | None = None
    pr_state: AwaitedPullRequestState | None = Field(
        default=None, sa_column=str_enum_column(AwaitedPullRequestState, nullable=True)
    )
    pr_url: str | None = None
    pr_title: str | None = None
    pr_detail: str | None = None
    pr_checked_at: datetime | None = None
    created_by: str
    created_at: datetime = Field(default_factory=utcnow)
    settled_at: datetime | None = None
    settled_how: WaitSettlement | None = Field(
        default=None, sa_column=str_enum_column(WaitSettlement, nullable=True)
    )


__all__ = [
    "UNRECORDED_WAIT_REASON",
    "AwaitedPullRequestState",
    "ParkWait",
    "TicketWait",
    "WaitKind",
    "WaitSettlement",
]
