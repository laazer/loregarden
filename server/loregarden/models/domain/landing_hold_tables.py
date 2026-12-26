"""A landing that failed and is still the machine's to finish.

A tree's publish and its merge-queue entry used to end in an inbox card on the
first red, whatever the cause. Over the 14 days to 2026-12-26 that was 96
cards on trees: suites that failed on the merged result, and suites that never
ran because the host was full. A person's part in nearly all of them was to
start an agent, or to wait and press retry.

A row here is that failure kept off the inbox while a retry or a repair turn is
still owed (`services.landing_holds`, `services.landing_repairs`). It is durable
because its one owner is a sweep: a restart between the failure and the turn
loses nothing. One per root, because a root publishes one branch and has one
newest failure on it.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from loregarden.models.domain.enums import str_enum_column, utcnow
from sqlmodel import Field, SQLModel

__all__ = ["LandingHold", "LandingHoldAction", "LandingHoldSource"]


class LandingHoldSource(StrEnum):
    """Which leg of the landing failed, and so what runs again and which card it earns."""

    PUBLISH = "publish"
    MERGE_QUEUE = "merge_queue"


class LandingHoldAction(StrEnum):
    """What the machine owes the failure next."""

    #: The code is at fault: a repair turn on the branch.
    REPAIR = "repair"
    #: Nothing was judged (a full host, a killed suite, a crash): the same step again.
    RETRY = "retry"


class LandingHold(SQLModel, table=True):
    """The failure of ``root_id``'s landing at ``tip``, held while the machine has a move."""

    __tablename__ = "landing_holds"

    root_id: str = Field(foreign_key="tickets.id", primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id")
    source: LandingHoldSource = Field(sa_column=str_enum_column(LandingHoldSource))
    action: LandingHoldAction = Field(sa_column=str_enum_column(LandingHoldAction))
    branch: str
    #: The branch tip that failed. A branch that moved has answered the failure.
    tip: str
    #: The merge-queue entry that stopped; "" for a publish.
    entry_id: str = Field(default="")
    #: The failure in the card's words, kept for the card it may still become.
    detail: str
    #: What the repair turn is shown: the failing output. "" for a conflict.
    failing: str = Field(default="")
    #: The conflicted paths, as a JSON list; "[]" when the merge is clean.
    files_json: str = Field(default="[]")
    #: RETRY only: how many times in a row this tip came back with nothing judged.
    tries: int = Field(default=0)
    first_at: datetime = Field(default_factory=utcnow)
    #: When the sweep may next act on it.
    due_at: datetime = Field(default_factory=utcnow)
