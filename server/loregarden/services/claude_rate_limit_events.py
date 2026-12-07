"""Claude plan limits as our own runs saw them, from ``rate_limit_event`` lines.

``claude -p --output-format stream-json`` prints the plan's state after API
calls. Observed in this repo's run logs (CLI 2.1.x, 2026-12-07):

    {"type":"rate_limit_event","rate_limit_info":{"status":"allowed_warning",
     "resetsAt":1796940000,"rateLimitType":"seven_day","utilization":0.98,
     "isUsingOverage":false,"surpassedThreshold":0.75}, ...}

- ``utilization`` (a 0–1 fraction) appears only on ``allowed_warning``. A plain
  ``allowed`` carries none, which means "below the warning threshold", not 0%,
  so it clears an older warning reading instead of becoming a meter.
- ``rejected`` carries none either: the window is exhausted, read as 100%.
- ``resetsAt`` is Unix seconds here; milliseconds are accepted too, since
  other consumers report that form.
- One CLI release wrote the event into the middle of another NDJSON line, so
  events are found by scanning for the object, not by splitting lines.

Each run's newest event per window is merged into one small file, so the
usage modal has a reading even when no live route works, stamped with when
it was observed so its age shows.
"""

from __future__ import annotations

import fcntl
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from loregarden.config import settings
from loregarden.models.domain.enums import utcnow
from pydantic import BaseModel, ConfigDict, ValidationError

logger = logging.getLogger(__name__)

OBSERVED_FILENAME = "claude-rate-limit-observed.json"
# The windows ``usage_service._claude_meters_from_body`` renders; others are
# kept out rather than stored for a meter nothing draws.
KNOWN_WINDOWS = frozenset({"five_hour", "seven_day", "seven_day_sonnet"})
_REJECTED = "rejected"  # py-org: allow-string - Claude CLI's rate_limit_info.status value

_EVENT_START = re.compile(r'\{\s*"type"\s*:\s*"rate_limit_event"')
_DECODER = json.JSONDecoder()
# A resetsAt above this is milliseconds (1e12 seconds is the year 33658).
_MS_THRESHOLD = 1e12


class _RateLimitInfo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: str | None = None
    rateLimitType: str | None = None  # noqa: N815 - the CLI's field name
    utilization: float | None = None
    resetsAt: float | None = None  # noqa: N815 - the CLI's field name


class _RateLimitEvent(BaseModel):
    model_config = ConfigDict(extra="ignore")

    rate_limit_info: _RateLimitInfo


class Reading(BaseModel):
    """The newest state one run saw for one window."""

    window: str
    status: str | None = None
    utilization: float | None = None
    resets_at: str | None = None
    observed_at: str


def _iso_from_epoch(value: float | None) -> str | None:
    if value is None:
        return None
    seconds = value / 1000 if value > _MS_THRESHOLD else value
    try:
        return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError):
        logger.warning("claude rate_limit_event: unreadable resetsAt %r; kept without it", value)
        return None


def latest_readings(stdout: str, *, observed_at: str) -> dict[str, Reading]:
    """The last ``rate_limit_event`` per known window in ``stdout``."""
    readings: dict[str, Reading] = {}
    for match in _EVENT_START.finditer(stdout):
        try:
            payload, _ = _DECODER.raw_decode(stdout, match.start())
            info = _RateLimitEvent.model_validate(payload).rate_limit_info
        except (json.JSONDecodeError, ValidationError):
            continue
        if info.rateLimitType not in KNOWN_WINDOWS:
            continue
        readings[info.rateLimitType] = Reading(
            window=info.rateLimitType,
            status=info.status,
            utilization=info.utilization,
            resets_at=_iso_from_epoch(info.resetsAt),
            observed_at=observed_at,
        )
    return readings


def observed_path() -> Path:
    return settings.repo_root / "data" / OBSERVED_FILENAME


def _read_stored(path: Path) -> dict[str, Reading]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return {window: Reading.model_validate(row) for window, row in raw.items()}
    except (OSError, json.JSONDecodeError, ValidationError, AttributeError) as exc:
        logger.warning(
            "claude rate-limit readings %s unreadable; starting over from this run: %s",
            path,
            exc,
        )
        return {}


def record_from_stdout(stdout: str) -> None:
    """Merge this run's newest reading per window into the stored file.

    Best-effort by design: a failure here must not fail the run whose usage is
    being recorded, so it is logged and the modal keeps its other routes.
    """
    readings = latest_readings(stdout, observed_at=utcnow().isoformat())
    if not readings:
        return
    path = observed_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Concurrent runs finish together; the lock keeps one run's merge from
        # dropping another's window.
        with path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                merged = {**_read_stored(path), **readings}
                tmp = path.with_suffix(".tmp")
                tmp.write_text(
                    json.dumps({w: r.model_dump() for w, r in merged.items()}, indent=2) + "\n",
                    encoding="utf-8",
                )
                os.replace(tmp, path)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
    except OSError:
        logger.exception(
            "could not record claude rate_limit_event readings to %s; the usage "
            "modal keeps its live routes and cache",
            path,
        )


def observed_body() -> tuple[dict[str, Any], str | None]:
    """Stored readings in the OAuth usage payload's shape, with the newest time.

    A window whose reset has passed is dropped: its reading describes a window
    that no longer exists.
    """
    now = utcnow()
    body: dict[str, Any] = {}
    newest: str | None = None
    for window, reading in _read_stored(observed_path()).items():
        resets = datetime.fromisoformat(reading.resets_at) if reading.resets_at else None
        if resets is not None and resets <= now:
            continue
        if reading.utilization is not None:
            percent = reading.utilization * 100
        elif reading.status == _REJECTED:
            percent = 100.0
        else:
            continue
        body[window] = {"utilization": percent, "resets_at": reading.resets_at}
        newest = max(newest or reading.observed_at, reading.observed_at)
    return body, newest
