"""The durable record that a provider is refusing work in a workspace.

A stage run whose provider refused it for a reason that is the provider's, not
the work's, marks that provider here (`services.provider_fallback`). Every later
dispatch in the workspace reads the live marks and skips the provider, so the
next ticket does not rediscover a quota the last one already ran into.

A mark stops applying when:

- its ``reset_at`` passes (the provider named when it would stop refusing);
- a person clears it (the settings panel, the MCP tool);
- for a missing CLI only, the binary resolves again. That is the one cause with
  a cheap, honest probe; an auth failure or a reset-less limit has none, so a
  person clears those.

A row past its reset is inert rather than deleted: it reads as available, and
the next mark on the same (workspace, adapter) replaces it.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from loregarden.models.domain import (
    ProviderUnavailability,
    ProviderUnavailabilityView,
    ProviderUnavailableCause,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.cli_settings import adapter_available
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

_DETAIL_LIMIT = 500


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
    row.cause = cause
    row.reset_at = _naive_utc(reset_at) if reset_at is not None else None
    row.detail = detail[:_DETAIL_LIMIT]
    row.recorded_at = utcnow()
    row.recorded_run_id = run_id
    row.cleared_at = None
    row.cleared_by = ""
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
    """The marks that still apply in this workspace, by adapter."""
    moment = now or utcnow()
    rows = session.exec(
        select(ProviderUnavailability).where(ProviderUnavailability.workspace_id == workspace_id)
    ).all()
    return {row.adapter: row for row in rows if _applies(row, now=moment)}


def clear_unavailability(session: Session, *, workspace_id: str, adapter: str, actor: str) -> bool:
    """Clear a live mark; False when there was none to clear."""
    row = live_unavailability(session, workspace_id).get(adapter)
    if row is None:
        return False
    row.cleared_at = utcnow()
    row.cleared_by = actor
    session.add(row)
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
    "clear_unavailability",
    "live_unavailability",
    "mark_unavailable",
    "unavailability_views",
]
