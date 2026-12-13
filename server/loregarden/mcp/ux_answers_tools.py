"""`loregarden_record_ux_answers`: a ticket's answers for its PR's user-facing surfaces section.

The tool is MCP's spelling of the `ux_answers_record` operation
(`services/operations/ux_answers_operations.py`), so its arguments and its
schema come from that operation's args model — which IS `UxAnswers` — and
nothing here restates them.

The answers are validated by the rules the "PR UX section" check applies, so a
bad one is refused when it is recorded rather than found in CI on the tree's PR
(`services.ux_answers`, `services.tree_ux_section`).
"""

from __future__ import annotations

from typing import Any

from loregarden.mcp.tool_ids import McpTool

UX_ANSWERS_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.RECORD_UX_ANSWERS,
        "description": (
            "Record what a ticket's user-facing change is for, for the 'User-facing surfaces' "
            "section of the PR that ships it, and what the design stage DECIDED. The three "
            "answers: the question the surface answers for the "
            "operator, the action it leads to, and what it showed on real data (with a number), "
            "or no_change_reason when nobody can see the change. Required for any ticket that "
            "changes client/src/pages or client/src/components: the tree's PR is assembled "
            "from these and fails its UX check without them. It also records the files the design "
            "governs (primary_target), the surface's mode, and how far its authority over "
            "the global design system reaches. Validated on write; the latest "
            "record wins."
        ),
    }
]
