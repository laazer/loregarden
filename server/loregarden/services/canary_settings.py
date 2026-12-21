"""Whether nightly canaries run on this server: one switch, read by every caller.

Until this module the switch was `settings.nightly_canary_enabled`, read once at
server start, so turning canaries off meant an environment variable and a
restart. An operator now flips it in Settings; the `canary_settings` row holds
their choice, and the environment's value decides only while nobody has made
one. `nightly_canary.start_due_canaries` and `canary_history.canary_switch`
both ask `canaries_enabled` here, never the setting directly.

A sandbox server never runs a canary whatever the switch says: it runs on a copy
of the database, but a queued run works in the real repositories. That guard
stays with the callers, which name it (`CanarySwitch.SANDBOX`).

Sits below `nightly_canary` and `canary_history`, so it may import only models
and config.
"""

from __future__ import annotations

from datetime import datetime

from loregarden.config import settings
from loregarden.models.domain import CanarySettings, CanarySwitchSource
from loregarden.models.domain.enums import utcnow
from pydantic import BaseModel
from sqlmodel import Session

SETTINGS_ID = "default"


class NightlyCanarySetting(BaseModel):
    """The switch as Settings shows it: its value, where it came from, and what it means here."""

    #: Whether canaries are on for every workspace (a profile may still turn one off).
    enabled: bool
    source: CanarySwitchSource
    #: What the environment says (`LOREGARDEN_NIGHTLY_CANARY_ENABLED`), which
    #: decides while `source` is `server_default`.
    server_default: bool
    #: True on a sandbox server, which never starts one whatever `enabled` says.
    sandbox: bool
    #: The UTC hour a night's canaries start.
    utc_hour: int
    #: When an operator last set it; None while the server default decides.
    updated_at: datetime | None


def canaries_enabled(session: Session) -> bool:
    """The switch's effective value: the stored choice, else the server default."""
    stored = session.get(CanarySettings, SETTINGS_ID)
    return stored.enabled if stored is not None else settings.nightly_canary_enabled


def canary_setting(session: Session) -> NightlyCanarySetting:
    stored = session.get(CanarySettings, SETTINGS_ID)
    return NightlyCanarySetting(
        enabled=canaries_enabled(session),
        source=CanarySwitchSource.STORED
        if stored is not None
        else CanarySwitchSource.SERVER_DEFAULT,
        server_default=settings.nightly_canary_enabled,
        sandbox=settings.sandbox,
        utc_hour=settings.nightly_canary_utc_hour,
        updated_at=stored.updated_at if stored is not None else None,
    )


def store_canaries_enabled(session: Session, enabled: bool) -> NightlyCanarySetting:
    """Persist the operator's choice; the next reconciliation pass obeys it."""
    stored = session.get(CanarySettings, SETTINGS_ID) or CanarySettings(
        id=SETTINGS_ID, enabled=enabled
    )
    stored.enabled = enabled
    stored.updated_at = utcnow()
    session.add(stored)
    session.commit()
    return canary_setting(session)
