#!/usr/bin/env python3
"""Serve `loregarden-cli.sh mcp call`'s terminal surface as a page a browser can size.

Some of this control plane's surfaces are a process's stdout and stderr, not a
pane: `mcp call`'s whole output is one JSON document on stdout, or one bare
refusal on stderr with exit 2. A visual review lane can only record what it
drove through an instance template and captured at two viewports, so a terminal
surface had no record shape it could honestly write — `lg-carry-product-825`
spent two rounds on exactly that, and the answer a person picked was to declare
a terminal instance template rather than to waive the lane.

This is that template's process. It runs the REAL command in the worktree it was
launched from and renders the bytes it got back verbatim — stdout, stderr and
the exit code, in a monospace page with no styling that could make a refusal
read as anything other than what the terminal shows. Nothing is summarised,
trimmed or re-worded: the point of a capture is that it is the output.

    python3 scripts/cli_terminal_surface.py --port 8123

`GET /` lists the scenarios; `GET /run?scenario=<name>&cli=<this|primary|mirror>`
runs one and renders it; `GET /health` answers without running anything, so the
launcher's readiness probe does not pay a scenario's 2.6-11s wait.

`cli` picks WHICH checkout's CLI is invoked, because that is the thing the refusal
is about: the same command refuses from the primary checkout and runs from a
linked worktree, and a surface that could show only one of those could not picture
the state a reviewer came to look at. `primary` is resolved the way
`scripts/lib/primary-checkout.sh` resolves it — git's own common dir — never a
path written into the committed template, which would be this machine's and
nobody else's. `mirror` is a copy of the launching checkout's package in a
repository with one working tree, which is therefore its own primary checkout:
before a guard lands on main, that is the only place on the machine where "the
code root IS the primary checkout" is true of the code under review.
"""

from __future__ import annotations

import argparse
import html
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

#: The CLI every scenario goes through — the surface itself, not a stand-in.
CLI = Path("scripts") / "loregarden-cli.sh"

#: Long enough for the measured first-call wait (11.1s cold) with room over it.
SCENARIO_TIMEOUT_SECONDS = 120

#: Which checkout's CLI a request asks for, and the label each one is shown under.
CHECKOUTS = {
    "this": "this checkout",
    "primary": "the primary checkout",
    "mirror": "a mirror of this branch, which is its own primary checkout",
}

#: Where the mirror is built. Rebuilt per request, so an edit made a second ago
#: is what the next capture shows.
MIRROR = Path(tempfile.gettempdir()) / "loregarden-cli-terminal-mirror"

#: What a mirror needs to be a checkout of this project: the package itself, the
#: two directories `config._find_repo_root` and `primary-checkout.sh` look for
#: before trusting a path, and `.github/scripts`, which `services/fix_coverage`
#: imports at module scope and refuses to start without. Not the client and not
#: the virtualenv — the mirror borrows the launching checkout's third-party
#: imports rather than installing any of its own.
MIRRORED = (
    Path("server") / "loregarden",
    Path("agent_context"),
    Path("scripts"),
    Path(".github") / "scripts",
)


@dataclass(frozen=True)
class Scenario:
    """One state of the surface, and the arguments that reach it."""

    name: str
    title: str
    #: What a reader should see, so a capture can be judged against something.
    expect: str
    #: Everything after the CLI itself; the checkout supplies argv[0].
    args: list[str] = field(default_factory=list)


#: Every state `lg-carry-product-825` decided, each reached by its own command.
#: The write scenario is deliberately a command that persists nothing wherever
#: it is NOT refused: `loregarden_claim_paths` is a write tool, so the guard
#: refuses it from the primary checkout before `execute_tool` is reached, and
#: from any other checkout the unknown run id fails it inside the tool instead.
#: A scenario that wrote a real row when the guard let it through would make
#: this page unsafe to open from a worktree.
SCENARIOS: tuple[Scenario, ...] = (
    Scenario(
        name="refused-write",
        title="A write from the primary checkout is refused",
        expect=(
            "the refusal on stderr, nothing on stdout, exit 2 — or, from a linked worktree, "
            "the tool's own error about the run id, which is what 'not refused here' looks like"
        ),
        args=[
            "mcp",
            "call",
            "loregarden_claim_paths",
            "run_id=run_000000",
            "paths=server/loregarden/cli/mcp_tools.py",
            "reason=driving the terminal surface for a visual review capture",
        ],
    ),
    Scenario(
        name="read",
        title="A read works from this checkout",
        expect="one JSON document on stdout, exit 0",
        args=[
            "mcp",
            "call",
            "loregarden_get_ticket",
            "ticket_id=lg-carry-product-825",
            "workspace_slug=loregarden",
        ],
    ),
    Scenario(
        name="empty",
        title="A read that matches nothing",
        expect=(
            "the tool's own empty JSON result on stdout and exit 0 — distinguishable from the "
            "refusal by exit code alone"
        ),
        args=[
            "mcp",
            "call",
            "loregarden_list_tickets",
            "workspace_slug=loregarden",
            "search=zzz-no-ticket-matches-this",
        ],
    ),
)

_BY_NAME = {scenario.name: scenario for scenario in SCENARIOS}

_STYLE = """
  :root { color-scheme: dark; }
  body { background: #11131a; color: #d7dae3; font: 13px/1.5 ui-monospace, SFMono-Regular, Menlo, monospace;
         margin: 0; padding: 24px; }
  h1 { font-size: 15px; font-weight: 600; margin: 0 0 4px; }
  p.lede { color: #8b93a7; margin: 0 0 20px; }
  nav a { color: #7aa2f7; display: inline-block; margin: 0 16px 8px 0; }
  section { margin: 0 0 20px; }
  h2 { font-size: 13px; font-weight: 600; margin: 0 0 2px; }
  .expect { color: #8b93a7; margin: 0 0 10px; }
  .command { color: #9ece6a; white-space: pre-wrap; word-break: break-all; margin: 0 0 10px; }
  .command::before { content: "$ "; color: #565f89; }
  pre { background: #0b0d13; border: 1px solid #222634; border-radius: 4px; margin: 0 0 10px;
        padding: 12px; overflow-x: auto; white-space: pre-wrap; word-break: break-word; }
  pre.stderr { border-color: #553344; }
  .label { color: #565f89; text-transform: uppercase; letter-spacing: .08em; font-size: 11px; }
  .exit { font-weight: 600; }
  .exit-0 { color: #9ece6a; }
  .exit-other { color: #f7768e; }
"""


def _page(title: str, body: str) -> bytes:
    return (
        "<!doctype html><html lang=en><head><meta charset=utf-8>"
        '<meta name=viewport content="width=device-width, initial-scale=1">'
        f"<title>{html.escape(title)}</title><style>{_STYLE}</style></head>"
        f"<body>{body}</body></html>"
    ).encode()


def _stream_block(label: str, text: str, *, stderr: bool = False) -> str:
    shown = text if text else "(empty)"
    css = "stderr" if stderr else "stdout"
    byte_count = len(text.encode())
    return (
        f'<p class=label>{html.escape(label)} — {byte_count} bytes</p>'
        f'<pre class="{css}">{html.escape(shown)}</pre>'
    )


def _primary_checkout(worktree: Path) -> Path | None:
    """The checkout holding the live database, as `scripts/lib/primary-checkout.sh` finds it.

    Resolved from git rather than configured, so the committed template carries
    no absolute path belonging to one machine. None when git cannot say, which
    the page reports instead of falling back to the worktree — a refusal scenario
    silently run against the wrong checkout is the one thing a capture must not do.
    """
    found = subprocess.run(  # noqa: S603 - a fixed argv, no shell, no request data in it
        ["git", "-C", str(worktree), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=False,
    )
    if found.returncode != 0:
        return None
    primary = Path(found.stdout.strip()).parent
    if not (primary / "server").is_dir() or not (primary / "agent_context").is_dir():
        return None
    return primary


def _mirror(worktree: Path) -> Path | None:
    """A copy of this branch's package in a repository with ONE working tree.

    The refusal only fires where the code root IS the primary checkout, and a
    linked worktree can never be that, while the primary checkout runs whatever
    main ships — so before this guard lands on main there is no checkout on the
    machine that can show it. A mirror is one: the package copied out, `git init`
    over it, and `loregarden.cli.main` imported from there, which is how this
    ticket's own implement stage proved the refusal end to end in the first place.
    Third-party imports still come from the launching checkout's environment, so
    nothing is installed and no worktree is synced.

    None when the copy cannot be made; the page says so rather than falling back.
    """
    if not (worktree / "server" / "loregarden").is_dir():
        return None
    try:
        shutil.rmtree(MIRROR, ignore_errors=True)
        for relative in MIRRORED:
            source = worktree / relative
            if source.is_dir():
                shutil.copytree(
                    source, MIRROR / relative, ignore=shutil.ignore_patterns("__pycache__")
                )
        initialised = subprocess.run(  # noqa: S603 - a fixed argv, no shell
            ["git", "-C", str(MIRROR), "init", "--quiet"],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    if initialised.returncode != 0:
        return None
    return MIRROR


def _checkout_root(which: str, worktree: Path) -> Path | None:
    """Where ``which``'s CLI lives, built on demand — the mirror costs a copy."""
    if which == "this":
        return worktree
    if which == "primary":
        return _primary_checkout(worktree)
    return _mirror(worktree)


def _invocation(which: str, root: Path, scenario: Scenario) -> tuple[list[str], Path, dict[str, str]]:
    """The argv, the directory to run it in, and the environment it runs under.

    The mirror has no `uv` environment of its own — installing one is the
    67-package wait this ticket exists to remove — so it is entered as a module
    with its own package ahead of everything on the path, taking third-party
    imports from the launching checkout's environment. `LOREGARDEN_REPO_ROOT` is
    cleared for it: the wrapper exports the PRIMARY checkout's path from every
    checkout, and inheriting that would point the mirror's config at a tree that
    is not its own.
    """
    # `VIRTUAL_ENV` goes in every case: this process is launched by the control
    # plane with the dev server's environment active, and `uv run` prints a
    # warning about it that an operator's own terminal never sees. Leaving it in
    # would put two lines of this launcher's noise on a captured stderr and
    # invite a reviewer to file them against the surface.
    env = {key: value for key, value in os.environ.items() if key != "VIRTUAL_ENV"}
    if which != "mirror":
        return [str(root / CLI), *scenario.args], root, env
    env.pop("LOREGARDEN_REPO_ROOT", None)
    env["PYTHONPATH"] = str(root / "server")
    return [sys.executable, "-m", "loregarden.cli.main", *scenario.args], root / "server", env


def _index(worktree: Path) -> bytes:
    sections = []
    for scenario in SCENARIOS:
        links = "".join(
            f'<a href="/run?scenario={scenario.name}&amp;cli={which}">{html.escape(label)}</a>'
            for which, label in CHECKOUTS.items()
        )
        sections.append(
            f"<section><h2>{html.escape(scenario.title)}</h2>"
            f"<p class=expect>{html.escape(scenario.expect)}</p>"
            f"<nav>{links}</nav></section>"
        )
    return _page(
        "mcp call — terminal surface",
        f"<h1>mcp call — terminal surface</h1>"
        f"<p class=lede>{html.escape(str(worktree))}</p>" + "".join(sections),
    )


def _render(scenario: Scenario, which: str, root: Path) -> bytes:
    """Run the scenario through ``root``'s own CLI and render exactly what came back."""
    argv, cwd, env = _invocation(which, root, scenario)
    heading = f"{scenario.title} — {CHECKOUTS[which]}"
    head = (
        f"<h1>{html.escape(heading)}</h1>"
        f"<p class=lede>{html.escape(str(root))}</p>"
        f"<p class=expect>Expected: {html.escape(scenario.expect)}</p>"
        f"<p class=command>{html.escape(shlex.join(argv))}</p>"
    )
    try:
        done = subprocess.run(  # noqa: S603 - a fixed argv, no shell, no request data in it
            argv,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=SCENARIO_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        # Rendered, not swallowed: a scenario that never returned is a finding
        # about the surface, and a blank page would read as a clean capture.
        return _page(
            heading,
            head + f"<pre class=stderr>no output after {SCENARIO_TIMEOUT_SECONDS}s; "
            "the process was killed</pre>",
        )
    except OSError as exc:
        return _page(heading, head + f"<pre class=stderr>{html.escape(f'{argv[0]}: {exc}')}</pre>")
    exit_css = "exit-0" if done.returncode == 0 else "exit-other"
    return _page(
        heading,
        head
        + _stream_block("stdout", done.stdout)
        + _stream_block("stderr", done.stderr, stderr=True)
        + f'<p class="exit {exit_css}">exit {done.returncode}</p>'
        + '<nav><a href="/">every scenario</a></nav>',
    )


class _Handler(BaseHTTPRequestHandler):
    worktree = Path(".")
    server_version = "LoregardenCliTerminal/1"

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler's own spelling
        route = urlparse(self.path)
        if route.path == "/health":
            self._reply(HTTPStatus.OK, b"ok", content_type="text/plain; charset=utf-8")
            return
        if route.path == "/":
            self._reply(HTTPStatus.OK, _index(self.worktree))
            return
        if route.path == "/run":
            self._run(parse_qs(route.query))
            return
        self._reply(HTTPStatus.NOT_FOUND, _page("not found", "<h1>not found</h1>"))

    def _run(self, query: dict[str, list[str]]) -> None:
        asked = query.get("scenario", [""])[0]
        scenario = _BY_NAME.get(asked)
        if scenario is None:
            self._not_found("scenario", asked, list(_BY_NAME))
            return
        which = query.get("cli", ["this"])[0]
        if which not in CHECKOUTS:
            self._not_found("checkout", which, list(CHECKOUTS))
            return
        root = _checkout_root(which, self.worktree)
        if root is None:
            self._reply(
                HTTPStatus.NOT_FOUND,
                _page(
                    "checkout unresolved",
                    f"<h1>{html.escape(CHECKOUTS[which])} could not be resolved</h1>"
                    "<p class=expect>The scenario is not run against a guessed path: a refusal "
                    "captured from the wrong checkout would be the one wrong thing this page "
                    "could show.</p>",
                ),
            )
            return
        self._reply(HTTPStatus.OK, _render(scenario, which, root))

    def _not_found(self, what: str, asked: str, known: list[str]) -> None:
        self._reply(
            HTTPStatus.NOT_FOUND,
            _page(
                f"unknown {what}",
                f"<h1>unknown {html.escape(what)} {html.escape(asked)!r}</h1>"
                f"<p class=lede>known: {html.escape(', '.join(known))}</p>",
            ),
        )

    def _reply(self, status: HTTPStatus, body: bytes, *, content_type: str = "text/html; charset=utf-8") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the base class names it
        # The launcher captures stdout/stderr as the instance's log, so requests
        # go there rather than being dropped.
        print(f"{self.address_string()} {format % args}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True, help="Port to serve on.")
    parser.add_argument("--host", default="127.0.0.1", help="Address to bind (default 127.0.0.1).")
    args = parser.parse_args()
    _Handler.worktree = Path.cwd()
    server = ThreadingHTTPServer((args.host, args.port), _Handler)
    print(f"serving {_Handler.worktree} on http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("stopped", flush=True)
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
