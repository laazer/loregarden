"""A workspace's provider fallback chain, as operations (`services/provider_fallback_settings.py`).

The settings page, agents and the CLI all come through here. The read
auto-approves; the two writes change a workspace setting and reach the inbox
like any other.
"""

from __future__ import annotations

from typing import Any

from loregarden.models.domain import FallbackChain, FallbackChainEntry
from loregarden.services.operations.spec import Caller, Effect, Operation, OperationId
from loregarden.services.organization_gate_service import workspace_for_slug
from loregarden.services.provider_fallback_settings import chain_state, save_chain
from loregarden.services.provider_unavailability import clear_unavailability
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session


class NoLiveMark(ValueError):
    """A clear named a provider with no live unavailability mark: nothing to clear."""


class ChainQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    workspace_slug: str = Field(min_length=1)
    """The workspace."""


class ChainChange(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    workspace_slug: str = Field(min_length=1)
    """The workspace."""
    entries: list[FallbackChainEntry]
    """The whole ordered chain, replacing the current one: each {adapter, model,
    effort}. [] removes the chain."""


class MarkClear(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    workspace_slug: str = Field(min_length=1)
    """The workspace."""
    adapter: str = Field(min_length=1)
    """The provider whose live unavailability mark to clear, so dispatches use it again."""


def _read(session: Session, query: ChainQuery, _caller: Caller) -> dict[str, Any]:
    ws = workspace_for_slug(session, query.workspace_slug)
    return chain_state(session, ws).model_dump(mode="json")


def _set(session: Session, change: ChainChange, _caller: Caller) -> dict[str, Any]:
    ws = workspace_for_slug(session, change.workspace_slug)
    # Validated from plain JSON, so a refusal's echoed input serializes in the 422.
    chain = FallbackChain.model_validate(
        {"entries": [entry.model_dump(mode="json") for entry in change.entries]}
    )
    return save_chain(session, ws, chain).model_dump(mode="json")


def _clear(session: Session, change: MarkClear, caller: Caller) -> dict[str, Any]:
    ws = workspace_for_slug(session, change.workspace_slug)
    actor = f"{caller.transport.value}:{caller.run_id}" if caller.run_id else caller.transport.value
    if not clear_unavailability(session, workspace_id=ws.id, adapter=change.adapter, actor=actor):
        raise NoLiveMark(f"no live unavailability mark for '{change.adapter}'")
    return chain_state(session, ws).model_dump(mode="json")


FALLBACK_CHAIN_OPERATIONS = (
    Operation(id=OperationId.FALLBACK_CHAIN, effect=Effect.READ, args=ChainQuery, handler=_read),
    Operation(
        id=OperationId.FALLBACK_CHAIN_SET, effect=Effect.WRITE, args=ChainChange, handler=_set
    ),
    Operation(
        id=OperationId.PROVIDER_UNAVAILABILITY_CLEAR,
        effect=Effect.WRITE,
        args=MarkClear,
        handler=_clear,
    ),
)
