"""Purge failed nightly canaries, as an operation (`services/canary_purge.py`).

Every finished canary purges itself once its outcome (and, for a failure, its
diagnosis) is recorded; the settle pass retries a purge that did not finish.
This clears one by hand, for when a person will not wait for that pass, with
the canary's own purge (checkouts, branches, then rows, in an order that never
strands a checkout), rather than a one-off script against the database.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from loregarden.models.domain import CanaryStatus, Workspace, WorkspaceCanaryRun
from loregarden.models.domain.enums import utcnow
from loregarden.services.canary_purge import canary_tickets
from loregarden.services.nightly_canary import purge_diagnosed
from loregarden.services.operations.spec import Caller, Effect, Operation, OperationId, Transport
from loregarden.services.organization_gate_service import workspace_for_slug
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session, col, select

#: Canaries that stopped short, whose tickets this purges.
_STOPPED = (CanaryStatus.FAILED, CanaryStatus.TRANSIENT)


class NotAFailedCanary(ValueError):
    """The night named has a canary that did not fail, or is already purged."""


class CanaryPurge(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    workspace_slug: str = ""
    """The workspace whose failed canaries to purge; empty for every workspace."""
    night: date | None = None
    """One night (YYYY-MM-DD) to purge; omitted for every failed night not yet purged."""


class PurgedNight(BaseModel):
    workspace_slug: str
    night: str
    tickets: list[str] = Field(description="External ids of the tickets removed or still there.")
    purged: bool
    error: str = Field(description="Why it was not purged; empty when it was.")


def _targets(session: Session, args: CanaryPurge) -> list[tuple[Workspace, WorkspaceCanaryRun]]:
    query = select(Workspace, WorkspaceCanaryRun).join(
        WorkspaceCanaryRun, col(WorkspaceCanaryRun.workspace_id) == col(Workspace.id)
    )
    if args.workspace_slug:
        workspace = workspace_for_slug(session, args.workspace_slug)
        query = query.where(col(Workspace.id) == workspace.id)
    if args.night is not None:
        query = query.where(col(WorkspaceCanaryRun.night) == args.night.isoformat())
    rows = list(session.exec(query.order_by(Workspace.slug, WorkspaceCanaryRun.night)).all())
    if args.night is not None:
        _refuse_a_named_night_that_cannot_be_purged(args, rows)
    return [
        (workspace, run)
        for workspace, run in rows
        if run.status in _STOPPED and run.purged_at is None
    ]


def _refuse_a_named_night_that_cannot_be_purged(
    args: CanaryPurge, rows: list[tuple[Workspace, WorkspaceCanaryRun]]
) -> None:
    """A night asked for by name that has nothing to purge is a mistake worth saying."""
    where = f" in {args.workspace_slug}" if args.workspace_slug else ""
    if not rows:
        raise NotAFailedCanary(f"no canary ran on {args.night}{where}")
    if args.workspace_slug:
        [(_, run)] = rows
        if run.status not in _STOPPED:
            raise NotAFailedCanary(
                f"the {args.night} canary{where} is {run.status.value}, not failed: "
                "a passed canary purges itself, and a running one is still in use"
            )
        if run.purged_at is not None:
            raise NotAFailedCanary(f"the {args.night} canary{where} is already purged")


def _purge(session: Session, args: CanaryPurge, _caller: Caller) -> dict[str, Any]:
    now = utcnow()
    results: list[PurgedNight] = []
    for workspace, run in _targets(session, args):
        tickets = [ticket.external_id for ticket in canary_tickets(session, run)]
        slug, night, run_id = workspace.slug, run.night, run.id
        purged = purge_diagnosed(session, run, now)
        reread = session.get(WorkspaceCanaryRun, run_id)
        results.append(
            PurgedNight(
                workspace_slug=slug,
                night=night,
                tickets=tickets,
                purged=purged,
                error="" if purged or reread is None else reread.purge_error,
            )
        )
    return {
        "purged": sum(1 for r in results if r.purged),
        "failed": sum(1 for r in results if not r.purged),
        "nights": [r.model_dump(mode="json") for r in results],
    }


CANARY_PURGE_OPERATIONS = (
    Operation(
        id=OperationId.CANARY_PURGE,
        effect=Effect.WRITE,
        args=CanaryPurge,
        handler=_purge,
        unavailable_on={
            Transport.REST: "no page purges a canary yet; the dashboard's Nightly canary "
            "section reads the history, and a person clears failures through this tool",
        },
    ),
)
