"""Tables owned by initiatives: their number pool, and their schedules.

**Number pool** — one row, one counter.

Initiatives are not workspace-bound, so they cannot draw from
``workspaces.last_ticket_number``. The pool mirrors ``docker_capacity_pool``:
a singleton keyed by ``id='global'`` that ``next_initiative_number`` can
UPDATE without racing a per-workspace column.

**Schedules** — a plan per initiative, a target per milestone, the
proposals the planner agent drafts, and the planner conversation. Forecasts are not stored: they are a
function of how fast work is finishing, so a column would be stale by
definition (`services.initiative_forecast` computes them on read).
"""

from __future__ import annotations

import json
from datetime import date, datetime
from uuid import uuid4

from loregarden.models.domain.appetite_enums import AppetiteSource
from loregarden.models.domain.enums import str_enum_column, utcnow
from loregarden.models.domain.initiative_schemas import BaselinePiece
from loregarden.models.domain.plan_enums import (
    AutopilotAction,
    DriveTrigger,
    DriveWakeOutcome,
    PlannerRole,
    PlannerTurnMode,
    PlannerTurnStatus,
    ProposalSource,
    ProposalStatus,
    ScheduleMode,
)
from sqlalchemy import UniqueConstraint
from sqlmodel import Field, SQLModel

#: There is one initiative counter for the whole control plane.
GLOBAL_INITIATIVE_POOL_ID = "global"


class InitiativeNumberPool(SQLModel, table=True):
    """High-water mark for initiative ``ticket_number`` values. Exactly one row."""

    __tablename__ = "initiative_number_pool"

    id: str = Field(default=GLOBAL_INITIATIVE_POOL_ID, primary_key=True)
    last_initiative_number: int = Field(default=0)


class InitiativePlan(SQLModel, table=True):
    """How one initiative's schedule behaves. At most one row per initiative;
    an initiative with no row is a FIXED plan with no notes.

    A milestone or parent ticket has a row too once its autopilot is set
    (`api.ticket_autopilot`): ``initiative_id`` is then that ticket's id, and only
    the autopilot columns mean anything.
    """

    __tablename__ = "initiative_plans"

    initiative_id: str = Field(foreign_key="tickets.id", primary_key=True)
    mode: ScheduleMode = Field(
        default=ScheduleMode.FIXED,
        sa_column=str_enum_column(ScheduleMode, ScheduleMode.FIXED),
    )
    #: The planner's reasoning for the current schedule, kept with it so the
    #: next person (or the next planner turn) knows why the dates are what they are.
    notes: str = ""
    #: Keep the plan's lanes busy: queue ready tickets as prerequisites land
    #: (`services.initiative_autopilot`). Off until someone turns it on.
    autopilot: bool = False
    #: Most tickets the autopilot keeps running or queued at once, across lanes.
    max_parallel: int = 3
    #: Why the autopilot stopped itself; blank while it has not.
    paused_reason: str = ""
    #: When autopilot was last turned on — its failure count starts here.
    autopilot_since: datetime | None = None
    #: `list[AutopilotStop]`: what ends a run on its own. `[]` runs until turned off.
    autopilot_stops_json: str = "[]"
    #: `AutopilotSchedule`: when it turns itself on. `{}` is no schedule.
    autopilot_schedule_json: str = "{}"
    #: Opening instant of the last schedule window it acted on, so a window it
    #: already handled (started, or found on, or found paused) is not re-entered
    #: after a person turns it off mid-window.
    autopilot_window_seen: datetime | None = None
    #: The current run was started by its window, which therefore also ends it.
    #: A run a person started is never ended by a window closing.
    autopilot_window_owns: bool = False
    #: Provider/model override for the planner conversation, layered over the
    #: workspace it runs in (`cli_settings.apply_runtime_overrides`). `{}` is none.
    planner_runtime_json: str = "{}"
    #: Wake the initiative's triage thread when the initiative stalls
    #: (`services.initiative_drive`). Off until the operator turns it on.
    drive: bool = False
    #: When Drive was last turned on: its no-progress count starts here.
    drive_since: datetime | None = None
    #: Why Drive turned itself off; blank while it has not.
    drive_stopped_reason: str = ""
    #: The stall conditions present at the last drive tick, so each one wakes
    #: the thread once when it appears rather than every tick while it holds.
    drive_seen_json: str = "[]"
    updated_at: datetime = Field(default_factory=utcnow)


class ScheduleTarget(SQLModel, table=True):
    """A committed date, and an order, for one milestone (or the initiative).

    The order is the sequence the forecast assumes work proceeds in within a
    workspace. ``target_date`` null means ordered but not yet dated.
    """

    __tablename__ = "schedule_targets"

    ticket_id: str = Field(foreign_key="tickets.id", primary_key=True)
    target_date: date | None = None
    plan_order: int = 0
    updated_by: str = ""
    updated_at: datetime = Field(default_factory=utcnow)


class ScheduleProposal(SQLModel, table=True):
    """A schedule the planner drafted, waiting for a person to accept it.

    The planner never writes targets directly: it proposes, and accepting is
    the one write. ``items_json`` is a list of `ScheduleTargetInput`.
    """

    __tablename__ = "schedule_proposals"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    initiative_id: str = Field(foreign_key="tickets.id", index=True)
    source: ProposalSource = Field(sa_column=str_enum_column(ProposalSource))
    status: ProposalStatus = Field(
        default=ProposalStatus.PENDING,
        sa_column=str_enum_column(ProposalStatus, ProposalStatus.PENDING, index=True),
    )
    #: The mode the proposal would switch the plan to; null keeps the current one.
    mode: ScheduleMode | None = Field(
        default=None, sa_column=str_enum_column(ScheduleMode, nullable=True)
    )
    rationale: str = ""
    items_json: str = "[]"
    created_at: datetime = Field(default_factory=utcnow)
    resolved_at: datetime | None = None


class InitiativePlannerMessage(SQLModel, table=True):
    """One message in an initiative's planner conversation.

    The turn's state lives on the assistant row (``status``, ``turn_mode``) so a
    restart settles it instead of leaving the composer locked.
    """

    __tablename__ = "initiative_planner_messages"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    initiative_id: str = Field(foreign_key="tickets.id", index=True)
    role: PlannerRole = Field(sa_column=str_enum_column(PlannerRole))
    content: str = ""
    status: PlannerTurnStatus = Field(
        default=PlannerTurnStatus.COMPLETE,
        sa_column=str_enum_column(PlannerTurnStatus, PlannerTurnStatus.COMPLETE, index=True),
    )
    turn_mode: PlannerTurnMode = Field(
        default=PlannerTurnMode.CHAT,
        sa_column=str_enum_column(PlannerTurnMode, PlannerTurnMode.CHAT),
    )
    #: Ordered ChatPart JSON (see chat_primitives). Empty when the turn is plain text.
    parts_json: str = "[]"
    created_at: datetime = Field(default_factory=utcnow)


class AutopilotEvent(SQLModel, table=True):
    """One thing the autopilot did, so a person can see why work started."""

    __tablename__ = "initiative_autopilot_events"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    initiative_id: str = Field(foreign_key="tickets.id", index=True)
    action: AutopilotAction = Field(sa_column=str_enum_column(AutopilotAction))
    ticket_id: str | None = Field(default=None, foreign_key="tickets.id")
    detail: str = ""
    created_at: datetime = Field(default_factory=utcnow, index=True)


class InitiativeDriveWake(SQLModel, table=True):
    """One time Drive woke an initiative's triage thread, or turned itself off.

    A wake with a turn links its pending assistant row and run; the thread
    renders that reply as a compact activity row built from this one. The
    ledger counts (`DriveLedgerCounts`) before and after are what the
    no-progress stop compares.
    """

    __tablename__ = "initiative_drive_wakes"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    initiative_id: str = Field(foreign_key="tickets.id", index=True)
    chat_session_id: str | None = Field(default=None, foreign_key="baxter_chat_sessions.id")
    #: The reply this wake's turn writes; null on a stop row.
    assistant_message_id: str | None = Field(
        default=None, foreign_key="baxter_chat_messages.id", index=True
    )
    run_id: str | None = Field(default=None, foreign_key="agent_runs.id")
    #: The headline trigger; null on a stop row.
    trigger: DriveTrigger | None = Field(
        default=None, sa_column=str_enum_column(DriveTrigger, nullable=True)
    )
    #: `list[DriveCondition]`: every new stall condition this wake named.
    conditions_json: str = "[]"
    outcome: DriveWakeOutcome = Field(
        default=DriveWakeOutcome.RUNNING,
        sa_column=str_enum_column(DriveWakeOutcome, DriveWakeOutcome.RUNNING, index=True),
    )
    #: Write tool calls the turn made (`services.initiative_drive_wakes.moves_from`).
    moves_json: str = "[]"
    #: `DriveLedgerCounts` when the wake started, and when its turn settled.
    ledger_before_json: str = "{}"
    ledger_after_json: str = "{}"
    #: What a stop row told the operator, or why a wake failed.
    note: str = ""
    created_at: datetime = Field(default_factory=utcnow, index=True)
    settled_at: datetime | None = None


class InitiativeMember(SQLModel, table=True):
    """A ticket an initiative tracks without parenting it.

    Membership is a planning relation, not a tree edge: the ticket keeps its
    parent, milestone, workspace and integration branch, and brings its whole
    subtree into the initiative's plan. One row per pair; a ticket may belong
    to several initiatives. See `services.initiative_coverage`.
    """

    __tablename__ = "initiative_members"

    initiative_id: str = Field(foreign_key="tickets.id", primary_key=True)
    ticket_id: str = Field(foreign_key="tickets.id", primary_key=True, index=True)
    added_at: datetime = Field(default_factory=utcnow)
    added_by: str = ""


class InitiativeAppetiteVersion(SQLModel, table=True):
    """One appetite an initiative has carried, in cycles (`lg-cycles-one-2852` AC2).

    **Append-only, with no mutable current-value column.** Current is
    ``max(version)``; original is version 1. "The original appetite stays
    readable after any rebaseline" is then true for free rather than
    maintained, which is the difference between an invariant and a promise —
    and the original is what `lg-scope-control-2855`'s circuit breaker measures
    against.

    ``source`` decides whether a *frozen* appetite accepts the row: once a
    baseline exists only `AppetiteSource.REPLAN_REVIEW` does.
    """

    __tablename__ = "initiative_appetite_versions"
    __table_args__ = (
        UniqueConstraint("initiative_id", "version", name="uq_initiative_appetite_version"),
    )

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    initiative_id: str = Field(foreign_key="tickets.id", index=True)
    #: From 1, dense. `set_appetite` is the only writer.
    version: int = Field(ge=1)
    #: Whole cycles, 1 or more. Zero is refused: it is indistinguishable on
    #: screen from having no appetite, and would put every initiative instantly
    #: over it.
    appetite_cycles: int = Field(ge=1)
    source: AppetiteSource = Field(sa_column=str_enum_column(AppetiteSource))
    #: The operator's "why this number"; "" when they gave none.
    note: str = ""
    created_by: str = ""
    created_at: datetime = Field(default_factory=utcnow)


class InitiativeBaseline(SQLModel, table=True):
    """The scope an initiative's blueprint was accepted at, frozen against an appetite.

    Growth is measured against this snapshot and the circuit breaker against
    the *original* appetite, so both have to stay readable after a rebaseline —
    hence a row per acceptance rather than one mutable row.

    ``pieces_json`` is a list of `BaselinePiece`, read through `pieces()`. A
    snapshot and not a set of references: a later edit to a ticket's estimate
    must not move the baseline it was compared against.
    `lg-construction-view-2899` adds columns here and fields to that model
    rather than creating a parallel table.
    """

    __tablename__ = "initiative_baselines"
    __table_args__ = (
        UniqueConstraint("initiative_id", "version", name="uq_initiative_baseline_version"),
    )

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    initiative_id: str = Field(foreign_key="tickets.id", index=True)
    #: From 1, dense. A rebaseline appends.
    version: int = Field(ge=1)
    #: The appetite version this baseline froze — the one accepted, not
    #: whichever is newest now. A later replan appends a version above it and
    #: this must still point at the number somebody actually accepted.
    appetite_version: int = Field(ge=1)
    pieces_json: str = "[]"
    created_at: datetime = Field(default_factory=utcnow)

    def pieces(self) -> list[BaselinePiece]:
        """The snapshot, as models rather than as raw JSON."""
        return [BaselinePiece.model_validate(row) for row in json.loads(self.pieces_json or "[]")]


__all__ = [
    "GLOBAL_INITIATIVE_POOL_ID",
    "InitiativeAppetiteVersion",
    "InitiativeBaseline",
    "InitiativeMember",
    "InitiativeNumberPool",
    "InitiativePlan",
    "ScheduleTarget",
    "ScheduleProposal",
    "InitiativePlannerMessage",
    "AutopilotEvent",
    "InitiativeDriveWake",
]
