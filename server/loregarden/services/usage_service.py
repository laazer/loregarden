from __future__ import annotations

import json
import logging
import os
import platform
import re
import sqlite3
import subprocess
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from loregarden.config import settings
from loregarden.services import (
    claude_header_usage,
    claude_rate_limit_events,
    claude_session_usage,
    codex_usage,
)
from loregarden.services.cli_settings import resolve_effective_adapter, resolve_model_for_adapter
from loregarden.services.rates import rate
from loregarden.services.transcript_token_index import TranscriptRow, scan_tokens_by_model
from loregarden.services.usage_rate_limit import (
    credential_fingerprint,
    provider_label,
    rate_limit_backoff_error,
    rate_limit_state,
    rate_limit_until,
    retry_after_seconds,
)

logger = logging.getLogger(__name__)

USAGE_CACHE_FILENAME = "usage-cache.json"

WARNING_PERCENT = 80.0
CRITICAL_PERCENT = 90.0

CLAUDE_CLIENT_ID = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
CLAUDE_SCOPES = (
    "user:profile user:inference user:sessions:claude_code user:mcp_servers user:file_upload"
)
CLAUDE_USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
CLAUDE_REFRESH_URL = "https://platform.claude.com/v1/oauth/token"

CURSOR_USAGE_URL = "https://api2.cursor.sh/aiserver.v1.DashboardService/GetCurrentPeriodUsage"
CURSOR_PLAN_URL = "https://api2.cursor.sh/aiserver.v1.DashboardService/GetPlanInfo"
CURSOR_ACCESS_KEY = "cursorAuth/accessToken"


@dataclass
class UsageBreakdownItem:
    name: str
    amount: float
    unit: str
    #: `None` when nothing was counted: a share over a zero grand total is not
    #: 0% of the activity, there is no share to report. Never coerced to a
    #: number on the way out or on the way back from the cache.
    share_percent: float | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "amount": round(self.amount, 2),
            "unit": self.unit,
            "share_percent": (None if self.share_percent is None else round(self.share_percent, 1)),
        }


def _share_percent(amount: float, grand_total: float) -> float | None:
    """`amount` as a percentage of `grand_total`, or `None` when nothing was counted.

    `services.rates.rate` owns the zero-denominator guard; this scales its
    fraction to the percentage the breakdown reports. `places` is set well past
    the one place `as_dict` displays, so the rounding here is only the guard's
    and not a second truncation of a real share.
    """
    fraction = rate(amount, grand_total, places=10)
    return None if fraction is None else fraction * 100


def _cached_share(value: Any) -> float | None:
    """A cached `share_percent`, keeping not-applicable not-applicable.

    Absent and `null` are the same fact — the second is what the producer
    writes now, the first is every row cached before it did.
    """
    return None if value is None else float(value)


@dataclass
class UsageMeter:
    key: str
    label: str
    used: float
    limit: float | None
    unit: str
    percent_used: float | None = None
    resets_at: str | None = None
    status: str = "ok"

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "used": round(self.used, 2),
            "limit": round(self.limit, 2) if self.limit is not None else None,
            "unit": self.unit,
            "percent_used": round(self.percent_used, 1) if self.percent_used is not None else None,
            "resets_at": self.resets_at,
            "status": self.status,
        }


@dataclass
class ProviderUsage:
    provider: str
    plan: str | None = None
    logged_in: bool = False
    error: str | None = None
    meters: list[UsageMeter] = field(default_factory=list)
    breakdown: list[UsageBreakdownItem] = field(default_factory=list)
    from_cache: bool = False
    cached_at: str | None = None
    rate_limited_until: str | None = None
    rate_limit_streak: int | None = None
    # Which credential earned the backoff. A backoff belongs to the credential
    # the endpoint refused, so a fresh `claude /login` is tried at once instead
    # of waiting out a previous credential's (up to four-hour) penalty.
    rate_limited_credential: str | None = None
    # Which model this provider's adapter would run with right now, and whether
    # it is the adapter a run started now would actually use. Resolved locally
    # from the settings chain, so it is never served from the usage cache.
    configured_model: str | None = None
    active_adapter: bool = False
    # When the underlying reading was taken, for providers that report their own
    # freshness instead of being fetched live (Codex). Distinct from
    # ``cached_at``, which means "a live fetch failed, this is the last good one".
    observed_at: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "plan": self.plan,
            "logged_in": self.logged_in,
            "error": self.error,
            "meters": [m.as_dict() for m in self.meters],
            "breakdown": [b.as_dict() for b in self.breakdown],
            "from_cache": self.from_cache,
            "cached_at": self.cached_at,
            "configured_model": self.configured_model,
            "active_adapter": self.active_adapter,
            "observed_at": self.observed_at,
        }


def _meter_status(percent_used: float | None) -> str:
    if percent_used is None:
        return "ok"
    if percent_used >= CRITICAL_PERCENT:
        return "critical"
    if percent_used >= WARNING_PERCENT:
        return "warning"
    return "ok"


def _iso_from_epoch_ms(value: Any) -> str | None:
    number = _as_number(value)
    if number is None:
        return None
    seconds = number / 1000 if abs(number) >= 1e10 else number
    return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat()


def _iso_from_text(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).isoformat()
    except ValueError:
        return None


def _as_number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _cents_to_dollars(value: float) -> float:
    return value / 100.0


def _claude_home() -> Path:
    override = os.environ.get("CLAUDE_CONFIG_DIR", "").strip()
    return Path(override).expanduser() if override else Path.home() / ".claude"


def _read_claude_credentials_file() -> dict[str, Any] | None:
    path = _claude_home() / ".credentials.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning(
            "claude credentials file %s exists but could not be read; falling back "
            "to the Keychain item and the CLAUDE_CODE_OAUTH_TOKEN routes: %s",
            path,
            exc,
        )
        return None


def claude_oauth_token_file_path() -> Path:
    """Where a `claude setup-token` long-lived token can be cached locally.

    Loaded automatically on every run, so once saved here the token survives
    server restarts without needing to be exported into the shell each time.
    Gitignored via the repo-root ``data/`` rule.
    """
    return settings.repo_root / "data" / ".claude-oauth-token"


def _read_claude_oauth_token_file() -> str | None:
    path = claude_oauth_token_file_path()
    if not path.is_file():
        return None
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        logger.warning(
            "claude oauth token file %s exists but could not be read; treating the "
            "token as absent: %s",
            path,
            exc,
        )
        return None
    if not token:
        return None
    # A bearer token is a single ASCII run with no embedded whitespace. If the
    # file instead holds captured terminal output (e.g. `claude setup-token`'s
    # interactive UI redirected wholesale into the file — spinner frames,
    # prompts, line breaks), using it as-is crashes the HTTP client when it
    # tries to encode the Authorization header. Treat anything that doesn't
    # look like a bare token as absent rather than letting it blow up the request.
    if not token.isascii() or any(ch.isspace() for ch in token):
        logger.warning(
            "claude oauth token file %s doesn't look like a bare token "
            "(non-ASCII or whitespace found) — ignoring it. Regenerate with "
            "`claude setup-token`, copying only the printed token into the file.",
            path,
        )
        return None
    return token


def _read_claude_keychain_credentials() -> dict[str, Any] | None:
    if platform.system() != "Darwin":
        return None
    try:
        result = subprocess.run(
            ["security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if result.returncode != 0 or not result.stdout.strip():
            return None
        return json.loads(result.stdout)
    except (OSError, json.JSONDecodeError, subprocess.SubprocessError) as exc:
        logger.warning(
            "could not read the Claude Code Keychain credentials; falling back to "
            "the credentials file and CLAUDE_CODE_OAUTH_TOKEN routes: %s",
            exc,
        )
        return None


def _claude_keychain_item_exists() -> bool:
    """Check whether the Keychain item exists, without reading its value.

    Deliberately omits ``-w`` (or ``-g``) so the credential itself is never
    captured — this only inspects the item's presence via the exit code.
    """
    if platform.system() != "Darwin":
        return False
    try:
        result = subprocess.run(
            ["security", "find-generic-password", "-s", "Claude Code-credentials"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning(
            "could not check whether the Claude Code Keychain item exists; "
            "reporting it as absent: %s",
            exc,
        )
        return False


def _claude_oauth() -> dict[str, Any] | None:
    """The credential to read usage with: an interactive login before a setup token.

    A ``claude setup-token`` token (env var or cached file) is inference-scoped,
    and the usage endpoint refuses it — with 403, or with a 429 that never clears.
    It used to replace a working login's token, so a fresh ``claude /login`` could
    not fix usage. It is now only the last resort, returned bare so callers can
    tell it apart (no ``refreshToken``).
    """
    file_data = _read_claude_credentials_file()
    keychain_data = _read_claude_keychain_credentials()
    for data in (keychain_data, file_data):
        oauth = (data or {}).get("claudeAiOauth") or {}
        if oauth.get("accessToken"):
            return oauth
    env_token = (
        os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "").strip()
        or _read_claude_oauth_token_file()
        or ""
    )
    if env_token:
        return {"accessToken": env_token}
    return None


def _with_login_hint(error: str, oauth: dict[str, Any]) -> str:
    """Name the real fix when only the inference-scoped setup token is available.

    That token can never read usage, so "rate limited — backing off" alone sends
    the operator waiting for a limit that will not lift.
    """
    if str(oauth.get("refreshToken") or "").strip():
        return error
    return f"{error} Using the inference-only setup token: {_claude_login_diagnosis()}"


def _claude_login_diagnosis() -> str:
    """Error message for the no-usable-oauth case.

    Three distinct states, which need three different fixes:

    - The Keychain item reads fine but its ``accessToken``/``refreshToken`` are
      empty strings. That's a logged-out session, and only ``claude /login``
      repopulates it.
    - The item exists but can't be read. macOS Keychain ACLs require GUI
      interaction to release a password's value, and a backgrounded process
      gets a silent denial instead of a prompt
      (https://github.com/anthropics/claude-code/issues/9403,
      https://github.com/anthropics/claude-code/issues/44089).
    - No item at all: never logged in.

    Note that ``claude setup-token`` is *not* a fix for any of them where usage
    is concerned. That token is inference-scoped, and this endpoint answers
    ``403 OAuth token does not meet scope requirement user:profile``. The
    session-key route in ``claude_session_usage`` is the working fallback.
    """
    keychain = _read_claude_keychain_credentials()
    if keychain is not None:
        oauth = keychain.get("claudeAiOauth") or {}
        if not str(oauth.get("accessToken") or "").strip():
            return "Claude Code session is logged out — run `claude /login`."
    if _claude_keychain_item_exists():
        return "Keychain unreadable by this process (not a login issue) — see AGENTS.md."
    return "Not logged in. Run `claude` to authenticate."


def _claude_plan_label(oauth: dict[str, Any]) -> str | None:
    subscription = str(oauth.get("subscriptionType") or "").strip()
    if not subscription:
        return None
    tier = str(oauth.get("rateLimitTier") or "").strip()
    label = subscription.replace("_", " ").title()
    if tier:
        match = re.search(r"(\d+x)", tier, re.I)
        if match:
            label = f"{label} {match.group(1)}"
    return label


def _refresh_claude_token(oauth: dict[str, Any], client: httpx.Client) -> dict[str, Any]:
    refresh_token = str(oauth.get("refreshToken") or "").strip()
    if not refresh_token:
        return oauth
    response = client.post(
        CLAUDE_REFRESH_URL,
        json={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": CLAUDE_CLIENT_ID,
            "scope": CLAUDE_SCOPES,
        },
        timeout=15,
    )
    if response.status_code >= 400:
        return oauth
    payload = response.json()
    access = str(payload.get("access_token") or "").strip()
    if not access:
        return oauth
    updated = {**oauth, "accessToken": access}
    if payload.get("refresh_token"):
        updated["refreshToken"] = payload["refresh_token"]
    if payload.get("expires_in") is not None:
        updated["expiresAt"] = (
            datetime.now(tz=timezone.utc).timestamp() * 1000 + float(payload["expires_in"]) * 1000
        )
    return updated


def _append_claude_window(
    body: dict[str, Any],
    key: str,
    label: str,
    meters: list[UsageMeter],
) -> None:
    window = body.get(key)
    if not isinstance(window, dict):
        return
    used = _as_number(window.get("utilization"))
    if used is None:
        return
    meters.append(
        UsageMeter(
            key=key,
            label=label,
            used=used,
            limit=100.0,
            unit="percent",
            percent_used=used,
            resets_at=_iso_from_text(window.get("resets_at"))
            or _iso_from_epoch_ms(window.get("resets_at")),
            status=_meter_status(used),
        )
    )


def _append_claude_scoped_limit(
    limits: Any,
    model_name: str,
    label: str,
    meters: list[UsageMeter],
) -> None:
    if not isinstance(limits, list):
        return
    for entry in limits:
        if not isinstance(entry, dict):
            continue
        scope = entry.get("scope") if isinstance(entry.get("scope"), dict) else {}
        model = scope.get("model") if isinstance(scope.get("model"), dict) else {}
        if entry.get("kind") != "weekly_scoped":
            continue
        if model.get("display_name") != model_name:
            continue
        used = _as_number(entry.get("percent"))
        if used is None:
            continue
        meters.append(
            UsageMeter(
                key=f"scoped_{model_name.lower()}",
                label=label,
                used=used,
                limit=100.0,
                unit="percent",
                percent_used=used,
                resets_at=_iso_from_text(entry.get("resets_at"))
                or _iso_from_epoch_ms(entry.get("resets_at")),
                status=_meter_status(used),
            )
        )
        return


def _append_claude_extra_usage(body: dict[str, Any], meters: list[UsageMeter]) -> None:
    extra = body.get("extra_usage")
    if not isinstance(extra, dict) or extra.get("is_enabled") is not True:
        return
    used_cents = _as_number(extra.get("used_credits"))
    if used_cents is None:
        return
    used = _cents_to_dollars(used_cents)
    limit_cents = _as_number(extra.get("monthly_limit"))
    if limit_cents and limit_cents > 0:
        limit = _cents_to_dollars(limit_cents)
        percent = used / limit * 100 if limit > 0 else None
        meters.append(
            UsageMeter(
                key="extra_usage",
                label="Extra usage",
                used=used,
                limit=limit,
                unit="dollars",
                percent_used=percent,
                status=_meter_status(percent),
            )
        )
    elif used > 0:
        meters.append(
            UsageMeter(
                key="extra_usage",
                label="Extra usage",
                used=used,
                limit=None,
                unit="dollars",
            )
        )


def _row_timestamp(row: dict[str, Any]) -> float | None:
    """Epoch seconds for a transcript row, from either timestamp encoding.

    Claude Code writes ISO-8601 strings (``2026-08-01T23:36:06.309Z``); numeric
    epochs only show up in older/other writers. Reading it as a number alone
    silently disabled the ``days_back`` window entirely.
    """
    raw = row.get("timestamp")
    parsed = _parse_iso_timestamp(raw)
    if parsed is not None:
        return parsed.timestamp()
    number = _as_number(raw)
    if number is None:
        return None
    return number / 1000 if abs(number) >= 1e10 else number


def _row_usage(row: dict[str, Any]) -> dict[str, Any] | None:
    """Token counts for a transcript row.

    Claude Code nests these under ``message.usage`` (the raw Anthropic API
    response envelope); a top-level ``usage`` is accepted too so other writers
    and older transcripts still count.
    """
    message = row.get("message")
    if isinstance(message, dict) and isinstance(message.get("usage"), dict):
        return message["usage"]
    usage = row.get("usage")
    return usage if isinstance(usage, dict) else None


def _row_model(row: dict[str, Any]) -> str:
    """Model name for a transcript row, top-level first then the message body."""
    message = row.get("message")
    nested = message.get("model") if isinstance(message, dict) else None
    model = row.get("model") or nested
    return str(model or "unknown").strip() or "unknown"


def _transcript_row(line: str) -> TranscriptRow | None:
    """One transcript line as an accounted row, or ``None`` if it spends nothing."""
    if '"usage"' not in line:
        return None
    try:
        row = json.loads(line)
    except json.JSONDecodeError:
        # silent-ok: one half-flushed JSONL row out of millions; every
        # other row in the transcript is still counted
        return None
    # A transcript row is a foreign payload written by another tool, and a line
    # that is not an object is not ours to model.
    if not isinstance(row, dict):  # py-org: allow-isinstance
        return None
    usage = _row_usage(row)
    if usage is None:
        return None
    tokens = (
        (_as_number(usage.get("input_tokens")) or 0)
        + (_as_number(usage.get("output_tokens")) or 0)
        + (_as_number(usage.get("cache_read_input_tokens")) or 0)
        + (_as_number(usage.get("cache_creation_input_tokens")) or 0)
    )
    if tokens <= 0:
        return None
    return TranscriptRow(
        timestamp=_row_timestamp(row),
        model=_row_model(row),
        tokens=tokens,
    )


def _scan_claude_logs(days_back: int = 7) -> list[UsageBreakdownItem]:
    """Per-model token breakdown from the local Claude Code transcripts.

    The walk is incremental (see ``transcript_token_index``), so a poll costs the
    bytes appended since the last one rather than the whole in-window history.
    """
    totals = scan_tokens_by_model(
        _claude_home() / "projects",
        days_back=days_back,
        read_row=_transcript_row,
    )
    if not totals:
        return []
    grand_total = sum(totals.values())
    items = [
        UsageBreakdownItem(
            name=name,
            amount=amount,
            unit="tokens",
            share_percent=_share_percent(amount, grand_total),
        )
        for name, amount in totals.items()
    ]
    items.sort(key=lambda item: item.amount, reverse=True)
    return items[:8]


def _parse_iso_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _format_usage_http_error(
    provider: str, response: httpx.Response, *, has_refresh_token: bool = True
) -> str:
    label = provider_label(provider)
    if response.status_code == 401:
        if provider == "claude" and not has_refresh_token:
            # A bare access token (CLAUDE_CODE_OAUTH_TOKEN / cached token file)
            # has no refresh token, so it can't silently renew — and re-running
            # `claude` to log in again does nothing for it, since it's a
            # separate credential from the interactive session's OAuth login.
            return "Cached token rejected or expired — run `task claude:setup-token` to refresh it."
        return f"{label} session expired — run `claude` to re-authenticate."
    if response.status_code == 403:
        if provider == "claude" and not has_refresh_token:
            # `claude setup-token` tokens are documented as scoped to inference
            # only — that's enough for Baxter/CLI-adapter calls but apparently
            # not for this usage-limits endpoint, which needs the broader scopes
            # (user:profile etc.) that only an interactive `/login` session gets.
            # Regenerating the token won't change its scope, so don't suggest that.
            return (
                "This token is scoped to inference only — can't read live usage limits (HTTP 403)."
            )
        return f"{label} usage request failed (HTTP {response.status_code})."
    if response.status_code == 429:
        detail = ""
        try:
            body = response.json()
            error = body.get("error") if isinstance(body, dict) else None
            if isinstance(error, dict):
                detail = str(error.get("message") or error.get("type") or "").strip()
        except (json.JSONDecodeError, ValueError):
            # silent-ok: the body only decorates the message; the rate-limit error and
            # its Retry-After hint are returned to the user either way
            detail = ""
        retry = retry_after_seconds(response)
        parts = [f"{label} usage API rate limited"]
        if detail:
            parts.append(f"({detail})")
        if retry is not None:
            parts.append(f"— retry in ~{retry // 60 or 1} min")
        return " ".join(parts)
    return f"{label} usage request failed (HTTP {response.status_code})."


def _claude_usage_request(client: httpx.Client, access_token: str) -> httpx.Response:
    return client.get(
        CLAUDE_USAGE_URL,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "anthropic-beta": "oauth-2025-04-20",
            "User-Agent": "loregarden/0.1",
        },
        timeout=10,
    )


def _fetch_claude_usage_oauth(
    client: httpx.Client,
    cache_entry: dict[str, Any] | None = None,
) -> ProviderUsage:
    oauth = _claude_oauth()
    if not oauth or not str(oauth.get("accessToken") or "").strip():
        return ProviderUsage(
            provider="claude",
            logged_in=False,
            error=_claude_login_diagnosis(),
            # The breakdown comes from local transcripts, not the API, so it is
            # still available with no credential at all — every other failure
            # branch includes it and this one should too.
            breakdown=_scan_claude_logs(),
        )

    scopes = oauth.get("scopes")
    if isinstance(scopes, list) and scopes and "user:profile" not in scopes:
        return ProviderUsage(
            provider="claude",
            plan=_claude_plan_label(oauth),
            logged_in=True,
            error="Re-login with `claude` to read live usage limits.",
            breakdown=_scan_claude_logs(),
        )

    credential = credential_fingerprint(oauth)
    backoff = rate_limit_state(cache_entry, credential)
    access_token = str(oauth.get("accessToken") or "").strip()
    expires_at = _as_number(oauth.get("expiresAt"))
    if (
        expires_at is not None
        and expires_at <= datetime.now(tz=timezone.utc).timestamp() * 1000 + 300_000
    ):
        oauth = _refresh_claude_token(oauth, client)
        access_token = str(oauth.get("accessToken") or "").strip()

    backoff_until = backoff.active_until()
    if backoff_until:
        return ProviderUsage(
            provider="claude",
            plan=_claude_plan_label(oauth),
            logged_in=True,
            error=_with_login_hint(rate_limit_backoff_error("claude", backoff_until), oauth),
            breakdown=_scan_claude_logs(),
            rate_limited_until=backoff_until.isoformat(),
            rate_limited_credential=credential,
        )

    response = _claude_usage_request(client, access_token)
    if response.status_code == 401 and str(oauth.get("refreshToken") or "").strip():
        refreshed = _refresh_claude_token(oauth, client)
        refreshed_token = str(refreshed.get("accessToken") or "").strip()
        if refreshed_token and refreshed_token != access_token:
            oauth = refreshed
            access_token = refreshed_token
            response = _claude_usage_request(client, access_token)

    if response.status_code >= 400:
        rate_limited_until = None
        rate_limit_streak = None
        if response.status_code == 429:
            prior_streak = backoff.rate_limit_streak
            rate_limit_streak = prior_streak + 1
            rate_limited_until = rate_limit_until(response, prior_streak)
        return ProviderUsage(
            provider="claude",
            plan=_claude_plan_label(oauth),
            logged_in=True,
            error=_with_login_hint(
                _format_usage_http_error(
                    "claude",
                    response,
                    has_refresh_token=bool(str(oauth.get("refreshToken") or "").strip()),
                ),
                oauth,
            ),
            breakdown=_scan_claude_logs(),
            rate_limited_until=rate_limited_until,
            rate_limit_streak=rate_limit_streak,
            rate_limited_credential=credential if rate_limited_until else None,
        )

    return ProviderUsage(
        provider="claude",
        plan=_claude_plan_label(oauth),
        logged_in=True,
        meters=_claude_meters_from_body(response.json()),
        breakdown=_scan_claude_logs(),
    )


def _claude_meters_from_body(body: Any) -> list[UsageMeter]:
    """Build meters from a Claude usage payload.

    Shared by both routes: the OAuth endpoint and claude.ai return the same
    shape, so neither gets its own parser to drift.
    """
    if not isinstance(body, dict):
        return []
    meters: list[UsageMeter] = []
    _append_claude_window(body, "five_hour", "Session (5h)", meters)
    _append_claude_window(body, "seven_day", "Weekly", meters)
    _append_claude_window(body, "seven_day_sonnet", "Sonnet weekly", meters)
    _append_claude_scoped_limit(body.get("limits"), "Fable", "Fable weekly", meters)
    _append_claude_extra_usage(body, meters)
    return meters


def _claude_usage_from_session_key(
    client: httpx.Client,
    oauth_result: ProviderUsage,
) -> ProviderUsage | None:
    """Second attempt at live meters, over the claude.ai session cookie.

    Returns None when the route isn't configured, leaving the OAuth result (and
    its error) untouched. When it *is* configured but fails, the session-key
    error is surfaced instead: a user who deliberately set this up needs to see
    why it isn't working, and it's the more actionable of the two messages.

    Rate-limit bookkeeping is carried over from the OAuth attempt either way, so
    backing off the Anthropic endpoint isn't reset by succeeding here.
    """
    try:
        body = claude_session_usage.fetch_usage_body(client)
    except claude_session_usage.SessionUsageUnavailable as exc:
        return ProviderUsage(
            provider="claude",
            plan=oauth_result.plan,
            logged_in=oauth_result.logged_in,
            error=exc.message,
            breakdown=oauth_result.breakdown or _scan_claude_logs(),
            rate_limited_until=oauth_result.rate_limited_until,
            rate_limit_streak=oauth_result.rate_limit_streak,
            rate_limited_credential=oauth_result.rate_limited_credential,
        )
    except httpx.HTTPError as exc:
        logger.warning(
            "claude.ai session-key usage request failed; keeping the OAuth result: %s",
            exc,
        )
        return None

    if body is None:
        return None

    meters = _claude_meters_from_body(body)
    if not meters:
        return None

    return ProviderUsage(
        provider="claude",
        plan=oauth_result.plan,
        # The cookie is itself proof of a logged-in account, even when no OAuth
        # credential was usable.
        logged_in=True,
        meters=meters,
        breakdown=oauth_result.breakdown or _scan_claude_logs(),
        rate_limited_until=oauth_result.rate_limited_until,
        rate_limit_streak=oauth_result.rate_limit_streak,
        rate_limited_credential=oauth_result.rate_limited_credential,
    )


def _claude_usage_from_headers(
    client: httpx.Client,
    oauth_result: ProviderUsage,
) -> ProviderUsage | None:
    """Second attempt at live meters: the rate-limit headers of a one-token call.

    Works with the inference-scoped setup token the OAuth route refuses. Returns
    None with no credential at all, leaving the OAuth result's login diagnosis
    in place. A failed probe returns its own error, since once a token exists
    the probe's failure is the actionable one. Rate-limit bookkeeping is carried
    over from the OAuth attempt, as in the session-key route.
    """
    oauth = _claude_oauth()
    access_token = str((oauth or {}).get("accessToken") or "").strip()
    if not access_token:
        return None
    carried = {
        "provider": "claude",
        "plan": oauth_result.plan,
        "logged_in": True,
        "breakdown": oauth_result.breakdown or _scan_claude_logs(),
        "rate_limited_until": oauth_result.rate_limited_until,
        "rate_limit_streak": oauth_result.rate_limit_streak,
        "rate_limited_credential": oauth_result.rate_limited_credential,
    }
    try:
        body = claude_header_usage.fetch_usage_body(client, access_token)
    except claude_header_usage.HeaderUsageUnavailable as exc:
        return ProviderUsage(**carried, error=exc.message)
    return ProviderUsage(**carried, meters=_claude_meters_from_body(body))


def _fetch_claude_usage(
    client: httpx.Client,
    cache_entry: dict[str, Any] | None = None,
) -> ProviderUsage:
    """Live Claude usage: OAuth, then the header probe, then the session key.

    The OAuth route is tried first because it's the official one. It can fail
    with no usable credential at all, or succeed at the HTTP level yet yield no
    meters if the payload shape moves — both are treated as "no live data" and
    hand off to the fallbacks. The header probe comes before the session key
    because it needs only the credential the OAuth route already read.
    """
    oauth_result = _fetch_claude_usage_oauth(client, cache_entry)
    if oauth_result.meters:
        return oauth_result
    header_result = _claude_usage_from_headers(client, oauth_result)
    if header_result is not None and header_result.meters:
        return header_result
    fallback = header_result or oauth_result
    live = _claude_usage_from_session_key(client, fallback) or fallback
    return live if live.meters else _claude_usage_from_run_events(live)


def _claude_usage_from_run_events(live: ProviderUsage) -> ProviderUsage:
    """Last resort: the limits our own runs' ``rate_limit_event`` lines reported.

    Keeps the live routes' error beside the meters, and stamps ``observed_at``
    so the modal says how old the reading is.
    """
    body, observed_at = claude_rate_limit_events.observed_body()
    meters = _claude_meters_from_body(body)
    if not meters:
        return live
    return replace(live, meters=meters, observed_at=observed_at)


def _cursor_state_db() -> Path:
    home = Path.home()
    if platform.system() == "Darwin":
        return home / "Library/Application Support/Cursor/User/globalStorage/state.vscdb"
    if platform.system() == "Windows":
        appdata = os.environ.get("APPDATA", "")
        return Path(appdata) / "Cursor/User/globalStorage/state.vscdb"
    return home / ".config/Cursor/User/globalStorage/state.vscdb"


def _read_cursor_access_token() -> str | None:
    from loregarden.services.cursor_cli_auth import read_cursor_ide_access_token

    return read_cursor_ide_access_token()


def _cursor_connect_post(client: httpx.Client, url: str, token: str) -> httpx.Response:
    return client.post(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "User-Agent": "loregarden/0.1",
        },
        json={},
        timeout=15,
    )


def _append_cursor_percent_meter(
    meters: list[UsageMeter],
    key: str,
    label: str,
    value: Any,
    resets_at: str | None,
) -> None:
    used = _as_number(value)
    if used is None:
        return
    meters.append(
        UsageMeter(
            key=key,
            label=label,
            used=used,
            limit=100.0,
            unit="percent",
            percent_used=used,
            resets_at=resets_at,
            status=_meter_status(used),
        )
    )


def _append_cursor_dollar_meter(
    meters: list[UsageMeter],
    key: str,
    label: str,
    used_cents: float,
    limit_cents: float,
    resets_at: str | None,
) -> None:
    used = _cents_to_dollars(used_cents)
    limit = _cents_to_dollars(limit_cents)
    percent = used / limit * 100 if limit > 0 else None
    meters.append(
        UsageMeter(
            key=key,
            label=label,
            used=used,
            limit=limit,
            unit="dollars",
            percent_used=percent,
            resets_at=resets_at,
            status=_meter_status(percent),
        )
    )


def _scan_cursor_activity(days_back: int = 7) -> list[UsageBreakdownItem]:
    db_path = Path.home() / ".cursor/ai-tracking/ai-code-tracking.db"
    if not db_path.is_file():
        return []
    since_ms = int((datetime.now(tz=timezone.utc).timestamp() - days_back * 86400) * 1000)
    totals: dict[str, int] = {}
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            rows = conn.execute(
                """
                SELECT COALESCE(NULLIF(model, ''), NULLIF(source, ''), 'unknown') AS name,
                       COUNT(*) AS events
                FROM ai_code_hashes
                WHERE createdAt >= ?
                GROUP BY name
                ORDER BY events DESC
                LIMIT 12
                """,
                (since_ms,),
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning(
            "cursor usage database %s could not be read; the Cursor activity "
            "breakdown will be empty: %s",
            db_path,
            exc,
        )
        return []
    for name, count in rows:
        totals[str(name)] = int(count)
    if not totals:
        return []
    grand_total = sum(totals.values())
    return [
        UsageBreakdownItem(
            name=name,
            amount=float(count),
            unit="events",
            share_percent=_share_percent(count, grand_total),
        )
        for name, count in sorted(totals.items(), key=lambda item: item[1], reverse=True)
    ][:8]


def _cursor_usage_http_error(
    usage_response: httpx.Response, cache_entry: dict[str, Any] | None
) -> ProviderUsage:
    rate_limited_until = None
    rate_limit_streak = None
    if usage_response.status_code == 429:
        prior_streak = rate_limit_state(cache_entry).rate_limit_streak
        rate_limit_streak = prior_streak + 1
        rate_limited_until = rate_limit_until(usage_response, prior_streak)
    return ProviderUsage(
        provider="cursor",
        logged_in=True,
        error=_format_usage_http_error("cursor", usage_response),
        breakdown=_scan_cursor_activity(),
        rate_limited_until=rate_limited_until,
        rate_limit_streak=rate_limit_streak,
    )


def _fetch_cursor_usage(
    client: httpx.Client,
    cache_entry: dict[str, Any] | None = None,
) -> ProviderUsage:
    token = _read_cursor_access_token()
    if not token:
        return ProviderUsage(
            provider="cursor",
            logged_in=False,
            error="Not logged in to Cursor.",
        )

    backoff_until = rate_limit_state(cache_entry).active_until()
    if backoff_until:
        plan_name = cache_entry.get("plan") if cache_entry else None
        return ProviderUsage(
            provider="cursor",
            plan=plan_name if isinstance(plan_name, str) else None,
            logged_in=True,
            error=rate_limit_backoff_error("cursor", backoff_until),
            breakdown=_scan_cursor_activity(),
            rate_limited_until=backoff_until.isoformat(),
        )

    usage_response = _cursor_connect_post(client, CURSOR_USAGE_URL, token)
    plan_response = _cursor_connect_post(client, CURSOR_PLAN_URL, token)
    if usage_response.status_code >= 400:
        return _cursor_usage_http_error(usage_response, cache_entry)

    usage_body = usage_response.json()
    plan_body = plan_response.json() if plan_response.status_code < 400 else {}
    plan_name = None
    if isinstance(plan_body, dict):
        plan_name = (
            str(
                plan_body.get("planName")
                or plan_body.get("plan")
                or (
                    plan_body.get("membershipType")
                    if isinstance(plan_body.get("membershipType"), str)
                    else ""
                )
                or ""
            ).strip()
            or None
        )

    if usage_body.get("enabled") is False:
        return ProviderUsage(
            provider="cursor",
            plan=plan_name,
            logged_in=True,
            error="No active Cursor subscription.",
            breakdown=_scan_cursor_activity(),
        )

    plan_usage = usage_body.get("planUsage")
    if not isinstance(plan_usage, dict):
        return ProviderUsage(
            provider="cursor",
            plan=plan_name,
            logged_in=True,
            error="Cursor usage data unavailable.",
            breakdown=_scan_cursor_activity(),
        )

    cycle_end = _iso_from_epoch_ms(usage_body.get("billingCycleEnd"))
    meters: list[UsageMeter] = []

    limit_cents = _as_number(plan_usage.get("limit"))
    remaining_cents = _as_number(plan_usage.get("remaining"))
    total_spend_cents = _as_number(plan_usage.get("totalSpend"))
    if total_spend_cents is None and limit_cents is not None and remaining_cents is not None:
        total_spend_cents = max(0.0, limit_cents - remaining_cents)

    total_percent = _as_number(plan_usage.get("totalPercentUsed"))
    if total_percent is None and limit_cents and total_spend_cents is not None and limit_cents > 0:
        total_percent = total_spend_cents / limit_cents * 100

    normalized_plan = (plan_name or "").lower()
    spend_limit = usage_body.get("spendLimitUsage")
    pooled_limit = (
        _as_number(spend_limit.get("pooledLimit")) if isinstance(spend_limit, dict) else None
    )
    is_team = normalized_plan == "team" or (pooled_limit or 0) > 0

    if is_team and limit_cents and total_spend_cents is not None:
        _append_cursor_dollar_meter(
            meters, "total", "Total usage", total_spend_cents, limit_cents, cycle_end
        )
    elif total_percent is not None:
        _append_cursor_percent_meter(meters, "total", "Total usage", total_percent, cycle_end)
    elif limit_cents and total_spend_cents is not None:
        _append_cursor_dollar_meter(
            meters, "total", "Total usage", total_spend_cents, limit_cents, cycle_end
        )

    _append_cursor_percent_meter(
        meters, "auto", "Auto usage", plan_usage.get("autoPercentUsed"), cycle_end
    )
    _append_cursor_percent_meter(
        meters, "api", "API usage", plan_usage.get("apiPercentUsed"), cycle_end
    )

    if isinstance(spend_limit, dict):
        on_demand_limit = _as_number(spend_limit.get("individualLimit")) or _as_number(
            spend_limit.get("pooledLimit")
        )
        on_demand_remaining = _as_number(spend_limit.get("individualRemaining")) or _as_number(
            spend_limit.get("pooledRemaining")
        )
        if on_demand_limit and on_demand_limit > 0 and on_demand_remaining is not None:
            spent = max(0.0, on_demand_limit - on_demand_remaining)
            _append_cursor_dollar_meter(
                meters, "on_demand", "On-demand", spent, on_demand_limit, cycle_end
            )

    return ProviderUsage(
        provider="cursor",
        plan=plan_name,
        logged_in=True,
        meters=meters,
        breakdown=_scan_cursor_activity(),
    )


def _fetch_codex_usage(
    client: httpx.Client,
    cache_entry: dict[str, Any] | None = None,
) -> ProviderUsage:
    """Codex usage: live ChatGPT meters, local activity breakdown.

    Implementation lives in ``codex_provider_usage`` so this module stays under
    the size gate; this wrapper keeps the call site next to the other providers.
    """
    from loregarden.services.codex_provider_usage import fetch_codex_provider

    return fetch_codex_provider(client, cache_entry)


def _usage_cache_path() -> Path:
    return settings.repo_root / "data" / USAGE_CACHE_FILENAME


def _read_usage_cache() -> dict[str, dict[str, Any]]:
    path = _usage_cache_path()
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning(
            "usage cache %s exists but could not be read; cached meters and "
            "rate-limit backoff state are lost for this poll: %s",
            path,
            exc,
        )
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for key, value in raw.items():
        if isinstance(key, str) and isinstance(value, dict):
            out[key] = value
    return out


def _write_usage_cache(cache: dict[str, dict[str, Any]]) -> None:
    path = _usage_cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, indent=2) + "\n", encoding="utf-8")


def _meters_from_cache(rows: Any) -> list[UsageMeter]:
    if not isinstance(rows, list):
        return []
    meters: list[UsageMeter] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        meters.append(
            UsageMeter(
                key=str(row.get("key") or ""),
                label=str(row.get("label") or ""),
                used=float(row.get("used") or 0),
                limit=float(row["limit"]) if row.get("limit") is not None else None,
                unit=str(row.get("unit") or ""),
                percent_used=float(row["percent_used"])
                if row.get("percent_used") is not None
                else None,
                resets_at=row.get("resets_at"),
                status=str(row.get("status") or "ok"),
            )
        )
    return meters


def _breakdown_from_cache(rows: Any) -> list[UsageBreakdownItem]:
    if not isinstance(rows, list):
        return []
    items: list[UsageBreakdownItem] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        items.append(
            UsageBreakdownItem(
                name=str(row.get("name") or ""),
                amount=float(row.get("amount") or 0),
                unit=str(row.get("unit") or ""),
                # Not `or 0`: a null written by the producer above, or a row
                # cached before this change carried the key at all, is
                # not-applicable. Coercing it here would reintroduce the
                # defect one layer down, after the fix.
                share_percent=_cached_share(row.get("share_percent")),
            )
        )
    return items


def _provider_from_cache_entry(data: dict[str, Any]) -> ProviderUsage:
    return ProviderUsage(
        provider=str(data.get("provider") or ""),
        plan=data.get("plan"),
        logged_in=bool(data.get("logged_in")),
        error=None,
        meters=_meters_from_cache(data.get("meters")),
        breakdown=_breakdown_from_cache(data.get("breakdown")),
        cached_at=data.get("cached_at"),
    )


def _resolve_provider_with_cache(
    provider: ProviderUsage,
    cache: dict[str, dict[str, Any]],
) -> tuple[ProviderUsage, dict[str, dict[str, Any]] | None]:
    # An error-free result carrying no meters means the payload shape moved, not
    # that usage is genuinely zero. Caching it would overwrite the last good
    # readings with nothing; fall through and keep serving those instead.
    if provider.error is None and provider.meters:
        cached_at = datetime.now(tz=timezone.utc).isoformat()
        return (
            ProviderUsage(
                provider=provider.provider,
                plan=provider.plan,
                logged_in=provider.logged_in,
                error=None,
                meters=provider.meters,
                breakdown=provider.breakdown,
                from_cache=False,
                cached_at=cached_at,
                # Keep the reading's own age (Codex local fallback) so a stale
                # transcript isn't re-stamped as "just fetched" by the cache write.
                observed_at=provider.observed_at,
            ),
            {**provider.as_dict(), "cached_at": cached_at},
        )

    if not provider.logged_in:
        return provider, None

    cached_entry = cache.get(provider.provider)
    if not cached_entry:
        return provider, None

    cached_provider = _provider_from_cache_entry(cached_entry)
    if not cached_provider.meters:
        return provider, None

    return (
        ProviderUsage(
            provider=provider.provider,
            plan=provider.plan or cached_provider.plan,
            logged_in=provider.logged_in,
            error=provider.error,
            meters=cached_provider.meters,
            breakdown=provider.breakdown or cached_provider.breakdown,
            from_cache=True,
            cached_at=cached_provider.cached_at,
        ),
        None,
    )


def _merge_cache_entry(
    provider: ProviderUsage,
    cache_entry: dict[str, dict[str, Any]] | None,
) -> dict[str, Any]:
    merged: dict[str, Any] = dict(cache_entry or {})
    merged["provider"] = provider.provider
    if provider.rate_limited_until:
        merged["rate_limited_until"] = provider.rate_limited_until
        if provider.rate_limit_streak is not None:
            merged["rate_limit_streak"] = provider.rate_limit_streak
        if provider.rate_limited_credential is not None:
            merged["rate_limited_credential"] = provider.rate_limited_credential
    elif provider.error is None:
        merged.pop("rate_limited_until", None)
        merged.pop("rate_limit_streak", None)
        merged.pop("rate_limited_credential", None)
    return merged


STALE_READING_HOURS = 24


def _as_utc(value: str | None) -> datetime | None:
    parsed = _parse_iso_timestamp(value)
    if parsed is None:
        return None
    return (
        parsed.replace(tzinfo=timezone.utc)
        if parsed.tzinfo is None
        else parsed.astimezone(timezone.utc)
    )


def _readable_timestamp(value: str | None) -> str:
    parsed = _as_utc(value)
    return parsed.strftime("%Y-%m-%d %H:%M UTC") if parsed else "an unknown time ago"


def _reading_is_stale(observed_at: str | None) -> bool:
    parsed = _as_utc(observed_at)
    if parsed is None:
        return False
    age = datetime.now(tz=timezone.utc) - parsed
    return age > timedelta(hours=STALE_READING_HOURS)


def _apply_configured_model(provider: ProviderUsage, active_adapter: str) -> None:
    """Stamp the locally-resolved model pin onto a provider result.

    Applied after cache resolution so a cached reading never carries a stale
    model: the pin comes from the settings chain, not from the usage API.
    When Codex has no pin, fall back to the model named in the newest local
    transcript so the modal matches what the last run actually used.
    """
    pinned = resolve_model_for_adapter(provider.provider, None) or None
    if not pinned and provider.provider == "codex":
        pinned = codex_usage.recent_model()
    provider.configured_model = pinned
    provider.active_adapter = provider.provider == active_adapter


def _meter_warnings(provider: ProviderUsage) -> list[str]:
    thresholds = {"warning": WARNING_PERCENT, "critical": CRITICAL_PERCENT}
    return [
        f"{provider.provider.title()} {meter.label} is above {thresholds[meter.status]:.0f}%"
        for meter in provider.meters
        if meter.status in thresholds
    ]


def _freshness_warning(provider: ProviderUsage) -> str | None:
    if provider.from_cache and provider.cached_at:
        return (
            f"{provider.provider.title()}: live usage unavailable — "
            f"showing cached data from {_readable_timestamp(provider.cached_at)}"
        )
    if provider.error and provider.logged_in:
        return f"{provider.provider.title()}: {provider.error}"
    if _reading_is_stale(provider.observed_at):
        return (
            f"{provider.provider.title()}: last recorded "
            f"{_readable_timestamp(provider.observed_at)} — it only updates when it runs."
        )
    return None


def _snapshot_warnings(providers: list[ProviderUsage]) -> tuple[list[str], bool]:
    warnings: list[str] = []
    near_limit = False
    for provider in providers:
        meter_warnings = _meter_warnings(provider)
        near_limit = near_limit or bool(meter_warnings)
        warnings.extend(meter_warnings)
        freshness = _freshness_warning(provider)
        if freshness:
            warnings.append(freshness)
    return warnings, near_limit


def get_usage_snapshot() -> dict[str, Any]:
    cache = _read_usage_cache()
    with httpx.Client() as client:
        providers = [
            _fetch_claude_usage(client, cache.get("claude")),
            _fetch_cursor_usage(client, cache.get("cursor")),
            _fetch_codex_usage(client, cache.get("codex")),
        ]

    active_adapter = resolve_effective_adapter(workspace=None)

    updated_cache = dict(cache)
    resolved_providers: list[ProviderUsage] = []
    for provider in providers:
        resolved, cache_entry = _resolve_provider_with_cache(provider, cache)
        resolved_providers.append(resolved)
        if cache_entry is not None:
            updated_cache[provider.provider] = _merge_cache_entry(provider, cache_entry)
        elif provider.rate_limited_until:
            updated_cache[provider.provider] = _merge_cache_entry(
                provider, updated_cache.get(provider.provider)
            )

    if updated_cache != cache:
        _write_usage_cache(updated_cache)

    for provider in resolved_providers:
        _apply_configured_model(provider, active_adapter)

    warnings, near_limit = _snapshot_warnings(resolved_providers)

    return {
        "providers": [provider.as_dict() for provider in resolved_providers],
        "near_limit": near_limit,
        "warnings": warnings,
        "fetched_at": datetime.now(tz=timezone.utc).isoformat(),
    }


def snapshot_from_stored_cache() -> dict[str, Any] | None:
    """A snapshot rebuilt from the on-disk cache, or ``None`` if it holds nothing.

    Answers the first poll after a restart so a page load never waits on the
    providers. Every provider is stamped ``from_cache`` and ``fetched_at`` is the
    newest reading's own timestamp, so the UI reports the real age of the numbers
    instead of "just now".
    """
    cache = _read_usage_cache()
    entries = [cache[name] for name in ("claude", "cursor", "codex") if cache.get(name)]
    providers = [
        provider for provider in map(_provider_from_cache_entry, entries) if provider.meters
    ]
    if not providers:
        return None
    active_adapter = resolve_effective_adapter(workspace=None)
    for provider in providers:
        provider.from_cache = True
        _apply_configured_model(provider, active_adapter)
    warnings, near_limit = _snapshot_warnings(providers)
    newest = max((provider.cached_at for provider in providers if provider.cached_at), default=None)
    return {
        "providers": [provider.as_dict() for provider in providers],
        "near_limit": near_limit,
        "warnings": warnings,
        "fetched_at": newest,
    }
