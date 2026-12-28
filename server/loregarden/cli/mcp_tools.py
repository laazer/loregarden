"""`loregarden mcp` — run any MCP tool from a terminal, without the control-plane server.

The MCP surface is normally reached over HTTP (`POST /mcp`) or the stdio proxy, both of
which assume a running server. `execute_tool` itself only needs a DB session, so these
subcommands dispatch it in-process against the same SQLite file the server uses:

    loregarden mcp list
    loregarden mcp describe loregarden_get_ticket
    loregarden mcp call loregarden_get_ticket ticket_id=42

Arguments are `key=value` pairs coerced through the tool's own JSON Schema, or a whole
JSON object via `--json`. `key=@path` reads the value from a file (`key=@-` from stdin),
which is how long content gets in without pasting it onto a command line.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Protocol, cast

from loregarden.cli.errors import UsageError
from loregarden.cli.main_build import run_on_main_build
from loregarden.cli.server_scheduler import start_on_server
from loregarden.config import DEFAULT_DATABASE_URL, resolved_database_path, settings
from loregarden.core.json_payload import parse_object
from loregarden.db import session as db_session
from loregarden.db.migrations import MIGRATIONS
from loregarden.db.migrations_runner import unknown_migration_ids
from loregarden.db.shared_database_guard import (
    CODE_ROOT,
    UnshippedMigrationError,
    primary_checkout,
)
from loregarden.mcp.caller import (
    CLAUDE_SESSION_ENV,
    CLI_CLIENT,
    chat_run_id_from_env,
    chat_turn_caller,
    claude_session_ref,
    mcp_client,
    orchestrated_from_env,
    run_id_from_env,
)
from loregarden.mcp.tool_ids import READ_ONLY_MCP_TOOLS, McpTool
from loregarden.mcp.tools import TOOL_DEFINITIONS, execute_tool
from loregarden.services.operations import Transport
from loregarden.services.path_resolve import collides, resolve_sqlite_path
from loregarden.services.scheduling import orchestration_scheduler
from loregarden.services.tool_call_ledger import record_dispatch
from loregarden.services.tool_telemetry import DECISION_EXECUTED, DECISION_FAILED
from sqlalchemy.exc import OperationalError
from sqlmodel import Session

TOOL_PREFIX = "loregarden_"


def _tool_def(name: str) -> dict[str, Any]:
    """Resolve a tool by name, accepting the name with or without its prefix."""
    candidates = {name, f"{TOOL_PREFIX}{name}"}
    for tool in TOOL_DEFINITIONS:
        if tool["name"] in candidates:
            return tool
    raise UsageError(f"Unknown tool: {name}. Run `list` to see the {len(TOOL_DEFINITIONS)} tools.")


def _properties(tool: dict[str, Any]) -> dict[str, Any]:
    return tool.get("inputSchema", {}).get("properties", {})


def _read_value_source(raw: str) -> str:
    """Expand a `@path` / `@-` value into its file or stdin contents."""
    if not raw.startswith("@"):
        return raw
    ref = raw[1:]
    if ref == "-":
        return sys.stdin.read()
    path = Path(ref)
    if not path.is_file():
        raise UsageError(f"No such file: {ref}")
    return path.read_text()


def _coerce_scalar(raw: str, *, key: str, kind: str) -> Any:
    if kind == "integer":
        try:
            return int(raw)
        except ValueError as exc:
            raise UsageError(f"{key} must be an integer: {raw!r}") from exc
    if kind == "number":
        try:
            return float(raw)
        except ValueError as exc:
            raise UsageError(f"{key} must be a number: {raw!r}") from exc
    if kind == "boolean":
        lowered = raw.strip().lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off"):
            return False
        raise UsageError(f"{key} must be a boolean (true/false): {raw!r}")
    return raw


def _coerce_structured(raw: str, *, key: str, kind: str) -> Any:
    """Parse an array/object value: JSON when it looks like JSON, else a text fallback."""
    text = raw.strip()
    if text.startswith(("[", "{")):
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise UsageError(f"{key} is not valid JSON: {exc}") from exc
    if kind == "object":
        raise UsageError(f"{key} must be a JSON object")
    # Arrays accept comma- or newline-separated text; the tool layer re-normalizes.
    separator = "\n" if "\n" in raw else ","
    return [part.strip() for part in raw.split(separator) if part.strip()]


def _coerce_value(raw: str, *, key: str, schema: dict[str, Any]) -> Any:
    kind = schema.get("type", "string")
    if kind in ("array", "object"):
        return _coerce_structured(raw, key=key, kind=kind)
    return _coerce_scalar(raw, key=key, kind=kind)


def parse_pair_arguments(tool: dict[str, Any], pairs: list[str]) -> dict[str, Any]:
    """Turn `key=value` CLI pairs into a tool argument mapping, typed by the schema."""
    properties = _properties(tool)
    arguments: dict[str, Any] = {}
    for pair in pairs:
        key, separator, raw = pair.partition("=")
        key = key.strip()
        if not separator or not key:
            raise UsageError(f"Expected key=value, got {pair!r}")
        if key not in properties:
            known = ", ".join(sorted(properties)) or "(none)"
            raise UsageError(f"{tool['name']} has no argument {key!r}. Accepts: {known}")
        arguments[key] = _coerce_value(_read_value_source(raw), key=key, schema=properties[key])
    return arguments


def _parse_json_arguments(raw: str) -> dict[str, Any]:
    text = sys.stdin.read() if raw.strip() == "-" else _read_value_source(raw)
    try:
        parsed = parse_object(text)
    except json.JSONDecodeError as exc:
        raise UsageError(f"--json is not valid JSON: {exc}") from exc
    if parsed is None:
        raise UsageError("--json must be a JSON object")
    return parsed


def build_arguments(tool: dict[str, Any], *, json_arg: str | None, pairs: list[str]) -> dict:
    """Merge `--json` and `key=value` arguments; pairs win on conflict."""
    arguments = _parse_json_arguments(json_arg) if json_arg else {}
    arguments.update(parse_pair_arguments(tool, pairs))
    return arguments


def _format_tool_list(*, as_json: bool) -> str:
    if as_json:
        return json.dumps(TOOL_DEFINITIONS, indent=2)
    width = max(len(tool["name"]) for tool in TOOL_DEFINITIONS)
    lines = [
        f"{tool['name']:<{width}}  {tool.get('description', '')}"
        for tool in sorted(TOOL_DEFINITIONS, key=lambda t: t["name"])
    ]
    return "\n".join(lines)


def _format_tool_schema(tool: dict[str, Any]) -> str:
    payload = {
        "name": tool["name"],
        "description": tool.get("description", ""),
        "inputSchema": tool.get("inputSchema", {}),
    }
    return json.dumps(payload, indent=2)


def _is_read_only(name: str) -> bool:
    """Whether `name` only reads. An unrecognised name is treated as a write."""
    try:
        return McpTool(name) in READ_ONLY_MCP_TOOLS
    except ValueError:
        # silent-ok: the ValueError IS the answer — an unknown tool is not on the
        # read-only list, and False fails closed by treating it as a write
        return False


class StaleBuildError(UsageError):
    """A write refused because this build does not know every migration the database has.

    `refusal` is the reason without the remedy, which depends on who catches it:
    `mcp call` hands the call to main's build, anything else reports it.
    """

    def __init__(self, message: str, refusal: str) -> None:
        super().__init__(message)
        self.refusal = refusal


def refuse_stale_write(name: str, *, allow_stale: bool, supervised: bool) -> None:
    """Refuse a write from a build older than the database it would write to.

    Reading from a database migrated by newer code is survivable; writing to it
    is not. A build that predates a column writes rows without it and they look
    fine — 38 tickets were once created this way, each carrying the default
    `ticket_number = 0`, which silently broke id resolution for all of them and
    set up a collision with the next ticket the real application would issue.

    The drift was detectable the whole time: the runner logs it on every startup.
    Logging it left the decision to whoever read the scrollback, so this is the
    same fact with the decision made.

    A supervised run cannot waive it: ``allow_stale`` is ignored there and the
    check runs anyway. The waiver exists for a person who has confirmed the
    write is unaffected; agents told about it by the refusal took it on 251 of
    the 364 runs that used it (30 days to 2026-09-30), which made the guard a
    speed bump. Ignored rather than rejected, because agents also pass it out of
    habit, and a write against a current database should still go through.
    """
    if _is_read_only(name):
        return
    if allow_stale and not supervised:
        return
    unknown = unknown_migration_ids(db_session.engine, {mid for mid, _ in MIGRATIONS})
    if not unknown:
        return
    detail = (
        f"Refusing to run {name}: this build does not know "
        f"{len(unknown)} migration(s) already applied to the database "
        f"({', '.join(unknown[:3])}"
        + (", …" if len(unknown) > 3 else "")
        + "). Writing from a build older than the database produces rows the "
        "current code cannot spell."
    )
    if supervised:
        raise StaleBuildError(
            f"{detail} --allow-stale does not apply to a supervised run, and this "
            "run cannot fix the build: report this refusal in your stage output so "
            "the operator can update the checkout that runs this CLI. Read-only "
            "tools still work.",
            detail,
        )
    raise StaleBuildError(
        f"{detail} Update this checkout, or pass --allow-stale if you have "
        "confirmed the write is unaffected.",
        detail,
    )


class PrimaryCheckoutWriteError(UsageError):
    """A write refused because this build *is* the primary checkout's.

    Deliberately not a `StaleBuildError`: `_run_tool` catches that one and hands
    the call to main's build, so a refusal that subclassed it would be performed
    rather than reported.
    """


def refuse_primary_checkout_write(name: str) -> None:
    """Refuse a write made from the primary checkout against its own live database.

    The primary checkout is routinely parked on another session's branch, so a
    write from here comes from a build that is not what main ships — the same
    hazard `refuse_stale_write` covers only the migration-shaped half of. Rather
    than ask "is this build what main ships" (a HEAD-versus-`origin/main`
    predicate that would refuse ordinary development), this uses the proxy "the
    code root IS the primary checkout", with `data/cli-main-build` — a detached
    worktree pinned to `origin/main` — as the sanctioned escape.

    Two resolved-path facts, ANDed, and neither alone refuses:

    (b) the target IS the live control-plane database, derived through config's
        own default url. A `task sandbox` copy, a snapshot, a launched
        instance's database and a test database are four different files, and
        all are legitimate write targets from here.

        Asked as IDENTITY, through `path_resolve.collides`, not as resolved
        strings. `Path.resolve()` normalizes symlinks, `..` and relative
        segments but does NOT fold case, and APFS — the filesystem this control
        plane runs on — does, so a `DATA/` spelling and a `data/` spelling of
        the same directory reach ONE file with one inode under two different
        strings. `resolved_database_path()` is whatever
        `LOREGARDEN_DATABASE_URL` says, so a string comparison lets any second
        spelling of the live database — a case-variant directory, or a hardlink,
        which needs no help from the filesystem — answer "not live" for a write
        that lands squarely in it. Comparing `(st_dev, st_ino)` is one condition
        rather than an enumeration of the ways two names reach one file. Where
        either path has no inode yet, `collides` falls back to resolved-string
        equality, which is why a database that does not exist yet is still
        refusable. Identity, never containment: `<primary>/data/cli-main-build`
        is the remedy this refusal names, and the database under its own `data/`
        is a different file that has to stay writable.

    (a) the code root is the same directory as the primary checkout — the same
        identity question as (b), asked the same way, because the same
        case-folding gap sits between `Path(__file__).resolve()` and the path
        git reports for the checkout.
        Resolved-root EQUALITY, not containment: `<primary>/data/cli-main-build`
        is a linked worktree nested *under* the primary, and it is where this very
        refusal sends the operator, so a containment test would reject the only
        remedy it offers. Keyed on the code root and not `settings.repo_root`,
        because `scripts/loregarden-cli.sh` exports `LOREGARDEN_REPO_ROOT=<primary>`
        from every checkout — a predicate on that refuses every worktree's writes
        while its reads still pass, the exact inversion of what this is for.

    They are evaluated in that order, (b) then (a), and the order is load-bearing
    even though the conjunction is not. (b) is path resolution and a `stat`, and
    cannot raise — `resolve()` keeps its default `strict=False` and `file_id`
    treats a missing inode as an answer; (a) asks git, which *can* fail, and `primary_checkout` raises rather than
    returning None when it cannot tell which repository a checkout belongs to —
    a linked worktree whose admin directory under `.git/worktrees/` has been
    pruned, say, which `git rev-parse --git-common-dir` exits 128 for. Asking the
    topology question first asks it unconditionally, so such a checkout would have
    EVERY `mcp call` write refused, its own sandbox copy included, with a
    migration-flavoured `UnshippedMigrationError` escaping to `cli/main.py`'s
    generic handler at `EXIT_ERROR` instead of this refusal at `EXIT_USAGE` — for
    a write making no migration, which before this guard existed went straight
    through. Deciding the target first means a non-live target never asks git.

    Unwaivable, and a leaf: a resolved Path and a git topology question, no
    session and no migration ledger, so it can be raised before `init_db` has
    touched anything. When the question *is* asked and git cannot answer, the
    raise propagates rather than being swallowed: catching it and returning turns
    "I cannot tell" into "go ahead", the one failure mode that leaves no trace.
    """
    if _is_read_only(name):
        # A read is safe here whatever the topology, so the question is not even
        # asked: an unreadable repository must not be able to fail a read.
        return
    code_root = CODE_ROOT.resolve()
    live = resolve_sqlite_path(DEFAULT_DATABASE_URL, code_root)
    if collides(live, resolved_database_path()) is None:
        return
    if collides(code_root, primary_checkout(CODE_ROOT)) is None:
        return
    raise PrimaryCheckoutWriteError(
        f"Refusing to run {name}: this is the primary checkout ({code_root}), and the "
        "target is its live control-plane database. The primary checkout is routinely "
        "parked on another session's branch, so a write from here comes from a build "
        "that is not what main ships — 38 tickets were once created that way, each "
        "carrying ticket_number = 0, which broke id resolution for all of them. Three "
        "ways to make this write: the run's attached MCP server "
        f"(`mcp__loregarden__{name}`; under Codex, the `loregarden` server's `{name}`); "
        "the worktree this work is being done in (`<that worktree>/scripts/"
        f"loregarden-cli.sh mcp call {name} …`); or main's own build at "
        f"`{code_root}/data/cli-main-build/scripts/loregarden-cli.sh mcp call {name} "
        "…`. Reads are not refused here: every read-only tool works from this checkout."
    )


class ReadOnlyDatabaseError(RuntimeError):
    """A write this process cannot make: the database is read-only to it."""


class _SqliteError(Protocol):
    #: Set on every `sqlite3.Error` since Python 3.11.
    sqlite_errorcode: int


def _is_read_only_database(exc: OperationalError) -> bool:
    # The database is SQLite and only SQLite, so the driver error is sqlite3's.
    # The low byte is the primary code, whatever extended code rides above it.
    return cast(_SqliteError, exc.orig).sqlite_errorcode & 0xFF == sqlite3.SQLITE_READONLY


def _read_only_database_error(name: str, exc: OperationalError) -> ReadOnlyDatabaseError:
    """Say why the write failed and where it goes instead.

    This CLI is the fallback for a run with no MCP server attached, and it opens
    the database file itself. A sandboxed agent (Codex's `workspace-write`) may
    read that file but not write it, so from inside one every write fails here;
    the run's attached `loregarden` MCP server writes from outside the sandbox.
    Two blobert canary stages on 2026-12-08 took this path instead of their MCP
    tools and blocked on the bare `OperationalError`, read as "loregarden is down".
    """
    return ReadOnlyDatabaseError(
        f"{name} could not write: the database at {resolved_database_path()} is read-only to "
        f"this process ({exc.orig}). This happens inside a sandboxed agent run, which may "
        "read that file but not write it. Call the tool through the run's attached "
        f"`loregarden` MCP server instead: `mcp__loregarden__{name}` (Claude Code names it "
        f"so; under Codex it is the `loregarden` server's `{name}` tool, reachable from code "
        f"mode as `tools.mcp__loregarden__{name}`). Read-only tools still work from this CLI."
    )


class BuildAheadOfDatabaseError(RuntimeError):
    """A read that failed because this build's model is ahead of the database's schema."""


def _names_missing_schema(exc: OperationalError) -> bool:
    """Whether SQLite refused the statement for a column or table it does not have.

    The primary code for both is `SQLITE_ERROR`; the two messages are what
    separates a schema the database lacks from any other statement error, and
    sqlite3 exposes no narrower code for them.
    """
    if cast(_SqliteError, exc.orig).sqlite_errorcode & 0xFF != sqlite3.SQLITE_ERROR:
        return False
    return str(exc.orig).startswith(("no such column", "no such table"))


def _main_build_root() -> str:
    """Where main's own build sits, for a message that must not raise.

    `primary_checkout` raises rather than guessing when git cannot say which
    repository a checkout belongs to. That contract is right for a guard and
    wrong inside an error message: raising here would replace the diagnosis with
    an unrelated `UnshippedMigrationError` and lose the failure it explains.
    """
    try:
        return f"{primary_checkout(CODE_ROOT)}/data/cli-main-build"
    except UnshippedMigrationError:
        return "<the primary checkout>/data/cli-main-build"


def _build_ahead_error(
    name: str, exc: OperationalError, pending: list[str]
) -> BuildAheadOfDatabaseError:
    """Say that this build is ahead of the database it read, and name the remedy.

    `refuse_stale_write` covers the other direction — a build OLDER than the
    database, for writes — with a diagnosable message. There was no counterpart
    for a build NEWER than the database, for reads, though every worktree off an
    integration branch carrying an unlanded additive migration is in exactly
    that state: `open_db_for_read` migrates nothing (it must not migrate the
    live database), so the first statement selecting the new column dies on a
    raw `OperationalError` naming one column, with nothing saying the build is
    ahead and nothing naming what to do. That contradicts the "reads work from
    any checkout" sentence this CLI's own docs carry at four sites.

    Not a refusal: a read that touches no unapplied column still works, and
    refusing every read from such a worktree would take away more than the
    confusion is worth. This diagnoses the failure that actually happens.
    """
    return BuildAheadOfDatabaseError(
        f"{name} could not read the database at {resolved_database_path()}: this build "
        f"carries {len(pending)} migration(s) it has not applied there "
        f"({', '.join(pending[:3])}{', …' if len(pending) > 3 else ''}), so its model knows "
        f"schema the database lacks ({exc.orig}). That is expected from a worktree on an "
        "integration branch: a worktree build deliberately migrates nothing in the shared "
        "database. Call the tool through the run's attached `loregarden` MCP server "
        f"(`mcp__loregarden__{name}`; under Codex, the `loregarden` server's `{name}`), or "
        "run this CLI from main's own build at "
        f"`{_main_build_root()}/scripts/loregarden-cli.sh`. "
        "Once this branch's migration lands on main, main's server applies it and this read "
        "works from here too."
    )


@contextmanager
def _recorded_call(
    session: Session, name: str, arguments: dict[str, Any], *, run_id: str, record: bool
) -> Iterator[None]:
    """Name the CLI as the caller, and record a write in `mcp_tool_calls` as dispatch does.

    A CLI write reached no ledger at all: dispatch records in `protocol`, and the
    CLI calls `execute_tool` directly. Reads are not recorded, because a read
    from a worktree opens the database for reading only.
    """
    started = time.monotonic()
    with mcp_client(CLI_CLIENT, _cli_ref()):
        try:
            yield
        except Exception:
            session.rollback()
            if record:
                _record(session, name, arguments, DECISION_FAILED, started, run_id)
            raise
        if record:
            _record(session, name, arguments, DECISION_EXECUTED, started, run_id)


def _cli_ref() -> str:
    """The session behind this CLI call: the Claude Code session that ran it, else its parent."""
    return claude_session_ref(os.environ.get(CLAUDE_SESSION_ENV, "")) or f"pid:{os.getppid()}"


def _record(
    session: Session,
    name: str,
    arguments: dict[str, Any],
    decision: str,
    started: float,
    run_id: str,
) -> None:
    record_dispatch(
        session,
        name=name,
        arguments=arguments,
        decision=decision,
        decision_ms=int((time.monotonic() - started) * 1000),
        transport_run_id=run_id,
    )


def _run_tool(
    name: str,
    arguments: dict[str, Any],
    *,
    orchestrated: bool,
    run_id: str,
    allow_stale: bool,
) -> str:
    # First, before `init_db`: after it, a refused write from the primary checkout
    # has already run `create_all` and the migrations against the live database,
    # which would make the refusal true about the tool and false about the process.
    refuse_primary_checkout_write(name)
    pending: list[str] = []
    if _is_read_only(name):
        # A read migrates nothing: from a worktree carrying an unshipped
        # migration, `init_db` is refused by `shared_database_guard`. What it
        # returns is this build's own migrations the database has not applied —
        # held so a statement that dies on schema the database lacks can say so.
        pending = db_session.open_db_for_read()
    else:
        db_session.init_db()
    try:
        refuse_stale_write(name, allow_stale=allow_stale, supervised=orchestrated)
    except StaleBuildError as stale:
        # Main's build knows every migration the database can have; see `main_build`.
        return run_on_main_build(
            settings.repo_root, name, arguments, orchestrated=orchestrated, why=stale.refusal
        )
    # The pipeline a write resumes runs in the server, never on a daemon thread
    # in this process, which exits as soon as the tool returns (`server_scheduler`).
    try:
        with (
            orchestration_scheduler(start_on_server),
            Session(db_session.engine) as session,
            _recorded_call(session, name, arguments, run_id=run_id, record=not _is_read_only(name)),
        ):
            return execute_tool(
                session,
                name,
                arguments,
                orchestrated=orchestrated,
                run_id=run_id,
                transport=Transport.CLI,
            )
    except OperationalError as exc:
        if _is_read_only_database(exc):
            raise _read_only_database_error(name, exc) from exc
        if pending and _names_missing_schema(exc):
            raise _build_ahead_error(name, exc, pending) from exc
        raise


def register(sub: argparse._SubParsersAction) -> None:
    """Add the `mcp` tool subcommands to the root CLI's `mcp` group."""
    list_parser = sub.add_parser("list", help="List every MCP tool with its description.")
    list_parser.add_argument("--json", action="store_true", help="Emit full tool definitions.")
    list_parser.set_defaults(run=_run_list)

    describe_parser = sub.add_parser("describe", help="Print one tool's JSON Schema.")
    describe_parser.add_argument("tool")
    describe_parser.set_defaults(run=_run_describe)

    call_parser = sub.add_parser("call", help="Execute a tool and print its JSON result.")
    call_parser.add_argument("tool")
    call_parser.add_argument(
        "args",
        nargs="*",
        metavar="key=value",
        help="Tool arguments. `key=@path` reads the value from a file, `key=@-` from stdin.",
    )
    call_parser.add_argument(
        "--json",
        dest="json_args",
        metavar="JSON",
        help="Arguments as a JSON object; `-` reads stdin, `@path` reads a file.",
    )
    call_parser.add_argument(
        "--allow-stale",
        action="store_true",
        help="Permit a write even when the database carries migrations this build lacks.",
    )
    call_parser.add_argument(
        "--orchestrated",
        action="store_true",
        help="Apply the orchestrated-agent tool policy (denies pipeline-restricted tools).",
    )
    call_parser.set_defaults(run=_run_call)


_VALUE_TAKING_FLAGS = ("--json",)


def hoist_call_flags(argv: list[str]) -> list[str]:
    """Move `call`'s options ahead of its `key=value` arguments.

    argparse stops collecting a variadic positional at the first option, so
    `mcp call tool a=b --orchestrated` would fail as an unrecognized argument. Tool
    arguments are always `key=value` and never start with `-`, so reordering is
    unambiguous. Only tokens after `call` move; the rest of the command line is untouched.

    Only `mcp call` itself: a `call` anywhere else — inside the command that
    `capacity run` or `git change-pr` passes through — is somebody else's word.
    """
    if argv[:2] != ["mcp", "call"]:
        return argv
    split = 2
    head, rest = argv[:split], argv[split:]
    flags: list[str] = []
    positionals: list[str] = []
    index = 0
    while index < len(rest):
        token = rest[index]
        if token == "--":
            positionals.extend(rest[index + 1 :])
            break
        if token.startswith("-") and token != "-":
            flags.append(token)
            if token in _VALUE_TAKING_FLAGS and index + 1 < len(rest):
                index += 1
                flags.append(rest[index])
        else:
            positionals.append(token)
        index += 1
    return [*head, *flags, *positionals]


def _run_list(args: argparse.Namespace) -> str:
    return _format_tool_list(as_json=args.json)


def _run_describe(args: argparse.Namespace) -> str:
    return _format_tool_schema(_tool_def(args.tool))


def _run_call(args: argparse.Namespace) -> str:
    tool = _tool_def(args.tool)
    arguments = build_arguments(tool, json_arg=args.json_args, pairs=args.args)
    # A supervised run's process carries its identity (see `mcp.caller`), so an
    # agent falling back to this CLI gets the pipeline policy without having to
    # remember a flag. `--orchestrated` can only add the policy, never remove it.
    orchestrated = args.orchestrated or orchestrated_from_env(os.environ)
    # A chat turn's shell carries its turn id the same way (`CHAT_RUN_ENV`).
    with chat_turn_caller("" if orchestrated else chat_run_id_from_env(os.environ)):
        return _run_tool(
            tool["name"],
            arguments,
            orchestrated=orchestrated,
            run_id=run_id_from_env(os.environ),
            allow_stale=args.allow_stale,
        )
