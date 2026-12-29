#!/usr/bin/env python3
"""Refuse an unattended agent's shell call to this control plane's HTTP API.

An agent reaches the control plane through its MCP tools, which apply the
orchestrated-agent policy and attribute every call to the run. The same server
answers plain HTTP on the same port, where neither happens. On 2026-10-20 a
review lane refused `loregarden_create_ticket` POSTed to ``/api/tickets`` with
curl and filed lg-milestone-that-1315 unattributed.

This denies any shell command naming the control plane's own address: a
loopback host (or the configured one) on its port. Other ports stay open, so an
agent can still drive a sandbox instance or its own dev server. It reads the
command text, so it stops an agent that follows the denial message's old advice
rather than one set on routing around it; `mcp.tool_ids` says the same of the
tool policy it backs up.

Run by Claude Code with the address as its argument (`cli_hook_settings`), and
with ``--cursor`` by cursor-agent (`cursor_plugin/`), whose hook file is static:
there the address comes from ``GUARDED_API_ENV``, set only on runs nobody
watches. Without it the run is a chat turn, which may use the API as a person
would, and everything passes.

Standard library only, Python 3.9: hooks run under the system `python3`.
"""

from __future__ import annotations

import os
import re
import sys
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING or __package__:
    from loregarden.agents.shared_stash_guard import command_of, respond
else:  # run as a hook script: its directory is on the path, the package is not
    from shared_stash_guard import command_of, respond

#: The API address a cursor run's shell may not name.
GUARDED_API_ENV = "LOREGARDEN_GUARDED_API_URL"

#: Every spelling of "this machine" a URL can use.
_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "0.0.0.0", "[::1]", "::1")  # noqa: S104 - matched, not bound

DENIAL = (
    "Pipeline agents may not call the Loregarden HTTP API from the shell: it skips the tool "
    "policy and records no run. Use the mcp__loregarden__* tools. If the tool you need is "
    "refused, say so in your report; do not route around the refusal."
)


def control_plane_pattern(api_base_url: str) -> re.Pattern[str]:
    """A pattern matching the control plane's host:port in command text."""
    parts = urlsplit(api_base_url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    hosts = {*_LOOPBACK_HOSTS, parts.hostname or ""} - {""}
    alternatives = "|".join(re.escape(host) for host in sorted(hosts, key=len, reverse=True))
    # The port must end there: :8000 must not match :80001.
    return re.compile(rf"(?:^|[^\w.-])(?:{alternatives}):{port}(?!\d)", re.IGNORECASE)


def denial(command: str, api_base_url: str) -> str:
    """Why ``command`` is refused, or ""."""
    return DENIAL if control_plane_pattern(api_base_url).search(command) else ""


def main(argv: list[str]) -> int:
    addresses = [arg for arg in argv if arg != "--cursor"] or [os.environ.get(GUARDED_API_ENV, "")]
    if len(addresses) != 1:
        print("usage: control_plane_http_hook.py <api-base-url> | --cursor", file=sys.stderr)
        return 2
    address = addresses[0]
    if not address:
        return 0
    return respond(
        argv,
        lambda payload: denial(command_of(payload), address),
        name="control_plane_http_hook",
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
