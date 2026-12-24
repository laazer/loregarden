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
        "The count is built ONLY from records that can tell a person's own action from one "
        "the harness performed on their behalf: an approval a person was asked to resolve "
        "(gates, decisions, questions, landing cards, overlap parks; ones the control plane "
        "settled itself are excluded and counted separately as `automatic_excluded`). A block "
        "that outlived the control plane's repair window is NOT counted and is reported as "
        "its own number in `unattributable`, naming why — a block event names the writing "
        "process, not whoever ended the block, so nothing in it can attribute the action. "
        "Returns the total, the count by cause (which sums to that total), a per-day series, "
        "the tickets that needed the most, every intervention no rule could classify, and "
        "the unattributable sources. `source` narrows the count to one record type and is "
        "REFUSED for a type that cannot attribute its rows. Read-only."
    ),
}
