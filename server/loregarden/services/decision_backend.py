"""LM Studio one-token logprobs backend — never reads message.content.

HTTP boundary only. Cap is the measured top_logprobs limit, not a claimed 255
(lg-code-knowledge-1140 AC9).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import httpx
from loregarden.models.domain.decision_enums import DecisionStatus, UnavailableReason
from loregarden.services.closed_decision import Codebook, DecisionResult, read_distribution

#: Measured against LM Studio's OpenAI-compatible chat completions surface.
#: Documented "up to 255 options" is unreachable through top_logprobs.
MEASURED_TOP_LOGPROBS_CAP = 20


def http_post(
    url: str, *, json: Mapping[str, Any] | None = None, timeout: float | None = None, **kwargs: Any
) -> httpx.Response:
    """Injectable POST seam for tests; production uses httpx directly."""
    return httpx.post(url, json=dict(json or {}), timeout=timeout, **kwargs)


class LmStudioBackend:
    """POST max_tokens=1, logprobs=true; answer from top_logprobs only."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout: float = 10.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout

    def decide(self, book: Codebook, *, prompt: str) -> DecisionResult:
        url = f"{self.base_url}/chat/completions"
        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 1,
            "logprobs": True,
            "top_logprobs": min(MEASURED_TOP_LOGPROBS_CAP, max(len(book.labels), 1)),
        }
        try:
            response = http_post(url, json=body, timeout=self.timeout)
        except (httpx.HTTPError, OSError, ConnectionError) as exc:
            return DecisionResult(
                status=DecisionStatus.UNAVAILABLE,
                reason=UnavailableReason.BACKEND_UNREACHABLE,
                probabilities=None,
                calibrated=False,
                chosen_text=str(exc),
                chosen_from_content=False,
            )

        try:
            payload = response.json()
        except ValueError:
            return DecisionResult(
                status=DecisionStatus.UNAVAILABLE,
                reason=UnavailableReason.LOGPROBS_UNSUPPORTED,
                probabilities=None,
                calibrated=False,
                chosen_from_content=False,
            )

        choices = payload.get("choices") or []
        if not choices:
            return DecisionResult(
                status=DecisionStatus.UNAVAILABLE,
                reason=UnavailableReason.LOGPROBS_UNSUPPORTED,
                probabilities=None,
                calibrated=False,
                chosen_from_content=False,
            )
        choice = choices[0]
        # Never read message.content for the answer — logprobs only.
        logprobs_block = choice.get("logprobs")
        if not logprobs_block:
            return DecisionResult(
                status=DecisionStatus.UNAVAILABLE,
                reason=UnavailableReason.LOGPROBS_UNSUPPORTED,
                probabilities=None,
                calibrated=False,
                chosen_from_content=False,
            )
        content_entries = logprobs_block.get("content") or []
        if not content_entries:
            return DecisionResult(
                status=DecisionStatus.UNAVAILABLE,
                reason=UnavailableReason.LOGPROBS_UNSUPPORTED,
                probabilities=None,
                calibrated=False,
                chosen_from_content=False,
            )
        top = content_entries[0].get("top_logprobs") or []
        token_logprobs: dict[str, float] = {}
        for entry in top:
            token = entry.get("token")
            if token is None:
                continue
            token_logprobs[str(token).strip()] = float(entry.get("logprob", 0.0))
        if not token_logprobs:
            return DecisionResult(
                status=DecisionStatus.UNAVAILABLE,
                reason=UnavailableReason.LOGPROBS_UNSUPPORTED,
                probabilities=None,
                calibrated=False,
                chosen_from_content=False,
            )
        result = read_distribution(book, token_logprobs)
        # chosen_from_content stays False — we never consulted message.content.
        return result
