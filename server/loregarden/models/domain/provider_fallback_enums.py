"""Vocabulary for the provider fallback chain (`services.provider_fallback`)."""

from __future__ import annotations

from enum import StrEnum


class ProviderUnavailableCause(StrEnum):
    """Why a provider refused a stage run in a way that says nothing about the work.

    A closed set on purpose: a run whose provider is unavailable for one of these
    may move to the next provider in its workspace's fallback chain, and nothing
    else may. A failure in the work itself (`BlockKind.WORK`) or a checkout
    conflict (`BlockKind.CONFLICT`) is never one of these.
    """

    #: The provider's usage or quota limit (`usage_limits.detect_usage_limit`).
    USAGE_LIMIT = "usage_limit"
    #: The adapter's CLI could not be spawned on this machine.
    BINARY_MISSING = "binary_missing"
    #: The CLI ran but could not authenticate (`cli_auth_errors`).
    AUTH_FAILURE = "auth_failure"
    #: The stage's transient-retry budget ran out on harness failures.
    TRANSIENT_BUDGET_EXHAUSTED = "transient_budget_exhausted"
    #: The run started and reported `blocked` with kind `harness`: something in
    #: the provider's environment stopped it (Codex's sandbox refused the network,
    #: then a nested `codex exec`, on blob-sprite-studio-194). Another provider may
    #: not have that limit. Evidence about this stage only, so it never marks the
    #: provider unavailable for the workspace.
    HARNESS_BLOCKED = "harness_blocked"
    #: The provider's API or CLI errored (`provider_errors.provider_error`): a
    #: server error, a CLI crash, a CLI refusing to start. Marked for
    #: `PROVIDER_ERROR_COOLDOWN` only, so the provider is tried again on its own.
    PROVIDER_ERROR = "provider_error"
    #: The account's plan does not include the model the run asked for
    #: (`provider_errors.model_unavailable`): Codex on a ChatGPT account refusing
    #: `gpt-5.5` with `model_not_found`, nine runs on 2026-12-03. Re-running
    #: cannot change it; a person changes the model or the plan, then clears it.
    MODEL_UNAVAILABLE = "model_unavailable"


__all__ = ["ProviderUnavailableCause"]
