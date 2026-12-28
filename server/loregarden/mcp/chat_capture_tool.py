"""`loregarden_attach_chat_image`: show the operator an image this chat turn captured.

The tool is MCP's spelling of the `chat_capture_store` operation
(`services/operations/chat_capture_operations.py`), so its arguments and schema
come from that operation's args model and nothing here restates them.
"""

from __future__ import annotations

from typing import Any

from loregarden.mcp.tool_ids import McpTool

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.ATTACH_CHAT_IMAGE,
        "description": (
            "Show the operator, in this Home chat thread, an image you captured or found on "
            "this machine (a screenshot, a rendered chart). Reading a file with your own "
            "tools shows it to you alone; this copies it into the thread's capture store "
            "(PNG, JPEG, GIF or WebP, at most 10 MB, sniffed from its bytes) and returns "
            "`capture_id` and a ready `card`. Emit `card` as-is in a fenced `loregarden` "
            "block to put the picture in the thread; add more shots to its `shots` list to "
            "show several in one card. Pass this thread's chat_session_id as the turn "
            "prompt gives it. Needs no ticket and no run. Auto-approved."
        ),
    }
]
