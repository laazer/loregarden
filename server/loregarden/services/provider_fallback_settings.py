"""Read and write a workspace's fallback chain, for the settings API and the MCP tool.

One place both edges call, so a chain the API refuses is refused by the tool in
the same words, and the state either one reports is built the same way.
"""

from __future__ import annotations

import json

from loregarden.models.domain import (
    FallbackChain,
    FallbackChainEntry,
    FallbackChainEntryStatus,
    FallbackChainState,
    Workspace,
)
from loregarden.models.domain.enums import CliAdapter
from loregarden.models.domain.enums_exit_actions import RuntimeAvailability
from loregarden.services.cli_settings import EFFORT_OPTIONS_BY_ADAPTER, adapter_available
from loregarden.services.codex_model_availability import require_available_codex_model
from loregarden.services.exit_action_probe import probe_credentials
from loregarden.services.provider_fallback import parse_chain
from loregarden.services.provider_unavailability import unavailability_views
from sqlmodel import Session

#: The credential probe's key for each adapter it can see. An adapter with no key
#: here has no credential source this process can read, so its sign-in is unknown.
_CREDENTIAL_KEY: dict[CliAdapter, str] = {
    CliAdapter.CLAUDE: "claude_profile",
    CliAdapter.CURSOR: "cursor_profile",
    CliAdapter.CODEX: "codex_profile",
}


def _sign_in_detected(adapter: CliAdapter, probed: dict[str, RuntimeAvailability]) -> bool | None:
    key = _CREDENTIAL_KEY.get(adapter)
    if key is None:
        return None
    return probed.get(key) == RuntimeAvailability.AVAILABLE


def chain_state(session: Session, workspace: Workspace) -> FallbackChainState:
    """The chain with each entry's installed / sign-in state, and the live marks."""
    probed = probe_credentials()
    return FallbackChainState(
        entries=[
            FallbackChainEntryStatus(
                adapter=entry.adapter.value,
                model=entry.model,
                effort=entry.effort,
                installed=adapter_available(entry.adapter.value),
                sign_in_detected=_sign_in_detected(entry.adapter, probed),
            )
            for entry in parse_chain(workspace)
        ],
        unavailable=unavailability_views(session, workspace.id),
    )


def _validated(entry: FallbackChainEntry, position: int) -> FallbackChainEntry:
    """The entry with its pins stripped, or ``ValueError`` naming the bad field."""
    adapter = entry.adapter.value
    effort = entry.effort.strip()
    valid_efforts = {opt["id"] for opt in EFFORT_OPTIONS_BY_ADAPTER.get(adapter, [])}
    if effort and effort not in valid_efforts:
        raise ValueError(f"entries[{position}].effort: '{effort}' is not an effort {adapter} takes")
    model = entry.model.strip()
    if entry.adapter is CliAdapter.CODEX:
        model = require_available_codex_model(model)
    return FallbackChainEntry(adapter=entry.adapter, model=model, effort=effort)


def save_chain(session: Session, workspace: Workspace, chain: FallbackChain) -> FallbackChainState:
    """Replace the chain whole. ``ValueError`` names the field that is wrong."""
    entries = [_validated(entry, i) for i, entry in enumerate(chain.entries)]
    workspace.cli_fallback_chain_json = json.dumps(
        [entry.model_dump(mode="json") for entry in entries]
    )
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    return chain_state(session, workspace)


__all__ = ["chain_state", "save_chain"]
