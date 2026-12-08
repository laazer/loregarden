"""Claude usage read from the unified rate-limit headers of a one-token call."""

from unittest.mock import MagicMock

import httpx
import pytest
from loregarden.services import claude_header_usage, usage_service

# 2026-12-10T22:00:00Z, the reset a live probe returned on 2026-12-07.
_RESET = "1796940000"
_RESET_ISO = "2026-12-10T22:00:00+00:00"


def _response(status_code: int = 200, headers: dict[str, str] | None = None) -> httpx.Response:
    return httpx.Response(
        status_code,
        headers=headers or {},
        json={},
        request=httpx.Request("POST", claude_header_usage.PROBE_URL),
    )


def _client(response: httpx.Response | Exception) -> MagicMock:
    """A client whose ``post`` returns ``response``, or raises it if it is an error."""
    client = MagicMock(spec=httpx.Client)
    client.post.side_effect = [response]
    return client


def _unified(**windows: tuple[str, str]) -> dict[str, str]:
    headers = {"anthropic-ratelimit-unified-status": "allowed"}
    for window, (utilization, reset) in windows.items():
        name = window.removeprefix("w")
        headers[f"anthropic-ratelimit-unified-{name}-utilization"] = utilization
        headers[f"anthropic-ratelimit-unified-{name}-reset"] = reset
    return headers


def test_probe_sends_the_claude_code_system_prompt_with_the_token():
    """Without the Claude Code system prompt an OAuth token gets a bare 429."""
    client = _client(_response(headers=_unified(w7d=("0.02", _RESET))))

    claude_header_usage.fetch_usage_body(client, "tok")

    kwargs = client.post.call_args.kwargs
    assert kwargs["headers"]["Authorization"] == "Bearer tok"
    assert kwargs["headers"]["anthropic-beta"] == "oauth-2025-04-20"
    assert kwargs["json"]["system"] == claude_header_usage.CLAUDE_CODE_SYSTEM_PROMPT
    assert kwargs["json"]["max_tokens"] == 1


def test_fraction_headers_become_oauth_shaped_percent_windows():
    client = _client(_response(headers=_unified(w5h=("0.375", _RESET), w7d=("0.02", _RESET))))

    body = claude_header_usage.fetch_usage_body(client, "tok")

    assert body == {
        "five_hour": {"utilization": 37.5, "resets_at": _RESET_ISO},
        "seven_day": {"utilization": 2.0, "resets_at": _RESET_ISO},
    }


def test_absent_window_is_left_out():
    """A window with no recent use sends no headers; it is not a 0% meter."""
    client = _client(_response(headers=_unified(w7d=("0.02", _RESET))))

    assert set(claude_header_usage.fetch_usage_body(client, "tok")) == {"seven_day"}


def test_exhausted_plan_429_still_yields_its_windows():
    client = _client(_response(429, headers=_unified(w5h=("1.0", _RESET))))

    body = claude_header_usage.fetch_usage_body(client, "tok")

    assert body["five_hour"]["utilization"] == 100.0


@pytest.mark.parametrize("raw", ["37.5", "-0.1", "nan-ish"])
def test_utilization_that_is_not_a_fraction_is_refused(raw):
    """A 0-100 value multiplied by 100 again would be a confidently wrong meter."""
    client = _client(_response(headers=_unified(w5h=(raw, _RESET))))

    with pytest.raises(claude_header_usage.HeaderUsageUnavailable):
        claude_header_usage.fetch_usage_body(client, "tok")


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (_response(401), "HTTP 401"),
        (_response(429), "HTTP 429"),
        (_response(200), "no plan limits"),
        (httpx.ConnectError("down"), "could not reach"),
    ],
)
def test_probe_without_windows_raises_a_named_reason(response, expected):
    with pytest.raises(claude_header_usage.HeaderUsageUnavailable) as exc:
        claude_header_usage.fetch_usage_body(_client(response), "tok")

    assert expected in exc.value.message


def test_unreadable_reset_keeps_the_meter_without_a_reset():
    client = _client(_response(headers=_unified(w7d=("0.5", "soon"))))

    assert claude_header_usage.fetch_usage_body(client, "tok")["seven_day"] == {
        "utilization": 50.0,
        "resets_at": None,
    }


@pytest.fixture
def _setup_token_only(monkeypatch):
    """The machine this exists for: only an inference-scoped setup token."""
    monkeypatch.setattr(usage_service, "_claude_oauth", lambda: {"accessToken": "setup-token"})
    monkeypatch.setattr(usage_service, "_scan_claude_logs", lambda: [])


def _scope_refusal() -> httpx.Response:
    return httpx.Response(
        403,
        json={"error": {"message": "OAuth token does not meet scope requirement user:profile"}},
        request=httpx.Request("GET", usage_service.CLAUDE_USAGE_URL),
    )


@pytest.mark.usefixtures("_setup_token_only")
def test_setup_token_gets_live_meters_from_the_probe_when_oauth_refuses_its_scope():
    client = MagicMock(spec=httpx.Client)
    client.get.return_value = _scope_refusal()
    client.post.return_value = _response(headers=_unified(w7d=("0.02", _RESET)))

    result = usage_service._fetch_claude_usage(client)

    assert result.error is None
    assert result.logged_in is True
    assert [(m.key, m.percent_used, m.resets_at) for m in result.meters] == [
        ("seven_day", 2.0, _RESET_ISO)
    ]


@pytest.mark.usefixtures("_setup_token_only")
def test_failed_probe_surfaces_its_error_and_still_tries_the_session_key(monkeypatch):
    client = MagicMock(spec=httpx.Client)
    client.get.return_value = _scope_refusal()
    client.post.return_value = _response(500)
    session_key = MagicMock(return_value=None)
    monkeypatch.setattr(usage_service, "_claude_usage_from_session_key", session_key)

    result = usage_service._fetch_claude_usage(client)

    assert result.meters == []
    assert "HTTP 500" in result.error
    assert session_key.call_args.args[1] is result


def test_no_credential_skips_the_probe_and_keeps_the_login_diagnosis(monkeypatch):
    monkeypatch.setattr(usage_service, "_claude_oauth", lambda: None)
    monkeypatch.setattr(usage_service, "_scan_claude_logs", lambda: [])
    client = MagicMock(spec=httpx.Client)

    result = usage_service._fetch_claude_usage(client)

    client.post.assert_not_called()
    assert result.logged_in is False
