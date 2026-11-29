"""The push-footprint tools' descriptions; their schemas and handlers are operations.

See `services/operations/push_footprint_operations.py`.
"""

from __future__ import annotations

from typing import Any

from loregarden.mcp.tool_ids import McpTool
from loregarden.models.domain import DEFAULT_PUSH_COMMAND
from loregarden.services.push_footprint import FALLBACK_FOOTPRINT

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.PUSH_FOOTPRINTS,
        "description": (
            "List the host-capacity footprint each pre-push command of a workspace "
            "reserves, as its wrapped hooks read them at push time. A command with no "
            f"row reserves the {DEFAULT_PUSH_COMMAND!r} row, and with neither, "
            f"{FALLBACK_FOOTPRINT.value}."
        ),
    },
    {
        "name": McpTool.SET_PUSH_FOOTPRINT,
        "description": (
            "Set what one pre-push command of a workspace reserves on the host ledger, "
            f"by its lefthook command name (or {DEFAULT_PUSH_COMMAND!r} for the workspace "
            "default). Takes effect on the next push; no reinstall. A command that "
            "applies an expensive instrument (coverage, a race detector, leak detection) "
            "names it in `instrument`, lists the tests it runs over in `instrument_select` "
            "(test paths; the command runs the rest without it), and says in "
            "`instrument_for` what it catches there. `clear: true` removes the row instead."
        ),
    },
]
