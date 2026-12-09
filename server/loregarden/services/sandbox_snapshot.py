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
from uuid import uuid4

from loregarden.config import resolved_database_path, resolved_memory_sqlite_path
from loregarden.models.domain import MemoryGraphStatus, SnapshotPhase, utcnow
from loregarden.services.local_instances import snapshot_database
from loregarden.services.review_kit import snapshot_captures
from loregarden.services.sqlite_header import BASE_GRAPH_LABEL, sniff_sqlite_header
from pydantic import BaseModel, Field, ValidationError

CAPTURES_DIR_NAME = "review-captures"
DATABASE_FILE_NAME = "loregarden.db"
MEMORY_DIR_NAME = "memory"
LOCK_FILE_NAME = "snapshot.lock"
#: A lock holds one small JSON object; anything larger is not a record this
#: module wrote, and a truncated read lands on `record=None`, i.e. reclaimable.
_LOCK_READ_LIMIT = 4096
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


def _file_id(path: Path) -> tuple[int, int] | None:
    """`(st_dev, st_ino)` — the filesystem's own answer to "which file is this?".

    `None` where the path cannot be stat'd, which here is not a failure but a
    distinct answer the one caller handles explicitly: a path with no inode yet
    has no identity to compare, so `_collides` falls back to its resolved
    strings. That fallback is required behaviour, not a degradation — a `--into`
    the operator has not created and a `LOREGARDEN_DATABASE_URL` naming a file
    that does not exist yet must both still be refusable.
    """
    try:
        info = path.stat()
    except OSError:  # silent-ok: no inode is an answer, not an error — `_collides` compares resolved strings instead, which is the required behaviour for a path that does not exist yet
        return None
    return (info.st_dev, info.st_ino)


def _collides(source: Path, target: Path) -> tuple[Path, Path] | None:
    """The ONE comparison: is `target` the live `source` itself?

    Every destructive site in this module clears its target before reading its
    source, and two of them can be handed a target that IS the source — so the
    comparison is asked in three places (the `take_snapshot` precheck and the
    `_clear` sites in `_copy_database` and `_backup`) and implemented once.
    Written twice it drifts, and the second copy is the one that gets the
    message wrong.

    IDENTITY, not path strings. `Path.resolve()` normalizes symlinks, `..` and
    relative segments but does NOT fold case, and APFS/HFS+ — the filesystem
    this control plane develops and runs on — does. So `<root>/DATA` and
    `<root>/data` are one directory with one inode while their resolved strings
    differ, and a string comparison never fires: `--into <live>/DATA` is a
    one-character typo that deleted the live database outright, and on the
    memory half deleted both live graphs while the run still exited 0.
    Comparing `(st_dev, st_ino)` is one condition rather than an enumeration of
    the ways two names can reach one file, so it also closes a hardlinked
    target inside `--into`.

    Where either path has no inode yet, the fallback is resolved-string
    equality — see `_file_id`. `resolve()` keeps its default `strict=False`, so
    a path that does not exist is compared rather than raising
    `FileNotFoundError` from inside the guard.

    Returns the resolved `(source, target)` pair on a collision, `None`
    otherwise. A PAIR because a case-variant collision is the first one where
    the two genuinely render as different strings, and both refusal lines name
    the live path and the typed one separately.
    """
    resolved_source = source.resolve()
    resolved_target = target.resolve()
    source_id = _file_id(resolved_source)
    target_id = _file_id(resolved_target)
    if source_id is None or target_id is None:
        same = resolved_source == resolved_target
    else:
        same = source_id == target_id
    return (resolved_source, resolved_target) if same else None


def _database_refusal(source: Path, target: Path) -> str:
    """REFUSED, not FAILED: nothing was attempted, so nothing was lost.

    `Nothing was removed.` is the operator's first question and comes before
    the remedy. The one next action is a different `--into`, which is not a
    command — and the two `SANCTIONED_COMMANDS` that would fit the slot are
    actively harmful here (`rm -rf <into>` names the live data directory, and
    `--seeded` abandons an intact database), so this line names none.
    """
    return (
        f"sandbox: {SnapshotPhase.DATABASE.value}: REFUSED — the snapshot would write the live "
        f"control-plane database over itself and delete it: the live file is {source} and "
        f"--into makes its copy {target}, the same file. Nothing was removed. Pass a --into "
        f"whose directory holds neither the live database nor the memory graphs: {target}"
    )


def _memory_refusal(source_root: Path, memory_root: Path) -> str:
    """One line for every graph, not one per workspace.

    `_copy_memory` derives the base graph and all six per-workspace graphs from
    `into / MEMORY_DIR_NAME`, so one `--into` is the single cause of all of
    them; six identical lines is a wall of repeated text.
    """
    return (
        f"sandbox: {SnapshotPhase.MEMORY.value}: REFUSED — the snapshot would write the live "
        f"memory graphs over themselves and delete them: the live graphs are in {source_root} "
        f"and --into makes their copy {memory_root}, the same directory. Nothing was removed. "
        "Pass a --into whose directory holds neither the live database nor the memory graphs: "
        f"{memory_root}"
    )


def _refuse_collisions(into: Path) -> None:
    """Refuse an `--into` that resolves onto a live source, before anything goes.

    A precheck, not a per-phase guard: by the time the database phase is
    reached, `_copy_captures` has already replaced — and on failure `rmtree`d —
    `into/review-captures` inside the operator's live data directory. It runs
    as the first statement inside `take_snapshot`'s `try`, after the lock, so a
    live run holding the lock is still refused on the lock and the existing
    `finally` releases ours on a refusal.

    The database is checked first because that is the phase the module reaches
    first, so a `--into` that collides in both is reported on the one the
    operator meets. `resolved_memory_sqlite_path()` returning `None` means
    there is no memory source to collide with, so that half is skipped and the
    database half still answers.
    """
    database = _collides(resolved_database_path(), into / DATABASE_FILE_NAME)
    if database is not None:
        raise SandboxSnapshotError(_database_refusal(*database))
    base = resolved_memory_sqlite_path()
    if base is None:
        return
    memory = _collides(base.parent, into / MEMORY_DIR_NAME)
    if memory is not None:
        raise SandboxSnapshotError(_memory_refusal(*memory))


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
    # The backstop for the memory half of `_refuse_collisions`. This is the one
    # site that unlinks a memory file, and the only one where both source and
    # target are already in scope; a guard that lived only at the boundary
    # would leave it destructive for every other caller and every refactor that
    # moves the call.
    collision = _collides(source, target)
    if collision is not None:
        live_graph, copy_graph = collision
        raise SandboxSnapshotError(_memory_refusal(live_graph.parent, copy_graph.parent))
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


@dataclass(frozen=True)
class _LockFile:
    """A lock's record together with the identity of the file it was read from.

    The identity is the whole point. A record read by one syscall and an
    identity taken by another describe two different files whenever a racer
    replaces the lock between them, so `_claim_lock`'s comparison would be
    decorative and the reclaim would be keyed to the path again — the root
    cause, one syscall over.
    """

    dev: int
    ino: int
    record: _LockRecord | None


@dataclass(frozen=True)
class _LockRead:
    """What one read of the lock path found, including why it found nothing.

    `file is None` is still one answer to the claim path's only question —
    there is no record to judge and no identity to key a reclaim to, so retry
    the `O_EXCL` create. But "the path is gone" and "this process cannot open
    it" are two different facts about what is left on disk, and collapsing them
    into a bare `None` is what let `_release_lock` walk away from a lock it had
    stranded without a word. The error rides on the result, the way
    `GateRunResult(ok=False, …)` and `HealthResult(ok=False, error=…)` already
    do here, so each caller answers for itself.
    """

    file: _LockFile | None
    error: OSError | None = None


def _lock_file(lock: Path) -> _LockRead:
    """The lock, read exactly once, through one descriptor.

    `file=None` means there is nothing at the path to say anything about, and
    the caller retries its `O_EXCL` create rather than reclaiming a file it
    never read; `error` then says whether the path was gone or merely
    unopenable. `record=None` means nothing can be said about a holder the file
    does not name: unparsable JSON, a missing pid and a non-positive pid
    (`_LockRecord.pid` is `Field(gt=0)`) all land there, and all stay
    reclaimable, because a lock nobody can interpret must not wedge the sandbox
    forever.
    """
    try:
        handle = os.open(lock, os.O_RDONLY)
    except FileNotFoundError:
        # Nothing is there: nothing to judge, and nothing left behind either.
        return _LockRead(file=None)
    except OSError as exc:
        # The file IS there and this process cannot open it. The claim path
        # treats that as "retry the create" exactly as before, and the loop's
        # own "its lock keeps being retaken" failure names the path; the
        # release has a lock it cannot interpret and must say so.
        return _LockRead(file=None, error=exc)
    try:
        info = os.fstat(handle)
        try:
            record = _LockRecord.model_validate_json(os.read(handle, _LOCK_READ_LIMIT))
        except (OSError, ValidationError):
            record = None
    finally:
        os.close(handle)
    return _LockRead(file=_LockFile(dev=info.st_dev, ino=info.st_ino, record=record))


def _reclaim_stale(lock: Path, held: _LockFile) -> bool:
    """Clear a lock established as stale, and say whether THIS call cleared it.

    `os.rename` is the claim: of several runs that read the same stale record
    only one rename finds the file, and the loser is told so by
    `FileNotFoundError`. The comparison is what keys that rename to the
    record that was read — without it a lock that became live after the read
    is moved aside and stolen (the ABA hole). It compares the record as well as
    `(st_dev, st_ino)`, because an inode number names a file only while it
    exists: the winner unlinks the stale lock and publishes its own a moment
    later in the same directory, and ext4 hands that new file the freed inode.
    On identity alone a racer still holding the stale read then deleted the
    winner's live lock and won too (CI, 1 of 24 two-run rounds). Every path,
    including an error between the rename and its cleanup, either removes the
    unique sibling or puts the file back at `snapshot.lock`.
    """
    aside = lock.with_name(f"{LOCK_FILE_NAME}.stale.{os.getpid()}.{uuid4().hex}")
    try:
        os.rename(lock, aside)
    # silent-ok: "no such file" IS this rename's answer — another racer renamed
    # the same stale lock first, so this call cleared nothing and the caller's
    # next `O_EXCL` create (or its refusal on the winner) is the real outcome
    except FileNotFoundError:
        return False
    reclaimed = False
    try:
        reclaimed = _lock_file(aside).file == held
    finally:
        if reclaimed:
            os.unlink(aside)
        else:
            # The mismatch path puts the file back, and that restore is itself a
            # write: `os.rename` replaces its target without a word, and between
            # the two renames `snapshot.lock` has no name on disk at all. With two
            # runs that is still sound — the only file either one can publish in
            # that gap is the one this call is about to restore. A third run's
            # `_publish_lock` can land in it, and this restore then clobbers a lock
            # whose holder is already copying.
            # ceiling: 3 or more runs starting together on one stale lock — upgrade: lg-carry-product-3071 swaps this protocol for an advisory lock (`fcntl.flock`) held for the duration of the snapshot
            # That upgrade retires `_alive`, the `(st_dev, st_ino)` comparison and
            # `_reclaim_stale` together, because POSIX has no portable "rename only
            # if the path is still inode I0" to close this inside the present shape.
            os.rename(aside, lock)
    return reclaimed


def _publish_lock(lock: Path) -> bool:
    """Make `snapshot.lock` exist only once it already names its holder.

    `os.open(lock, O_CREAT|O_EXCL)` followed by a write publishes the path in
    two steps, and the file is visible at ZERO BYTES in between. A racer
    reading it there gets `record=None` — "nothing can be said about a holder"
    — judges a LIVE holder's lock reclaimable, and `_reclaim_stale` moves it
    aside with the identity comparison agreeing, because that genuinely is the
    file it just read. The winner then copies into `--into` with no lock on
    disk at all, so the next run's create succeeds at once: the doubled 8.11 GB
    write this lock exists to prevent. Measured at 20-24 of 24 two-racer
    rounds.

    So the record is written to a unique sibling first (same directory: a
    cross-directory link can raise `EXDEV`) and `os.link` publishes it under
    the lock's own name. `os.link` is the mutual exclusion the `O_EXCL` create
    was — it raises `FileExistsError` rather than overwriting, which is exactly
    why `os.rename` cannot be used here — and it publishes a file that is
    complete before it has a name any racer reads. The sibling is removed on
    every path, won or lost, so AC6's "no litter on any path the process
    controls" covers it too.
    """
    staged = lock.with_name(f"{LOCK_FILE_NAME}.new.{os.getpid()}.{uuid4().hex}")
    handle = os.open(staged, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    try:
        with os.fdopen(handle, "w") as out:
            out.write(json.dumps({"pid": os.getpid(), "started_at": utcnow().isoformat()}))
        try:
            os.link(staged, lock)
        # silent-ok: "the path exists" IS this link's answer, and it is the
        # mutual exclusion itself — `False` means "someone else holds the lock",
        # which `_claim_lock` acts on by reading WHO and then refusing on a live
        # holder or reclaiming a stale one. The real outcome is that refusal or
        # that reclaim line, never a quiet success
        except FileExistsError:
            return False
    finally:
        os.unlink(staged)
    return True


def _release_lock(lock: Path) -> None:
    """Remove the lock only when it still names this process.

    Two reasons this is not `lock.unlink(missing_ok=True)`. It must not remove
    a file this run did not write — after a reclaim race that file is another
    run's live lock, and deleting it is the same theft at the other end of the
    protocol. And it runs in `take_snapshot`'s `finally`, so it must not raise:
    an exception here replaces the failure the operator actually needs to read
    (a torn database arriving as a lock error), so its own `OSError` is
    reported on stderr instead.
    """
    try:
        read = _lock_file(lock)
        if read.error is not None:
            # A lock that could not even be read is still at the path, refusing
            # the next run. Unreadable and absent are one answer to the claim
            # path and two different facts here: saying nothing is how a
            # sandbox gets wedged with no line in the log naming the file.
            _report_unreleasable(lock, read.error)
            return
        held = read.file
        if held is None:
            return  # already gone: nothing left behind, so nothing to report
        if held.record is not None and held.record.pid == os.getpid():
            os.unlink(lock)
            return
        holder = f"pid {held.record.pid}" if held.record is not None else "an unnamed holder"
        # A bare stderr line, like CLEANUP_LINE_PREFIX: `_say` interpolates a
        # phase, and a lock left behind belongs to neither copy. Informational,
        # so it carries no `FAILED` and no sanctioned command, and it still
        # ends in the lock's absolute path.
        print(
            f"sandbox: left the snapshot lock in place because it now names {holder}, "
            f"not this run (pid {os.getpid()}): {lock}",
            file=sys.stderr,
            flush=True,
        )
    except OSError as exc:
        _report_unreleasable(lock, exc)


def _report_unreleasable(lock: Path, exc: OSError) -> None:
    """Say, on stderr, that the lock is still there and this run could not clear it.

    One line for both halves of AC7 — a read that failed and an unlink that
    failed leave the operator in the same position, holding a sandbox the next
    run will refuse. Informational like the decline line above it, so no
    `FAILED` and no sanctioned command, and it ends in the lock's path.
    """
    print(
        f"sandbox: could not release the snapshot lock ({exc}): {lock}",
        file=sys.stderr,
        flush=True,
    )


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
        if _publish_lock(lock):
            return lock
        held = _lock_file(lock).file
        if held is None:
            # Gone, or unopenable by this process: either way there is no
            # record to judge and no identity to key a reclaim to, so this
            # path legitimately wants one answer for both. Retry the publish.
            continue
        record = held.record
        if record is not None and _alive(record.pid):
            # A live holder is a pure read: nothing on disk is touched, so
            # another run's lock is never even moved aside.
            raise SandboxSnapshotError(
                f"refusing to snapshot into {into}: another run is already writing there, "
                f"pid {record.pid} started at {record.started_at}. Wait for it, or re-run "
                f"with `{SANCTIONED_COMMANDS[1]}` to reuse the snapshot it leaves; if that "
                f"process is gone, remove its lock: {lock}"
            ) from None
        if not _reclaim_stale(lock, held):
            # Either a racer cleared it first, or the file at the path is no
            # longer the one we judged — the next iteration refuses on the
            # holder it names. No reclaim happened, so nothing says one did.
            continue
        holder = (
            f"pid {record.pid}, started {record.started_at}"
            if record is not None
            else "an unnamed holder"
        )
        _say(
            SnapshotPhase.DATABASE,
            f"reclaimed a snapshot lock whose holder ({holder}) is no longer running: {lock}",
        )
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
    # The backstop for the database half of `_refuse_collisions`: `_clear`
    # unlinks `target` and its sidecars before `snapshot_database` resolves its
    # source, so when the two are the same file the copy deletes what it was
    # about to read.
    collision = _collides(resolved_database_path(), target)
    if collision is not None:
        raise SandboxSnapshotError(_database_refusal(*collision))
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
        except SandboxSnapshotError:
            # A collision refusal is FATAL. Swallowed here it becomes a
            # non-fatal UNREADABLE outcome, the run exits 0, and
            # `_copy_memory` hands the LIVE base graph back as
            # `snap.memory_sqlite` for the sandbox server to open read-write —
            # a prevented deletion turned into live-graph corruption.
            raise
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
        except SandboxSnapshotError:
            raise  # FATAL — see `_copy_graph` for what swallowing this costs.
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
        _refuse_collisions(into)
        captures = _copy_captures(into)
        database = _copy_database(into, state)
        return _copy_memory(into, database, captures, state)
    finally:
        _release_lock(lock)
