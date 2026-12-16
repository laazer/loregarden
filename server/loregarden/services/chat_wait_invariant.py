"""Invariant: a chat thread's outstanding wait names a child that is still alive.

A wait is registered while its child runs and settles when the child exits —
`chat_wait_watch.poll_chat_waits` reads the pid every cycle and continues the
thread. A row left `outstanding` with a dead child is a thread nobody is going
to wake: the operator sees "in flight" and no turn ever arrives.

Before lg-carry-product-3302 this was also how a turn lost its second child. The
unique index let one wait exist per thread, so a turn that started a push and a
merge-queue wait could register only the first; worse, a wait whose child had
already exited still held the slot until the watcher reaped it, so even a
sequential pair was refused. The index is gone and a thread now watches every
child it starts, which leaves this reading honest: an outstanding row with a
dead child means the watcher did not run, not that the thread is busy.

Report-only. The repair is the watcher's own pass, which this invariant calls:
it continues the thread or settles the wait, and either way the row stops
reading outstanding.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timezone

from loregarden.models.domain import InvariantReentry, ProcessState
from loregarden.models.domain.chat_wait_enums import ChatWaitStatus
from loregarden.models.domain.chat_wait_tables import ChatWait
from loregarden.models.domain.enums import utcnow
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.process_identity import liveness
from sqlmodel import Session, select


def _past_deadline(wait: ChatWait, now: datetime) -> bool:
    """The row's deadline against now, either of which may be naive on SQLite."""
    deadline = wait.deadline
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=timezone.utc)
    return now >= deadline


def _exited(session: Session) -> list[ChatWait]:
    """Outstanding waits whose child is gone and whose thread the repair can move.

    A wait whose thread has a turn in flight is held on purpose — a thread may
    not run two turns at once (lg-carry-product-3302) — and inside its deadline
    that hold is the system working. Reporting it would be a count the repair
    cannot reduce, which reads as a stuck invariant rather than a busy thread.
    Past the deadline it is reported again, because there the repair does settle
    it: the wake is moot once later turns have read the world.
    """
    from loregarden.services.chat_wait_watch import held_by_a_turn_in_flight

    waits = session.exec(
        select(ChatWait).where(ChatWait.status == ChatWaitStatus.OUTSTANDING)
    ).all()
    now = utcnow()
    gone = [
        wait
        for wait in waits
        if wait.pid_identity and liveness(wait.pid, wait.pid_identity) is ProcessState.GONE
    ]
    return [
        wait
        for wait in gone
        if _past_deadline(wait, now) or not held_by_a_turn_in_flight(session, wait)
    ]


def outstanding_waits_whose_child_exited(session: Session) -> list[Violation]:
    """Waits still reading outstanding whose child is gone.

    `entered_at` is `registered_at`: the row's own moment. The child's exit time
    is not recorded anywhere this can read, so a wait registered before `since`
    whose child died later still reads as backlog, which errs towards silence.
    """
    return [
        Violation(
            subject_id=wait.id,
            ticket_id=None,
            entered_at=wait.registered_at,
            detail=(
                f"{wait.surface.value} thread {wait.thread_key} still waits on pid "
                f"{wait.pid} ({wait.command[:80]!r}), which has exited"
            ),
        )
        for wait in _exited(session)
    ]


def settle_waits_whose_child_exited(session: Session, violations: Sequence[Violation]) -> int:
    """Run the watcher's pass, which continues the thread or settles the wait."""
    from loregarden.services.chat_wait_watch import poll_chat_waits

    if not violations:
        return 0
    before = {wait.id for wait in _exited(session)}
    poll_chat_waits(session)
    after = {wait.id for wait in _exited(session)}
    return len(before - after)


OUTSTANDING_CHAT_WAITS_NAME_A_LIVE_CHILD = Invariant(
    name="outstanding_chat_waits_name_a_live_child",
    ticket="lg-carry-product-3302",
    statement="every outstanding chat wait names a child process that is still running",
    detect=outstanding_waits_whose_child_exited,
    repair=settle_waits_whose_child_exited,
    reentry=InvariantReentry.EXPECTED,
    expected_because=(
        "a child exits between the watcher's polls, so a wait reads outstanding with a dead "
        "child for up to one cycle; only a row that outlives the watcher is a defect"
    ),
    since=date(2026, 12, 14),
)
