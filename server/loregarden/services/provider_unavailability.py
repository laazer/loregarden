"""The durable record that a provider is refusing work in a workspace.

A stage run whose provider refused it for a reason that is the provider's, not
the work's, marks that provider here (`services.provider_fallback`). Every later
dispatch in the workspace reads the live marks and skips the provider, so the
next ticket does not rediscover a quota the last one already ran into.

A usage limit belongs to the account, and every workspace on this machine runs on
the same login, so a usage-limit mark recorded in one workspace applies in all of
them. Every other cause stays with the workspace that met it: a model the plan
lacks depends on that workspace's model, a broken CLI run on its checkout.

A mark stops applying when:

- its ``reset_at`` passes (the provider named when it would stop refusing);
- a person clears it (the settings panel, the MCP tool);
- for a usage limit, the provider is seen working again before its stated reset
  (`provider_limit_release`);
- for a missing CLI only, the binary resolves again. That is the one cause with
  a cheap, honest probe; an auth failure or a reset-less limit has none, so a
  person clears those.

A row past its reset is inert rather than deleted: it reads as available, and
the next mark on the same (workspace, adapter) replaces it.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from loregarden.models.domain import (
    ProviderUnavailability,
    ProviderUnavailabilityView,
    ProviderUnavailableCause,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.cli_settings import adapter_available
from sqlalchemy import or_
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

_DETAIL_LIMIT = 500

#: `cleared_by` for a limit lifted early on evidence rather than by a person.
RELEASED_ON_EVIDENCE = "usage-recovered"
#: A limit refused again this soon after such a release keeps that `cleared_by`,
#: which tells `provider_limit_release` its evidence was wrong: the mark then
#: stands until the stated reset. Without it a provider whose meters disagree with
#: its refusals would be released and refused all day, a failed run each time.
_RELEASE_WAS_WRONG_WITHIN = timedelta(hours=6)


def _naive_utc(value: datetime) -> datetime:
    """Stored timestamps are naive UTC; an aware value is converted, never relabelled."""
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def mark_unavailable(
    session: Session,
    *,
    workspace_id: str,
    adapter: str,
    cause: ProviderUnavailableCause,
    reset_at: datetime | None,
    detail: str,
    run_id: str = "",
) -> ProviderUnavailability:
    """Record that ``adapter`` refuses work in this workspace, replacing any earlier mark."""
    row = session.exec(
        select(ProviderUnavailability).where(
            ProviderUnavailability.workspace_id == workspace_id,
            ProviderUnavailability.adapter == adapter,
        )
    ).first()
    if row is None:
        row = ProviderUnavailability(workspace_id=workspace_id, adapter=adapter, cause=cause)
    refused_again = _released_recently(session, adapter)
    row.cause = cause
    row.reset_at = _naive_utc(reset_at) if reset_at is not None else None
    row.detail = detail[:_DETAIL_LIMIT]
    row.recorded_at = utcnow()
    row.recorded_run_id = run_id
    row.cleared_at = None
    row.cleared_by = RELEASED_ON_EVIDENCE if refused_again else ""
    session.add(row)
    session.commit()
    session.refresh(row)
    logger.warning(
        "Provider %s marked unavailable in workspace %s (%s, until %s)",
        adapter,
        workspace_id,
        cause.value,
        row.reset_at.isoformat() if row.reset_at else "cleared by a person",
    )
    return row


def _released_recently(session: Session, adapter: str) -> bool:
    """Whether evidence lifted this provider's limit within the last few hours."""
    return (
        session.exec(
            select(ProviderUnavailability.id).where(
                ProviderUnavailability.adapter == adapter,
                ProviderUnavailability.cleared_by == RELEASED_ON_EVIDENCE,
                col(ProviderUnavailability.cleared_at) > utcnow() - _RELEASE_WAS_WRONG_WITHIN,
            )
        ).first()
        is not None
    )


def _applies(row: ProviderUnavailability, *, now: datetime) -> bool:
    if row.cleared_at is not None:
        return False
    if row.reset_at is not None and row.reset_at <= _naive_utc(now):
        return False
    if row.cause is ProviderUnavailableCause.BINARY_MISSING and adapter_available(row.adapter):
        return False
    return True


def live_unavailability(
    session: Session, workspace_id: str, *, now: datetime | None = None
) -> dict[str, ProviderUnavailability]:
    """The marks that still apply in this workspace, by adapter.

    Its own, plus every other workspace's usage limits. Its own mark wins over
    another's for the same provider, and the newest wins among the others.
    """
    moment = now or utcnow()
    rows = session.exec(
        select(ProviderUnavailability)
        .where(
            or_(
                ProviderUnavailability.workspace_id == workspace_id,
                ProviderUnavailability.cause == ProviderUnavailableCause.USAGE_LIMIT,
            )
        )
        .order_by(col(ProviderUnavailability.recorded_at))
    ).all()
    applying = [row for row in rows if _applies(row, now=moment)]
    shared = {row.adapter: row for row in applying if row.workspace_id != workspace_id}
    return shared | {row.adapter: row for row in applying if row.workspace_id == workspace_id}


def live_usage_limits(
    session: Session, *, now: datetime | None = None
) -> list[ProviderUnavailability]:
    """Every usage-limit mark still in force, whichever workspace recorded it."""
    moment = now or utcnow()
    rows = session.exec(
        select(ProviderUnavailability).where(
            ProviderUnavailability.cause == ProviderUnavailableCause.USAGE_LIMIT
        )
    ).all()
    return [row for row in rows if _applies(row, now=moment)]


def clear_unavailability(session: Session, *, workspace_id: str, adapter: str, actor: str) -> bool:
    """Clear a live mark; False when there was none to clear.

    A usage limit is the account's, so clearing it clears every workspace's mark
    for that provider: one left behind would keep the provider out here too.
    """
    row = live_unavailability(session, workspace_id).get(adapter)
    if row is None:
        return False
    limits = [mark for mark in live_usage_limits(session) if mark.adapter == adapter]
    cleared_at = utcnow()
    for mark in {mark.id: mark for mark in (row, *limits)}.values():
        mark.cleared_at = cleared_at
        mark.cleared_by = actor
        session.add(mark)
    session.commit()
    logger.warning(
        "Provider %s unavailability in workspace %s cleared by %s", adapter, workspace_id, actor
    )
    return True


def unavailability_views(
    session: Session, workspace_id: str, *, now: datetime | None = None
) -> list[ProviderUnavailabilityView]:
    """The live marks as the settings panel and the MCP tool read them, oldest first."""
    rows = sorted(
        live_unavailability(session, workspace_id, now=now).values(),
        key=lambda row: row.recorded_at,
    )
    return [
        ProviderUnavailabilityView(
            adapter=row.adapter,
            cause=row.cause,
            reset_at=row.reset_at.replace(tzinfo=timezone.utc) if row.reset_at else None,
            detail=row.detail,
            recorded_at=row.recorded_at.replace(tzinfo=timezone.utc),
        )
        for row in rows
    ]


__all__ = [
    "RELEASED_ON_EVIDENCE",
    "clear_unavailability",
    "live_unavailability",
    "live_usage_limits",
    "mark_unavailable",
    "unavailability_views",
]
