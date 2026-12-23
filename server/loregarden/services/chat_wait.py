"""CRUD for chat waits: register, outstanding lookup, cancel, continuation prompt.

The watcher (`chat_wait_watch`) starts continuation turns. This module does not
import the three run services, so they can import it without a cycle.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from loregarden.agents.executors.approval_scope import HOME_CHAT_STAGE_KEY
from loregarden.agents.executors.permission_bridge import BRANCH_TRIAGE_STAGE_KEY
from loregarden.core.terminal_text import strip_ansi
from loregarden.core.timestamps import as_utc
from loregarden.models.domain import (
    AgentRun,
    BaxterChatMessage,
    BranchTriageMessage,
    ChatSurface,
    ProcessState,
    RunStatus,
    TriageMessage,
    Workspace,
)
from loregarden.models.domain.chat_wait_enums import ChatWaitRefuseReason, ChatWaitStatus
from loregarden.models.domain.chat_wait_tables import ChatWait
from loregarden.models.domain.enums import utcnow
from loregarden.services.process_identity import identify, liveness, session_of
from loregarden.services.runs.run_concurrency import TRIAGE_STAGE_KEY
from loregarden.services.runs.run_output_files import recorded_exit_status
from pydantic import BaseModel
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

WAIT_CEILING_SECONDS = 7200
#: Continuations in a row that moved no work before the thread stops continuing.
MAX_CHAT_WAIT_CONTINUATIONS = 3
#: Continuations before the thread stops, however much each one moved: a loop
#: that pushes a new commit every turn and never goes green still ends. Counted
#: over every turn descended from the one a person or a Drive wake started, not
#: one path through them: a turn that registers several waits branches, and on
#: 2026-12-16 a Drive thread ran 42 turns from one answer while no single path
#: reached 12 (`continuations_since`).
MAX_CHAT_WAIT_CHAIN = 12

_UNIT_SEP = "\x1f"
#: How much of a wait's log is read to find its last line, and how much of that
#: line the card shows.
_LOG_TAIL_BYTES = 4096
_LOG_LINE_CHARS = 240
_THREAD_SURFACES = frozenset(
    {ChatSurface.HOME, ChatSurface.TICKET_TRIAGE, ChatSurface.BRANCH_TRIAGE}
)


@dataclass(frozen=True)
class ContinuationPayload:
    exit_code: int | None
    log_tail: str
    command: str
    log_path: str
    #: When the wait was registered, so the prompt can tell this child's `.rc`
    #: from one an earlier child left at the same log path.
    registered_at: datetime


def take_continuations(session: Session, run_id: str) -> list[ContinuationPayload]:
    """Every payload persisted on the waits this continuation reports, oldest first.

    One turn reports every child of its thread that had exited when it started
    (`chat_wait_watch._finished_riders`), so a run can carry several.
    """
    waits = session.exec(
        select(ChatWait)
        .where(ChatWait.continuation_run_id == run_id)
        .order_by(col(ChatWait.registered_at))
    ).all()
    return [
        ContinuationPayload(
            exit_code=wait.exit_code,
            log_tail=wait.log_tail,
            command=wait.command,
            log_path=wait.log_path,
            registered_at=wait.registered_at,
        )
        for wait in waits
        if wait.log_tail is not None
    ]


def take_continuation(session: Session, run_id: str) -> ContinuationPayload | None:
    """The newest payload this continuation reports, or None for a turn no wait started."""
    payloads = take_continuations(session, run_id)
    return payloads[-1] if payloads else None


def continuation_prompt(session: Session, run_id: str | None) -> list[str] | None:
    """The prompt sections for every child this continuation reports, or None.

    None for a turn no wait started: the operator's or a Drive wake's.
    """
    payloads = take_continuations(session, run_id) if run_id else []
    if not payloads:
        return None
    blocks: list[str] = []
    for index, payload in enumerate(payloads):
        blocks += continuation_blocks(
            payload.exit_code,
            payload.log_tail,
            payload.command,
            payload.log_path,
            registered_at=payload.registered_at,
            first=index == 0,
        )
    return blocks


def attach_continuation_run(
    session: Session, wait: ChatWait, run_id: str, riders: Sequence[ChatWait] = ()
) -> None:
    """Bind the minted run before schedule_* so execute can find every payload.

    ``riders`` are the thread's other children that had already exited: bound
    in the same commit, so the turn's prompt can never be built without them.
    """
    for bound in (wait, *riders):
        bound.continuation_run_id = run_id
        session.add(bound)
    session.commit()


def thread_key(
    surface: ChatSurface,
    *,
    ticket_id: str | None = None,
    chat_session_id: str | None = None,
    workspace_slug: str | None = None,
    branch: str | None = None,
) -> str:
    """The unique key for one chat thread on one surface."""
    if surface is ChatSurface.HOME:
        if not chat_session_id:
            raise ValueError("chat_session_id is required for HOME")
        return chat_session_id
    if surface is ChatSurface.TICKET_TRIAGE:
        if not ticket_id:
            raise ValueError("ticket_id is required for TICKET_TRIAGE")
        return ticket_id
    if surface is ChatSurface.BRANCH_TRIAGE:
        if not workspace_slug or not branch:
            raise ValueError("workspace_slug and branch are required for BRANCH_TRIAGE")
        return f"{workspace_slug}{_UNIT_SEP}{branch}"
    raise ValueError(f"chat wait is not offered on {surface.value}")


def branch_thread_parts(key: str) -> tuple[str, str]:
    """``(workspace_slug, branch)`` of a BRANCH_TRIAGE ``thread_key``."""
    slug, sep, branch = key.partition(_UNIT_SEP)
    if not sep:
        raise ValueError(f"{key!r} is not a branch thread key")
    return slug, branch


def outstanding_all(session: Session, surface: ChatSurface, key: str) -> list[ChatWait]:
    """Every child this thread is watching, oldest first.

    A turn that starts a push and a merge-queue wait registers both, so a thread
    holds as many outstanding waits as it started children
    (lg-carry-product-3302). Callers asking only *whether* the thread is waiting
    use `outstanding_for`.
    """
    return list(
        session.exec(
            select(ChatWait)
            .where(
                ChatWait.surface == surface,
                ChatWait.thread_key == key,
                ChatWait.status == ChatWaitStatus.OUTSTANDING,
            )
            .order_by(col(ChatWait.registered_at))
        ).all()
    )


def outstanding_for(session: Session, surface: ChatSurface, key: str) -> ChatWait | None:
    """The thread's oldest outstanding wait, or None. 'Is this thread waiting?'"""
    waits = outstanding_all(session, surface, key)
    return waits[0] if waits else None


def watching(session: Session, surface: ChatSurface, key: str) -> list[dict[str, Any]]:
    """What this thread is already watching, for a turn that is about to register.

    A turn cannot read `chat_waits`, so without this the only safe-looking move
    is to register again — which is how one merge-queue entry came to be watched
    three times and to wake the thread three times (lg-carry-product-3369).
    """
    return [
        {
            "wait_id": wait.id,
            "pid": wait.pid,
            "command": wait.command,
            "log_path": wait.log_path,
            "alive": liveness(wait.pid, wait.pid_identity) is ProcessState.ALIVE,
        }
        for wait in outstanding_all(session, surface, key)
    ]


def _duplicate_watch(
    session: Session,
    surface: ChatSurface,
    key: str,
    pid: int,
    command: str,
    log_path: str,
) -> ChatWait | None:
    """The outstanding wait this registration would duplicate, or None.

    The same pid is the same child — a repeated call. The same *command* or the
    same *log file* with a live child is the same work watched twice: a second
    row would wake the thread a second time for one event. The log file is the
    broader identity of the two, because the command is free text a later turn
    can annotate ("… (census fix for #1425)") while still naming one child's
    output; two live children writing one log cannot both be the thing watched.
    A matching wait whose child is gone blocks nothing: that is a retry of work
    that ended, and the new child is the one to watch.
    """
    for wait in outstanding_all(session, surface, key):
        if wait.pid == pid:
            return wait
        same_work = wait.command == command or wait.log_path == log_path
        if same_work and liveness(wait.pid, wait.pid_identity) is ProcessState.ALIVE:
            return wait
    return None


#: A ref `git push` updated ("   1a2b3c4..5d6e7f8  HEAD -> branch", "* [new branch]
#: HEAD -> branch", a forced "+ a...b"). A rejected ref ("! [rejected]") and
#: "Everything up-to-date" move nothing and do not match.
_PUSHED_REF = re.compile(
    r"^\s*[+*]?\s*(?:[0-9a-f]{7,}\.\.\.?[0-9a-f]{7,}|\[new branch\])\s+\S+\s+->\s+\S+",
    re.MULTILINE,
)
#: `merge-queue wait`'s last line when the entry merged.
_QUEUE_MERGED = re.compile(r"^merged \| merged as [0-9a-f]+", re.MULTILINE)


def moved_work(exit_code: int | None, log_tail: str | None) -> bool:
    """Whether a finished wait's child moved work outward: a push that updated a
    ref, or a merge-queue entry that merged.

    The evidence is the child's own output; an exit code alone cannot say it,
    since a wait on a log watcher exits 0 having moved nothing. A non-zero exit
    is never progress, even after a ref line: the command as a whole failed.
    """
    if exit_code not in (0, None) or not log_tail:
        return False
    return bool(_PUSHED_REF.search(log_tail) or _QUEUE_MERGED.search(log_tail))


@dataclass(frozen=True)
class ContinuationChain:
    """The continuations in a row that led to a run."""

    #: Links since the last one whose child moved work, up to the cap.
    idle: int
    #: Every link, up to `MAX_CHAT_WAIT_CHAIN`.
    length: int

    def capped(self) -> bool:
        return self.idle >= MAX_CHAT_WAIT_CONTINUATIONS or self.length >= MAX_CHAT_WAIT_CHAIN


def continuation_chain(session: Session, run_id: str) -> ContinuationChain:
    """The continuations in a row that led to ``run_id``.

    A turn a person or a Drive wake started is no wait's continuation, so its
    chain is empty and a chain it begins gets the full allowance. The cap bounds
    a run of turns nobody asked for; counting every continuation a thread ever had
    would end continuation for good on a long-lived thread.

    A link whose child pushed or merged resets ``idle``: a thread fixing CI pushes,
    waits, reads the red run and pushes again, and three such turns in a row are
    progress, not a loop (PR #1393, 2026-12-15, capped five waits while each push
    carried a fix). ``length`` still ends a chain that moves work forever.
    """
    idle = length = 0
    counting_idle = True
    while length < MAX_CHAT_WAIT_CHAIN:
        parents = _parents(session, run_id)
        if not parents:
            break
        length += 1
        moved = any(moved_work(parent.exit_code, parent.log_tail) for parent in parents)
        if counting_idle and moved:
            counting_idle = False
        elif counting_idle:
            idle += 1
        run_id = parents[0].origin_run_id
    return ContinuationChain(idle=idle, length=length)


def _parents(session: Session, run_id: str) -> list[ChatWait]:
    """The waits ``run_id`` continued, newest first: several when it reported
    several children. The newest one's origin is the link the walk follows."""
    return list(
        session.exec(
            select(ChatWait)
            .where(
                ChatWait.continuation_run_id == run_id,
                ChatWait.status == ChatWaitStatus.CONTINUED,
            )
            .order_by(col(ChatWait.registered_at).desc())
        ).all()
    )


def continuations_since(session: Session, root_run_id: str) -> int:
    """How many continuation turns descend from ``root_run_id``, on every branch.

    A turn that registers two waits gets two children, each of which may do the
    same, so a path's length says nothing of the total. This counts the tree,
    which is what the operator pays for. ``seen`` only guards a row written by hand.
    """
    seen = {root_run_id}
    frontier = [root_run_id]
    while frontier:
        children = session.exec(
            select(ChatWait.continuation_run_id).where(
                col(ChatWait.origin_run_id).in_(frontier),
                ChatWait.status == ChatWaitStatus.CONTINUED,
                col(ChatWait.continuation_run_id).is_not(None),
            )
        ).all()
        frontier = [run for run in set(children) if run and run not in seen]
        seen.update(frontier)
    return len(seen) - 1


def chain_root(session: Session, run_id: str) -> str:
    """The turn a person or a Drive wake started, that ``run_id`` continues.

    Unbounded by ``MAX_CHAT_WAIT_CHAIN``, which bounds how many turns may follow
    it, not how far back its start is. Each link names an older run, so the walk
    ends; ``seen`` only guards a row written by hand.
    """
    seen: set[str] = set()
    while run_id not in seen:
        seen.add(run_id)
        parents = _parents(session, run_id)
        if not parents:
            break
        run_id = parents[0].origin_run_id
    return run_id


def drive_off_copy(command: str, log_path: str) -> str:
    return (
        f"“Wake Baxter when work stalls” is off, so {command} finishing did not start "
        f"another turn here — turn it on, or ask here. Its log is {log_path}."
    )


class WaitLanding(BaseModel):
    """A landing in flight on a wait's ticket, as its card shows it."""

    #: Where it is, in one line ("Landing on main: verifying · pytest (5/5) · …").
    summary: str
    #: Tests through the running check, and its total, when the check reports them.
    done: int | None = None
    total: int | None = None


def wait_payload(wait: ChatWait, *, landing: WaitLanding | None = None) -> dict[str, object]:
    """A wait as a chat snapshot publishes it.

    ``log_line`` is the last line the waited child wrote, so the card says what
    it is doing rather than only how long it may take. ``landing`` is the
    caller's account of a landing in flight on the thread's ticket, when it has
    one: a waiter that watches a pid writes nothing until it exits, and the
    landing it waits on keeps its progress on the ledger instead.
    """
    # SQLite hands the stamps back naive; without the offset a browser reads
    # them as its own wall clock, and the card's countdown ran a whole UTC
    # offset long ("6h 59m left" on a 2h ceiling, lg-code-knowledge-1055).
    return {
        "id": wait.id,
        "command": wait.command,
        "log_path": wait.log_path,
        "registered_at": as_utc(wait.registered_at).isoformat(),
        "deadline": as_utc(wait.deadline).isoformat(),
        "log_line": last_log_line(wait.log_path),
        "landing": landing.model_dump() if landing is not None else None,
    }


def last_log_line(log_path: str) -> str:
    """The last non-blank line of ``log_path``, without terminal escapes.

    Reads only the file's tail: a long-running child's log grows without bound
    and the card is polled. A carriage return starts a line too, because a
    progress bar redraws itself with one.
    """
    try:
        with Path(log_path).open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - _LOG_TAIL_BYTES))
            tail = handle.read().decode("utf-8", errors="replace")
    except FileNotFoundError:
        # silent-ok: the shell creates the log when the child starts; before
        # that there is truthfully no line, and the card still shows the command.
        return ""
    except OSError as exc:
        logger.warning("chat wait log %s could not be read: %s", log_path, exc)
        return f"(log unreadable: {exc.strerror or exc})"
    lines = [line.strip() for line in strip_ansi(tail).replace("\r", "\n").split("\n")]
    last = next((line for line in reversed(lines) if line), "")
    return last[:_LOG_LINE_CHARS]


#: How much of a wait's log the log modal shows: its end, where a suite names
#: what it is doing and a failure names its cause.
WAIT_LOG_TAIL_BYTES = 256 * 1024


class WaitLog(BaseModel):
    """The end of a wait's log, as the card's log modal reads it."""

    wait_id: str
    log_path: str
    status: ChatWaitStatus
    #: Whether the log file exists yet; the shell creates it when the child starts.
    exists: bool
    #: The file's size in bytes, so "the last 256 KB of 4 MB" can be said.
    size_bytes: int
    #: True when ``text`` starts partway through the file.
    truncated: bool
    text: str


def read_wait_log(wait: ChatWait, *, max_bytes: int = WAIT_LOG_TAIL_BYTES) -> WaitLog:
    """The last ``max_bytes`` of ``wait``'s own log, without terminal escapes.

    Only a registered wait's ``log_path`` is ever read: the route takes a wait
    id, never a path, so it cannot be pointed at another file. An unreadable
    log raises ``OSError`` for the caller to report; a missing one is the
    truthful "nothing written yet".
    """
    path = Path(wait.log_path)
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - max_bytes))
            raw = handle.read()
    except FileNotFoundError:
        # silent-ok: the shell creates the log when the child starts; the
        # response says exists=False and the modal says so.
        return WaitLog(
            wait_id=wait.id,
            log_path=wait.log_path,
            status=wait.status,
            exists=False,
            size_bytes=0,
            truncated=False,
            text="",
        )
    # A progress bar redraws its line with a bare carriage return; what a
    # terminal would show is the text after the last one on each line.
    lines = strip_ansi(raw.decode("utf-8", errors="replace")).replace("\r\n", "\n").split("\n")
    text = "\n".join(line.rstrip("\r").rsplit("\r", 1)[-1] for line in lines)
    return WaitLog(
        wait_id=wait.id,
        log_path=wait.log_path,
        status=wait.status,
        exists=True,
        size_bytes=size,
        truncated=size > max_bytes,
        text=text,
    )


@dataclass(frozen=True)
class ExitReading:
    """What a wait's own ``.rc`` says, and why there is no code when there is none.

    A log path is reused — ``/tmp/mqwait-1424.log`` is written by every wait on
    that PR — so the file alone does not say whose exit it records. Only a
    ``.rc`` written after the wait was registered can be this child's.
    """

    #: The exit code of this wait's child, or None for "never found out".
    code: int | None
    #: When this wait's own ``.rc`` was written, for the prompt's "Exited:" line.
    recorded_at: datetime | None = None
    #: Set when an ``.rc`` was present but predates the wait, and was ignored.
    stale_rc_at: datetime | None = None


def read_exit(log_path: str, registered_at: datetime) -> ExitReading:
    """This wait's exit code, never an earlier child's at the same log path.

    `lg-carry-product-3370`: on 2026-12-15 `/tmp/mqwait-1424.log.rc` held a 1
    written four minutes before the live wait that shared its log path. Reported
    as that wait's status it would have told a turn to redo work still running.
    An `.rc` older than the registration is evidence about a different command,
    so it yields no code at all.
    """
    written = exit_recorded_at(log_path)
    if written is None:
        return ExitReading(code=None)
    registered = as_utc(registered_at)
    if written < registered:
        logger.warning(
            "Ignoring %s.rc: written %s, before this wait was registered at %s. "
            "It records an earlier child that reused the log path.",
            log_path,
            written.isoformat(),
            registered.isoformat(),
        )
        return ExitReading(code=None, stale_rc_at=written)
    return ExitReading(code=recorded_exit_status(Path(f"{log_path}.rc")), recorded_at=written)


def exit_recorded_at(log_path: str) -> datetime | None:
    """When the wrapper wrote ``{log_path}.rc``, which is when the child exited.

    The mtime, not a column: the wrapper writes the file and nothing else
    records the moment. None means no ``.rc``, the same "never found out" that
    `recorded_exit_status` reports for the code itself.
    """
    try:
        written = Path(f"{log_path}.rc").stat().st_mtime
    except FileNotFoundError:
        # silent-ok: no `.rc` is the expected state of a child still in flight,
        # and of one whose wrapper died before writing it. The caller omits the
        # line rather than guessing an exit time.
        return None
    except OSError:
        logger.warning("Could not stat the exit-code file %s.rc", log_path, exc_info=True)
        return None
    return datetime.fromtimestamp(written, tz=timezone.utc)


def held_for_text(delta: timedelta) -> str:
    """``1h41m`` / ``7m`` / ``12s`` — how long a wake sat between exit and delivery."""
    seconds = max(0, int(delta.total_seconds()))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h{minutes:02d}m"
    if minutes:
        return f"{minutes}m"
    return f"{secs}s"


def continuation_blocks(
    exit_code: int | None,
    log_tail: str,
    command: str,
    log_path: str,
    *,
    registered_at: datetime,
    first: bool = True,
) -> list[str]:
    """Prompt sections for a turn the control plane started because a wait exited.

    ``first`` is False for each further child the same turn reports: it gets its
    own heading, without repeating why the turn started.
    """
    reading = read_exit(log_path, registered_at)
    if exit_code is not None:
        exit_text = str(exit_code)
    elif reading.stale_rc_at is not None:
        exit_text = (
            "unknown — the only .rc file at this log path was written "
            f"{as_utc(reading.stale_rc_at).isoformat()}, before this wait was "
            "registered, so it records an earlier child and not this one"
        )
    else:
        exit_text = "unknown — no .rc file"
    heading = (
        [
            "## Background operation finished",
            "This is a new turn started by the control plane because a registered "
            "background operation exited. The operator did not send a message.",
        ]
        if first
        else [
            "## Another background operation finished",
            "This one had also exited when the turn started. Read every result "
            "below before acting: one turn answers them all.",
        ]
    )
    blocks = [
        *heading,
        f"Command: {command}",
        f"Exit code: {exit_text}",
    ]
    # A wake is held on every poll while the thread has a turn in flight
    # (`chat_wait_watch.held_by_a_turn_in_flight`), so on a busy thread it can
    # arrive hours after the child exited, worded exactly like a fresh one. Say
    # when, or the turn re-pushes a commit the branch has already moved past.
    exited = reading.recorded_at
    if exited is not None:
        blocks.append(
            f"Exited: {as_utc(exited).isoformat()}, "
            f"{held_for_text(utcnow() - exited)} before this turn started — "
            "re-read the repository and the ledger before acting on it, since "
            "both may have moved in that time."
        )
    blocks += [
        f"Log path: {log_path}",
        "Log tail:",
        log_tail or "",
    ]
    return blocks


def stop_copy(command: str, log_path: str) -> str:
    return (
        f"Stopped waiting for {command} at your request. "
        f"The process was not killed — ask again, or watch {log_path}."
    )


def superseded_copy(command: str, log_path: str, *, by_wait_id: str) -> str:
    """One child, one wake. A thread that watched one command more than once
    (lg-carry-product-3369) settles the extra rows against the one that woke it,
    rather than starting a turn apiece for a single event."""
    return (
        f"Stopped waiting for {command}: this thread already watched the same "
        f"command, and wait {by_wait_id} reported it. "
        f"Nothing was killed — the log is still at {log_path}."
    )


def timeout_copy(command: str, log_path: str) -> str:
    return (
        f"Gave up waiting for {command} after 2 hours. "
        f"The process was not killed — ask again, or watch {log_path}."
    )


def held_out_copy(command: str, log_path: str, exited_at: datetime | None) -> str:
    """A child that exited while its thread was busy, and no turn read it in time.

    Never "the process was not killed": it had already exited. Saying it was
    still running (the timeout copy) sent operators looking for a live process.
    """
    when = f" at {as_utc(exited_at).isoformat()}" if exited_at is not None else ""
    return (
        f"{command} finished{when} while this thread was busy with another turn, "
        f"and no turn read its result within 2 hours, so none will. "
        f"Its output is in {log_path}."
    )


def cap_copy(command: str, log_path: str, *, turns: int = MAX_CHAT_WAIT_CONTINUATIONS) -> str:
    return (
        f"This thread has continued {turns} times in a row "
        f"from background work. {command} finished but another turn was not started "
        f"— ask again, or watch {log_path}."
    )


def boot_unknown_copy(command: str, log_path: str) -> str:
    return (
        f"Lost track of {command} after a server restart. "
        f"It may still be running — ask again, or watch {log_path}."
    )


def persist_system_message(session: Session, wait: ChatWait, content: str) -> None:
    """Write a Loregarden `role=system` row into the wait's thread."""
    if wait.surface is ChatSurface.TICKET_TRIAGE:
        session.add(TriageMessage(ticket_id=wait.thread_key, role="system", content=content))
        return
    if wait.surface is ChatSurface.HOME:
        session.add(
            BaxterChatMessage(
                session_id=wait.thread_key,
                role="system",
                content=content,
                status="complete",
            )
        )
        return
    slug, sep, branch = wait.thread_key.partition(_UNIT_SEP)
    if not sep:
        logger.warning("Branch wait %s has no unit-separator thread_key", wait.id)
        return
    workspace = session.exec(select(Workspace).where(Workspace.slug == slug)).first()
    if workspace is None:
        logger.warning(
            "Branch wait %s names workspace slug %r which is gone; system message not stored",
            wait.id,
            slug,
        )
        return
    session.add(
        BranchTriageMessage(
            workspace_id=workspace.id,
            branch=branch,
            role="system",
            content=content,
            status="complete",
        )
    )


def settle_wait(
    session: Session,
    wait: ChatWait,
    status: ChatWaitStatus,
    *,
    message: str | None = None,
    continued_index: int | None = None,
) -> None:
    wait.status = status
    if continued_index is not None:
        wait.continued_index = continued_index
    session.add(wait)
    if message is not None:
        persist_system_message(session, wait, message)
    session.commit()


def cancel_wait(session: Session, surface: ChatSurface, key: str) -> ChatWait | None:
    wait = outstanding_for(session, surface, key)
    if wait is None:
        return None
    settle_wait(
        session, wait, ChatWaitStatus.CANCELLED, message=stop_copy(wait.command, wait.log_path)
    )
    return wait


def _refuse(
    reason: ChatWaitRefuseReason,
    *,
    existing: ChatWait | None = None,
    watched: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {"ok": False, "error_kind": reason.value}
    if existing is not None:
        payload["already_watching"] = {
            "wait_id": existing.id,
            "pid": existing.pid,
            "command": existing.command,
            "log_path": existing.log_path,
        }
    if watched is not None:
        payload["watching"] = watched
    return payload


def _locator_family(
    ticket_id: str | None,
    chat_session_id: str | None,
    workspace_slug: str | None,
    branch: str | None,
) -> ChatSurface | None:
    has_ticket = bool(ticket_id)
    has_home = bool(chat_session_id)
    has_slug = bool(workspace_slug)
    has_branch = bool(branch)
    has_branch_family = has_slug and has_branch
    families = sum((has_ticket, has_home, has_branch_family))
    if families != 1:
        return None
    if has_ticket:
        return ChatSurface.TICKET_TRIAGE if not (has_slug or has_branch) else None
    if has_home:
        return ChatSurface.HOME if not (has_slug or has_branch) else None
    if has_slug ^ has_branch:
        return None
    return ChatSurface.BRANCH_TRIAGE


def _bound_running_run(session: Session, run_id: str | None, stage_key: str) -> AgentRun | None:
    if not run_id:
        return None
    run = session.get(AgentRun, run_id)
    if run is None or run.stage_key != stage_key or run.status != RunStatus.RUNNING:
        return None
    return run


def running_home_origin(session: Session, chat_session_id: str) -> AgentRun | None:
    """The RUNNING origin turn of this Home thread, or None.

    Public because a chat turn's own declarations are bound to the same run a
    wait is (`services.chat_turn_tickets`): the thread id is what the agent
    knows, and the run behind it is what the record hangs on.
    """
    pending = session.exec(
        select(BaxterChatMessage)
        .where(
            BaxterChatMessage.session_id == chat_session_id,
            BaxterChatMessage.status == "pending",
        )
        .order_by(col(BaxterChatMessage.created_at).desc())
        .limit(1)
    ).first()
    return _bound_running_run(session, pending.run_id if pending else None, HOME_CHAT_STAGE_KEY)


def _running_branch_origin(session: Session, workspace_slug: str, branch: str) -> AgentRun | None:
    workspace = session.exec(select(Workspace).where(Workspace.slug == workspace_slug)).first()
    if workspace is None:
        return None
    pending = session.exec(
        select(BranchTriageMessage)
        .where(
            BranchTriageMessage.workspace_id == workspace.id,
            BranchTriageMessage.branch == branch,
            BranchTriageMessage.status == "pending",
        )
        .order_by(col(BranchTriageMessage.created_at).desc())
        .limit(1)
    ).first()
    return _bound_running_run(session, pending.run_id if pending else None, BRANCH_TRIAGE_STAGE_KEY)


def _running_origin(
    session: Session,
    surface: ChatSurface,
    *,
    ticket_id: str | None,
    chat_session_id: str | None,
    workspace_slug: str | None,
    branch: str | None,
) -> AgentRun | None:
    if surface is ChatSurface.TICKET_TRIAGE and ticket_id:
        return session.exec(
            select(AgentRun).where(
                AgentRun.ticket_id == ticket_id,
                AgentRun.stage_key == TRIAGE_STAGE_KEY,
                AgentRun.status == RunStatus.RUNNING,
            )
        ).first()
    if surface is ChatSurface.HOME and chat_session_id:
        return running_home_origin(session, chat_session_id)
    if surface is ChatSurface.BRANCH_TRIAGE and workspace_slug and branch:
        return _running_branch_origin(session, workspace_slug, branch)
    return None


def _detached_from_origin(pid: int, origin: AgentRun) -> bool:
    """True when pid's POSIX session is neither the server's nor the origin agent's.

    Only `agent_spawn` detaches an agent into its own session, and it records
    `agent_transport` on every spawn. A run without one, such as every
    permission-bridge chat turn, is a plain child of this server, so its agent's
    session is the server's and the check above already covers it. The bridge
    deliberately records no `agent_pid`, because a pid would make a restarted
    server try to adopt a run it can no longer answer (see
    `test_detached_spawn_inventory`). Refusing on that absent pid refused every
    Home and branch chat registration ever made.
    """
    child_sid = session_of(pid)
    if child_sid is None:
        return False
    if child_sid == os.getsid(os.getpid()):
        return False
    if origin.agent_pid is None:
        # Detached with a failed identity record: its session is unknowable.
        return origin.agent_transport is None
    agent_sid = session_of(origin.agent_pid)
    return agent_sid is not None and child_sid != agent_sid


def register(
    session: Session,
    *,
    pid: int,
    command: str,
    log_path: str,
    ticket_id: str | None = None,
    chat_session_id: str | None = None,
    workspace_slug: str | None = None,
    branch: str | None = None,
) -> dict[str, Any]:
    """Record an outstanding wait for a detached child. Never spawns the child."""
    command = command.strip()
    log_path = log_path.strip()
    ticket_id = ticket_id.strip() if ticket_id else None
    chat_session_id = chat_session_id.strip() if chat_session_id else None
    workspace_slug = workspace_slug.strip() if workspace_slug else None
    branch = branch.strip() if branch else None

    if not command:
        return _refuse(ChatWaitRefuseReason.MISSING_COMMAND)
    if not log_path:
        return _refuse(ChatWaitRefuseReason.MISSING_LOG_PATH)

    surface = _locator_family(ticket_id, chat_session_id, workspace_slug, branch)
    if surface is None or surface not in _THREAD_SURFACES:
        return _refuse(ChatWaitRefuseReason.INVALID_LOCATOR)

    try:
        key = thread_key(
            surface,
            ticket_id=ticket_id,
            chat_session_id=chat_session_id,
            workspace_slug=workspace_slug,
            branch=branch,
        )
    except ValueError:
        return _refuse(ChatWaitRefuseReason.INVALID_LOCATOR)

    origin = _running_origin(
        session,
        surface,
        ticket_id=ticket_id,
        chat_session_id=chat_session_id,
        workspace_slug=workspace_slug,
        branch=branch,
    )
    if origin is None:
        return _refuse(ChatWaitRefuseReason.NO_IN_FLIGHT_TURN)

    duplicate = _duplicate_watch(session, surface, key, pid, command, log_path)
    if duplicate is not None:
        return _refuse(
            ChatWaitRefuseReason.ALREADY_WAITING,
            existing=duplicate,
            watched=watching(session, surface, key),
        )

    reading = identify(pid)
    if reading.state is not ProcessState.ALIVE or not reading.stamp:
        return _refuse(ChatWaitRefuseReason.NOT_ALIVE)

    if not _detached_from_origin(pid, origin):
        return _refuse(ChatWaitRefuseReason.SAME_SESSION)

    now = utcnow()
    wait = ChatWait(
        surface=surface,
        thread_key=key,
        origin_run_id=origin.id,
        pid=pid,
        pid_identity=reading.stamp,
        command=command,
        log_path=log_path,
        registered_at=now,
        deadline=now + timedelta(seconds=WAIT_CEILING_SECONDS),
        status=ChatWaitStatus.OUTSTANDING,
    )
    session.add(wait)
    session.commit()
    session.refresh(wait)
    return {
        "ok": True,
        "wait_id": wait.id,
        "deadline": as_utc(wait.deadline).isoformat(),
        "watching": watching(session, surface, key),
    }
