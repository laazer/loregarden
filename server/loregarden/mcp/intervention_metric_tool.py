"""The `loregarden_intervention_metric` tool's description; its schema and handler are an operation.

See `services/operations/intervention_operations.py`.
"""

from __future__ import annotations

from typing import Any

from loregarden.mcp.tool_ids import McpTool

TOOL_DEFINITION: dict[str, Any] = {
    "name": McpTool.INTERVENTION_METRIC,
    "description": (
        "Measure how much hand-holding tickets needed: operator interventions per "
        "finished ticket over the last `days` (default 30), for one workspace or all. "
        "An intervention is an approval a person was asked to resolve (gates, decisions, "
        "questions, landing cards, overlap parks; ones the control plane settled itself "
        "are excluded and counted) or a block that stood longer than the control plane's "
        "own repair window. Returns the total, the count by cause, a per-day series, the "
        "tickets that needed the most, and every intervention no rule could classify. "
        "Read-only."
    ),
}
