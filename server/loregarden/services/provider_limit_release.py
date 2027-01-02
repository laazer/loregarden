"""Lift a provider's usage-limit mark early, once the provider is seen working again.

A mark ends at the reset the provider stated, and each provider keeps its own
schedule: Claude five hours and a week, Codex five hours and a week, Cursor a
monthly cycle. The stated time is not always when it ends. On 2026-12-14 Claude
refused four runs until "Dec 17 at 5pm" and answered again that afternoon, three
days early; a hold to the stated time would have kept back every Claude stage for
those days. Cursor's refusal names only a date, hours later than its real reset.

Two kinds of evidence lift a mark, both newer than the refusal:

- a run on that provider started after it and succeeded;
- the provider's own usage reading (the numbers in the usage modal) shows every
  plan window clearly below full.

Neither is used for a limit on one model ("Opus limit"), because another model's
success or the account's total says nothing about it. Nor for a limit that came
back soon after such a release (`provider_unavailability.RELEASED_ON_EVIDENCE`):
the evidence was wrong once, so that one waits for its reset or a person.

The reading comes from the usage cache, refreshed on its own thread, so this never
waits on a provider.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from loregarden.models.domain import AgentRun, ProviderUnavailability, RunStatus
from loregarden.models.domain.enums import comparable_utc, utcnow
from loregarden.services.cli_settings import adapter_for_command
from loregarden.services.exit_action_ledger import stored_run_adapter
from loregarden.services.provider_unavailability import RELEASED_ON_EVIDENCE, live_usage_limits
from loregarden.services.usage_limits import detect_usage_limit
from loregarden.services.usage_snapshot_cache import read_usage_snapshot
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.orm import defer
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: A window at or above this share is not evidence of recovery: the next stage
#: could spend what is left, and the meters round.
RECOVERED_BELOW_PERCENT = 90.0
#: How old a reading may be before this asks for another. A monthly limit keeps a
#: mark live for weeks, and the usage modal's two-minute pace would call every
#: provider's usage API all that time.
READING_MAX_AGE_SECONDS = 15 * 60
#: The windows that cover the whole account, in the words the refusals use.
_ACCOUNT_SCOPES = frozenset({"", "limit", "usage limit", "session limit", "weekly limit"})


class _Meter(BaseModel):
    model_config = ConfigDict(extra="ignore")

    key: str
    unit: str
    percent_used: float | None = None


class _Reading(BaseModel):
    """One provider's row of the usage snapshot, as far as this needs it."""

    model_config = ConfigDict(extra="ignore")

    provider: str
    error: str | None = None
    meters: list[_Meter] = []
    cached_at: datetime | None = None
    observed_at: datetime | None = None


def _covers_the_account(mark: ProviderUnavailability) -> bool:
    limit = detect_usage_limit(mark.detail)
    return limit is None or limit.scope.lower() in _ACCOUNT_SCOPES


def _ran_since(session: Session, mark: ProviderUnavailability) -> str:
    """The code of a run that started on this provider after the refusal and succeeded."""
    runs = session.exec(
        select(AgentRun)
        .options(defer(AgentRun.stdout), defer(AgentRun.stderr))
        .where(
            AgentRun.status == RunStatus.SUCCEEDED,
            col(AgentRun.started_at) > mark.recorded_at,
        )
        .order_by(col(AgentRun.started_at).desc())
    )
    for run in runs:
        if (stored_run_adapter(run) or adapter_for_command(run.command or "")) == mark.adapter:
            return run.run_code
    return ""


def _readings() -> dict[str, _Reading]:
    snapshot = read_usage_snapshot(max_age_seconds=READING_MAX_AGE_SECONDS)
    readings: dict[str, _Reading] = {}
    for row in snapshot.get("providers") or []:
        try:
            reading = _Reading.model_validate(row)
        except ValidationError:
            logger.warning(
                "A usage reading is not in the expected shape; its provider's limit "
                "waits for the stated reset",
                exc_info=True,
            )
            continue
        readings[reading.provider] = reading
    return readings


def _shows_room(reading: _Reading | None, mark: ProviderUnavailability) -> str:
    """What the reading shows when it is newer than the refusal and has room, or ""."""
    if reading is None or reading.error:
        return ""
    taken = reading.observed_at or reading.cached_at
    if taken is None or comparable_utc(taken) <= comparable_utc(mark.recorded_at):
        return ""
    # Dollar meters are spend on top of the plan, and a `scoped_` one is one model's.
    windows = [
        meter.percent_used
        for meter in reading.meters
        if meter.unit == "percent"
        and meter.percent_used is not None
        and not meter.key.startswith("scoped_")
    ]
    if not windows or max(windows) >= RECOVERED_BELOW_PERCENT:
        return ""
    return f"its usage reading shows {max(windows):.0f}% used"


def release_recovered_limits(session: Session, *, now: datetime | None = None) -> list[str]:
    """Clear each usage-limit mark whose provider works again; the providers released."""
    moment = now or utcnow()
    marks = [
        mark
        for mark in live_usage_limits(session, now=moment)
        if mark.cleared_by != RELEASED_ON_EVIDENCE and _covers_the_account(mark)
    ]
    if not marks:
        return []
    readings = _readings()
    released: list[str] = []
    for mark in marks:
        run_code = _ran_since(session, mark)
        why = f"run {run_code} succeeded on it" if run_code else ""
        why = why or _shows_room(readings.get(mark.adapter), mark)
        if not why:
            continue
        mark.cleared_at = moment
        mark.cleared_by = RELEASED_ON_EVIDENCE
        session.add(mark)
        released.append(mark.adapter)
        logger.warning(
            "Provider %s is out of its usage limit before the stated reset (%s): %s",
            mark.adapter,
            mark.reset_at.replace(tzinfo=timezone.utc).isoformat() if mark.reset_at else "none",
            why,
        )
    if released:
        session.commit()
    return sorted(set(released))


__all__ = ["READING_MAX_AGE_SECONDS", "RECOVERED_BELOW_PERCENT", "release_recovered_limits"]
