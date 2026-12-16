"""`loregarden_declare_turn_ticket`: which ticket this chat turn's work belongs to.

The tool is MCP's spelling of the `chat_turn_ticket_declare` operation
(`services/operations/chat_ticket_operations.py`), so its arguments and its
schema come from that operation's args model and nothing here restates them.

The description spells out the one thing an agent gets wrong by default:
nothing infers the ticket. A turn that does not say publishes a commit naming
none, and its fix has to be settled by hand (lg-carry-product-3396).
"""

from __future__ import annotations

from typing import Any

from loregarden.mcp.tool_ids import McpTool

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.DECLARE_TURN_TICKET,
        "description": (
            "Declare that this chat turn's work belongs to a ticket, so the commit and PR "
            "the chat rail publishes carry `Ticket: <external id>` on a line of its own and "
            "the done ledger settles the ticket by itself. Call it once per ticket you worked "
            "on, in the turn that wrote the code; repeat calls for the same ticket are ONE "
            "declaration, not a doubled trailer line. NOTHING INFERS THIS: a turn that "
            "declares nothing publishes a commit naming no ticket, and its fix has to be "
            "settled by a hand record_delivery call. Pass this thread's chat_session_id as "
            "the turn prompt gives it. Auto-approved because an inbox click would expire the "
            "turn. With no running turn on that thread it answers a named refusal "
            "(`ok: false`) rather than storing a declaration nothing will publish."
        ),
    }
]
