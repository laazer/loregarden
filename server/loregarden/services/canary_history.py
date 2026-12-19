"""Each workspace's recent nightly canaries, for the Workspaces table and a workspace's dashboard.

The doctor and the inbox card say the last canary failed; this answers "which
workspaces' canaries are failing, since when, and where do I look?" as rows.
A night's ticket is linked only while it exists: a pass purges its own, and a
failure's stays for diagnosis until someone clears it (on 2026-12-09 every
failed night's had been).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from loregarden.config import settings
from loregarden.models.domain import (
    CanaryFailurePoint,
    CanaryStatus,
    CanarySwitch,
    Ticket,
    Workspace,
    WorkspaceCanaryRun,
)
from loregarden.services.canary_settings import canaries_enabled
from loregarden.services.orchestration_profile import (
    ProfileUnreadableError,
    resolve_orchestration_profile,
)
from pydantic import BaseModel
from sqlmodel import Session, col, select

#: Nights the Workspaces table shows per workspace.
TABLE_NIGHTS = 7
#: Most nights one request may ask for.
MAX_NIGHTS = 90


class CanaryNight(BaseModel):
    """One night's canary for one workspace."""

    night: str
    status: CanaryStatus
    failed_at: CanaryFailurePoint
    #: The workflow stage, when `failed_at` is `stage` or `timeout`.
    failed_stage: str
    cause: str
    #: The canary's feature ticket, while it still exists; None once purged.
    ticket_id: str | None
    ticket_external_id: str
    runs: int
    #: None when no run reported a figure: unmeasured, not free.
    total_tokens: int | None
    wall_seconds: float | None
    started_at: datetime
    finished_at: datetime | None


class WorkspaceCanaries(BaseModel):
    workspace_slug: str
    switch: CanarySwitch
    #: The UTC hour each night's canary starts.
    utc_hour: int
    #: Newest night first.
    nights: list[CanaryNight]


def canary_switch(session: Session, workspace: Workspace) -> CanarySwitch:
    """Which switch, if any, keeps this server from starting the workspace's canary."""
    if settings.sandbox:
        return CanarySwitch.SANDBOX
    if not canaries_enabled(session):
        return CanarySwitch.OFF_EVERYWHERE
    try:
        profile = resolve_orchestration_profile(workspace)
    except ProfileUnreadableError:  # silent-ok: start_canary runs it anyway and records a SETUP failure naming the profile error, which this history then shows
        return CanarySwitch.ON
    return CanarySwitch.ON if profile.canary.enabled else CanarySwitch.OFF_FOR_WORKSPACE


def workspace_canaries(
    session: Session, workspaces: list[Workspace], nights: int
) -> list[WorkspaceCanaries]:
    """The last ``nights`` canaries of each workspace, in the order given."""
    if not workspaces:
        return []
    # One row per workspace per night: years at today's 5 workspaces before this is slow.
    # ceiling: 20000 canary rows -- upgrade: a ROW_NUMBER() window per workspace in SQL
    rows = session.exec(
        select(WorkspaceCanaryRun)
        .where(col(WorkspaceCanaryRun.workspace_id).in_([w.id for w in workspaces]))
        .order_by(col(WorkspaceCanaryRun.night).desc())
    ).all()
    by_workspace: dict[str, list[WorkspaceCanaryRun]] = defaultdict(list)
    for row in rows:
        if len(by_workspace[row.workspace_id]) < nights:
            by_workspace[row.workspace_id].append(row)
    shown = [row for kept in by_workspace.values() for row in kept]
    ticket_ids = {row.canary_ticket_id for row in shown if row.canary_ticket_id}
    existing = (
        set(session.exec(select(Ticket.id).where(col(Ticket.id).in_(ticket_ids))).all())
        if ticket_ids
        else set()
    )
    return [
        WorkspaceCanaries(
            workspace_slug=workspace.slug,
            switch=canary_switch(session, workspace),
            utc_hour=settings.nightly_canary_utc_hour,
            nights=[_night(row, existing) for row in by_workspace[workspace.id]],
        )
        for workspace in workspaces
    ]


def _night(row: WorkspaceCanaryRun, existing: set[str]) -> CanaryNight:
    return CanaryNight(
        night=row.night,
        status=row.status,
        failed_at=row.failed_at,
        failed_stage=row.failed_stage,
        cause=row.cause,
        ticket_id=row.canary_ticket_id if row.canary_ticket_id in existing else None,
        ticket_external_id=row.canary_ticket_external_id,
        runs=row.runs,
        total_tokens=row.total_tokens,
        wall_seconds=row.wall_seconds,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )
