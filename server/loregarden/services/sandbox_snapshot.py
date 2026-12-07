"""Copy production's database, review screenshots and memory graphs for a sandbox server to read.

UI built against a fixture or an empty dev database looks fine at three rows and
fails at production volume: the Monitor tab with 138 findings, a memory map of
33 unlinked records, 74 milestones behind one sentence. Each shipped because
nobody had looked at it on real data — and looking took a hand-built launch
config. This makes the copy one call (`loregarden sandbox snapshot`, behind
`task sandbox`).

Everything goes through SQLite's backup API (see `local_instances.snapshot_database`
for why a file copy of a WAL database is not safe), read-only on the source. The
sandbox server that reads these copies runs with `LOREGARDEN_SANDBOX=1`, so it
never adopts main's runs or worktrees, and its memory writes land in the copies.

Two phases, and the difference between them is the point. The ticket database is
a measured 1,979,411 pages — 8.11 GB, about four minutes at ~34 MB/s — and the
memory graphs are kilobytes apiece. So a graph that cannot be read costs its own
workspace and nothing else: it is named, skipped, and the run still exits 0,
because dying there costs the four minutes again. Only a database-phase failure,
or a lock held by a live run, is non-zero.

HARD CONSTRAINT on the output channel. `scripts/sandbox.sh` redirects this
command's **stdout** into `env.sh` and then `source`s it, so stdout carries only
`export …` lines and one `#` comment. Every human line here goes to **stderr**;
a `print()` to stdout is a bash syntax error and the sandbox dies on the fix.
And `cli/main.py` renders an escaping exception as `TypeName: str(exc)` with no
traceback, so `SandboxSnapshotError`'s own message has to carry the phase, the
absolute path, what was attempted and the remediation by itself.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sqlite3
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from loregarden.config import resolved_memory_sqlite_path
from loregarden.models.domain import MemoryGraphStatus, SnapshotPhase, utcnow
from loregarden.services.local_instances import snapshot_database
from loregarden.services.review_kit import snapshot_captures
from loregarden.services.sqlite_header import BASE_GRAPH_LABEL, sniff_sqlite_header
from pydantic import BaseModel, Field, ValidationError

CAPTURES_DIR_NAME = "review-captures"
DATABASE_FILE_NAME = "loregarden.db"
MEMORY_DIR_NAME = "memory"
LOCK_FILE_NAME = "snapshot.lock"
_SQLITE_SIDECARS = ("-wal", "-shm", "-journal")

#: The only commands any line here may tell the operator to run. One per line,
#: so a failure never offers a choice of three things to try. `<into>` is
#: substituted with the snapshot directory.
SANCTIONED_COMMANDS = (
    "task sandbox -- --seeded",
    "task sandbox -- --keep",
    "rm -rf <into>",
)

#: Every non-PASS line ends in the absolute path at fault — except this one,
#: whose wording is fixed by the ticket, carries two paths and two commands, and
#: ends in "discard.". Named here so the test that enforces the invariant
#: excludes it deliberately rather than by accident.
CLEANUP_LINE_PREFIX = "sandbox: removed the partial copy "

#: At most one progress line per this many seconds, and only on a TTY. The live
#: ~240 s copy is sampled every `local_instances.PROGRESS_POLL_SECONDS`, so it
#: offers ~480 readings; `scripts/sandbox.sh` captures this output, and 480
#: lines in a captured log is noise rather than a loading state.
PROGRESS_INTERVAL_SECONDS = 2.0


class SandboxSnapshotError(RuntimeError):
    """A failure that cost the operator the snapshot, with the whole diagnosis in its message.

    One exception type rather than a hierarchy: `cli/main.py` prints
    `TypeName: str(exc)` and nothing else, so the message is what has to carry
    the phase, the path, the attempt and the remediation. The type carries
    nothing a person reads.
    """


class MemoryGraphOutcome(BaseModel):
    """What became of one directory under the memory root.

    `target` is set only when the copy landed, and `error` only when it did not:
    a model that fills both always reads as a failure everywhere it is rendered.
    """

    #: The directory's name. A workspace slug for the five that are one, and a
    #: vault directory's name (BlogPosts, Learnings, …) for the four that never
    #: hold a graph. Resolving which is which would need a database `Session`
    #: this service does not have and must not grow for a label.
    workspace: str
    source: Path
    #: The copy, when there is one; `None` for ABSENT and UNREADABLE.
    target: Path | None = None
    status: MemoryGraphStatus
    #: Why it could not be read; `""` unless UNREADABLE.
    error: str = ""


class SandboxSnapshot(BaseModel):
    database: Path
    #: Where the sandbox's base graph lives, under `--into`. `None` ONLY when
    #: this install has no memory graph location at all — never merely because
    #: the base source was absent or unreadable, because the CLI exports this as
    #: the sandbox's graph URL and an empty one resolves to the LIVE graph. So
    #: `None` here also means "configured nowhere", which is what the `#`
    #: summary tells apart from "configured and empty".
    memory_sqlite: Path | None
    #: One entry per directory under the memory root, in a stable order.
    memory: list[MemoryGraphOutcome]
    #: The review screenshots the database names.
    captures: Path

    @property
    def copied(self) -> list[MemoryGraphOutcome]:
        return [o for o in self.memory if o.status is MemoryGraphStatus.COPIED]

    @property
    def absent(self) -> list[MemoryGraphOutcome]:
        return [o for o in self.memory if o.status is MemoryGraphStatus.ABSENT]

    @property
    def unreadable(self) -> list[MemoryGraphOutcome]:
        return [o for o in self.memory if o.status is MemoryGraphStatus.UNREADABLE]


@dataclass
class _Writing:
    """The one destination a backup is mid-write on, and what is worth keeping.

    `path` is set before each backup and cleared the moment it returns, so the
    `finally` that reads it removes a partial copy on an exception, on a
    SIGINT-raised `KeyboardInterrupt`, and on nothing at all after a clean
    return — with no `except` clause anywhere to waive.
    """

    into: Path
    #: The completed ticket-database copy, once there is one. It is kept
    #: deliberately on a later failure: a retry can reuse four minutes of work.
    database: Path | None = None
    path: Path | None = None


def _say(phase: SnapshotPhase, message: str) -> None:
    """One human line, on stderr, carrying which phase it belongs to."""
    print(f"sandbox: {phase.value}: {message}", file=sys.stderr, flush=True)


def _size(path: Path) -> str:
    try:
        size = float(path.stat().st_size)
    except OSError:
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1000 or unit == "TB":
            return f"{size:.0f} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1000
    raise AssertionError("unreachable")  # pragma: no cover


def _clear(db_path: Path) -> None:
    """Remove a copy, sidecars included, so the backup starts clean."""
    for suffix in ("", *_SQLITE_SIDECARS):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)


def _sanctioned(template: str, into: Path) -> str:
    # Quoted: the live memory root is `~/Library/Mobile Documents/…`, and an
    # unquoted path makes the `rm -rf` this hands the operator a two-argument
    # command that removes neither thing. Identity on a space-free path.
    return template.replace("<into>", shlex.quote(str(into)))


def _underlying(exc: BaseException) -> str:
    """The trailing `<ExceptionType>: <text>` clause, with aggregates flattened.

    `shutil.Error` carries a list of `(src, dst, why)` triples, so `str(exc)` is
    a Python tuple repr — `Error: [('/a/b.png', '/c/b.png', "[Errno 13] …")]`.
    That is precisely the thing this ticket calls a storage error reported
    verbatim as the whole diagnosis: the triple's reason is the diagnosis and
    the repr around it is noise. Every other exception renders as itself.
    """
    if isinstance(exc, shutil.Error):  # py-org: allow-isinstance - a stdlib aggregate, not ours
        reasons = "; ".join(str(why) for *_paths, why in exc.args[0])
        return f"{type(exc).__name__}: {reasons}"
    return f"{type(exc).__name__}: {exc}"


def _memory_failure(workspace: str, source: Path, underlying: str) -> str:
    """One workspace's failure line, in the clause order the ticket fixes.

    The underlying diagnosis comes after the human sentence rather than instead
    of it (`DatabaseError: file is not a database` on its own was the whole
    original message), and the absolute source path is the last token, because
    that is the rule a test can enforce.
    """
    return (
        f"FAILED {workspace} — copying its memory graph into the sandbox; {underlying}. "
        "Remove or replace that file and re-run, or run `task sandbox -- --seeded` to "
        f"build a sandbox from the production-shaped scenario instead: {source}"
    )


def _announce_graph_failure(
    workspace: str, source: Path, announced: list[str]
) -> Callable[[BaseException], None]:
    """Say why a graph copy failed, and record the reason for the caller's outcome.

    Handed to `_backup` as its `on_error`, so this runs while the exception is
    still in flight and before the partial destination is removed — the order
    the operator needs to read them in.
    """

    def announce(exc: BaseException) -> None:
        reason = _underlying(exc)
        announced.append(reason)
        _say(SnapshotPhase.MEMORY, _memory_failure(workspace, source, reason))

    return announce


def _discard_partial(path: Path, state: _Writing) -> None:
    """Remove the destination a backup did not finish, and say what survived it."""
    size = _size(path)
    existed = any(Path(f"{path}{suffix}").exists() for suffix in ("", *_SQLITE_SIDECARS))
    _clear(path)
    if not existed:
        return
    if state.database is not None:
        kept = (
            f"Kept {state.database} ({_size(state.database)}): re-run with "
            f"`{SANCTIONED_COMMANDS[1]}` to reuse it, or "
            f"`{_sanctioned(SANCTIONED_COMMANDS[2], state.into)}` to discard."
        )
    else:
        kept = f"Nothing else was copied, so there is nothing to reuse: {state.into}"
    print(f"{CLEANUP_LINE_PREFIX}{path} ({size}). {kept}", file=sys.stderr, flush=True)


@contextmanager
def _writing(state: _Writing, target: Path) -> Iterator[None]:
    state.path = target
    try:
        yield
        state.path = None
    finally:
        if state.path is not None:
            _discard_partial(state.path, state)
            state.path = None


def _backup(
    source: Path,
    target: Path,
    state: _Writing,
    on_error: Callable[[BaseException], None] | None = None,
) -> None:
    """Copy one SQLite file. The caller has already sniffed ``source``'s header.

    ``on_error`` is called with the in-flight exception before `_writing`'s
    `finally` removes the partial destination, so the line explaining the
    failure precedes the line reporting the cleanup. The handler only announces
    and re-raises bare — it waives nothing, and the `finally` still runs for an
    exception, a `KeyboardInterrupt` and a clean return alike.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    _clear(target)
    with _writing(state, target):
        try:
            with (
                sqlite3.connect(f"file:{source}?mode=ro", uri=True) as src,
                sqlite3.connect(target) as dst,
            ):
                src.backup(dst)
        except BaseException as exc:
            if on_error is not None:
                on_error(exc)
            raise


class _ProgressReporter:
    """sqlite's `Connection.backup(progress=…)` callback, throttled and TTY-only.

    `pagecount` arrives with the first callback, so this reports a true
    percentage rather than a spinner — four minutes of total silence is the
    loading state it replaces.
    """

    def __init__(self) -> None:
        self._last: float | None = None

    def __call__(self, status: int, remaining: int, pagecount: int) -> None:
        if pagecount <= 0 or not sys.stderr.isatty():
            return
        now = time.monotonic()
        if self._last is not None and now - self._last < PROGRESS_INTERVAL_SECONDS:
            return
        self._last = now
        done = max(pagecount - remaining, 0)
        _say(
            SnapshotPhase.DATABASE,
            f"{done / pagecount * 100:.1f}% ({done:,} of {pagecount:,} pages)",
        )


class _LockRecord(BaseModel):
    """What a `snapshot.lock` says about the run holding it.

    A model rather than hand-rolled `hasattr`/`type(...) is int` checks on a
    parsed dict: that shape is a schema check written by hand, which is what
    Pydantic is already for at this boundary.
    """

    pid: int = Field(gt=0)
    started_at: str = "an unrecorded time"


def _lock_record(lock: Path) -> _LockRecord | None:
    """The lock's contents, or ``None`` when it does not name a usable holder.

    Unparsable JSON, a missing pid and a nonsense pid all land here, and all
    mean the same thing: nothing can be said about a holder the file does not
    name, and a lock nobody can interpret must not wedge the sandbox forever.
    No criterion covers that case, and reclaiming with a line saying so is the
    answer consistent with the dead-pid rule.
    """
    try:
        return _LockRecord.model_validate_json(lock.read_text())
    except (OSError, ValidationError):
        return None


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:  # silent-ok: "no such process" IS this predicate's answer
        return False
    except PermissionError:
        return True  # another user owns it, which means it exists — that is the question
    return True


def _claim_lock(into: Path) -> Path:
    """Refuse a second concurrent snapshot into the same directory.

    Not demanded by any original criterion. It is here because the measured cost
    of the race is two 8.11 GB four-minute writes into one directory against 39
    GiB free, which is the same class of harm as the leftovers the ticket is
    about.
    """
    lock = into / LOCK_FILE_NAME
    for _ in range(2):
        try:
            handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            held = _lock_record(lock)
            if held is not None and _alive(held.pid):
                raise SandboxSnapshotError(
                    f"refusing to snapshot into {into}: another run is already writing there, "
                    f"pid {held.pid} started at {held.started_at}. Wait for it, or re-run with "
                    f"`{SANCTIONED_COMMANDS[1]}` to reuse the snapshot it leaves; if that "
                    f"process is gone, remove its lock: {lock}"
                ) from None
            holder = f"pid {held.pid}, started {held.started_at}" if held else "an unnamed holder"
            _say(
                SnapshotPhase.DATABASE,
                f"reclaimed a snapshot lock whose holder ({holder}) is no longer running: {lock}",
            )
            lock.unlink(missing_ok=True)
            continue
        with os.fdopen(handle, "w") as out:
            out.write(json.dumps({"pid": os.getpid(), "started_at": utcnow().isoformat()}))
        return lock
    raise SandboxSnapshotError(
        f"refusing to snapshot into {into}: its lock keeps being retaken by another run. "
        f"Re-run with `{SANCTIONED_COMMANDS[1]}` to reuse what is there, or remove: {lock}"
    )


def _copy_captures(into: Path) -> Path:
    """The review screenshots, with a failure the operator can act on.

    This is the FIRST copy the snapshot makes, and it was the one phase nothing
    wrapped — so `shutil.copytree` hitting an unreadable screenshot reached the
    operator through `cli/main.py` as `Error: [('/a/b.png', '/c/b.png', "[Errno
    13] …")]`: a bare type name, a raw tuple repr, no phase, no attempt, no
    remediation and no path at the end. That is defect 3 of this ticket's own
    three, surviving on the copy that runs first.

    The partial tree goes with the failure. `snapshot_captures` replaces its
    target, so a half-copied one is a partial copy like any other, and the disk
    this was measured on is 96% used. `review_kit.snapshot_captures` itself is
    out of scope and unchanged; this wraps the call.
    """
    target = into / CAPTURES_DIR_NAME
    try:
        return snapshot_captures(target)
    except Exception as exc:  # noqa: BLE001 - re-raised whole; the message IS the diagnosis
        removed = "The partial copy was removed" if target.exists() else "Nothing was left behind"
        shutil.rmtree(target, ignore_errors=True)
        raise SandboxSnapshotError(
            f"sandbox: {SnapshotPhase.CAPTURES.value}: FAILED — copying the review screenshots "
            f"into the sandbox did not finish; {_underlying(exc)}. {removed}; run "
            f"`{SANCTIONED_COMMANDS[0]}` to build a sandbox with no screenshots instead: {target}"
        ) from exc


def _copy_database(into: Path, state: _Writing) -> Path:
    target = into / DATABASE_FILE_NAME
    _clear(target)
    _say(SnapshotPhase.DATABASE, f"copying the control-plane database into the sandbox: {target}")
    started = time.monotonic()
    try:
        with _writing(state, target):
            snapshot_database(target, progress=_ProgressReporter())
    except Exception as exc:  # noqa: BLE001 - re-raised whole; the message IS the diagnosis
        raise SandboxSnapshotError(
            f"sandbox: {SnapshotPhase.DATABASE.value}: FAILED — copying the control-plane "
            f"database into the sandbox did not finish; {_underlying(exc)}. Run "
            f"`{SANCTIONED_COMMANDS[0]}` to build a sandbox from the production-shaped "
            f"scenario instead, which needs no live database: {target}"
        ) from exc
    state.database = target
    _say(
        SnapshotPhase.DATABASE,
        f"copied {_size(target)} in {time.monotonic() - started:.1f} s: {target}",
    )
    return target


def _copy_graph(workspace: str, source: Path, target: Path, state: _Writing) -> MemoryGraphOutcome:
    """One directory's graph, sniffed before any destination is opened or created.

    The sniff is the whole fix for the reported failure: `sqlite3.connect(target)`
    creates the destination, so the original code had already produced a
    zero-byte `memory.db` by the time the source turned out not to be a
    database — and the next reader saw that zero-byte file as corrupt.
    """
    if not source.exists():
        return MemoryGraphOutcome(
            workspace=workspace, source=source, status=MemoryGraphStatus.ABSENT
        )
    reason = sniff_sqlite_header(source)
    if not reason:
        # Announced through `on_error` rather than from the `except` below, so
        # the line explaining the failure precedes the one reporting the
        # cleanup. Read the other way round the operator meets "removed the
        # partial copy X" before anything has said why.
        announced: list[str] = []
        try:
            _backup(source, target, state, _announce_graph_failure(workspace, source, announced))
        except Exception as exc:  # noqa: BLE001 - named on stderr and carried on the outcome
            reason = announced[0] if announced else _underlying(exc)
        else:
            return MemoryGraphOutcome(
                workspace=workspace,
                source=source,
                target=target,
                status=MemoryGraphStatus.COPIED,
            )
    else:
        _say(SnapshotPhase.MEMORY, _memory_failure(workspace, source, reason))
    return MemoryGraphOutcome(
        workspace=workspace, source=source, status=MemoryGraphStatus.UNREADABLE, error=reason
    )


def _report_memory(outcomes: list[MemoryGraphOutcome]) -> None:
    """The memory phase's PASS line: skips cost one line between them, not one each.

    Four of the live nine children are vault directories that will never hold a
    graph, so one line carries the count and every name. It is a PASS line, so
    it names no path at fault and no command.
    """
    copied = [o.workspace for o in outcomes if o.status is MemoryGraphStatus.COPIED]
    absent = [o.workspace for o in outcomes if o.status is MemoryGraphStatus.ABSENT]
    unreadable = [o.workspace for o in outcomes if o.status is MemoryGraphStatus.UNREADABLE]
    if not copied and not unreadable:
        _say(
            SnapshotPhase.MEMORY,
            f"0 of {len(outcomes)} directories held a graph — nothing to copy",
        )
        return
    clauses = []
    if copied:
        clauses.append(f"{len(copied)} graphs copied ({', '.join(copied)})")
    if absent:
        clauses.append(f"{len(absent)} directories held none, skipped ({', '.join(absent)})")
    if clauses:
        _say(SnapshotPhase.MEMORY, "; ".join(clauses))


def _copy_base_graph(base: Path, target: Path, state: _Writing) -> None:
    """Copy the base `memory.db`, saying so when it is absent or unreadable.

    Reports rather than returns: the caller points the sandbox at ``target``
    whatever happens here, and must not be able to decide otherwise. See
    `_copy_memory` for why.
    """
    if not base.exists():
        _say(
            SnapshotPhase.MEMORY,
            "there is no base graph to copy, so the sandbox gets an empty one of its own at "
            f"{target}; nothing has been recorded outside a workspace at: {base}",
        )
        return
    reason = sniff_sqlite_header(base)
    if not reason:
        announced: list[str] = []
        try:
            _backup(base, target, state, _announce_graph_failure(BASE_GRAPH_LABEL, base, announced))
        except Exception as exc:  # noqa: BLE001 - named on stderr; the run keeps going
            if not announced:
                _say(
                    SnapshotPhase.MEMORY, _memory_failure(BASE_GRAPH_LABEL, base, _underlying(exc))
                )
        return
    _say(SnapshotPhase.MEMORY, _memory_failure(BASE_GRAPH_LABEL, base, reason))


def _copy_memory(into: Path, database: Path, captures: Path, state: _Writing) -> SandboxSnapshot:
    """Every memory graph, keeping the layout the server derives paths from.

    `memory.db` at the root and `<slug>/memory.db` per workspace, because the
    server derives the per-workspace path from the base one
    (`resolved_memory_sqlite_path`).
    """
    base = resolved_memory_sqlite_path()
    if base is None:
        _say(
            SnapshotPhase.MEMORY,
            "none configured (LOREGARDEN_MEMORY_SQLITE_URL is unset)"
            " — the sandbox starts with an empty graph",
        )
        return SandboxSnapshot(database=database, memory_sqlite=None, memory=[], captures=captures)

    memory_root = into / MEMORY_DIR_NAME
    # The sandbox's graph is this path WHATEVER became of the base source, and
    # that is not a detail. `cli/sandbox._exports` turns a `None` here into
    # `LOREGARDEN_MEMORY_SQLITE_URL=''`, and an empty value is NOT read as
    # "none": `config._memory_sqlite_base_path` finds the url empty and falls
    # through to `resolved_obsidian_vault()` and then `resolved_icloud_root()`,
    # so the sandbox server would read and WRITE the live production graph and
    # ignore the copy just made. `LOREGARDEN_SANDBOX=1` does not stop it. An
    # empty graph the sandbox creates for itself inside `--into` is the only
    # safe answer when the base source is absent or unreadable.
    memory_base = memory_root / base.name
    _copy_base_graph(base, memory_base, state)
    outcomes: list[MemoryGraphOutcome] = []
    if base.parent.is_dir():
        # Sorted, because the summary's slug list and the skipped line's names
        # are built from this order and an unsorted `iterdir` makes both
        # non-reproducible between two runs over the same vault.
        for child in sorted(base.parent.iterdir()):
            if not child.is_dir():
                continue
            outcomes.append(
                _copy_graph(
                    child.name, child / base.name, memory_root / child.name / base.name, state
                )
            )
    _report_memory(outcomes)
    return SandboxSnapshot(
        database=database, memory_sqlite=memory_base, memory=outcomes, captures=captures
    )


def take_snapshot(into: Path) -> SandboxSnapshot:
    """Snapshot the configured database, its screenshots and every memory graph.

    Raises `SandboxSnapshotError` only when the operator has no sandbox to look
    at: the captures or database phase failed, or a live run holds the lock. A
    memory graph that could not be read is named and carried on the result
    instead, because it costs its own workspace and nothing else.
    """
    into.mkdir(parents=True, exist_ok=True)
    lock = _claim_lock(into)
    state = _Writing(into=into)
    try:
        captures = _copy_captures(into)
        database = _copy_database(into, state)
        return _copy_memory(into, database, captures, state)
    finally:
        lock.unlink(missing_ok=True)
