"""Loregarden's templates for local instances, built on `lore_eden.instances`.

Two templates, one per way of testing a change:

- **client** — a Vite dev client from any worktree, proxied to a server
  instance: main for a UI-only change, a branch server otherwise. The proxy
  target reaches Vite as ``LOREGARDEN_API_TARGET`` (see `client/vite.config.ts`).
- **server** — a control plane from any worktree, on its own port and its own
  database: a snapshot of main's (the default) or a fresh one.

A branch server runs in sandbox mode. Its snapshot describes main's live agent
runs and worktrees, and an ordinary boot acts on that description — adopting
run processes, failing runs it thinks were interrupted, pruning worktrees,
resuming orchestrations. In a snapshot every one of those would be done to
main's machinery. See `Settings.sandbox`.

Worktrees are offered as choices from ``git worktree list`` of the repo root
rather than accepted as free text: the parameter becomes a working directory
and a ``LOREGARDEN_REPO_ROOT``, and anything outside this repository's own
worktrees has no business being either.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from lore_eden.instances import (
    FileInstanceRegistry,
    InstanceKind,
    InstanceManager,
    InstanceRecord,
    InstanceRole,
    InstanceTemplate,
    LaunchContext,
    LaunchRequest,
    LaunchSpec,
    SelfRegistration,
    TemplateInfo,
    TemplateParam,
    TemplateParamError,
    register_self,
    resolve_params,
)
from loregarden.config import settings
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.path_resolve import resolve_sqlite_path, sqlite_url_for_path
from loregarden.services.review_kit import snapshot_captures
from loregarden.services.settled_file_change import SettledFileChange
from loregarden.services.signal_relay import SignalRelay, Terminated
from loregarden.services.workspace_instance_templates import WorkspaceTemplateSource

logger = logging.getLogger(__name__)

PROJECT = "loregarden"
MAIN_TARGET = "main"
SERVER_PORT_RANGE = (8100, 8199)
CLIENT_PORT_RANGE = (5180, 5299)
#: A fresh worktree syncs its virtualenv before uvicorn starts.
SERVER_READY_TIMEOUT_SECONDS = 300.0
#: A fresh worktree runs `npm ci` before Vite starts.
CLIENT_READY_TIMEOUT_SECONDS = 600.0
#: How long a stopped branch server waits for requests still being answered. Without
#: a limit uvicorn waits for them forever, so a stop during one slow request sat out
#: lore-eden's whole 10 s SIGTERM grace and ended in SIGKILL. Kept under that grace.
SERVER_GRACEFUL_SHUTDOWN_SECONDS = 5


class DatabaseMode(StrEnum):
    """What a branch server starts from."""

    #: A copy of main's database, taken at launch.
    SNAPSHOT = "snapshot"
    #: An empty database, schema'd and seeded at boot.
    FRESH = "fresh"


@dataclass(frozen=True)
class Worktree:
    path: Path
    branch: str


def list_worktrees(repo_root: Path) -> list[Worktree]:
    """This repository's worktrees, the primary checkout first."""
    result = run_git(
        ["worktree", "list", "--porcelain"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        # The primary checkout is still launchable; a worktree picker that
        # offers only it is degraded, not wrong. Said, not swallowed.
        logger.warning("git worktree list failed in %s: %s", repo_root, result.stderr.strip())
        return [Worktree(repo_root, "")]
    trees: list[Worktree] = []
    path: Path | None = None
    for line in result.stdout.splitlines():
        if line.startswith("worktree "):
            path = Path(line.removeprefix("worktree "))
        elif line.startswith("branch ") and path is not None:
            trees.append(Worktree(path, line.removeprefix("branch refs/heads/")))
            path = None
        elif line == "detached" and path is not None:
            trees.append(Worktree(path, "(detached)"))
            path = None
    return trees or [Worktree(repo_root, "")]


def _worktree_param() -> tuple[TemplateParam, dict[str, Worktree]]:
    trees = {str(tree.path): tree for tree in list_worktrees(settings.repo_root)}
    return (
        TemplateParam(
            key="worktree",
            label="Worktree",
            description="The checkout to run. Commit or not — it runs what is on disk.",
            required=True,
            default=str(settings.repo_root),
            choices=list(trees),
        ),
        trees,
    )


#: Pages per `Connection.backup` step, and it must stay -1: one step, holding
#: the source read lock for the whole copy.
#:
#: Any N > 0 releases that lock between steps, and SQLite then restarts the
#: entire backup whenever an EXTERNAL process writes the source. Both callers
#: copy a live-written database, so that restart is the normal case, not the
#: edge: measured on a 615 MB source with a writer committing every 50 ms,
#: `remaining` went back UP 1087 times and the copy finished only once the
#: writer stopped, at 61 s, against 0.21 s for -1. The live database is 8.1 GB
#: and takes ~240 s to copy while the dev server writes its WAL in 13 of every
#: 19 seconds, so a stepped copy could never converge at all.
#: `test_the_database_copy_converges_while_main_keeps_writing` holds this.
SNAPSHOT_BACKUP_PAGES = -1

#: How often the progress watcher stats the destination. The caller does the
#: rate limiting on top of this (see `sandbox_snapshot`, which prints at most
#: one line per 2 s and only on a TTY); one `stat` twice a second costs nothing.
PROGRESS_POLL_SECONDS = 0.5

#: sqlite3's own `Connection.backup(progress=…)` signature: (status, remaining,
#: pagecount). `pagecount` is the total, so the first call already carries the
#: size of the whole copy.
BackupProgress = Callable[[int, int, int], None]


def _page_geometry(connection: sqlite3.Connection) -> tuple[int, int]:
    """The source's ``(page_count, page_size)``, known before the first byte moves."""
    pages = connection.execute("PRAGMA page_count").fetchone()[0]
    size = connection.execute("PRAGMA page_size").fetchone()[0]
    return int(pages), int(size)


@contextlib.contextmanager
def _progress_watcher(
    target: Path, pagecount: int, page_size: int, progress: BackupProgress | None
) -> Iterator[None]:
    """Report the copy's real progress from the destination's measured growth.

    A single-step backup cannot report through sqlite's own callback — that
    fires once, on completion, which is the four minutes of silence this
    replaces. The destination does grow throughout the step, though, because
    the destination pager spills to the file as its cache fills: measured
    18.7 → 53.2 → 87.8 → 123.2 MB across one 123 MB copy. So the fraction
    reported here is read from the bytes actually on disk over a page count
    known up front — a true percentage, not a spinner.

    The callback keeps sqlite's own ``(status, remaining, pagecount)`` shape, so
    a caller cannot tell where the numbers came from and needs no change.
    """
    if progress is None or pagecount <= 0 or page_size <= 0:
        yield
        return

    stop = threading.Event()

    def watch() -> None:
        while not stop.wait(PROGRESS_POLL_SECONDS):
            try:
                written = target.stat().st_size // page_size
            # silent-ok: the destination does not exist until the backup's first
            # spill, and the next poll 0.5 s later reads it; the copy's own
            # failure is raised by `backup` on the calling thread regardless.
            except OSError:
                continue
            # The file exists, empty, from the moment the backup opens it, so a
            # poll that lands before the first spill measures nothing written.
            # That is not a reading: it would report 0% as if it were measured.
            if written == 0:
                continue
            progress(0, max(pagecount - written, 0), pagecount)

    thread = threading.Thread(target=watch, name="snapshot-progress", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=PROGRESS_POLL_SECONDS * 4)


def snapshot_database(target: Path, *, progress: BackupProgress | None = None) -> None:
    """A consistent copy of main's database, taken while main keeps writing.

    Through SQLite's backup API rather than a file copy: a copy of a WAL
    database taken mid-write can be torn, and one missing its ``-wal`` file is
    missing whatever has not been checkpointed yet.

    The copy is one `backup` step (`SNAPSHOT_BACKUP_PAGES` is -1), which holds
    the source read lock throughout, so an external writer cannot restart it.
    That is what makes it converge against a source main is still writing.

    ``progress`` keeps sqlite's own ``(status, remaining, pagecount)`` shape,
    but a single step would only fire it on completion — which is the four
    minutes of total silence this replaced. So it is driven instead from the
    destination's measured growth over the source's page count, which is known
    before the first byte moves: a true percentage rather than a spinner. See
    `_progress_watcher`.
    """
    source = resolve_sqlite_path(settings.database_url, settings.repo_root)
    with sqlite3.connect(f"file:{source}?mode=ro", uri=True) as src, sqlite3.connect(target) as dst:
        pagecount, page_size = _page_geometry(src)
        with _progress_watcher(target, pagecount, page_size, progress):
            src.backup(dst, pages=SNAPSHOT_BACKUP_PAGES)


class ServerTemplate:
    def _info(self) -> tuple[TemplateInfo, dict[str, Worktree]]:
        worktree, trees = _worktree_param()
        info = TemplateInfo(
            name=f"{PROJECT}/server",
            kind=InstanceKind.SERVER,
            description="A control plane from a worktree, on its own port and database (sandboxed).",
            params=[
                worktree,
                TemplateParam(
                    key="database",
                    label="Database",
                    description="A snapshot of main's data, or an empty database.",
                    default=DatabaseMode.SNAPSHOT,
                    choices=list(DatabaseMode),
                ),
            ],
        )
        return info, trees

    def describe(self) -> TemplateInfo:
        return self._info()[0]

    def build(self, request: LaunchRequest, ctx: LaunchContext) -> LaunchSpec:
        info, trees = self._info()
        values = resolve_params(info, request.params)
        tree = trees[values["worktree"]]
        server_dir = tree.path / "server"
        if not (server_dir / "pyproject.toml").is_file():
            raise TemplateParamError(f"{tree.path} has no server/pyproject.toml to run")
        db_path = ctx.instance_dir / "loregarden.db"
        captures_dir = ctx.instance_dir / "review-captures"
        if DatabaseMode(values["database"]) == DatabaseMode.SNAPSHOT:
            snapshot_database(db_path)
            snapshot_captures(captures_dir)
        return LaunchSpec(
            project=PROJECT,
            name=request.name or f"server-{tree.branch or tree.path.name}",
            kind=InstanceKind.SERVER,
            command=[
                "uv",
                "run",
                "--project",
                str(server_dir),
                "uvicorn",
                "loregarden.main:app",
                "--host",
                "{host}",
                "--port",
                "{port}",
                "--timeout-graceful-shutdown",
                str(SERVER_GRACEFUL_SHUTDOWN_SECONDS),
            ],
            cwd=server_dir,
            env={
                "LOREGARDEN_REPO_ROOT": str(tree.path),
                "LOREGARDEN_DATABASE_URL": sqlite_url_for_path(db_path),
                "LOREGARDEN_SANDBOX": "1",
                "LOREGARDEN_MCP_URL": "{url}/mcp",
                "LOREGARDEN_DEV_PORT": "{port}",
                # Main's memory lives outside the database; a sandbox that
                # inherited these would write its experiments into it.
                "LOREGARDEN_OBSIDIAN_VAULT_DIR": "",
                "LOREGARDEN_MEMORY_SQLITE_URL": "",
                "LOREGARDEN_REVIEW_CAPTURES_DIR": str(captures_dir),
            },
            port_range=SERVER_PORT_RANGE,
            health_path="/health",
            ready_timeout_seconds=SERVER_READY_TIMEOUT_SECONDS,
            labels={
                "branch": tree.branch,
                "worktree": str(tree.path),
                "database": values["database"],
            },
        )


class ClientTemplate:
    def _info(self, registry: FileInstanceRegistry) -> tuple[TemplateInfo, dict[str, Worktree]]:
        worktree, trees = _worktree_param()
        branch_servers = [
            record.id
            for record in registry.scan(PROJECT).records
            if record.kind == InstanceKind.SERVER and record.managed and registry.is_alive(record)
        ]
        info = TemplateInfo(
            name=f"{PROJECT}/client",
            kind=InstanceKind.CLIENT,
            description="A dev client from a worktree, pointed at main or at a branch server.",
            params=[
                worktree,
                TemplateParam(
                    key="target",
                    label="Server",
                    description="main for a UI-only change; a branch server for a server change.",
                    default=MAIN_TARGET,
                    choices=[MAIN_TARGET, *branch_servers],
                ),
            ],
        )
        return info, trees

    def describe(self) -> TemplateInfo:
        return self._info(get_registry())[0]

    def build(self, request: LaunchRequest, ctx: LaunchContext) -> LaunchSpec:
        info, trees = self._info(ctx.registry)
        values = resolve_params(info, request.params)
        tree = trees[values["worktree"]]
        client_dir = tree.path / "client"
        if not (client_dir / "package.json").is_file():
            raise TemplateParamError(f"{tree.path} has no client/package.json to run")
        target = _resolve_target(ctx.registry, values["target"])
        return LaunchSpec(
            project=PROJECT,
            name=request.name or f"client-{tree.branch or tree.path.name}",
            kind=InstanceKind.CLIENT,
            command=[
                "sh",
                "-c",
                # The node preflight comes first, and any non-zero exit stops
                # the command: under a Node older than client/package.json
                # engines.node, Vite dies on syntax it cannot parse and still
                # exits 0, so the instance would report only a readiness
                # timeout naming neither Node nor the version needed. Refused
                # here, a bad node costs neither an `npm ci` nor a Vite start,
                # and the checker's own stderr (version found, range required)
                # is inherited into the instance log. The range is the
                # checker's to read from client/package.json; it is never
                # copied into Python. Non-zero rather than exit 1, because the
                # checker's exit 2 ("cannot check the Node version") is no
                # evidence the bad state was avoided.
                "node scripts/check-node-version.cjs || exit $?; "
                'test -d node_modules || npm ci; exec npm run dev -- --host "$1" --port "$2" --strictPort',
                "vite",
                "{host}",
                "{port}",
            ],
            cwd=client_dir,
            env={"LOREGARDEN_API_TARGET": target.url},
            port_range=CLIENT_PORT_RANGE,
            # Vite answers its index as soon as it is listening.
            health_path="/",
            ready_timeout_seconds=CLIENT_READY_TIMEOUT_SECONDS,
            target_instance_id=target.id,
            labels={"branch": tree.branch, "worktree": str(tree.path), "api": target.url},
        )


def _resolve_target(registry: FileInstanceRegistry, target: str) -> InstanceRecord:
    record = registry.find_main(PROJECT) if target == MAIN_TARGET else registry.get(target)
    if record is None or not registry.is_alive(record):
        if target == MAIN_TARGET:
            raise TemplateParamError(
                "No main server is registered. Start it with `task server` "
                "(it registers itself), or point the client at a branch server."
            )
        raise TemplateParamError(f"Server {target} is no longer running")
    return record


@lru_cache(maxsize=1)
def get_registry() -> FileInstanceRegistry:
    return FileInstanceRegistry()


def _code_templates() -> dict[str, list[InstanceTemplate]]:
    """Loregarden's own templates, which only its own workspace has."""
    return {PROJECT: [ClientTemplate(), ServerTemplate()]}


@lru_cache(maxsize=1)
def get_template_source() -> WorkspaceTemplateSource:
    return WorkspaceTemplateSource(get_registry(), _code_templates)


@lru_cache(maxsize=1)
def get_instance_manager() -> InstanceManager:
    return InstanceManager(get_registry(), get_template_source())


def register_main() -> SelfRegistration | None:
    """Advertise this process as loregarden's main server, when it is a dev server.

    Only `scripts/dev-server.sh` says which port it bound (``LOREGARDEN_DEV_PORT``);
    a test process or the packaged sidecar does not, and advertising a port
    nobody knows would send every client to the wrong place. A launched
    branch server is registered by its launcher, and `register_self` knows
    to leave that record alone.
    """
    if settings.dev_port is None or settings.sandbox:
        return None
    try:
        return register_self(
            get_registry(),
            project=PROJECT,
            name="main",
            kind=InstanceKind.SERVER,
            host=settings.dev_host,
            port=settings.dev_port,
            labels={"worktree": str(settings.repo_root)},
        )
    except OSError:
        # Discovery is a convenience beside the control plane, not part of
        # it: an unwritable home directory must not stop the server booting.
        # Logged, so a client that cannot find main has a reason on record.
        logger.exception("could not register this server in the local instance registry")
        return None


@dataclass(frozen=True)
class SelfAdvertisement:
    """How a process started outside the launcher describes itself to the registry."""

    name: str
    kind: InstanceKind
    role: InstanceRole
    host: str
    port: int
    health_path: str
    labels: Mapping[str, str]


def run_registered(
    advertisement: SelfAdvertisement,
    command: Sequence[str],
    *,
    report: Callable[[str], None],
    environ: Mapping[str, str] | None = None,
    restart_on: Path | None = None,
) -> int:
    """Run `command` registered in the local instance registry; return its status.

    For processes that cannot register themselves — a Vite client, or a server
    whose own `register_main` stands down (a sandbox). The record names this
    wrapper's pid, which lives exactly as long as the command, and is removed
    when the command exits. A failure to register is reported and the command
    still runs: discovery is a convenience beside it, as in `register_main`.

    With `restart_on`, the command is stopped and started again, under the same
    registration, each time that file changes and settles
    (`settled_file_change`): how the dev client picks up a dependency install.
    """
    registration: SelfRegistration | None = None
    with SignalRelay() as relay:
        try:
            try:
                registration = register_self(
                    get_registry(),
                    project=PROJECT,
                    name=advertisement.name,
                    kind=advertisement.kind,
                    role=advertisement.role,
                    host=advertisement.host,
                    port=advertisement.port,
                    health_path=advertisement.health_path,
                    labels=dict(advertisement.labels),
                )
            except OSError as exc:
                report(
                    f"instance: could not register {PROJECT}/{advertisement.name} ({exc}); "
                    "running it unregistered, so nothing can discover it"
                )
            if registration is not None:
                report(
                    f"instance: registered {registration.record.id} at {registration.record.url}"
                )
            env = environ or os.environ
            if restart_on is None:
                return relay.run(command, env, None)
            watched = SettledFileChange(restart_on)
            while (
                code := relay.run_until(command, env, None, restart_when=watched.changed)
            ) is None:
                report(f"instance: {restart_on} changed; restarting {advertisement.name}")
            return code
        except Terminated as stopped:
            return 128 + stopped.signum
        finally:
            if registration is not None:
                _release(registration, report)


def _release(registration: SelfRegistration, report: Callable[[str], None]) -> None:
    try:
        registration.release()
    except OSError as exc:
        # The pid in the record dies with this process, so every reader already
        # sees it as exited; the stale file is cosmetic until the next start
        # under the same id overwrites it.
        report(f"instance: could not remove record {registration.record.id} ({exc})")
