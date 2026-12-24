"""`loregarden_propose_ticket_plan`: a whole ticket tree, held for the operator's review.

MCP's spelling of the `ticket_plan_propose` operation
(`services/operations/ticket_plan_operations.py`); its schema comes from that
operation's args model. Auto-approved because it creates no ticket: the
operator's Create button on the chat's `ticket_plan` card is the write.
"""

from __future__ import annotations

from typing import Any

from loregarden.mcp.tool_ids import McpTool

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.PROPOSE_TICKET_PLAN,
        "description": (
            "Propose a tree of tickets (an initiative or milestone and the features, "
            "capabilities and tasks under it) for the operator to review in this chat before "
            "any is created. Use it instead of creating tickets one by one whenever a request "
            "needs more than one. The draft is checked as a whole: a refusal lists every "
            "problem (hierarchy, edges, workspaces, criteria caps), so fix them all and call "
            "again. Returns `plan_id` and `show`, the exact ```loregarden fence to put in your "
            "reply: the card shows the plan as a table where the operator edits, deselects "
            "and creates it. Nothing exists until they press Create. A new proposal replaces "
            "this chat's earlier unreviewed one. Pass this thread's chat_session_id as the "
            "turn prompt gives it."
        ),
    }
]
