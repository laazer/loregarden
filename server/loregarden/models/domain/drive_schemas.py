"""Read models for Drive: an initiative's triage thread waking itself on a stall.

See `services.initiative_drive` for when it wakes and when it stops.
"""

from __future__ import annotations

from datetime import datetime

from loregarden.models.domain.plan_enums import DriveTrigger, DriveWakeOutcome
from pydantic import BaseModel, ConfigDict


class DriveCondition(BaseModel):
    """One stall condition present now. ``key`` is stable while the condition holds."""

    key: str
    trigger: DriveTrigger
    #: One line naming it for the operator and the agent.
    label: str


class DriveLedgerCounts(BaseModel):
    """The done ledger reduced to the numbers progress is judged on.

    A wake made progress when, against the counts it started from, more is
    settled on main, fewer done items are off main, or fewer items are stuck.
    """

    #: On main, plus won't-do.
    settled: int = 0
    total: int = 0
    #: Done but not on main: landed off main, or no landing recorded.
    off_main: int = 0
    #: Blocked, or waiting on a person.
    stuck: int = 0
    ready: int = 0
    finished: bool = False

    def improved_on(self, before: DriveLedgerCounts) -> bool:
        return (
            self.settled > before.settled
            or self.off_main < before.off_main
            or self.stuck < before.stuck
        )


class DriveWakeView(BaseModel):
    id: str
    trigger: DriveTrigger | None
    conditions: list[DriveCondition]
    outcome: DriveWakeOutcome
    moves: list[str]
    ledger_before: DriveLedgerCounts | None
    ledger_after: DriveLedgerCounts | None
    note: str
    created_at: datetime
    settled_at: datetime | None


class DriveView(BaseModel):
    enabled: bool = False
    #: Why Drive turned itself off; blank when it has not.
    stopped_reason: str = ""
    #: The initiative has a triage thread Drive can wake.
    has_thread: bool = False
    #: False on a sandbox server, where the loop that wakes it never runs.
    available: bool = True
    last_wake: DriveWakeView | None = None


class DriveUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    enabled: bool
    """On wakes the initiative's triage thread when it stalls; off stops waking it."""


__all__ = [
    "DriveCondition",
    "DriveLedgerCounts",
    "DriveUpdate",
    "DriveView",
    "DriveWakeView",
]
