"""The canary purge tool's description; its schema and handler are an operation.

See `services/operations/canary_purge_operations.py`.
"""

from __future__ import annotations

from typing import Any

from loregarden.mcp.tool_ids import McpTool

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.PURGE_FAILED_CANARIES,
        "description": (
            "Remove failed nightly canaries' tickets with the canary's own purge: their "
            "checkouts, then their branches, then every row naming them, and stamp each "
            "canary row purged. A failed canary is purged automatically once its diagnosis is "
            "on its row, and the reconciliation pass retries a purge that did not finish; this "
            "clears one now. `workspace_slug` narrows it to one workspace and "
            "`night` (YYYY-MM-DD) to one night; with neither, every failed canary not yet "
            "purged. A night named that did not fail, or is already purged, is refused. "
            "Each night reports `purged` or the `error` that stopped it (a live run, a "
            "checkout that would not go); a failure leaves its rows in place to retry. "
            "The 'Nightly canary failed' inbox card stays: it is about the cause, not the tickets."
        ),
    },
]
