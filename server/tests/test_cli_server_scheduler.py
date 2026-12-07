"""A pipeline a CLI tool call resumes is started by the server (`cli.server_scheduler`)."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import pytest
from loregarden.cli import mcp_tools
from loregarden.cli.server_scheduler import ServerStartFailed, start_on_server
from loregarden.models.domain import OrchestrationDriver
from loregarden.services import scheduling

TICKET = "728fe125-6057-43da-a017-d340d368a7ec"


@dataclass
class FakeServer:
    url: str
    reply_status: int = 200
    reply_body: str = "{}"
    requests: list[tuple[str, dict]] = field(default_factory=list)


@pytest.fixture(name="server")
def server_fixture() -> Iterator[FakeServer]:
    fake = FakeServer(url="")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - http.server's name
            length = int(self.headers.get("Content-Length", "0"))
            fake.requests.append((self.path, json.loads(self.rfile.read(length) or b"{}")))
            self.send_response(fake.reply_status)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(fake.reply_body.encode())

        def log_message(self, *_args: object) -> None:
            return

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    fake.url = f"http://127.0.0.1:{httpd.server_address[1]}"
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    with mock.patch.dict("os.environ", {"LOREGARDEN_API_URL": fake.url}):
        yield fake
    httpd.shutdown()
    httpd.server_close()


def test_a_start_asks_the_server_with_the_resumed_runs_settings(server):
    start_on_server(TICKET, driver=OrchestrationDriver.BUILTIN_AUTOPILOT, auto_approve=True)

    assert server.requests == [
        (
            f"/api/tickets/{TICKET}/orchestrate",
            {
                "driver": "builtin_autopilot",
                "auto_approve": True,
                "approve_design_plans": True,
                "auto_repair": True,
                "ignore_prerequisites": False,
            },
        )
    ]


def test_a_pipeline_already_running_is_nothing_to_start(server):
    server.reply_status = 400
    server.reply_body = json.dumps({"detail": "Orchestration already running: orch_1"})

    start_on_server(TICKET)

    assert len(server.requests) == 1


def test_a_refused_start_says_so_and_what_was_kept(server):
    server.reply_status = 409
    server.reply_body = json.dumps({"detail": "waits on blob-sprite-studio-190"})

    with pytest.raises(ServerStartFailed, match="409") as failed:
        start_on_server(TICKET)

    assert str(failed.value).startswith("Saved, but ticket")
    assert "loregarden_start_orchestration" in str(failed.value)


def test_no_server_is_a_failure_not_a_silent_drop():
    with (
        mock.patch.dict("os.environ", {"LOREGARDEN_API_URL": "http://127.0.0.1:9"}),
        pytest.raises(ServerStartFailed, match="no server answered"),
    ):
        start_on_server(TICKET)


def test_a_resume_inside_a_cli_tool_call_reaches_the_server(server):
    """blob-sprite-studio-192: a relayed answer requeued the stage and nothing ran,
    because the resume's daemon thread died when the CLI process exited."""

    def a_write_that_resumes(*_args: object, **_kwargs: object) -> str:
        scheduling.schedule_orchestration(TICKET, auto_approve=True)
        return "{}"

    with (
        mock.patch.object(mcp_tools.db_session, "init_db"),
        mock.patch.object(mcp_tools, "refuse_stale_write"),
        mock.patch.object(mcp_tools, "Session"),
        mock.patch.object(mcp_tools, "execute_tool", side_effect=a_write_that_resumes),
        mock.patch("loregarden.services.run_service.threading.Thread") as thread,
    ):
        mcp_tools._run_tool(  # noqa: SLF001 - the CLI's own entry
            "loregarden_relay_operator_answer",
            {},
            orchestrated=False,
            run_id="",
            allow_stale=False,
        )

    thread.assert_not_called()
    assert [path for path, _ in server.requests] == [f"/api/tickets/{TICKET}/orchestrate"]
    # Only for that call: the process's own scheduler is back afterwards.
    assert scheduling._scheduler is not start_on_server  # noqa: SLF001 - the wiring point
