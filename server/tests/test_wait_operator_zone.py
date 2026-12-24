"""A bare wake date arrives at the operator's midnight, not UTC's.

`2027-01-18` is stored as 00:00 UTC on the 18th. Read as that instant, it woke
a ticket in Los Angeles at 16:00 on the 17th, and one in Tokyo nine hours after
the 18th had begun. The sweep, the Schedule page's overdue flag and the refusal
of a date already past all read it as the operator's day instead. A date-time
keeps its exact instant.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone

import pytest
from loregarden.config import Settings, settings
from loregarden.services.operator_clock import operator_today
from loregarden.services.tickets.ticket_waits import (
    WaitRefused,
    parse_wake_at,
    wake_has_arrived,
)

_BARE_18TH = datetime(2027, 1, 18, tzinfo=timezone.utc)


def _utc(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2027, 1, day, hour, minute, tzinfo=timezone.utc)


@pytest.fixture
def los_angeles(monkeypatch):
    monkeypatch.setattr(settings, "operator_timezone", "America/Los_Angeles")


@pytest.fixture
def tokyo(monkeypatch):
    monkeypatch.setattr(settings, "operator_timezone", "Asia/Tokyo")


def test_west_of_utc_a_bare_date_waits_for_the_operators_midnight(los_angeles):
    # 00:00 UTC on the 18th is 16:00 on the 17th in Los Angeles.
    assert not wake_has_arrived(_BARE_18TH, _utc(18, 0))
    assert not wake_has_arrived(_BARE_18TH, _utc(18, 7, 59))
    # 08:00 UTC is midnight on the 18th there.
    assert wake_has_arrived(_BARE_18TH, _utc(18, 8))


def test_east_of_utc_a_bare_date_arrives_before_utc_midnight(tokyo):
    # 15:00 UTC on the 17th is midnight on the 18th in Tokyo.
    assert not wake_has_arrived(_BARE_18TH, _utc(17, 14, 59))
    assert wake_has_arrived(_BARE_18TH, _utc(17, 15))


def test_a_date_time_keeps_its_instant_whatever_the_zone(los_angeles):
    at = _utc(18, 9, 30)
    assert not wake_has_arrived(at, _utc(18, 9, 29))
    assert wake_has_arrived(at, _utc(18, 9, 30))


def test_a_bare_date_is_refused_once_it_is_today_for_the_operator(los_angeles):
    # Still the 17th in Los Angeles: the 18th is ahead.
    assert parse_wake_at("2027-01-18", now=_utc(18, 3)) == _BARE_18TH
    with pytest.raises(WaitRefused, match="already passed"):
        parse_wake_at("2027-01-18", now=_utc(18, 8))


def test_the_sweep_wakes_a_bare_date_wait_at_the_operators_midnight(
    los_angeles, client, db_session
):
    from loregarden.services.wait_wake import due_waits
    from tests.test_wait_wake import _park, _wait

    ticket = _park(client, db_session, "zone wake", wait_reason="window", wake_at="2099-01-18")
    wait = _wait(db_session, ticket.id)

    def due(now: datetime) -> bool:
        return wait.id in {d.wait_id for d in due_waits(db_session, now=now)}

    assert not due(datetime(2099, 1, 18, 7, 59, tzinfo=timezone.utc))
    assert due(datetime(2099, 1, 18, 8, 0, tzinfo=timezone.utc))


def test_the_board_calls_a_bare_date_wait_overdue_on_the_same_day(los_angeles, client, db_session):
    from loregarden.models.domain import Workspace
    from loregarden.services.waiting_board import waiting_board
    from sqlmodel import select
    from tests.test_wait_wake import _park

    _park(client, db_session, "zone board", wait_reason="window", wake_at="2099-01-18")
    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()

    def overdue(now: datetime) -> bool:
        board = waiting_board(db_session, workspace, now=now)
        [row] = [r for r in board["dated"] if r["ticket"]["title"] == "zone board"]
        return row["wait"]["overdue"]

    assert not overdue(datetime(2099, 1, 18, 7, 59, tzinfo=timezone.utc))
    assert overdue(datetime(2099, 1, 18, 8, 0, tzinfo=timezone.utc))


def test_with_no_zone_set_the_operator_is_where_the_host_is(monkeypatch):
    monkeypatch.setattr(settings, "operator_timezone", "")
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()
    try:
        assert operator_today(_utc(18, 7)).day == 17
        assert operator_today(_utc(18, 8)).day == 18
    finally:
        monkeypatch.undo()
        time.tzset()


def test_an_unknown_zone_is_refused_when_settings_load():
    with pytest.raises(ValueError, match="unknown time zone 'America/Atlantis'"):
        Settings(operator_timezone="America/Atlantis")
    assert Settings(operator_timezone=" Asia/Tokyo ").operator_timezone == "Asia/Tokyo"
