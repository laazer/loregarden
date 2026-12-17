"""POST /mcp must not run a tool on the event loop.

A tool can take as long as it likes — `loregarden_start_orchestration` on the
builtin driver runs the whole orchestration before returning. Called inline
from the async handler, that parked every other request on the server for the
life of the run: /health, the UI, every agent's own MCP call.
"""

from __future__ import annotations

import asyncio
import threading
from unittest import mock

import httpx
from loregarden.api import mcp as mcp_api
from loregarden.main import app

#: How long the parked tool waits to be released before giving up. Only an inline
#: call (the bug) ever waits it out: the event loop that would release it is the
#: one the tool is blocking.
PARK_SECONDS = 10.0


async def test_a_slow_tool_does_not_park_the_rest_of_the_server():
    entered = threading.Event()
    release = threading.Event()
    returned = threading.Event()

    def slow_tool(session, body, *, orchestrated, run_id, chat_run_id, client, client_ref):
        # A synchronous tool, the way every tool is, parked until the test has
        # had its /health answer: "slow" is a state the test holds, not a guess.
        entered.set()
        release.wait(timeout=PARK_SECONDS)
        returned.set()
        return {"jsonrpc": "2.0", "id": body.get("id"), "result": {"slow": True}}

    transport = httpx.ASGITransport(app=app)
    try:
        with mock.patch.object(mcp_api, "handle_message", side_effect=slow_tool):
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                slow = asyncio.create_task(
                    client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
                )
                # The slow request gets in first: the tool is running before /health is asked.
                assert await asyncio.to_thread(entered.wait, PARK_SECONDS), "the tool never ran"
                health = await client.get("/health")
                tool_had_returned = returned.is_set()
                release.set()
                response = await slow
    finally:
        release.set()

    assert health.status_code == 200
    # Ordering, not a wall-clock budget: only the inline call makes /health wait
    # for the whole tool, so without the fix /health lands after the tool returns.
    assert not tool_had_returned, "/health waited for the tool, which ran on the event loop"
    assert response.json()["result"] == {"slow": True}
