"""The fallback-chain tools' descriptions; their schemas and handlers are operations.

See `services/operations/fallback_chain_operations.py`.
"""

from __future__ import annotations

from typing import Any

from loregarden.mcp.tool_ids import McpTool

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.FALLBACK_CHAIN,
        "description": (
            "Read a workspace's provider fallback chain: the ordered providers a stage "
            "run moves to when its own is out of tokens, its CLI is missing, it is not "
            "signed in, it is still failing after retries, its API or CLI is broken, or "
            "it reported its environment blocked the stage. Each entry says whether its CLI is "
            "installed and whether a sign-in was detected; `unavailable` lists the "
            "providers dispatches skip right now, why, and until when."
        ),
    },
    {
        "name": McpTool.SET_FALLBACK_CHAIN,
        "description": (
            "Replace a workspace's provider fallback chain (`entries`, whole and in "
            "order; [] removes it). The chain is consulted only when the workspace's "
            "provider is unavailable; it never changes which provider an ordinary run uses."
        ),
    },
    {
        "name": McpTool.CLEAR_PROVIDER_UNAVAILABLE,
        "description": (
            "Clear one provider's unavailability mark in a workspace (`adapter`), so "
            "dispatches use it again: for a provider that is signed in again, or whose "
            "limit lifted before the time it named."
        ),
    },
]
