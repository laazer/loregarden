"""What a refused usage request means, worded for the usage modal's provider row."""

from __future__ import annotations

import httpx
from loregarden.services.usage_rate_limit import provider_label, retry_after_seconds
from pydantic import BaseModel, ValidationError


class _ErrorDetail(BaseModel):
    message: str | None = None
    type: str | None = None


class _ErrorBody(BaseModel):
    error: _ErrorDetail


def _provider_detail(response: httpx.Response) -> str:
    """What the provider itself says went wrong, or "" when it did not say."""
    try:
        error = _ErrorBody.model_validate_json(response.content).error
    except ValidationError:
        # silent-ok: the body only decorates the message; the rate-limit error and
        # its Retry-After hint are returned to the user either way
        return ""
    return (error.message or error.type or "").strip()


def format_usage_http_error(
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
        return f"{label} session expired. Sign in again."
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
        detail = _provider_detail(response)
        retry = retry_after_seconds(response)
        parts = [f"{label} usage API rate limited"]
        if detail:
            parts.append(f"({detail})")
        if retry is not None:
            parts.append(f"— retry in ~{retry // 60 or 1} min")
        return " ".join(parts)
    return f"{label} usage request failed (HTTP {response.status_code})."
