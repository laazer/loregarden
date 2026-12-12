"""Claude plan limits recorded from our own runs' ``rate_limit_event`` lines."""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import httpx
from loregarden.agents import usage_record
from loregarden.agents.cli_invocation import CliInvocation
from loregarden.models.domain import AgentRun, CliAdapter
from loregarden.services import claude_rate_limit_events as events
from loregarden.services import usage_service

_FUTURE = int((datetime.now(tz=timezone.utc) + timedelta(days=3)).timestamp())
_PAST = int((datetime.now(tz=timezone.utc) - timedelta(hours=1)).timestamp())


def _event(status: str, *, window: str = "seven_day", resets: int = _FUTURE, **extra) -> str:
    """A rate_limit_event line in the shape captured from a 2026-12-07 run log."""
    info = {"status": status, "resetsAt": resets, "rateLimitType": window, **extra}
    return json.dumps(
        {"type": "rate_limit_event", "rate_limit_info": info, "uuid": "u", "session_id": "s"},
        separators=(",", ":"),
    )


_WARNING = _event("allowed_warning", utilization=0.98, surpassedThreshold=0.75)


def test_last_event_per_window_wins():
    stdout = "\n".join([_event("allowed_warning", utilization=0.5), _WARNING, '{"type":"result"}'])

    readings = events.latest_readings(stdout, observed_at="t")

    assert readings["seven_day"].utilization == 0.98
    assert readings["seven_day"].status == "allowed_warning"


def test_event_written_mid_line_is_still_found():
    """CLI 2.1.74 wrote the event into the middle of an assistant line."""
    stdout = '{"type":"assistant","message":{"content":[' + _WARNING + "]}}\n"

    assert events.latest_readings(stdout, observed_at="t")["seven_day"].utilization == 0.98


def test_unknown_window_and_broken_json_are_skipped():
    stdout = _event("allowed_warning", window="mystery", utilization=0.4) + "\n"
    stdout += '{"type":"rate_limit_event","rate_limit_info":{"status":\n'

    assert events.latest_readings(stdout, observed_at="t") == {}


def test_resets_at_in_milliseconds_is_read_as_the_same_time():
    seconds = events.latest_readings(_event("rejected"), observed_at="t")
    millis = events.latest_readings(_event("rejected", resets=_FUTURE * 1000), observed_at="t")

    assert seconds["seven_day"].resets_at == millis["seven_day"].resets_at


def test_warning_reading_becomes_a_percent_meter_with_its_age():
    events.record_from_stdout(_WARNING)

    body, observed_at = events.observed_body()

    assert body["seven_day"]["utilization"] == 98.0
    assert observed_at is not None


def test_rejected_without_utilization_reads_as_exhausted():
    events.record_from_stdout(_event("rejected"))

    assert events.observed_body()[0]["seven_day"]["utilization"] == 100.0


def test_later_plain_allowed_clears_an_older_warning():
    """`allowed` omits utilization because it is below the warning threshold;
    keeping the 98% reading would show a full meter that is no longer true."""
    events.record_from_stdout(_WARNING)
    events.record_from_stdout(_event("allowed"))

    assert events.observed_body() == ({}, None)


def test_window_past_its_reset_is_dropped():
    events.record_from_stdout(_event("allowed_warning", utilization=0.9, resets=_PAST))

    assert events.observed_body() == ({}, None)


def test_runs_merge_windows_instead_of_replacing_the_file():
    events.record_from_stdout(_event("allowed_warning", window="five_hour", utilization=0.8))
    events.record_from_stdout(_WARNING)

    assert set(events.observed_body()[0]) == {"five_hour", "seven_day"}


def test_unreadable_store_is_replaced_by_the_next_run():
    path = events.observed_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json", encoding="utf-8")

    events.record_from_stdout(_WARNING)

    assert events.observed_body()[0]["seven_day"]["utilization"] == 98.0


def _invocation(adapter: CliAdapter) -> MagicMock:
    invocation = MagicMock(spec=CliInvocation)
    invocation.adapter = adapter.value
    invocation.model = None
    invocation.effort = None
    return invocation


def test_recording_a_claude_run_stores_its_readings():
    session = MagicMock()

    usage_record.record_usage(
        session, AgentRun(), stdout=_WARNING, invocation=_invocation(CliAdapter.CLAUDE)
    )

    assert events.observed_body()[0]["seven_day"]["utilization"] == 98.0


def test_recording_another_adapter_stores_nothing():
    usage_record.record_usage(
        MagicMock(), AgentRun(), stdout=_WARNING, invocation=_invocation(CliAdapter.CURSOR)
    )

    assert not events.observed_path().exists()


def test_run_readings_are_the_last_resort_when_no_live_route_answers(monkeypatch):
    monkeypatch.setattr(usage_service, "_claude_oauth", lambda: {"accessToken": "setup-token"})
    monkeypatch.setattr(usage_service, "_scan_claude_logs", lambda: [])
    events.record_from_stdout(_WARNING)
    client = MagicMock(spec=httpx.Client)
    client.get.return_value = httpx.Response(
        403, json={}, request=httpx.Request("GET", usage_service.CLAUDE_USAGE_URL)
    )
    client.post.return_value = httpx.Response(
        500, json={}, request=httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    )

    result = usage_service._fetch_claude_usage(client)

    assert [(m.key, m.percent_used) for m in result.meters] == [("seven_day", 98.0)]
    assert result.observed_at is not None
    assert "HTTP 500" in result.error


def test_live_meters_are_not_replaced_by_run_readings(monkeypatch):
    monkeypatch.setattr(usage_service, "_claude_oauth", lambda: {"accessToken": "setup-token"})
    monkeypatch.setattr(usage_service, "_scan_claude_logs", lambda: [])
    events.record_from_stdout(_WARNING)
    client = MagicMock(spec=httpx.Client)
    client.get.return_value = httpx.Response(
        403, json={}, request=httpx.Request("GET", usage_service.CLAUDE_USAGE_URL)
    )
    client.post.return_value = httpx.Response(
        200,
        headers={"anthropic-ratelimit-unified-7d-utilization": "0.04"},
        json={},
        request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"),
    )

    result = usage_service._fetch_claude_usage(client)

    assert [(m.key, m.percent_used) for m in result.meters] == [("seven_day", 4.0)]
    assert result.observed_at is None
