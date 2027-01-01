"""When the usage modal offers a Claude sign-in: only where signing in fixes usage."""

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from loregarden.services import claude_header_usage, usage_service
from loregarden.services.usage_rate_limit import credential_fingerprint

LOGIN = {"accessToken": "stored", "refreshToken": "r", "scopes": ["user:profile"]}
SETUP_TOKEN = {"accessToken": "setup"}
WINDOWS = {"five_hour": {"utilization": 12.0, "resets_at": None}}
PROBE_OK = {"anthropic-ratelimit-unified-5h-utilization": "0.12"}


@pytest.fixture(name="claude", autouse=True)
def claude_fixture(monkeypatch: pytest.MonkeyPatch):
    """Claude's three endpoints, answering with the statuses a test sets."""

    class Claude:
        oauth: dict | None = LOGIN
        usage_status: dict[str, int] = {}
        refresh_status = 400
        probe_status: dict[str, int] = {}
        keychain: dict | None = {"claudeAiOauth": {}}
        keychain_exists = True

        def handle(self, request: httpx.Request) -> httpx.Response:
            token = request.headers.get("authorization", "").removeprefix("Bearer ")
            url = str(request.url)
            if url == usage_service.CLAUDE_REFRESH_URL:
                return httpx.Response(self.refresh_status, json={"access_token": "renewed"})
            if url == claude_header_usage.PROBE_URL:
                status = self.probe_status.get(token, 401)
                return httpx.Response(status, headers=PROBE_OK if status == 200 else {}, json={})
            assert url == usage_service.CLAUDE_USAGE_URL
            return httpx.Response(self.usage_status.get(token, 401), json=WINDOWS)

        def read(self, cache_entry: dict | None = None) -> usage_service.ProviderUsage:
            with httpx.Client(transport=httpx.MockTransport(self.handle)) as client:
                return usage_service._fetch_claude_usage(client, cache_entry)

    claude = Claude()
    monkeypatch.setattr(usage_service, "_claude_oauth", lambda: claude.oauth)
    monkeypatch.setattr(usage_service, "_read_claude_keychain_credentials", lambda: claude.keychain)
    monkeypatch.setattr(
        usage_service, "_claude_keychain_item_exists", lambda: claude.keychain_exists
    )
    monkeypatch.setattr(usage_service, "_scan_claude_logs", lambda: [])
    monkeypatch.setattr(usage_service.claude_session_usage, "fetch_usage_body", lambda client: None)
    monkeypatch.setattr(usage_service.claude_rate_limit_events, "observed_body", lambda: ({}, None))
    return claude


def test_an_expired_login_that_cannot_refresh_needs_a_sign_in(claude) -> None:
    result = claude.read()

    assert result.needs_login is True
    # The probe's 401 used to replace this with "run `task claude:setup-token`",
    # which mints a token that cannot read usage.
    assert result.error == "Claude session expired. Sign in again."


def test_a_login_the_server_refreshed_does_not(claude) -> None:
    claude.refresh_status = 200
    claude.usage_status = {"renewed": 200}

    result = claude.read()

    assert result.meters and result.needs_login is False


def test_a_refreshed_login_that_is_rate_limited_does_not(claude) -> None:
    """The probe reads the stored token, already expired; its 401 says nothing
    about the login that was just renewed."""
    claude.refresh_status = 200
    claude.usage_status = {"renewed": 429}

    result = claude.read()

    assert result.needs_login is False
    assert "rate limited" in (result.error or "")


def test_an_expired_login_still_needs_one_while_backing_off(claude) -> None:
    now = datetime.now(tz=timezone.utc)
    claude.oauth = {**LOGIN, "expiresAt": (now - timedelta(hours=1)).timestamp() * 1000}
    backoff = {
        "rate_limited_until": (now + timedelta(hours=1)).isoformat(),
        "rate_limited_credential": credential_fingerprint(claude.oauth),
    }

    assert claude.read(backoff).needs_login is True
    claude.refresh_status = 200
    assert claude.read(backoff).needs_login is False


def test_a_login_without_the_usage_scope_needs_one(claude) -> None:
    claude.oauth = {**LOGIN, "scopes": ["user:inference"]}

    assert claude.read().needs_login is True


def test_a_rejected_setup_token_needs_one(claude) -> None:
    claude.oauth = SETUP_TOKEN

    result = claude.read()

    assert result.needs_login is True
    assert "claude:setup-token" in (result.error or "")


def test_a_setup_token_the_probe_can_read_with_does_not(claude) -> None:
    claude.oauth = SETUP_TOKEN
    claude.usage_status = {"setup": 403}
    claude.probe_status = {"setup": 200}

    result = claude.read()

    assert result.meters and result.needs_login is False


@pytest.mark.parametrize("oauth", [None, SETUP_TOKEN])
def test_an_unreadable_keychain_offers_no_sign_in(claude, oauth) -> None:
    """A new login would be stored where this process still cannot read it."""
    claude.oauth, claude.keychain = oauth, None

    assert claude.read().needs_login is False


def test_cached_meters_keep_the_flag_and_it_reaches_the_client(claude) -> None:
    cached = usage_service.ProviderUsage(
        provider="claude",
        logged_in=True,
        meters=[usage_service.UsageMeter("five_hour", "Session (5h)", 12, 100, "percent")],
    )
    resolved, _ = usage_service._resolve_provider_with_cache(
        claude.read(), {"claude": cached.as_dict()}
    )

    assert resolved.from_cache is True
    assert resolved.as_dict()["needs_login"] is True
