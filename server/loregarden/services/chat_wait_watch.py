"""Poll outstanding chat waits and dispatch continuation or a system message.

Lives apart from `chat_wait` so the three run services can import CRUD without
importing this watcher (which imports them).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

from loregarden.models.domain import (
    AgentRun,
    BaxterChatMessage,
    BaxterChatSession,
    BranchTriageMessage,
    ChatSurface,
    ProcessState,
    Ticket,
    Workspace,
)
from loregarden.models.domain.chat_wait_enums import ChatWaitStatus, ChatWaitUnknownPolicy
from loregarden.models.domain.chat_wait_tables import ChatWait
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.status_groups import (
    IN_PROGRESS_RUN_STATUSES,
    UNFINISHED_RUN_STATUSES,
)
from loregarden.services.baxter_chat_run_service import (
    schedule_baxter_chat_turn,
    start_baxter_chat_continuation,
)
from loregarden.services.branch_triage_run_service import (
    schedule_branch_triage_turn,
    start_branch_triage_continuation,
)
from loregarden.services.chat_queue import has_queued, is_busy, start_idle_queued
from loregarden.services.chat_turn_resume import start_queued
from loregarden.services.chat_wait import (
    MAX_CHAT_WAIT_CHAIN,
    boot_unknown_copy,
    cap_copy,
    chain_root,
    continuation_chain,
    continuations_since,
    drive_off_copy,
    exit_recorded_at,
    held_out_copy,
    moved_work,
    read_exit,
    settle_wait,
    superseded_copy,
    timeout_copy,
)
from loregarden.services.initiative_drive_wakes import drive_is_off_for
from loregarden.services.process_identity import liveness
from loregarden.services.runs.run_output_files import read_output_text
from loregarden.services.triage_run_service import schedule_triage_turn, start_triage_continuation
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

_LOG_TAIL_CHARS = 8000
_UNIT_SEP = "\x1f"


def _aware(stamp: datetime) -> datetime:
    return stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=timezone.utc)


def _past_deadline(wait: ChatWait, now: datetime) -> bool:
    return _aware(now) >= _aware(wait.deadline)


def _origin_in_flight(session: Session, wait: ChatWait) -> bool:
    origin = session.get(AgentRun, wait.origin_run_id)
    return origin is not None and origin.status in IN_PROGRESS_RUN_STATUSES


def _sibling_continuation_in_flight(session: Session, wait: ChatWait) -> bool:
    """Another child of this thread already woke it and that turn is still running.

    A thread may watch several children (lg-carry-product-3302). When two exit in
    one poll the first continues and the second must hold for that turn, or the
    thread runs two turns at once. The second is picked up on a later poll, which
    is also where its own `_origin_in_flight` check lands once the first turn has
    become its origin's successor.
    """
    siblings = session.exec(
        select(ChatWait).where(
            ChatWait.surface == wait.surface,
            ChatWait.thread_key == wait.thread_key,
            ChatWait.status == ChatWaitStatus.CONTINUED,
        )
    ).all()
    for sibling in siblings:
        if sibling.id == wait.id or not sibling.continuation_run_id:
            continue
        run = session.get(AgentRun, sibling.continuation_run_id)
        # QUEUED counts: a continuation holds the thread's next turn from the
        # moment it is minted, before the runner picks it up.
        if run is not None and run.status in UNFINISHED_RUN_STATUSES:
            return True
    return False


def _log_tail(log_path: str) -> str:
    return read_output_text(Path(log_path))[-_LOG_TAIL_CHARS:]


def wait_exit_code(wait: ChatWait) -> int | None:
    """This wait's own exit code: an `.rc` older than the registration is an
    earlier child's at the same log path, and yields None (lg-carry-product-3370)."""
    return read_exit(wait.log_path, wait.registered_at).code


def held_by_a_turn_in_flight(session: Session, wait: ChatWait) -> bool:
    """Whether continuing this wait now would run two turns of its thread at once.

    Read by the invariant as well, so what it reports is what the repair can act
    on: a wait held here is waiting for a turn, not stranded.
    """
    return (
        _origin_in_flight(session, wait)
        or _sibling_continuation_in_flight(session, wait)
        or _thread_turn_in_flight(session, wait)
    )


def _thread_turn_in_flight(session: Session, wait: ChatWait) -> bool:
    """Any turn on the thread holds its waits, the operator's own included, and so
    does a message of theirs still queued for one.

    An outstanding wait no longer refuses the operator's message, so their turn
    can be running when a child exits; neither its origin nor a sibling
    continuation, it is caught only here. A queued message goes first
    (`chat_queue`): the operator asked before the child finished.
    """
    return is_busy(session, wait.surface, wait.thread_key) or has_queued(
        session, wait.surface, wait.thread_key
    )


def driven_while_off(session: Session, wait: ChatWait) -> bool:
    """Whether the turns this wait would continue began with a Drive wake, and Drive is off.

    Off has to mean the thread stops working by itself. Before this, the waits a
    Drive turn registered went on starting turns after the operator turned Drive
    off, and on 2026-12-15 one of those turns read Drive off and turned it back
    on. A chain a person started is theirs, and continues whatever Drive is.
    """
    return drive_is_off_for(session, chain_root(session, wait.origin_run_id))


def _fold_duplicate_siblings(session: Session, wait: ChatWait) -> int:
    """Settle this thread's other outstanding watches of the same command.

    Before lg-carry-product-3369 register deduped on the pid alone, so a thread
    could watch one merge-queue entry three times and take three turns to learn
    it merged once. A sibling whose child is still alive is left alone: it is a
    genuine retry, and its own exit is still news.
    """
    siblings = session.exec(
        select(ChatWait).where(
            ChatWait.status == ChatWaitStatus.OUTSTANDING,
            ChatWait.surface == wait.surface,
            ChatWait.thread_key == wait.thread_key,
            ChatWait.command == wait.command,
            ChatWait.id != wait.id,
        )
    ).all()
    folded = 0
    for sibling in siblings:
        if liveness(sibling.pid, sibling.pid_identity) is ProcessState.ALIVE:
            continue
        settle_wait(
            session,
            sibling,
            ChatWaitStatus.CANCELLED,
            message=superseded_copy(sibling.command, sibling.log_path, by_wait_id=wait.id),
        )
        folded += 1
    if folded:
        logger.warning(
            "Chat wait %s folded %d duplicate watch(es) of %r on thread %s",
            wait.id,
            folded,
            wait.command,
            wait.thread_key,
        )
    return folded


def _finished_riders(session: Session, wait: ChatWait) -> list[ChatWait]:
    """The thread's other waits whose child has exited too, with their results read.

    They ride in the turn ``wait`` starts. Before this each exited child started
    a turn of its own, one after another, and each of those registered more:
    on 2026-12-16 one Drive thread's turns branched into 42 from a single answer,
    while the children held behind a busy thread sat until their 2-hour deadline
    and reported "not killed" for processes long gone.
    """
    riders = []
    for sibling in session.exec(
        select(ChatWait).where(
            ChatWait.status == ChatWaitStatus.OUTSTANDING,
            ChatWait.surface == wait.surface,
            ChatWait.thread_key == wait.thread_key,
            ChatWait.id != wait.id,
        )
    ).all():
        if not sibling.pid_identity:
            continue
        if liveness(sibling.pid, sibling.pid_identity) is not ProcessState.GONE:
            continue
        sibling.exit_code = wait_exit_code(sibling)
        sibling.log_tail = _log_tail(sibling.log_path)
        session.add(sibling)
        riders.append(sibling)
    session.commit()
    return riders


def _continue_or_cap(session: Session, wait: ChatWait, now: datetime) -> None:
    if held_by_a_turn_in_flight(session, wait):
        # Held, but not forever. A thread whose operator keeps it busy always
        # has a turn in flight, so a dead child's wait would otherwise be passed
        # over on every poll for the life of the session. Past its own deadline
        # the wake is moot — later turns have read the world since — so it ends
        # here, saying the child finished: it is gone, never "not killed".
        if _past_deadline(wait, now):
            settle_wait(
                session,
                wait,
                ChatWaitStatus.TIMED_OUT,
                message=held_out_copy(wait.command, wait.log_path, exit_recorded_at(wait.log_path)),
            )
        return
    wait.exit_code = wait_exit_code(wait)
    wait.log_tail = _log_tail(wait.log_path)
    session.add(wait)
    session.commit()
    _fold_duplicate_siblings(session, wait)
    if driven_while_off(session, wait):
        settle_wait(
            session,
            wait,
            ChatWaitStatus.CANCELLED,
            message=drive_off_copy(wait.command, wait.log_path),
        )
        return
    chain = continuation_chain(session, wait.origin_run_id)
    turns = continuations_since(session, chain_root(session, wait.origin_run_id))
    riders = _finished_riders(session, wait)
    # The children this turn would report are the newest evidence: when one
    # pushed or merged, the turns that started them moved work.
    moved_now = any(moved_work(each.exit_code, each.log_tail) for each in (wait, *riders))
    if turns >= MAX_CHAT_WAIT_CHAIN or (not moved_now and chain.capped()):
        settle_wait(
            session,
            wait,
            ChatWaitStatus.CAPPED,
            message=cap_copy(
                wait.command,
                wait.log_path,
                turns=turns if turns >= MAX_CHAT_WAIT_CHAIN else chain.idle,
            ),
        )
        return
    origin = session.get(AgentRun, wait.origin_run_id)
    if origin is None:
        logger.warning("Chat wait %s origin run %s is gone", wait.id, wait.origin_run_id)
        settle_wait(
            session,
            wait,
            ChatWaitStatus.INTERRUPTED,
            message=boot_unknown_copy(wait.command, wait.log_path),
        )
        return
    index = chain.length + 1
    run = _start_continuation(session, wait, origin, riders)
    if run is None:
        logger.warning("Chat wait %s could not start a continuation", wait.id)
        settle_wait(
            session,
            wait,
            ChatWaitStatus.INTERRUPTED,
            message=boot_unknown_copy(wait.command, wait.log_path),
        )
        return
    for reported in (wait, *riders):
        settle_wait(session, reported, ChatWaitStatus.CONTINUED, continued_index=index)


def _start_continuation(
    session: Session, wait: ChatWait, origin: AgentRun, riders: list[ChatWait]
) -> AgentRun | None:
    if wait.surface is ChatSurface.TICKET_TRIAGE:
        ticket = session.get(Ticket, wait.thread_key)
        if ticket is None:
            return None
        return start_triage_continuation(session, ticket, origin=origin, wait=wait, riders=riders)
    if wait.surface is ChatSurface.HOME:
        chat = session.get(BaxterChatSession, wait.thread_key)
        if chat is None:
            return None
        return start_baxter_chat_continuation(
            session, chat, origin=origin, wait=wait, riders=riders
        )
    slug, sep, branch = wait.thread_key.partition(_UNIT_SEP)
    if not sep:
        return None
    workspace = session.exec(select(Workspace).where(Workspace.slug == slug)).first()
    if workspace is None:
        return None
    return start_branch_triage_continuation(
        session, workspace, branch, origin=origin, wait=wait, riders=riders
    )


def _handle_wait(
    session: Session,
    wait: ChatWait,
    *,
    on_unknown: ChatWaitUnknownPolicy,
    now: datetime,
) -> None:
    if not wait.pid_identity:
        if on_unknown is ChatWaitUnknownPolicy.INTERRUPT:
            settle_wait(
                session,
                wait,
                ChatWaitStatus.INTERRUPTED,
                message=boot_unknown_copy(wait.command, wait.log_path),
            )
        elif _past_deadline(wait, now):
            settle_wait(
                session,
                wait,
                ChatWaitStatus.TIMED_OUT,
                message=timeout_copy(wait.command, wait.log_path),
            )
        return

    state = liveness(wait.pid, wait.pid_identity)
    if state is ProcessState.ALIVE:
        if _past_deadline(wait, now):
            settle_wait(
                session,
                wait,
                ChatWaitStatus.TIMED_OUT,
                message=timeout_copy(wait.command, wait.log_path),
            )
        return
    if state is ProcessState.GONE:
        _continue_or_cap(session, wait, now)
        return
    # UNKNOWN
    if on_unknown is ChatWaitUnknownPolicy.INTERRUPT:
        settle_wait(
            session,
            wait,
            ChatWaitStatus.INTERRUPTED,
            message=boot_unknown_copy(wait.command, wait.log_path),
        )
        return
    if _past_deadline(wait, now):
        settle_wait(
            session,
            wait,
            ChatWaitStatus.TIMED_OUT,
            message=timeout_copy(wait.command, wait.log_path),
        )


def poll_chat_waits(
    session: Session, *, on_unknown: ChatWaitUnknownPolicy = ChatWaitUnknownPolicy.SKIP
) -> int:
    """Timer path. UNKNOWN is never GONE; skip until the deadline, then timeout."""
    now = utcnow()
    waits = list(
        session.exec(select(ChatWait).where(ChatWait.status == ChatWaitStatus.OUTSTANDING)).all()
    )
    for wait in waits:
        _handle_wait(session, wait, on_unknown=on_unknown, now=now)
    # The net under every turn-ending path: a queued message whose thread went
    # idle without starting it (a path that missed the call, or a process that
    # died between a turn's settle and the start) starts here.
    start_idle_queued(session)
    return len(waits)


def _start_queued_turn(session: Session, run: AgentRun) -> bool:
    """Schedule one QUEUED chat turn on its own surface; False when its thread is gone."""
    if run.ticket_id:
        if session.get(Ticket, run.ticket_id) is None:
            return False
        schedule_triage_turn(run.id)
        return True
    for table, schedule in (
        (BaxterChatMessage, schedule_baxter_chat_turn),
        (BranchTriageMessage, schedule_branch_triage_turn),
    ):
        reply_id = session.exec(
            select(table.id).where(table.run_id == run.id, table.status == "pending")
        ).first()
        if reply_id is not None:
            schedule(reply_id)
            return True
    return False


def start_queued_chat_turns(session: Session) -> int:
    """Timer only: start the turns a restart cut off, now that this server answers."""
    return start_queued(session, _start_queued_turn)


def resume_chat_waits(
    session: Session, *, on_unknown: ChatWaitUnknownPolicy = ChatWaitUnknownPolicy.INTERRUPT
) -> int:
    """Boot path. UNKNOWN / empty stamp write Boot UNKNOWN; ALIVE keeps watching."""
    return poll_chat_waits(session, on_unknown=on_unknown)
