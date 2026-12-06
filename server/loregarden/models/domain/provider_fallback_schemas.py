"""API shapes for a workspace's provider fallback chain (`services.provider_fallback`)."""

from __future__ import annotations

from datetime import datetime

from loregarden.models.domain.enums import CliAdapter
from loregarden.models.domain.provider_fallback_enums import ProviderUnavailableCause
from pydantic import BaseModel, ConfigDict, Field, field_validator

#: Adapters a chain may name. `default` is the "inherit" sentinel, not a
#: provider, and `local` is the dev stub: falling back onto it would report
#: work done that nothing did.
CHAIN_ADAPTERS: tuple[CliAdapter, ...] = tuple(
    a for a in CliAdapter if a not in (CliAdapter.DEFAULT, CliAdapter.LOCAL)
)


class FallbackChainEntry(BaseModel):
    """One provider in the chain, with the model and effort it runs at."""

    model_config = ConfigDict(extra="forbid")

    adapter: CliAdapter
    model: str = ""
    effort: str = ""

    @field_validator("adapter")
    @classmethod
    def _a_real_provider(cls, value: CliAdapter) -> CliAdapter:
        if value not in CHAIN_ADAPTERS:
            raise ValueError(f"'{value.value}' cannot be in a fallback chain")
        return value


class FallbackChain(BaseModel):
    """The whole ordered chain; always read and written whole."""

    model_config = ConfigDict(extra="forbid")

    entries: list[FallbackChainEntry] = Field(default_factory=list, max_length=len(CHAIN_ADAPTERS))

    @field_validator("entries")
    @classmethod
    def _each_provider_once(cls, value: list[FallbackChainEntry]) -> list[FallbackChainEntry]:
        seen: set[CliAdapter] = set()
        for entry in value:
            if entry.adapter in seen:
                raise ValueError(f"'{entry.adapter.value}' is in the fallback chain twice")
            seen.add(entry.adapter)
        return value


class ProviderUnavailabilityView(BaseModel):
    """A live unavailability mark, as the settings panel and the MCP tool read it."""

    adapter: str
    cause: ProviderUnavailableCause
    reset_at: datetime | None
    detail: str
    recorded_at: datetime


class FallbackChainEntryStatus(BaseModel):
    """An entry plus what this machine can say about it right now."""

    adapter: str
    model: str
    effort: str
    #: The CLI resolves on PATH (or its env override).
    installed: bool
    #: A credential source was found. False means *not detected*, not "logged out";
    #: None means this process has no credential source to read for the adapter.
    sign_in_detected: bool | None


class FallbackChainState(BaseModel):
    """GET /api/workspaces/{slug}/fallback-chain."""

    entries: list[FallbackChainEntryStatus]
    unavailable: list[ProviderUnavailabilityView]


__all__ = [
    "CHAIN_ADAPTERS",
    "FallbackChain",
    "FallbackChainEntry",
    "FallbackChainEntryStatus",
    "FallbackChainState",
    "ProviderUnavailabilityView",
]
