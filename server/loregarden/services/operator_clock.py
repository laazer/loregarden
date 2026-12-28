"""The operator's calendar: which day it is where the operator is.

A wake date given as a bare date (``2027-01-18``) means that day where the
operator is, so it arrives at their midnight, not UTC's. The zone is
``LOREGARDEN_OPERATOR_TIMEZONE`` when set, else the zone of the machine the
server runs on: loregarden is a local control plane, so that machine is the
operator's.
"""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

from loregarden.config import settings
from loregarden.models.domain.enums import comparable_utc


def operator_today(now: datetime) -> date:
    """The date it is for the operator at the instant ``now``."""
    moment = comparable_utc(now)
    if settings.operator_timezone:
        return moment.astimezone(ZoneInfo(settings.operator_timezone)).date()
    # No argument: the host's own zone, with its daylight-saving rules.
    return moment.astimezone().date()
