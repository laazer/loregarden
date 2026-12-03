"""A pipeline started from the CLI is started by the server, not by the CLI process.

`services.scheduling` hands a resume to `run_service`, which starts it on a
daemon thread in the calling process. Inside the server that is right. Inside
`loregarden mcp call` it is not: the process exits as soon as the tool returns,
and the daemon thread dies with it before it has written an orchestration row.
On blob-sprite-studio-192 an operator's answer relayed from a terminal
requeued the stage, reported "requeued", and nothing ran for seven minutes
while two lanes sat free.

So the CLI installs this scheduler in place of the thread: it asks the running
server to start the pipeline (`POST /api/tickets/{id}/orchestrate`), which also
puts it through the queue's admission like any other start. When no server
answers, the start fails loudly and says what was saved and how to start it.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from http import HTTPStatus

from loregarden.models.domain import OrchestrationDriver, StartOrchestrationRequest

DEFAULT_SERVER_URL = "http://127.0.0.1:8000"
#: The server's reply when a pipeline is already running; a resume then has nothing to do.
_ALREADY_RUNNING = "Orchestration already running"
_TIMEOUT_SECONDS = 30


class ServerStartFailed(RuntimeError):
    """The server did not start the pipeline; whatever the call wrote is kept."""


def server_url() -> str:
    return os.environ.get("LOREGARDEN_API_URL", DEFAULT_SERVER_URL).rstrip("/")


def _failure(ticket_id: str, reason: str) -> ServerStartFailed:
    return ServerStartFailed(
        f"Saved, but ticket {ticket_id}'s pipeline was not started: {reason}. "
        "Start it with loregarden_start_orchestration once the server is up."
    )


def start_on_server(
    ticket_id: str,
    /,
    *,
    max_stages: int | None = None,
    driver: OrchestrationDriver | None = None,
    stop_at_stage_key: str | None = None,
    auto_approve: bool = False,
    approve_design_plans: bool = True,
    auto_repair: bool = True,
    timeout_seconds: int | None = None,
) -> None:
    """`services.scheduling`'s scheduler for a CLI process: ask the server to start it."""
    body = StartOrchestrationRequest(
        driver=driver,
        max_stages=max_stages,
        stop_at_stage_key=stop_at_stage_key,
        auto_approve=auto_approve,
        approve_design_plans=approve_design_plans,
        auto_repair=auto_repair,
        timeout_seconds=timeout_seconds,
    ).model_dump(mode="json", exclude_none=True)
    url = f"{server_url()}/api/tickets/{ticket_id}/orchestrate"
    request = urllib.request.Request(  # noqa: S310 - operator-set local URL
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS):  # noqa: S310 - operator-set local URL
            return
    except urllib.error.HTTPError as refused:
        detail = refused.read().decode(errors="replace")
        if refused.code == HTTPStatus.BAD_REQUEST and _ALREADY_RUNNING in detail:
            return
        raise _failure(ticket_id, f"the server refused it ({refused.code}: {detail})") from refused
    except (urllib.error.URLError, OSError) as unreachable:
        raise _failure(ticket_id, f"no server answered at {server_url()} ({unreachable})") from (
            unreachable
        )
