"""`loregarden_record_friction`: one loop that keeps forcing a person to step in.

The tool is MCP's spelling of the `friction_record` operation
(`services/operations/friction_operations.py`), so its arguments and its schema
come from that operation's args model and nothing here restates them.

The description spells out the one thing an agent gets wrong by default: a
record missing its outside judge or its improvement metric is still worth
filing. It is reported, not refused.
"""

from __future__ import annotations

from typing import Any

from loregarden.mcp.tool_ids import McpTool
from loregarden.models.domain.friction_enums import FrictionExit, FrictionRole

_ROLES = ", ".join(member.value for member in FrictionRole)
_EXITS = ", ".join(member.value for member in FrictionExit)

FRICTION_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.RECORD_FRICTION,
        "description": (
            "File a friction record: one loop that keeps forcing a person to step in — a manual "
            "copy, restated context, glue, human routing or a manual deploy. Files during any "
            "run and CREATES NO TICKET. Identity is the LOOP, so file the same `loop` sentence "
            "every time it recurs and the filings merge into one loop with many evidence rows. "
            f"`role` is the role the person was forced into, one of: {_ROLES} — use "
            "`unclassified` when none of the six fits, which is a successful filing and the "
            f"signal to revise the set. `proposed_exit` is the kind of fix, cheapest first: "
            f"{_EXITS}; it must be allowed for the role, and anything but the cheapest allowed "
            "one needs `why_not_earlier`. `proposed_owner_workspace` is the slug of the "
            "workspace that owns the FIX, which need not be this ticket's. "
            "Name `outside_judge` (what besides you and the person can judge the result) and "
            "`improvement_metric` (which number would show the loop got better) — but FILE IT "
            "EITHER WAY: a record missing one or both is stored exactly as filed and reported "
            "as not actionable, never refused. Both are named, never measured."
        ),
    }
]
