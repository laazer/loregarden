"""The top bar can say why no ticket is starting when the server is about to update.

On 2026-12-23 the operator asked twice why nothing was running; both times the
lanes were held for a reload, and only the server's log said so.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest
from fastapi.testclient import TestClient
from loregarden.config import settings
from loregarden.dev_supervisor import STATE_DIR
from loregarden.models.domain import FollowMainState, ServerUpdatePhase
from loregarden.services import reload_hold
from loregarden.services.follow_main import _record
from loregarden.services.follow_main_status import FOLLOW_FILE, FollowStatus
from loregarden.services.server_update import server_update

BOOTED = datetime(2026, 12, 24, 9, 0, 0, 500_000, tzinfo=timezone.utc)
AFTER_BOOT = "2026-12-24T09:02:00Z"
BEFORE_BOOT = "2026-12-24T08:59:59Z"
PUBLISH = {"ticket_id": "t-1", "external_id": "lg-tree-1", "doing": "publishing"}
DRAIN_AFTER = settings.follow_main_drain_after_seconds
DRAIN = settings.follow_main_drain_seconds


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(name="clock", autouse=True)
def clock_fixture() -> Iterator[Clock]:
    clock = Clock()
    reload_hold.reset()
    with (
        mock.patch.object(reload_hold, "_now", clock),
        mock.patch("loregarden.services.server_update.running_build", return_value=("abc", BOOTED)),
    ):
        yield clock
    reload_hold.reset()


def _ticked(repo: Path, state: FollowMainState, *, at: str = AFTER_BOOT) -> None:
    waits = state in (FollowMainState.WAITING_FOR_IDLE, FollowMainState.HOLDING)
    status = FollowStatus(
        state,
        "what the tick said",
        at=at,
        waiting_since="2026-12-24T07:00:00Z" if waits else "",
        waiting_on=[PUBLISH] if waits else [],
    )
    _record(repo, status)


def _minutes_away(stamp: str) -> float:
    moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    return (moment - datetime.now(timezone.utc)) / timedelta(minutes=1)


def test_a_waiting_change_pauses_nothing_and_says_when_it_would(tmp_path: Path, clock: Clock):
    reload_hold.note_waiting()
    clock.now += 600
    _ticked(tmp_path, FollowMainState.WAITING_FOR_IDLE)

    update = server_update(tmp_path)

    assert update.phase is ServerUpdatePhase.WAITING
    assert update.waiting_since == "2026-12-24T07:00:00Z"
    assert _minutes_away(update.pauses_at) == pytest.approx((DRAIN_AFTER - 600) / 60, abs=0.5)
    assert update.restarts_by == ""
    assert [line.model_dump() for line in update.waiting_on] == [PUBLISH]


def test_a_drain_is_a_pause_with_the_moment_it_ends(tmp_path: Path, clock: Clock):
    reload_hold.note_waiting()
    clock.now += DRAIN_AFTER
    reload_hold.note_waiting()
    clock.now += 60
    _ticked(tmp_path, FollowMainState.HOLDING)

    update = server_update(tmp_path)

    assert update.phase is ServerUpdatePhase.PAUSED
    assert update.pauses_at == ""
    assert _minutes_away(update.restarts_by) == pytest.approx((DRAIN - 60) / 60, abs=0.5)


def test_a_pause_that_lapsed_before_the_next_tick_is_not_called_one(tmp_path: Path, clock: Clock):
    """The lanes ask `reload_hold`, so the tick's older word must not outrank it."""
    reload_hold.note_waiting()
    clock.now += DRAIN_AFTER
    reload_hold.note_waiting()
    _ticked(tmp_path, FollowMainState.HOLDING)
    clock.now += DRAIN + 1

    assert not reload_hold.holds_starts()
    assert server_update(tmp_path).phase is ServerUpdatePhase.WAITING


def test_a_requested_reload_is_a_restart(tmp_path: Path):
    reload_hold.hold_through_reload()
    _ticked(tmp_path, FollowMainState.RELOADING)

    assert server_update(tmp_path).phase is ServerUpdatePhase.RESTARTING


def test_a_refused_build_is_not_shown_restarting_for_ever(tmp_path: Path):
    """Every later tick still records `reloading`, with the hold ended."""
    _ticked(tmp_path, FollowMainState.RELOADING)

    assert server_update(tmp_path).phase is ServerUpdatePhase.NONE


@pytest.mark.parametrize("state", [FollowMainState.RELOADING, FollowMainState.HOLDING])
def test_what_the_last_process_recorded_is_over_once_this_one_booted(
    tmp_path: Path, state: FollowMainState
):
    _ticked(tmp_path, state, at=BEFORE_BOOT)

    update = server_update(tmp_path)

    assert update.phase is ServerUpdatePhase.NONE
    assert update.waiting_on == []


def test_a_tick_in_the_second_it_booted_counts(tmp_path: Path):
    _ticked(tmp_path, FollowMainState.WAITING_FOR_IDLE, at="2026-12-24T09:00:00Z")

    assert server_update(tmp_path).phase is ServerUpdatePhase.WAITING


@pytest.mark.parametrize(
    "state",
    sorted(
        set(FollowMainState)
        - {FollowMainState.WAITING_FOR_IDLE, FollowMainState.HOLDING, FollowMainState.RELOADING}
    ),
)
def test_no_other_state_is_an_update_on_its_way(tmp_path: Path, state: FollowMainState):
    _ticked(tmp_path, state)

    assert server_update(tmp_path).phase is ServerUpdatePhase.NONE


def test_a_server_that_never_followed_shows_nothing(tmp_path: Path):
    assert server_update(tmp_path).phase is ServerUpdatePhase.NONE


def test_an_unreadable_record_says_so_and_still_reports_a_pause(tmp_path: Path):
    path = tmp_path / STATE_DIR / FOLLOW_FILE
    path.parent.mkdir(parents=True)
    path.write_text("{", encoding="utf-8")
    reload_hold.hold_through_reload()

    update = server_update(tmp_path)

    assert update.phase is ServerUpdatePhase.PAUSED
    assert update.error


def test_the_page_reads_it_at_system_update(client: TestClient, tmp_path: Path):
    _ticked(tmp_path, FollowMainState.WAITING_FOR_IDLE)
    with mock.patch(
        "loregarden.services.operations.version_operations.settings",
        mock.Mock(repo_root=tmp_path),
    ):
        resp = client.get("/api/system/update")

    assert resp.status_code == 200
    assert resp.json()["phase"] == "waiting"
    assert resp.json()["waiting_on"] == [PUBLISH]
