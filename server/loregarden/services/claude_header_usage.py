"""Claude usage read from the rate-limit headers of a one-token inference call.

The OAuth usage endpoint needs the ``user:profile`` scope, which a
``claude setup-token`` token never carries (``403 OAuth token does not meet
scope requirement user:profile``). Every ``/v1/messages`` reply to a
subscription login, though, carries the plan's unified limits as headers:

    anthropic-ratelimit-unified-7d-utilization: 0.02
    anthropic-ratelimit-unified-7d-reset: 1796940000
    anthropic-ratelimit-unified-5h-utilization: ...

so an inference-scoped token can read them with the smallest call possible.

Observed, not documented (probed 2026-12-07 against a setup token):

- ``utilization`` is a 0–1 fraction and ``reset`` is Unix seconds.
- A window only appears while it is active; with no recent use the reply had
  the 7d headers and no 5h ones.
- An OAuth-token request without the Claude Code system prompt is refused with
  a bare ``429 rate_limit_error``, so the probe sends it.

The body is rebuilt in the OAuth endpoint's shape (``five_hour`` /
``seven_day`` with ``utilization`` in percent and ISO ``resets_at``) so
``usage_service`` keeps one meter parser for every route.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import httpx

logger = logging.getLogger(__name__)

PROBE_URL = "https://api.anthropic.com/v1/messages"
# The cheapest current model: the probe's only output is its response headers.
PROBE_MODEL = "claude-haiku-5-5"
CLAUDE_CODE_SYSTEM_PROMPT = "You are Claude Code, Anthropic's official CLI for Claude."

_HEADER_PREFIX = "anthropic-ratelimit-unified-"
# Header window name -> the OAuth payload key ``usage_service`` already renders.
WINDOW_KEYS = {"5h": "five_hour", "7d": "seven_day"}
# Utilization is a fraction; a value past this is not one, and showing it
# multiplied by 100 would be a confidently wrong meter. Headroom above 1.0
# because a window can overshoot slightly once it is exhausted.
_MAX_FRACTION = 1.5


class HeaderUsageUnavailable(Exception):
    """The probe could not produce usage windows.

    ``message`` renders in the usage modal's ~240px provider error slot, so it
    stays short and names what to do. ``token_rejected`` is a 401: the credential
    itself was refused, rather than the probe failing.
    """

    def __init__(self, message: str, *, token_rejected: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.token_rejected = token_rejected


def _probe(client: httpx.Client, access_token: str) -> httpx.Response:
    return client.post(
        PROBE_URL,
        headers={
            "Authorization": f"Bearer {access_token}",
            "anthropic-version": "2023-06-01",
            "anthropic-beta": "oauth-2025-04-20",
            "Content-Type": "application/json",
            "User-Agent": "loregarden/0.1",
        },
        json={
            "model": PROBE_MODEL,
            "max_tokens": 1,
            "system": CLAUDE_CODE_SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": "."}],
        },
        timeout=15,
    )


def _iso_from_epoch_seconds(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc).isoformat()
    except (ValueError, OverflowError, OSError):
        logger.warning(
            "claude usage probe: unreadable reset header %r; meter shows no reset", value
        )
        return None


def windows_from_headers(headers: httpx.Headers) -> dict[str, Any]:
    """The unified-limit windows in ``headers``, in the OAuth payload's shape."""
    body: dict[str, Any] = {}
    for window, key in WINDOW_KEYS.items():
        raw = headers.get(f"{_HEADER_PREFIX}{window}-utilization")
        if raw is None:
            continue
        try:
            fraction = float(raw)
        except ValueError as exc:
            raise HeaderUsageUnavailable(
                f"Usage probe returned an unreadable {window} utilization."
            ) from exc
        if not 0 <= fraction <= _MAX_FRACTION:
            raise HeaderUsageUnavailable(
                f"Usage probe returned {window} utilization {raw}, not a fraction."
            )
        body[key] = {
            "utilization": fraction * 100,
            "resets_at": _iso_from_epoch_seconds(headers.get(f"{_HEADER_PREFIX}{window}-reset")),
        }
    return body


def fetch_usage_body(client: httpx.Client, access_token: str) -> dict[str, Any]:
    """Probe once and return the usage windows, or raise ``HeaderUsageUnavailable``."""
    try:
        response = _probe(client, access_token)
    except httpx.HTTPError as exc:
        logger.warning("claude usage probe could not reach Anthropic: %s", exc)
        raise HeaderUsageUnavailable("Usage probe could not reach Anthropic.") from exc

    # A 429 for an exhausted plan still carries the windows, and that reading
    # (a full meter) is the one the operator most needs, so parse before
    # judging the status.
    body = windows_from_headers(response.headers)
    if body:
        return body
    if response.status_code == 401:
        raise HeaderUsageUnavailable(
            "Token rejected (HTTP 401) — run `task claude:setup-token` to refresh it.",
            token_rejected=True,
        )
    if response.status_code >= 400:
        raise HeaderUsageUnavailable(f"Usage probe failed (HTTP {response.status_code}).")
    raise HeaderUsageUnavailable("Usage probe reply carried no plan limits (API-key login?).")
