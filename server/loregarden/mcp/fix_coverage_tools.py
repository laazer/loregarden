"""`loregarden_record_fix_coverage`: how a bug ticket's fix covers the whole bad state.

The tool is MCP's spelling of the `fix_coverage_record` operation
(`services/operations/fix_coverage_operations.py`), so its arguments and its
schema come from that operation's args model — which IS `FixCoverage` — and
nothing here restates them.

The answers are validated by the shape rules the "PR fix coverage" check
applies (`services.fix_coverage`), and the learning is written to the memory
graph in the same call, before the record: a record exists only when its
learning does.
"""

from __future__ import annotations

from typing import Any

from loregarden.mcp.tool_ids import McpTool
from loregarden.services.fix_coverage import PREVENTION_SHAPE

FIX_COVERAGE_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.RECORD_FIX_COVERAGE,
        "description": (
            "Record how a bug ticket's fix covers the whole bad state, for the 'Fix coverage' "
            "section of the PR that ships it: existing (how rows already in the state are found "
            "and repaired, or the query showing none), reentry (the invariant in "
            "services/invariant_registry.py, in backticks, that catches the state coming back, "
            "or 'no detector: <reason>'), prevention (the test proving the state cannot be "
            f"entered, given {PREVENTION_SHAPE}) and learning (why the state was reachable, "
            "as a rule the next change can use). Or not_a_state_bug when the fix leaves no "
            "state behind. "
            "Required before a bug ticket's spec stage passes. Writes the learning to memory, "
            "then the record; the latest record wins."
        ),
    }
]
