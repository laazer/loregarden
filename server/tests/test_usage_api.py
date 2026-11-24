import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient
from loregarden.services import (
    transcript_token_index,
    usage_rate_limit,
    usage_service,
    usage_snapshot_cache,
)


class _RefusingHttpx:
    """`httpx` with a Client that cannot reach the network.

    Delegates everything else, so `httpx.HTTPStatusError` and friends still refer
    to the real classes the code catches.
    """

    def __init__(self, real, client):
        self._real = real
        self.Client = client

    def __getattr__(self, name):
        return getattr(self._real, name)


@pytest.fixture(autouse=True)
def no_live_provider_calls(monkeypatch):
    """No test in this module reaches a provider over the real network.

    `get_usage_snapshot` fetches THREE providers and builds its own
    `httpx.Client`. Five tests stubbed the two fetchers they cared about, and
    `_fetch_codex_usage` connected out on every run — the same shape as the DNS
    escape in lg-workflow-integrity-621, where the guard covered the mechanism
    its author had in mind while the code reached out one layer over. A fourth
    provider would have joined it silently.

    Blocks the TRANSPORT rather than the fetchers, which is what
    `reference_network_refused` does in conftest and why it survives: a test that
    exercises a fetcher for real passes its own client (`_FakeHttpClient`) and is
    untouched, so AC4's "tests that deliberately exercise connection failure keep
    doing so" holds by construction rather than by an opt-out list.
    """
    real = usage_service.httpx

    def refuse(request):
        raise real.ConnectError(
            "the usage tests refuse real network; pass your own client to exercise a fetch"
        )

    class _RefusingClient(real.Client):
        def __init__(self, **kwargs):
            if kwargs.get("transport") is None:
                kwargs["transport"] = real.MockTransport(refuse)
            super().__init__(**kwargs)

    monkeypatch.setattr(usage_service, "httpx", _RefusingHttpx(real, _RefusingClient))


@pytest.fixture(autouse=True)
def clean_usage_caches(tmp_path, monkeypatch):
    """Both usage caches are process-global, so a test must not inherit one.

    `transcript_token_index` remembers how far into each transcript it counted and
    `usage_snapshot_cache` holds the last snapshot; either one carried between
    tests turns a real regression into a pass.

    Also points the transcript walk and the on-disk provider cache at empty
    paths. Two tests here reach `get_usage_snapshot` for real, and without the
    first they scan the developer's own `~/.claude/projects` — 33s and 36s of
    suite time reading files no assertion looks at. Without the second, a real
    `data/usage-cache.json` makes `read_usage_snapshot` serve that stored reading
    instead of the stub the test installed: the cache tests passed alone and
    failed in the suite, which is the isolation bug and not a flake. Tests that
    exercise either path point it somewhere of their own.
    """
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "empty-claude-home"))
    monkeypatch.setattr(
        usage_service, "_usage_cache_path", lambda: tmp_path / "empty-data" / "usage-cache.json"
    )
    transcript_token_index.reset_index()
    usage_snapshot_cache.reset_cache()
    yield
    transcript_token_index.reset_index()
    usage_snapshot_cache.reset_cache()


class _FakeResponse:
    status_code = 500

    def json(self) -> dict:
        return {}


class _FakeHttpClient:
    """Stand-in for httpx.Client that never hits the network."""

    def __init__(self, *args, **kwargs) -> None:
        pass

    def __enter__(self) -> "_FakeHttpClient":
        return self

    def __exit__(self, *args) -> bool:
        return False

    def get(self, *args, **kwargs) -> _FakeResponse:
        return _FakeResponse()

    def post(self, *args, **kwargs) -> _FakeResponse:
        return _FakeResponse()


def test_usage_snapshot_never_leaks_access_token(monkeypatch):
    """A live OAuth token must never surface in the (unauthenticated) usage payload."""
    sentinel = "sk-ant-oauth-SENTINEL-TOKEN-abcdef0123456789"
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", sentinel)
    # Force the token to load from env and keep the fetch off the network.
    monkeypatch.setattr(usage_service, "_read_claude_credentials_file", lambda: None)
    monkeypatch.setattr(usage_service, "_read_claude_keychain_credentials", lambda: None)
    monkeypatch.setattr(usage_service.httpx, "Client", _FakeHttpClient)

    snapshot = usage_service.get_usage_snapshot()

    # The claude provider is exercised with a real token loaded; it must not appear.
    serialized = json.dumps(snapshot)
    assert sentinel not in serialized
    claude = next(p for p in snapshot["providers"] if p["provider"] == "claude")
    assert claude["logged_in"] is True


def test_claude_oauth_reads_cached_token_file_when_no_env_var(monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.setattr(usage_service, "_read_claude_credentials_file", lambda: None)
    monkeypatch.setattr(usage_service, "_read_claude_keychain_credentials", lambda: None)
    monkeypatch.setattr(usage_service, "_read_claude_oauth_token_file", lambda: "cached-token")

    oauth = usage_service._claude_oauth()

    assert oauth == {"accessToken": "cached-token"}


def test_claude_oauth_prefers_login_token_over_setup_token(monkeypatch):
    """The setup token cannot read usage; letting it replace a logged-in session's
    token meant `claude /login` could never fix the usage meters."""
    login = {"accessToken": "login-token", "refreshToken": "r", "scopes": ["user:profile"]}
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "setup-token")
    monkeypatch.setattr(usage_service, "_read_claude_credentials_file", lambda: None)
    monkeypatch.setattr(
        usage_service, "_read_claude_keychain_credentials", lambda: {"claudeAiOauth": login}
    )

    assert usage_service._claude_oauth() == login


def test_claude_usage_on_setup_token_names_the_login_fix(monkeypatch):
    """A 429 on the inference-only token never lifts, so the error must say to log in
    rather than only "backing off"."""
    monkeypatch.setattr(usage_service, "_claude_oauth", lambda: {"accessToken": "setup-token"})
    monkeypatch.setattr(usage_service, "_scan_claude_logs", lambda: [])
    monkeypatch.setattr(
        usage_service,
        "_claude_login_diagnosis",
        lambda: "session is logged out — run `claude /login`.",
    )
    monkeypatch.setattr(
        usage_service,
        "_claude_usage_request",
        lambda client, token: httpx.Response(429, json={"error": {"type": "rate_limit_error"}}),
    )

    fresh = usage_service._fetch_claude_usage_oauth(MagicMock(), None)
    backing_off = usage_service._fetch_claude_usage_oauth(
        MagicMock(),
        {
            "rate_limited_until": fresh.rate_limited_until,
            "rate_limited_credential": fresh.rate_limited_credential,
        },
    )

    for result in (fresh, backing_off):
        assert "claude /login" in (result.error or "")


def test_claude_oauth_token_file_persists_across_restarts(tmp_path, monkeypatch):
    """The whole point of the cache file is that it survives without re-exporting env vars."""
    token_path = tmp_path / "data" / ".claude-oauth-token"
    token_path.parent.mkdir(parents=True)
    token_path.write_text("  saved-token  \n", encoding="utf-8")
    monkeypatch.setattr(usage_service, "claude_oauth_token_file_path", lambda: token_path)
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.setattr(usage_service, "_read_claude_credentials_file", lambda: None)
    monkeypatch.setattr(usage_service, "_read_claude_keychain_credentials", lambda: None)

    oauth = usage_service._claude_oauth()

    assert oauth == {"accessToken": "saved-token"}


def test_claude_oauth_ignores_cached_file_holding_captured_terminal_output(tmp_path, monkeypatch):
    """`claude setup-token`'s interactive UI (spinners, prompts) can end up in the
    file if piped in naively — that must be treated as absent, not fed to httpx as
    a bearer token (which previously crashed with UnicodeEncodeError on the
    non-ASCII spinner glyphs)."""
    token_path = tmp_path / "data" / ".claude-oauth-token"
    token_path.parent.mkdir(parents=True)
    token_path.write_text("Setting up token\n✳ working …\nsome-token-fragment\n", encoding="utf-8")
    monkeypatch.setattr(usage_service, "claude_oauth_token_file_path", lambda: token_path)
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.setattr(usage_service, "_read_claude_credentials_file", lambda: None)
    monkeypatch.setattr(usage_service, "_read_claude_keychain_credentials", lambda: None)

    oauth = usage_service._claude_oauth()

    assert oauth is None


def test_claude_login_diagnosis_distinguishes_logged_out_from_unreadable():
    """A readable Keychain item with empty token fields is a logged-out session,
    not a Keychain ACL denial — it was previously reported as the latter, which
    sent users at a workaround that could not fix it."""
    empty_tokens = {"claudeAiOauth": {"accessToken": "", "refreshToken": "", "scopes": []}}

    with patch.object(
        usage_service, "_read_claude_keychain_credentials", return_value=empty_tokens
    ):
        message = usage_service._claude_login_diagnosis()

    assert "logged out" in message.lower()
    assert "claude /login" in message


def test_claude_login_diagnosis_reports_unreadable_keychain():
    with (
        patch.object(usage_service, "_read_claude_keychain_credentials", return_value=None),
        patch.object(usage_service, "_claude_keychain_item_exists", return_value=True),
    ):
        message = usage_service._claude_login_diagnosis()

    assert "unreadable" in message.lower()


def test_claude_login_diagnosis_never_suggests_setup_token():
    """`claude setup-token` mints an inference-scoped token; the usage endpoint
    answers 403 `does not meet scope requirement user:profile`, so pointing
    users there is a dead end no matter which state they're in."""
    states = [
        ({"claudeAiOauth": {"accessToken": ""}}, True),
        (None, True),
        (None, False),
    ]
    for keychain, item_exists in states:
        with (
            patch.object(usage_service, "_read_claude_keychain_credentials", return_value=keychain),
            patch.object(usage_service, "_claude_keychain_item_exists", return_value=item_exists),
        ):
            message = usage_service._claude_login_diagnosis()

        assert "setup-token" not in message
        # Renders in a 240px-wide UI slot next to the provider title
        # (.usage-provider-error in client/src/index.css), not a details panel.
        assert len(message) < 100


def test_usage_endpoint_returns_snapshot(client: TestClient):
    snapshot = {
        "providers": [
            {
                "provider": "claude",
                "plan": "Max 20x",
                "logged_in": True,
                "error": None,
                "meters": [
                    {
                        "key": "five_hour",
                        "label": "Session (5h)",
                        "used": 42.0,
                        "limit": 100.0,
                        "unit": "percent",
                        "percent_used": 42.0,
                        "resets_at": None,
                        "status": "ok",
                    }
                ],
                "breakdown": [
                    {
                        "name": "claude-sonnet-4-6",
                        "amount": 1200,
                        "unit": "tokens",
                        "share_percent": 100,
                    }
                ],
            },
            {
                "provider": "cursor",
                "plan": "Ultra",
                "logged_in": True,
                "error": None,
                "meters": [],
                "breakdown": [],
            },
        ],
        "near_limit": False,
        "warnings": [],
        "fetched_at": "2026-07-05T20:00:00+00:00",
    }
    with patch("loregarden.api.usage.read_usage_snapshot", return_value=snapshot):
        res = client.get("/api/usage")
    assert res.status_code == 200
    assert res.json() == snapshot


def test_meter_status_thresholds():
    assert usage_service._meter_status(79.9) == "ok"
    assert usage_service._meter_status(85.0) == "warning"
    assert usage_service._meter_status(95.0) == "critical"


def test_usage_snapshot_flags_near_limit():
    providers = [
        usage_service.ProviderUsage(
            provider="claude",
            logged_in=True,
            meters=[
                usage_service.UsageMeter(
                    key="seven_day",
                    label="Weekly",
                    used=92,
                    limit=100,
                    unit="percent",
                    percent_used=92,
                    status="critical",
                )
            ],
        )
    ]
    warnings: list[str] = []
    near_limit = False
    for provider in providers:
        for meter in provider.meters:
            if meter.status in {"warning", "critical"}:
                near_limit = True
                warnings.append(f"{provider.provider.title()} {meter.label} is high")
    assert near_limit is True
    assert warnings


def test_usage_cache_stores_successful_provider(tmp_path, monkeypatch):
    cache_path = tmp_path / "data" / usage_service.USAGE_CACHE_FILENAME
    monkeypatch.setattr(usage_service, "_usage_cache_path", lambda: cache_path)

    success = usage_service.ProviderUsage(
        provider="claude",
        plan="Max 20x",
        logged_in=True,
        meters=[
            usage_service.UsageMeter(
                key="five_hour",
                label="Session (5h)",
                used=42.0,
                limit=100.0,
                unit="percent",
                percent_used=42.0,
                status="ok",
            )
        ],
    )
    failure = usage_service.ProviderUsage(
        provider="cursor",
        logged_in=True,
        error="Usage request failed (HTTP 500).",
    )

    monkeypatch.setattr(
        usage_service,
        "_fetch_claude_usage",
        lambda client, cache_entry=None: success,
    )
    monkeypatch.setattr(
        usage_service,
        "_fetch_cursor_usage",
        lambda client, cache_entry=None: failure,
    )

    snapshot = usage_service.get_usage_snapshot()

    assert cache_path.is_file()
    cached = json.loads(cache_path.read_text(encoding="utf-8"))
    assert cached["claude"]["plan"] == "Max 20x"
    assert cached["claude"]["meters"][0]["key"] == "five_hour"
    assert "cursor" not in cached

    claude = next(p for p in snapshot["providers"] if p["provider"] == "claude")
    assert claude["from_cache"] is False
    assert claude["cached_at"] is not None
    assert claude["meters"][0]["used"] == 42.0


def test_usage_cache_fallback_on_api_error(tmp_path, monkeypatch):
    cache_path = tmp_path / "data" / usage_service.USAGE_CACHE_FILENAME
    monkeypatch.setattr(usage_service, "_usage_cache_path", lambda: cache_path)
    cache_path.parent.mkdir(parents=True)
    cache_path.write_text(
        json.dumps(
            {
                "claude": {
                    "provider": "claude",
                    "plan": "Max 20x",
                    "logged_in": True,
                    "error": None,
                    "meters": [
                        {
                            "key": "five_hour",
                            "label": "Session (5h)",
                            "used": 55.0,
                            "limit": 100.0,
                            "unit": "percent",
                            "percent_used": 55.0,
                            "resets_at": None,
                            "status": "ok",
                        }
                    ],
                    "breakdown": [],
                    "from_cache": False,
                    "cached_at": "2026-07-05T20:00:00+00:00",
                }
            }
        ),
        encoding="utf-8",
    )

    failure = usage_service.ProviderUsage(
        provider="claude",
        plan="Max 20x",
        logged_in=True,
        error="Usage request failed (HTTP 500).",
    )
    cursor = usage_service.ProviderUsage(
        provider="cursor",
        logged_in=False,
        error="Not logged in to Cursor.",
    )

    monkeypatch.setattr(
        usage_service, "_fetch_claude_usage", lambda client, cache_entry=None: failure
    )
    monkeypatch.setattr(
        usage_service, "_fetch_cursor_usage", lambda client, cache_entry=None: cursor
    )

    snapshot = usage_service.get_usage_snapshot()
    claude = next(p for p in snapshot["providers"] if p["provider"] == "claude")

    assert claude["from_cache"] is True
    assert claude["cached_at"] == "2026-07-05T20:00:00+00:00"
    assert claude["error"] == "Usage request failed (HTTP 500)."
    assert claude["meters"][0]["used"] == 55.0
    assert any("cached data" in warning.lower() for warning in snapshot["warnings"])


def test_format_usage_http_error_for_claude_rate_limit():
    response = httpx.Response(
        429,
        headers={"retry-after": "188"},
        json={
            "error": {
                "type": "rate_limit_error",
                "message": "Rate limited. Please try again later.",
            }
        },
        request=httpx.Request("GET", usage_service.CLAUDE_USAGE_URL),
    )
    message = usage_service._format_usage_http_error("claude", response)
    assert "Claude usage API rate limited" in message
    assert "Rate limited" in message
    assert "3 min" in message


def test_format_usage_http_error_for_claude_unauthorized():
    response = httpx.Response(
        401,
        request=httpx.Request("GET", usage_service.CLAUDE_USAGE_URL),
    )
    message = usage_service._format_usage_http_error("claude", response)
    assert message == "Claude session expired — run `claude` to re-authenticate."


def test_format_usage_http_error_for_claude_unauthorized_without_refresh_token():
    """A bare cached/env token can't be silently refreshed, so re-running `claude`
    (which only touches the interactive keychain session) wouldn't fix it — the
    message must point at regenerating the cached token instead."""
    response = httpx.Response(
        401,
        request=httpx.Request("GET", usage_service.CLAUDE_USAGE_URL),
    )
    message = usage_service._format_usage_http_error("claude", response, has_refresh_token=False)
    assert "claude:setup-token" in message
    assert "run `claude` to re-authenticate" not in message
    assert len(message) < 100


def test_format_usage_http_error_for_claude_forbidden_without_refresh_token_explains_scope():
    """A `claude setup-token` credential is scoped to inference only — a 403 here
    is an inherent scope limitation, not something regenerating the token fixes,
    so the message must not suggest that."""
    response = httpx.Response(
        403,
        request=httpx.Request("GET", usage_service.CLAUDE_USAGE_URL),
    )
    message = usage_service._format_usage_http_error("claude", response, has_refresh_token=False)
    assert "scoped to inference only" in message
    assert "regenerate" not in message.lower()
    assert len(message) < 100


def test_format_usage_http_error_for_claude_forbidden_with_refresh_token_is_generic():
    """A full interactive-login credential getting a 403 is not the known scope
    limitation, so it should fall back to the generic HTTP-status message."""
    response = httpx.Response(
        403,
        request=httpx.Request("GET", usage_service.CLAUDE_USAGE_URL),
    )
    message = usage_service._format_usage_http_error("claude", response, has_refresh_token=True)
    assert message == "Claude usage request failed (HTTP 403)."


def test_fetch_claude_usage_points_at_cached_token_regen_on_401_without_refresh(monkeypatch):
    monkeypatch.setattr(usage_service, "_claude_oauth", lambda: {"accessToken": "cached-token"})
    monkeypatch.setattr(
        usage_service,
        "_claude_usage_request",
        lambda client, access_token: httpx.Response(
            401, request=httpx.Request("GET", usage_service.CLAUDE_USAGE_URL)
        ),
    )
    monkeypatch.setattr(usage_service, "_scan_claude_logs", lambda: [])

    with httpx.Client() as client:
        result = usage_service._fetch_claude_usage(client)

    assert result.logged_in is True
    assert "claude:setup-token" in result.error
    assert "run `claude` to re-authenticate" not in result.error


def test_fetch_claude_usage_retries_after_unauthorized(monkeypatch):
    oauth = {
        "accessToken": "stale-token",
        "refreshToken": "refresh-token",
        "subscriptionType": "max",
    }
    calls = {"usage": 0, "refresh": 0}

    def fake_refresh(current_oauth, client):
        calls["refresh"] += 1
        return {**current_oauth, "accessToken": "fresh-token"}

    def fake_usage_request(client, access_token):
        calls["usage"] += 1
        if calls["usage"] == 1:
            assert access_token == "stale-token"
            return httpx.Response(
                401,
                request=httpx.Request("GET", usage_service.CLAUDE_USAGE_URL),
            )
        assert access_token == "fresh-token"
        return httpx.Response(
            200,
            json={"five_hour": {"utilization": 12.5}},
            request=httpx.Request("GET", usage_service.CLAUDE_USAGE_URL),
        )

    monkeypatch.setattr(usage_service, "_claude_oauth", lambda: oauth)
    monkeypatch.setattr(usage_service, "_refresh_claude_token", fake_refresh)
    monkeypatch.setattr(usage_service, "_claude_usage_request", fake_usage_request)
    monkeypatch.setattr(usage_service, "_scan_claude_logs", lambda: [])

    with httpx.Client() as client:
        result = usage_service._fetch_claude_usage(client)

    assert calls["refresh"] == 1
    assert calls["usage"] == 2
    assert result.error is None
    assert result.logged_in is True
    assert result.meters


def test_fetch_claude_usage_reports_plain_not_logged_in_when_keychain_item_absent(monkeypatch):
    monkeypatch.setattr(usage_service, "_claude_oauth", lambda: None)
    monkeypatch.setattr(usage_service, "_read_claude_keychain_credentials", lambda: None)
    monkeypatch.setattr(usage_service, "_claude_keychain_item_exists", lambda: False)
    monkeypatch.setattr(usage_service, "_scan_claude_logs", lambda *a, **k: [])
    monkeypatch.setattr(usage_service.claude_session_usage, "fetch_usage_body", lambda client: None)

    result = usage_service._fetch_claude_usage(_FakeHttpClient())

    assert result.logged_in is False
    assert result.error == "Not logged in. Run `claude` to authenticate."


def test_fetch_claude_usage_reports_keychain_access_issue_when_item_unreadable(monkeypatch):
    monkeypatch.setattr(usage_service, "_claude_oauth", lambda: None)
    monkeypatch.setattr(usage_service, "_read_claude_keychain_credentials", lambda: None)
    monkeypatch.setattr(usage_service, "_claude_keychain_item_exists", lambda: True)
    monkeypatch.setattr(usage_service, "_scan_claude_logs", lambda *a, **k: [])
    monkeypatch.setattr(usage_service.claude_session_usage, "fetch_usage_body", lambda client: None)

    result = usage_service._fetch_claude_usage(_FakeHttpClient())

    assert result.logged_in is False
    assert "Keychain unreadable" in result.error
    assert "re-authenticate" not in result.error
    assert len(result.error) < 100


def test_usage_rate_limit_backoff_skips_live_fetch(tmp_path, monkeypatch):
    cache_path = tmp_path / "data" / usage_service.USAGE_CACHE_FILENAME
    monkeypatch.setattr(usage_service, "_usage_cache_path", lambda: cache_path)
    future = (datetime.now(tz=timezone.utc) + timedelta(minutes=10)).isoformat()
    cache_path.parent.mkdir(parents=True)
    cache_path.write_text(
        json.dumps(
            {
                "claude": {
                    "provider": "claude",
                    "rate_limited_until": future,
                    "rate_limited_credential": usage_rate_limit.credential_fingerprint(
                        {"accessToken": "token"}
                    ),
                }
            }
        ),
        encoding="utf-8",
    )

    calls = {"count": 0}

    def fake_get(*args, **kwargs):
        calls["count"] += 1
        raise AssertionError("should not call Claude usage API during backoff")

    monkeypatch.setattr(usage_service, "_claude_oauth", lambda: {"accessToken": "token"})
    # `fake_get` patches httpx wholesale, so it trips on *any* provider's live
    # call. The other providers are stubbed out for that reason — this test is
    # about Claude's own backoff, not about whether cursor or codex fetch.
    monkeypatch.setattr(
        usage_service,
        "_fetch_cursor_usage",
        lambda client, cache_entry=None: usage_service.ProviderUsage(
            provider="cursor", logged_in=False
        ),
    )
    monkeypatch.setattr(
        usage_service,
        "_fetch_codex_usage",
        lambda client, cache_entry=None: usage_service.ProviderUsage(
            provider="codex", logged_in=False
        ),
    )

    with patch.object(usage_service.httpx.Client, "get", fake_get):
        snapshot = usage_service.get_usage_snapshot()

    assert calls["count"] == 0
    claude = next(p for p in snapshot["providers"] if p["provider"] == "claude")
    assert "backing off" in claude["error"].lower()


def test_claude_backoff_earned_by_another_credential_does_not_block_a_new_login(monkeypatch):
    """A setup token's 429 backoff kept a fresh `claude /login` showing cached
    meters for up to four hours; the backoff belongs to the credential refused."""
    setup_token = {"accessToken": "setup-token"}
    login = {"accessToken": "login-token", "refreshToken": "r", "scopes": ["user:profile"]}
    future = (datetime.now(tz=timezone.utc) + timedelta(hours=4)).isoformat()
    cache_entry = {
        "rate_limited_until": future,
        "rate_limit_streak": 35,
        "rate_limited_credential": usage_rate_limit.credential_fingerprint(setup_token),
    }
    monkeypatch.setattr(usage_service, "_claude_oauth", lambda: login)
    monkeypatch.setattr(usage_service, "_scan_claude_logs", lambda: [])
    request = MagicMock(
        return_value=httpx.Response(
            200, json={"five_hour": {"utilization": 8.0, "resets_at": future}}
        )
    )
    monkeypatch.setattr(usage_service, "_claude_usage_request", request)

    provider = usage_service._fetch_claude_usage_oauth(MagicMock(), cache_entry)

    request.assert_called_once()
    assert provider.error is None
    assert [m.key for m in provider.meters] == ["five_hour"]


def test_claude_backoff_from_before_credentials_were_recorded_is_retried(monkeypatch):
    """An entry with no credential is the state the live cache was left in; it must
    not keep blocking, and a new 429 restarts the streak rather than doubling 35."""
    future = (datetime.now(tz=timezone.utc) + timedelta(hours=4)).isoformat()
    monkeypatch.setattr(
        usage_service, "_claude_oauth", lambda: {"accessToken": "t", "refreshToken": "r"}
    )
    monkeypatch.setattr(usage_service, "_scan_claude_logs", lambda: [])
    monkeypatch.setattr(
        usage_service,
        "_claude_usage_request",
        lambda client, token: httpx.Response(429, json={"error": {"type": "rate_limit_error"}}),
    )

    provider = usage_service._fetch_claude_usage_oauth(
        MagicMock(), {"rate_limited_until": future, "rate_limit_streak": 35}
    )

    assert provider.rate_limit_streak == 1
    assert provider.rate_limited_credential == usage_rate_limit.credential_fingerprint(
        {"refreshToken": "r"}
    )
    merged = usage_service._merge_cache_entry(provider, {})
    assert merged["rate_limited_credential"] == provider.rate_limited_credential


def test_malformed_backoff_state_is_ignored_and_reported(caplog):
    """A corrupt cache entry must neither block the provider nor break the endpoint."""
    with caplog.at_level("WARNING", logger=usage_rate_limit.__name__):
        state = usage_rate_limit.rate_limit_state(
            {"rate_limited_until": "not a date", "rate_limit_streak": -3}
        )

    assert state.active_until() is None
    assert state.rate_limit_streak == 0
    assert caplog.records


def test_cursor_rate_limit_backoff_skips_live_fetch(tmp_path, monkeypatch):
    cache_path = tmp_path / "data" / usage_service.USAGE_CACHE_FILENAME
    monkeypatch.setattr(usage_service, "_usage_cache_path", lambda: cache_path)
    future = (datetime.now(tz=timezone.utc) + timedelta(minutes=10)).isoformat()
    cache_path.parent.mkdir(parents=True)
    cache_path.write_text(
        json.dumps(
            {
                "cursor": {
                    "provider": "cursor",
                    "plan": "Pro",
                    "rate_limited_until": future,
                }
            }
        ),
        encoding="utf-8",
    )

    calls = {"count": 0}

    def fake_post(*args, **kwargs):
        calls["count"] += 1
        raise AssertionError("should not call Cursor usage API during backoff")

    monkeypatch.setattr(
        usage_service,
        "_fetch_claude_usage",
        lambda client, cache_entry=None: usage_service.ProviderUsage(
            provider="claude", logged_in=False
        ),
    )
    monkeypatch.setattr(usage_service, "_read_cursor_access_token", lambda: "cursor-token")

    with patch.object(usage_service.httpx.Client, "post", fake_post):
        snapshot = usage_service.get_usage_snapshot()

    assert calls["count"] == 0
    cursor = next(p for p in snapshot["providers"] if p["provider"] == "cursor")
    assert cursor["plan"] == "Pro"
    assert "backing off" in cursor["error"].lower()


def test_usage_cache_not_used_when_not_logged_in(tmp_path, monkeypatch):
    cache_path = tmp_path / "data" / usage_service.USAGE_CACHE_FILENAME
    monkeypatch.setattr(usage_service, "_usage_cache_path", lambda: cache_path)
    cache_path.parent.mkdir(parents=True)
    cache_path.write_text(
        json.dumps(
            {
                "cursor": {
                    "provider": "cursor",
                    "plan": "Ultra",
                    "logged_in": True,
                    "error": None,
                    "meters": [
                        {
                            "key": "total",
                            "label": "Total usage",
                            "used": 10.0,
                            "limit": 100.0,
                            "unit": "percent",
                            "percent_used": 10.0,
                            "resets_at": None,
                            "status": "ok",
                        }
                    ],
                    "breakdown": [],
                    "from_cache": False,
                    "cached_at": "2026-07-05T20:00:00+00:00",
                }
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        usage_service,
        "_fetch_claude_usage",
        lambda client, cache_entry=None: usage_service.ProviderUsage(
            provider="claude", logged_in=False, error="Not logged in."
        ),
    )
    monkeypatch.setattr(
        usage_service,
        "_fetch_cursor_usage",
        lambda client, cache_entry=None: usage_service.ProviderUsage(
            provider="cursor", logged_in=False, error="Not logged in to Cursor."
        ),
    )

    snapshot = usage_service.get_usage_snapshot()
    cursor = next(p for p in snapshot["providers"] if p["provider"] == "cursor")

    assert cursor["from_cache"] is False
    assert cursor["meters"] == []


# --- Claude transcript scanning ---------------------------------------------


def _transcript_line(*, timestamp: str, model: str, output_tokens: int) -> str:
    """One assistant row in the shape Claude Code actually writes.

    Token counts live under `message.usage`, not at the top level, and the
    timestamp is an ISO-8601 string rather than an epoch number.
    """
    return json.dumps(
        {
            "type": "assistant",
            "timestamp": timestamp,
            "message": {
                "model": model,
                "usage": {
                    "input_tokens": 10,
                    "output_tokens": output_tokens,
                    "cache_read_input_tokens": 0,
                    "cache_creation_input_tokens": 0,
                },
            },
        }
    )


def _write_transcript(claude_home, lines) -> None:
    project_dir = claude_home / "projects" / "-Users-someone-repo"
    project_dir.mkdir(parents=True, exist_ok=True)
    (project_dir / "session.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _recent(hours_ago: int) -> str:
    return (datetime.now(tz=timezone.utc) - timedelta(hours=hours_ago)).isoformat()


def test_scan_claude_logs_reads_usage_nested_under_message(tmp_path):
    """Regression: the scanner read `row["usage"]`, which Claude Code never
    writes, so the per-model breakdown was silently always empty."""
    _write_transcript(
        tmp_path,
        [
            _transcript_line(timestamp=_recent(1), model="claude-opus-5", output_tokens=90),
            _transcript_line(timestamp=_recent(2), model="claude-sonnet-5", output_tokens=40),
        ],
    )

    with patch.object(usage_service, "_claude_home", return_value=tmp_path):
        items = usage_service._scan_claude_logs()

    assert [item.name for item in items] == ["claude-opus-5", "claude-sonnet-5"]
    # 10 input + 90 output, and 10 + 40.
    assert [item.amount for item in items] == [100.0, 50.0]


def test_scan_claude_logs_still_reads_top_level_usage(tmp_path):
    """Other writers and older transcripts put usage at the top level; the fix
    must add the nested shape without dropping that one."""
    line = json.dumps(
        {
            "timestamp": _recent(1),
            "model": "claude-opus-5",
            "usage": {"input_tokens": 5, "output_tokens": 5},
        }
    )
    _write_transcript(tmp_path, [line])

    with patch.object(usage_service, "_claude_home", return_value=tmp_path):
        items = usage_service._scan_claude_logs()

    assert [(item.name, item.amount) for item in items] == [("claude-opus-5", 10.0)]


def test_scan_claude_logs_applies_the_days_back_window(tmp_path):
    """Regression: ISO timestamps were parsed as numbers, yielding None, so the
    window never excluded anything and every row ever written was counted."""
    _write_transcript(
        tmp_path,
        [
            _transcript_line(timestamp=_recent(1), model="claude-opus-5", output_tokens=90),
            _transcript_line(timestamp=_recent(24 * 30), model="claude-opus-5", output_tokens=990),
        ],
    )

    with patch.object(usage_service, "_claude_home", return_value=tmp_path):
        items = usage_service._scan_claude_logs(days_back=7)

    assert [(item.name, item.amount) for item in items] == [("claude-opus-5", 100.0)]


def test_scan_claude_logs_shares_sum_to_one_hundred(tmp_path):
    _write_transcript(
        tmp_path,
        [
            _transcript_line(timestamp=_recent(1), model="claude-opus-5", output_tokens=140),
            _transcript_line(timestamp=_recent(1), model="claude-sonnet-5", output_tokens=40),
        ],
    )

    with patch.object(usage_service, "_claude_home", return_value=tmp_path):
        items = usage_service._scan_claude_logs()

    assert round(sum(item.share_percent for item in items), 1) == 100.0


# --- Session-key fallback ----------------------------------------------------


_SESSION_BODY = {
    "five_hour": {"utilization": 33.0, "resets_at": "2026-08-03T12:00:00Z"},
    "seven_day": {"utilization": 12.0, "resets_at": "2026-08-09T12:00:00Z"},
}


def _oauth_failure(error: str = "Not logged in. Run `claude` to authenticate."):
    return usage_service.ProviderUsage(provider="claude", logged_in=False, error=error)


def test_session_key_supplies_meters_when_oauth_has_none():
    with (
        patch.object(usage_service, "_fetch_claude_usage_oauth", return_value=_oauth_failure()),
        patch.object(usage_service, "_scan_claude_logs", return_value=[]),
        patch.object(
            usage_service.claude_session_usage, "fetch_usage_body", return_value=_SESSION_BODY
        ),
    ):
        provider = usage_service._fetch_claude_usage(_FakeHttpClient())

    assert provider.error is None
    assert provider.logged_in is True
    assert [(m.key, m.used) for m in provider.meters] == [
        ("five_hour", 33.0),
        ("seven_day", 12.0),
    ]


def test_oauth_result_wins_when_it_already_has_meters():
    """The official route is preferred; the fallback must not fire behind it."""
    oauth_ok = usage_service.ProviderUsage(
        provider="claude",
        logged_in=True,
        meters=[
            usage_service.UsageMeter(
                key="five_hour", label="Session (5h)", used=7.0, limit=100.0, unit="percent"
            )
        ],
    )

    with (
        patch.object(usage_service, "_fetch_claude_usage_oauth", return_value=oauth_ok),
        patch.object(usage_service.claude_session_usage, "fetch_usage_body") as fetch_body,
    ):
        provider = usage_service._fetch_claude_usage(_FakeHttpClient())

    fetch_body.assert_not_called()
    assert provider.meters[0].used == 7.0


def test_oauth_error_is_kept_when_session_key_is_not_configured():
    with (
        patch.object(
            usage_service,
            "_fetch_claude_usage_oauth",
            return_value=_oauth_failure("Claude Code session is logged out — run `claude /login`."),
        ),
        patch.object(usage_service, "_scan_claude_logs", return_value=[]),
        patch.object(usage_service.claude_session_usage, "fetch_usage_body", return_value=None),
    ):
        provider = usage_service._fetch_claude_usage(_FakeHttpClient())

    assert provider.error == "Claude Code session is logged out — run `claude /login`."
    assert provider.meters == []


def test_session_key_failure_is_surfaced_over_the_oauth_error():
    """A user who deliberately configured the fallback needs to see why it is
    failing; the OAuth message would just send them back to a dead end."""
    unavailable = usage_service.claude_session_usage.SessionUsageUnavailable(
        "claude.ai blocked the request (Cloudflare challenge)."
    )

    with (
        patch.object(usage_service, "_fetch_claude_usage_oauth", return_value=_oauth_failure()),
        patch.object(usage_service, "_scan_claude_logs", return_value=[]),
        patch.object(
            usage_service.claude_session_usage, "fetch_usage_body", side_effect=unavailable
        ),
    ):
        provider = usage_service._fetch_claude_usage(_FakeHttpClient())

    assert provider.error == "claude.ai blocked the request (Cloudflare challenge)."


def test_session_key_fallback_preserves_rate_limit_backoff():
    """Succeeding against claude.ai must not clear the Anthropic-side backoff,
    or the next poll would hammer an endpoint that is still rate limiting."""
    backing_off = usage_service.ProviderUsage(
        provider="claude",
        logged_in=True,
        error="Claude usage API rate limited — backing off.",
        rate_limited_until="2026-08-03T13:00:00+00:00",
        rate_limit_streak=2,
        rate_limited_credential="abc",
    )

    with (
        patch.object(usage_service, "_fetch_claude_usage_oauth", return_value=backing_off),
        patch.object(usage_service, "_scan_claude_logs", return_value=[]),
        patch.object(
            usage_service.claude_session_usage, "fetch_usage_body", return_value=_SESSION_BODY
        ),
    ):
        provider = usage_service._fetch_claude_usage(_FakeHttpClient())

    assert provider.meters
    assert provider.rate_limited_until == "2026-08-03T13:00:00+00:00"
    assert provider.rate_limit_streak == 2
    assert provider.rate_limited_credential == "abc"


def test_network_error_in_fallback_leaves_the_oauth_error_intact():
    with (
        patch.object(usage_service, "_fetch_claude_usage_oauth", return_value=_oauth_failure()),
        patch.object(usage_service, "_scan_claude_logs", return_value=[]),
        patch.object(
            usage_service.claude_session_usage,
            "fetch_usage_body",
            side_effect=httpx.ConnectError("no route"),
        ),
    ):
        provider = usage_service._fetch_claude_usage(_FakeHttpClient())

    assert provider.error == "Not logged in. Run `claude` to authenticate."


def test_empty_meters_do_not_overwrite_the_cached_readings(tmp_path, monkeypatch):
    """An error-free response carrying no meters means the payload shape moved,
    not that usage is zero — caching it would destroy the last good readings."""
    cache_path = tmp_path / "data" / usage_service.USAGE_CACHE_FILENAME
    monkeypatch.setattr(usage_service, "_usage_cache_path", lambda: cache_path)
    cache_path.parent.mkdir(parents=True)
    cache_path.write_text(
        json.dumps(
            {
                "claude": {
                    "provider": "claude",
                    "logged_in": True,
                    "error": None,
                    "meters": [
                        {
                            "key": "five_hour",
                            "label": "Session (5h)",
                            "used": 55.0,
                            "limit": 100.0,
                            "unit": "percent",
                            "percent_used": 55.0,
                            "resets_at": None,
                            "status": "ok",
                        }
                    ],
                    "breakdown": [],
                    "cached_at": "2026-07-05T20:00:00+00:00",
                }
            }
        ),
        encoding="utf-8",
    )

    shape_drift = usage_service.ProviderUsage(provider="claude", logged_in=True, error=None)
    cursor = usage_service.ProviderUsage(provider="cursor", logged_in=False, error="No Cursor.")

    monkeypatch.setattr(
        usage_service, "_fetch_claude_usage", lambda client, cache_entry=None: shape_drift
    )
    monkeypatch.setattr(
        usage_service, "_fetch_cursor_usage", lambda client, cache_entry=None: cursor
    )

    snapshot = usage_service.get_usage_snapshot()

    cached = json.loads(cache_path.read_text(encoding="utf-8"))
    assert cached["claude"]["meters"][0]["used"] == 55.0
    claude = next(p for p in snapshot["providers"] if p["provider"] == "claude")
    assert claude["from_cache"] is True


def test_scan_claude_logs_skips_transcripts_older_than_the_window(tmp_path):
    """Reading every transcript ever written cost ~13s per poll against a 1.4 GB
    tree. A file last written before the window can only hold rows outside it."""
    project_dir = tmp_path / "projects" / "-Users-someone-repo"
    project_dir.mkdir(parents=True)

    fresh = project_dir / "fresh.jsonl"
    fresh.write_text(
        _transcript_line(timestamp=_recent(1), model="claude-opus-5", output_tokens=90) + "\n",
        encoding="utf-8",
    )
    stale = project_dir / "stale.jsonl"
    stale.write_text(
        # An in-window timestamp inside a long-untouched file: only the mtime
        # check can exclude it, so this fails if the skip regresses.
        _transcript_line(timestamp=_recent(1), model="claude-sonnet-5", output_tokens=990) + "\n",
        encoding="utf-8",
    )
    stale_mtime = (datetime.now(tz=timezone.utc) - timedelta(days=30)).timestamp()
    os.utime(stale, (stale_mtime, stale_mtime))

    with patch.object(usage_service, "_claude_home", return_value=tmp_path):
        items = usage_service._scan_claude_logs(days_back=7)

    assert [(item.name, item.amount) for item in items] == [("claude-opus-5", 100.0)]


def test_breakdown_survives_a_missing_credential(monkeypatch):
    """The breakdown is parsed from local transcripts, so a logged-out account
    still gets one — the no-credential branch used to drop it on the floor."""
    item = usage_service.UsageBreakdownItem(
        name="claude-opus-5", amount=100.0, unit="tokens", share_percent=100.0
    )
    monkeypatch.setattr(usage_service, "_claude_oauth", lambda: None)
    monkeypatch.setattr(usage_service, "_read_claude_keychain_credentials", lambda: None)
    monkeypatch.setattr(usage_service, "_claude_keychain_item_exists", lambda: False)
    monkeypatch.setattr(usage_service, "_scan_claude_logs", lambda *a, **k: [item])
    monkeypatch.setattr(usage_service.claude_session_usage, "fetch_usage_body", lambda client: None)

    result = usage_service._fetch_claude_usage(_FakeHttpClient())

    assert result.logged_in is False
    assert [b.name for b in result.breakdown] == ["claude-opus-5"]


def test_the_snapshot_builds_its_own_client_and_is_therefore_guarded():
    """AC5: pin the reason the guard works, so a refactor cannot quietly undo it.

    `get_usage_snapshot` constructs `httpx.Client()` itself rather than taking
    one, which is what makes a transport-level guard sufficient and what made
    stubbing individual fetchers insufficient — a fourth provider would have
    joined `_fetch_codex_usage` in reaching the network unnoticed.

    If this stops being true — the snapshot starts accepting an injected client,
    or a fetcher builds its own — the guard no longer covers it, and this test is
    where that gets noticed.
    """
    import inspect

    source = inspect.getsource(usage_service.get_usage_snapshot)
    assert "httpx.Client()" in source, (
        "get_usage_snapshot no longer builds its own client; the autouse "
        "transport guard may no longer cover every provider fetch"
    )

    fetchers = sorted(
        name
        for name in dir(usage_service)
        if name.startswith("_fetch_") and name.endswith("_usage")
    )
    for name in fetchers:
        signature = inspect.signature(getattr(usage_service, name))
        assert "client" in signature.parameters, (
            f"{name} does not take a client, so it may build its own and escape the transport guard"
        )


# --- Incremental transcript scanning ----------------------------------------


def test_scan_claude_logs_only_reads_the_appended_bytes(tmp_path):
    """The whole point of the index: a second poll must not re-read the file.

    Reading every in-window transcript per poll cost 68s warm / 95s cold against
    757 MB here, and it ran on the `GET /api/usage` request thread.
    """
    _write_transcript(
        tmp_path,
        [_transcript_line(timestamp=_recent(1), model="claude-opus-5", output_tokens=90)],
    )
    transcript = tmp_path / "projects" / "-Users-someone-repo" / "session.jsonl"

    with patch.object(usage_service, "_claude_home", return_value=tmp_path):
        first = usage_service._scan_claude_logs()

        reads: list[str] = []
        real_open = Path.open

        def counting_open(self, mode="r", *args, **kwargs):
            if mode.startswith("r"):
                reads.append(str(self))
            return real_open(self, mode, *args, **kwargs)

        with patch.object(Path, "open", counting_open):
            unchanged = usage_service._scan_claude_logs()
            assert reads == []

            with transcript.open("a", encoding="utf-8") as handle:
                handle.write(
                    _transcript_line(
                        timestamp=_recent(1), model="claude-sonnet-5", output_tokens=40
                    )
                    + "\n"
                )
            grown = usage_service._scan_claude_logs()

    assert [(item.name, item.amount) for item in first] == [("claude-opus-5", 100.0)]
    assert [(item.name, item.amount) for item in unchanged] == [("claude-opus-5", 100.0)]
    # The opus row is counted once, not twice, and the appended row is picked up.
    assert [(item.name, item.amount) for item in grown] == [
        ("claude-opus-5", 100.0),
        ("claude-sonnet-5", 50.0),
    ]
    assert reads == [str(transcript)]


def test_scan_claude_logs_does_not_split_a_half_flushed_row(tmp_path):
    """A live session can be mid-write. Consuming a partial row would lose it and
    leave the next pass parsing the tail as a line of its own."""
    project_dir = tmp_path / "projects" / "-Users-someone-repo"
    project_dir.mkdir(parents=True)
    transcript = project_dir / "session.jsonl"
    whole = _transcript_line(timestamp=_recent(1), model="claude-opus-5", output_tokens=90)
    partial = _transcript_line(timestamp=_recent(1), model="claude-sonnet-5", output_tokens=40)
    transcript.write_text(whole + "\n" + partial[:20], encoding="utf-8")

    with patch.object(usage_service, "_claude_home", return_value=tmp_path):
        mid_write = usage_service._scan_claude_logs()
        with transcript.open("a", encoding="utf-8") as handle:
            handle.write(partial[20:] + "\n")
        completed = usage_service._scan_claude_logs()

    assert [(item.name, item.amount) for item in mid_write] == [("claude-opus-5", 100.0)]
    assert [(item.name, item.amount) for item in completed] == [
        ("claude-opus-5", 100.0),
        ("claude-sonnet-5", 50.0),
    ]


def test_scan_claude_logs_recounts_a_rewritten_transcript(tmp_path):
    """Transcripts are append-only in practice, but a rewrite must not be read as
    an append — the remembered offset no longer describes the file."""
    _write_transcript(
        tmp_path,
        [_transcript_line(timestamp=_recent(1), model="claude-opus-5", output_tokens=90)],
    )
    transcript = tmp_path / "projects" / "-Users-someone-repo" / "session.jsonl"

    with patch.object(usage_service, "_claude_home", return_value=tmp_path):
        usage_service._scan_claude_logs()
        # Same byte count, different content: only the mtime separates the two.
        transcript.write_text(
            _transcript_line(timestamp=_recent(1), model="claude-opus-5", output_tokens=90).replace(
                "claude-opus-5", "claude-sonne5"
            )
            + "\n",
            encoding="utf-8",
        )
        rewritten = usage_service._scan_claude_logs()

    assert [(item.name, item.amount) for item in rewritten] == [("claude-sonne5", 100.0)]


def test_scan_claude_logs_forgets_a_deleted_transcript(tmp_path):
    """A deleted transcript's tokens must leave the breakdown, and its index entry
    must not accumulate for the life of the process."""
    project_dir = tmp_path / "projects" / "-Users-someone-repo"
    project_dir.mkdir(parents=True)
    kept = project_dir / "kept.jsonl"
    kept.write_text(
        _transcript_line(timestamp=_recent(1), model="claude-opus-5", output_tokens=90) + "\n",
        encoding="utf-8",
    )
    removed = project_dir / "removed.jsonl"
    removed.write_text(
        _transcript_line(timestamp=_recent(1), model="claude-sonnet-5", output_tokens=40) + "\n",
        encoding="utf-8",
    )

    with patch.object(usage_service, "_claude_home", return_value=tmp_path):
        usage_service._scan_claude_logs()
        removed.unlink()
        after = usage_service._scan_claude_logs()

    assert [(item.name, item.amount) for item in after] == [("claude-opus-5", 100.0)]
    assert str(removed) not in transcript_token_index._state


def test_scan_claude_logs_drops_rows_that_fall_out_of_the_window(tmp_path):
    """Counted totals are bucketed by day so the rolling window can be re-applied
    without re-reading; a bucket older than the window must stop counting."""
    project_dir = tmp_path / "projects" / "-Users-someone-repo"
    project_dir.mkdir(parents=True)
    transcript = project_dir / "session.jsonl"
    transcript.write_text(
        _transcript_line(timestamp=_recent(24 * 6), model="claude-opus-5", output_tokens=90)
        + "\n"
        + _transcript_line(timestamp=_recent(1), model="claude-sonnet-5", output_tokens=40)
        + "\n",
        encoding="utf-8",
    )

    with patch.object(usage_service, "_claude_home", return_value=tmp_path):
        inside = usage_service._scan_claude_logs(days_back=7)
        aged_out = usage_service._scan_claude_logs(days_back=2)

    assert sorted(item.name for item in inside) == ["claude-opus-5", "claude-sonnet-5"]
    assert [(item.name, item.amount) for item in aged_out] == [("claude-sonnet-5", 50.0)]


# --- Snapshot cache ----------------------------------------------------------


def _stub_snapshot(marker: str) -> dict:
    return {
        "providers": [
            {
                "provider": "claude",
                "plan": marker,
                "logged_in": True,
                "error": None,
                "meters": [
                    {
                        "key": "five_hour",
                        "label": "Session (5h)",
                        "used": 42.0,
                        "limit": 100.0,
                        "unit": "percent",
                        "percent_used": 42.0,
                        "resets_at": None,
                        "status": "ok",
                    }
                ],
                "breakdown": [],
            }
        ],
        "near_limit": False,
        "warnings": [],
        "fetched_at": "2026-07-05T20:00:00+00:00",
    }


def test_snapshot_is_served_from_memory_within_the_ttl():
    """Regression: the endpoint rebuilt the snapshot per poll — three provider
    round-trips plus a transcript walk — and stalled every request behind it."""
    calls = []

    def build():
        calls.append(1)
        return _stub_snapshot("live")

    with patch.object(usage_snapshot_cache, "get_usage_snapshot", side_effect=build):
        first = usage_snapshot_cache.read_usage_snapshot()
        second = usage_snapshot_cache.read_usage_snapshot()

    assert len(calls) == 1
    assert first is second


def test_forced_read_always_fetches_live_numbers():
    calls = []

    def build():
        calls.append(1)
        return _stub_snapshot("live")

    with patch.object(usage_snapshot_cache, "get_usage_snapshot", side_effect=build):
        usage_snapshot_cache.read_usage_snapshot()
        usage_snapshot_cache.read_usage_snapshot(force=True)

    assert len(calls) == 2


def test_first_poll_after_a_restart_serves_the_stored_reading():
    """The refresh must run off the request thread, so the first poll answers from
    the on-disk cache rather than waiting on the providers."""
    stored = _stub_snapshot("stored")
    started = []

    with (
        patch.object(usage_snapshot_cache, "snapshot_from_stored_cache", return_value=stored),
        patch.object(usage_snapshot_cache, "_start_background_refresh", lambda: started.append(1)),
        patch.object(usage_snapshot_cache, "get_usage_snapshot") as live,
    ):
        served = usage_snapshot_cache.read_usage_snapshot()

    assert served is stored
    assert started == [1]
    live.assert_not_called()


def test_stale_reading_is_served_while_the_refresh_runs():
    started = []
    with patch.object(usage_snapshot_cache, "get_usage_snapshot", return_value=_stub_snapshot("a")):
        first = usage_snapshot_cache.read_usage_snapshot()

    with (
        patch.object(usage_snapshot_cache, "_start_background_refresh", lambda: started.append(1)),
        patch.object(usage_snapshot_cache, "time") as clock,
    ):
        clock.monotonic.return_value = (
            time.monotonic() + usage_snapshot_cache.SNAPSHOT_TTL_SECONDS + 1
        )
        stale = usage_snapshot_cache.read_usage_snapshot()

    assert stale is first
    assert started == [1]


def test_stored_snapshot_reports_the_reading_age_not_now(tmp_path, monkeypatch):
    """A cached reading served as if it were fresh would hide its own staleness."""
    cache_path = tmp_path / "data" / usage_service.USAGE_CACHE_FILENAME
    cache_path.parent.mkdir(parents=True)
    cache_path.write_text(
        json.dumps(
            {
                "claude": {
                    "provider": "claude",
                    "plan": "Max 20x",
                    "logged_in": True,
                    "meters": [
                        {
                            "key": "five_hour",
                            "label": "Session (5h)",
                            "used": 42.0,
                            "limit": 100.0,
                            "unit": "percent",
                            "percent_used": 42.0,
                        }
                    ],
                    "breakdown": [],
                    "cached_at": "2026-07-05T20:00:00+00:00",
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(usage_service, "_usage_cache_path", lambda: cache_path)

    snapshot = usage_service.snapshot_from_stored_cache()

    assert snapshot is not None
    assert snapshot["fetched_at"] == "2026-07-05T20:00:00+00:00"
    assert snapshot["providers"][0]["from_cache"] is True


def test_stored_snapshot_is_none_when_nothing_has_been_read(tmp_path, monkeypatch):
    monkeypatch.setattr(usage_service, "_usage_cache_path", lambda: tmp_path / "absent.json")

    assert usage_service.snapshot_from_stored_cache() is None


# --------------------------------------------------------------------------
# lg-code-knowledge-1335, AC2: `share_percent` is not-applicable over a zero
# grand total, and the nullable is never coerced back to a number at a
# boundary.
#
# NOTE for the implementer and for review: the zero-denominator arm at
# `usage_service.py:584` is not reachable through `_scan_claude_logs`' own
# inputs. `_transcript_row` returns None for any row whose tokens are `<= 0`,
# so a non-empty `totals` always sums above zero; `_scan_cursor_activity`'s
# arm at `:960` is likewise unreachable, because `COUNT(*)` per GROUP BY is
# never 0. The guard is therefore exercised at the seam below the function
# (`scan_tokens_by_model`, the filesystem scanner) rather than through a
# transcript fixture that cannot produce it. The reachable half of this
# criterion is the cache boundary.
# --------------------------------------------------------------------------


def test_a_zero_grand_total_leaves_the_share_not_applicable():
    """AC2. `share_percent is None`, never 0.

    A zero share says "this model is 0% of the activity"; the honest answer
    when nothing was counted is that there is no share to report. The scanner
    is patched rather than fed a transcript because no transcript can produce
    a zero total (see the note above).
    """
    with patch.object(usage_service, "scan_tokens_by_model", return_value={"claude-opus-5": 0.0}):
        items = usage_service._scan_claude_logs()

    assert [item.name for item in items] == ["claude-opus-5"]
    assert items[0].share_percent is None


def test_a_measured_zero_share_is_still_a_zero():
    """Kills the mutant that returns None whenever the share rounds to nothing.

    One model with a single token beside one with a million has a real share
    of ~0.0001%, which is a measurement and not an absence. A helper that
    collapsed a falsy result to None would pass the test above and erase it.
    """
    with patch.object(
        usage_service,
        "scan_tokens_by_model",
        return_value={"big": 1_000_000.0, "tiny": 1.0},
    ):
        items = usage_service._scan_claude_logs()

    shares = {item.name: item.share_percent for item in items}
    assert shares["big"] is not None and shares["big"] > 99
    assert shares["tiny"] is not None
    assert shares["tiny"] < 1


def test_the_breakdown_item_serialises_a_missing_share_as_null():
    """AC2. The nullable reaches the wire.

    `as_dict` rounds `share_percent` to one place, which raises `TypeError` on
    None today. The payload must carry `null` rather than 0 — the client keys
    its muted em-dash off exactly this.
    """
    item = usage_service.UsageBreakdownItem(
        name="claude-opus-5", amount=0.0, unit="tokens", share_percent=None
    )

    assert item.as_dict()["share_percent"] is None


def test_a_cached_null_share_is_not_rehydrated_as_zero():
    """AC2. `None` means not-applicable and is never coerced at the boundary.

    `_breakdown_from_cache` reads `float(row.get("share_percent") or 0)`, so a
    `null` written by the branch above comes back as `0.0` — the defect
    reintroduced one layer down, after the fix. Named because it is invisible
    from the producer's own tests: every test above passes with this coercion
    in place.
    """
    rehydrated = usage_service._breakdown_from_cache(
        [{"name": "claude-opus-5", "amount": 0.0, "unit": "tokens", "share_percent": None}]
    )

    assert [item.name for item in rehydrated] == ["claude-opus-5"]
    assert rehydrated[0].share_percent is None


def test_a_cached_real_share_still_rehydrates_as_a_number():
    """The control for the test above: removing the `or 0` must not turn every
    cached share into None."""
    rehydrated = usage_service._breakdown_from_cache(
        [{"name": "claude-opus-5", "amount": 10.0, "unit": "tokens", "share_percent": 79.2}]
    )

    assert rehydrated[0].share_percent == 79.2


def test_a_cached_share_that_is_absent_entirely_is_also_not_applicable():
    """A row written before this change carries no `share_percent` key at all.

    Reading it as 0 would claim a measured zero share for every cached entry
    from before the migration; the honest answer is the same not-applicable
    the null arm gets.
    """
    rehydrated = usage_service._breakdown_from_cache(
        [{"name": "claude-opus-5", "amount": 10.0, "unit": "tokens"}]
    )

    assert rehydrated[0].share_percent is None


def test_the_provider_payload_carries_a_null_share_through_to_the_client():
    """The whole serialisation path, not the one dataclass.

    `GET /api/usage` returns the dict `ProviderUsage.as_dict()` builds, with
    no Pydantic response model between it and the client, so this is the last
    place a `None` can be coerced before `UsageModal.tsx:122` meets it. Every
    test above can pass while `ProviderUsage.as_dict` still rounds the share
    on its way out.
    """
    provider = usage_service.ProviderUsage(
        provider="claude",
        logged_in=True,
        breakdown=[
            usage_service.UsageBreakdownItem(
                name="claude-opus-5", amount=0.0, unit="tokens", share_percent=None
            ),
            usage_service.UsageBreakdownItem(
                name="claude-sonnet-5", amount=10.0, unit="tokens", share_percent=79.24
            ),
        ],
    )

    shares = [item["share_percent"] for item in provider.as_dict()["breakdown"]]
    assert shares == [None, 79.2]
