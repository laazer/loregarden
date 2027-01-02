"""One algorithm for "a process holds this key", keyed on whatever the caller owns.

The publish claim (`tree_publish_claims`) was the first of these, and it is
where every line below was paid for: a conditional insert on a primary key as
the one atomic moment, a steal when the holder's process is gone, and two
in-process maps that answer what a pid cannot. The landing claim
(`landing_claims`) asks the same question of a different key, so it is the same
answer rather than a second one — a hand-written copy would be two conventions
for one question, and the cross-file duplicate-body catalog refuses it
(lg-carry-product-3534).

The take is conditional, not a replace: a read that found the key free is
already stale by the time the insert runs, so two actors dispatched together
both see "free" and the loser's `IntegrityError` is the refusal. It is also a
*steal* when the holder's process is gone, because a lock nothing can break
wedges its key for good after one crash, which is strictly worse than the state
it guards against. The steal is logged at WARNING naming the dead pid, never
silent.

**Held and taking are PER INSTANCE, and that is not a detail.** For a root
ticket `root_id` and `ticket.id` are the same string, so module-level maps
would have a root's landing mark itself as holding the tree's publish: the
landing's exit would then clear the marker the publish's `drop_claim` and
`record_cut` test ownership with, and the publish row would never be deleted
(lg-findings-triage-3591, re-created inside the fix for 3534). The actor
`ContextVar` below is deliberately the other way round and stays shared: one
thread of execution is one actor, across every kind of claim it takes.

A claim whose holder pid is later handed to an unrelated live process reads as
held for good. Accepted, not guarded: separating the two needs a process
start-time comparison, and both registries carry the exposure identically.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from enum import Enum, auto
from typing import Any
from uuid import uuid4

from loregarden.core.process_liveness import pid_alive
from loregarden.models.domain.enums import utcnow
from sqlalchemy import delete as sql_delete
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

logger = logging.getLogger(__name__)

#: `ClaimHeld.pid` when the row was taken and dropped under every read, so no
#: process can be named. Never a real holder: POSIX gives no user process pid 0.
HOLDER_UNKNOWN = 0

#: Reads-then-inserts before the take gives up and refuses. The second attempt
#: is for the race the first lost: the row the winner inserted may already be
#: gone (its work ended) or dead (it crashed), and both are takeable. A third
#: would be a retry loop on a lock, which is what the refusal is instead of.
_TAKE_ATTEMPTS = 2

#: The actor running on this thread or task. A claim is taken and dropped inside
#: one try/finally on one thread, so the thread of execution IS the actor, and a
#: context variable is how a callee four frames down (`drop_claim`, the publish's
#: `record_cut`) can ask which one called it without every caller in between
#: threading a token through. Shared across registries on purpose: the actor is
#: the landing, and one landing may hold both its own claim and its tree's.
_ACTOR: ContextVar[str | None] = ContextVar("loregarden_claim_actor", default=None)


def this_actor() -> str:
    """Identity of the actor running here, minted on first use and kept."""
    actor = _ACTOR.get()
    if actor is None:
        actor = uuid4().hex
        _ACTOR.set(actor)
    return actor


def reset_actor() -> None:
    """Forget this thread's actor. For test helpers only."""
    _ACTOR.set(None)


@dataclass(frozen=True)
class ClaimWording:
    """What one registry's refusals and steals call the thing they guard.

    Three of these are the refusal's own text and the reason this is not a
    single `what` noun: the publish says "this landing cut nothing" where the
    landing says "this landing queued for nothing and started no tests", and
    their unknown-holder arms diverge too. One shared consequence clause would
    quietly reword the publish claim's refusal, which is a behaviour change
    wearing a refactor's clothes.
    """

    #: "publish of this tree" / "landing of this ticket".
    what: str
    #: What the refused actor got for its trouble.
    consequence: str
    #: The same, for the arm that can name no holder.
    unknown_consequence: str
    #: The noun the log lines use: "publish" / "landing".
    kind: str
    #: What the key is a key to: "tree" / "ticket".
    subject: str
    #: The verb the give-up warning uses: "publish" / "land".
    verb: str
    #: How that warning ends, once it has said no holder can be named.
    no_holder_tail: str


@dataclass(frozen=True)
class ClaimHeld:
    """Why a take was refused: who holds the key, and since when.

    Both facts, because either alone is unreadable. The pid is what a person
    runs `ps` on, and `started_at` is what tells work that began seconds ago
    from work that has been running for twelve minutes.
    """

    key: str
    pid: int
    started_at: datetime
    wording: ClaimWording

    @property
    def detail(self) -> str:
        if self.pid == HOLDER_UNKNOWN:
            return (
                f"a {self.wording.what} is running, and which process holds it could not be "
                "settled: the claim was taken and dropped again under every read. "
                f"{self.wording.unknown_consequence}"
            )
        return (
            f"a {self.wording.what} is already running under pid {self.pid}, started "
            f"{self.started_at.isoformat(timespec='seconds')}; {self.wording.consequence}"
        )


@dataclass(frozen=True)
class ClaimTable:
    """What makes one table a claim table: its key, its pid, and when it started.

    Columns for the statements and accessors for the instances, rather than
    field-name strings read back with `getattr`: the names are known at the
    adapter, which is where they belong, and a renamed column is a type error
    here instead of an `AttributeError` at the first refusal.
    """

    table: type[Any]
    key_col: Any
    pid_col: Any
    started_col: Any
    key_of: Callable[[Any], str]
    pid_of: Callable[[Any], int]
    started_of: Callable[[Any], datetime]
    #: Build the row this registry writes: the key, plus the adapter's own fields.
    new_row: Callable[..., Any]


@dataclass(frozen=True)
class ClaimSeams:
    """Steps an adapter re-exports so a test can hold a take open at them.

    Each is a thunk the adapter writes as a call to its own module-level
    function, so the NAME is resolved at call time: the race tests patch
    `tree_publish_claims._ours` and `tree_publish_claims._remember_held` to stop
    one take between its read and its write, and a registry that had bound those
    functions at construction would let those patches silently do nothing — the
    one way this extraction could change behaviour invisibly. None means "use
    the registry's own", which is what a registry with no race tests wants.
    """

    remember_held: Callable[[str], None] | None = None
    ours: Callable[[str], bool] | None = None
    pid_alive: Callable[[int], bool] | None = None
    holder_or_steal: Callable[[Session, str], ClaimHeld | TakeVerdict | None] | None = None


class TakeVerdict(Enum):
    """A take verdict that is neither a holder nor a free key.

    `ROW_CHANGED`: the row the read decided on is no longer the row the key
    holds. Not `None` and not a `ClaimHeld`, because both of those would be
    asserting something about a row nobody looked at. The take reads again.
    """

    ROW_CHANGED = auto()


class ProcessClaims:
    """The claim algorithm for one `ClaimTable`, rendered in one registry's words.

    Held and taking are per instance, the actor is not; the module docstring says
    why each way round. ``seams`` lets an adapter hand back the steps its own
    race tests patch.
    """

    def __init__(
        self,
        columns: ClaimTable,
        *,
        wording: ClaimWording,
        seams: ClaimSeams | None = None,
    ) -> None:
        self._columns = columns
        self.wording = wording
        self._seams = seams or ClaimSeams()
        self._guard = threading.Lock()
        #: Keys this process holds *right now*, each mapped to the actor holding
        #: it. The pid alone cannot answer "is this row live": the pid on the row
        #: is the server's, and the server outlives the work, so work that ended
        #: without dropping its row leaves a row naming a process that is still
        #: alive. That row then refuses every later take for the life of the
        #: server — observed on 2026-12-25, when nine `lg-carry-product-817`
        #: landings in a row cut nothing and the pid they named was uvicorn.
        #: Inside this process the question IS answerable, and this map answers it.
        #:
        #: The VALUE answers the second question the pid cannot: *which* actor.
        #: Two landings of one tree run in one process and `os.getpid()` is true
        #: of both, so a release guarded on the pid alone lets the actor that
        #: took nothing delete the row of the one that is working
        #: (lg-findings-triage-3591).
        self._held_here: dict[str, str] = {}
        #: Keys whose take is running in this process *right now*, held from
        #: before the row is written until the take has won or lost. `_held_here`
        #: cannot cover that window: the row is readable by every other session
        #: the instant the insert commits, and the earliest its success can be
        #: recorded is after that commit returns. A concurrent take in this same
        #: process, landing between the two, reads a row naming this pid with
        #: nothing held — the exact signature of the stale row above — and steals
        #: a claim whose work is about to start.
        #:
        #: Counted, not flagged. Every racing actor enters the window for the
        #: SAME key and all but one leave it by losing the insert, so a set would
        #: have each loser's exit discard the winner's marker on its way out.
        #: Measured, not reasoned: 8 landings raced in one process handed the
        #: tree to 3 of them under a set, about 1 run in 15.
        self._taking_here: dict[str, int] = {}

    # -- the in-process record ------------------------------------------------

    def remember_held(self, key: str) -> None:
        """Record that the actor running here is the one holding ``key``."""
        actor = this_actor()
        with self._guard:
            self._held_here[key] = actor

    def forget_held(self, key: str) -> None:
        """Forget ``key``, but only if the actor running here is the one holding it.

        An actor that took nothing releases nothing — including the in-process
        record. Clearing another actor's marker is the same defect as deleting
        its row, one step quieter: the row survives, the process stops reporting
        live work, and the next taker reads the row as stale and steals a key
        that is still in use.
        """
        actor = this_actor()
        with self._guard:
            if self._held_here.get(key) == actor:
                del self._held_here[key]

    def held_here(self, key: str) -> bool:
        """Whether work on ``key`` is running in THIS process, holding the claim."""
        with self._guard:
            return key in self._held_here

    def held_by_this_actor(self, key: str) -> bool:
        """Whether the claim on ``key`` was taken by the actor running here.

        The question every removal and rewrite of the row has to ask. `held_here`
        is the process-wide one, which is right for staleness and wrong for
        ownership.
        """
        actor = this_actor()
        with self._guard:
            return self._held_here.get(key) == actor

    def ours(self, key: str) -> bool:
        """Whether this process is taking ``key``'s claim or already holding it.

        The question `holder_or_steal` asks, and a wider one than `held_here`: a
        row this process is in the middle of taking is no more stale than one it
        is working under. `held_here` stays the narrower answer because its
        caller means work a restart would lose, which an unwritten row is not.
        """
        with self._guard:
            return key in self._held_here or key in self._taking_here

    @contextmanager
    def taking(self, key: str) -> Iterator[None]:
        """Say this process is taking ``key`` for as long as the take runs.

        Entered before the row is written and left only once the take has won or
        lost, so there is no instant at which the row is readable and this
        process is not claiming it: taking, then taking-and-held, then held. The
        exit is a `finally`, because a take that died between the two — the
        session needing a rollback, SQLite's one writer busy — would otherwise
        leave a marker no drop clears, which is the wedge wearing the opposite
        mask.
        """
        with self._guard:
            self._taking_here[key] = self._taking_here.get(key, 0) + 1
        try:
            yield
        finally:
            with self._guard:
                remaining = self._taking_here.get(key, 0) - 1
                if remaining > 0:
                    self._taking_here[key] = remaining
                else:
                    self._taking_here.pop(key, None)

    def reset_process_state(self) -> None:
        """Drop this registry's in-process record. For test helpers only."""
        with self._guard:
            self._held_here.clear()
            self._taking_here.clear()

    # -- the row -------------------------------------------------------------

    def _row_identity(self, row: Any) -> tuple[Any, Any, Any]:
        """The three columns that name a ROW rather than a key."""
        columns = self._columns
        return (
            columns.key_col == columns.key_of(row),
            columns.pid_col == columns.pid_of(row),
            columns.started_col == columns.started_of(row),
        )

    def steal_the_row_that_was_read(self, session: Session, existing: Any) -> bool:
        """Delete ``existing`` itself, never whatever row now holds its key.

        The staleness decision is made on a row that was read; by the time the
        delete runs, a second actor can have stolen the same row and started
        work. `session.delete(existing)` emits `DELETE WHERE <key> = ?`, which
        matches that winner's row just as happily, so the repair path hands two
        actors one key — the 2026-12-15 double publish (lg-milestone-that-3350)
        reached through the lock's own repair. Measured at 16 threads on one
        pre-seeded stale row: 7 of 8 trials handed the tree to 4 or 5 landings,
        against exactly 1 winner in 8 of 8 with no stale row.

        So the statement carries what was read — the holder and when it started,
        which together name the row rather than the key — and False means some
        other actor changed it first. The instance is expunged either way: the
        identity map would otherwise answer the next read with the row that was
        just deleted, and refuse the replacement insert as a conflicting key.
        """
        deleted = session.connection().execute(
            sql_delete(self._columns.table).where(*self._row_identity(existing))
        )
        took_it = deleted.rowcount == 1
        session.commit()
        session.expunge(existing)
        return took_it

    def holder_or_steal(self, session: Session, key: str) -> ClaimHeld | TakeVerdict | None:
        """Who holds ``key``, None once the row is gone or stolen.

        `TakeVerdict.ROW_CHANGED` when a steal lost its row to another actor
        between the read and the delete, which is neither of the other two
        answers.

        A live holder is reported as read, without confirming the row is still
        there. That confirmation was written and then removed: it compares
        `started_at`, and SQLite stores the column as text, so a row written
        without microseconds — by hand, by an older build — never matched its own
        re-read and every refusal about it came back as `HOLDER_UNKNOWN` naming
        nobody. Measured on a real row (`2027-01-02 06:11:04`, pid 1): D2 where
        D1 was the truth. The refusal is about the row that was READ, and the
        race it would cover (the holder finishing between the read and the
        refusal) resolves itself — the refused actor retries and finds the key
        free.
        """
        alive = self._seams.pid_alive or pid_alive
        ours = self._seams.ours or self.ours
        existing = session.get(self._columns.table, key)
        if existing is None:
            return None
        pid, started = self._columns.pid_of(existing), self._columns.started_of(existing)
        if pid == os.getpid() and not ours(key):
            logger.warning(
                "Stealing the %s claim on %s from this process (pid %s): it was taken %s and "
                "no %s of that %s is running here, so the row outlived its %s",
                self.wording.kind,
                key,
                pid,
                started.isoformat(timespec="seconds"),
                self.wording.kind,
                self.wording.subject,
                self.wording.kind,
            )
            return (
                None
                if self.steal_the_row_that_was_read(session, existing)
                else TakeVerdict.ROW_CHANGED
            )
        if alive(pid):
            return ClaimHeld(key=key, pid=pid, started_at=started, wording=self.wording)
        logger.warning(
            "Stealing the %s claim on %s from pid %s, which is gone: it was taken %s and "
            "its %s ended without dropping it",
            self.wording.kind,
            key,
            pid,
            started.isoformat(timespec="seconds"),
            self.wording.kind,
        )
        return (
            None if self.steal_the_row_that_was_read(session, existing) else TakeVerdict.ROW_CHANGED
        )

    def insert_claim(self, session: Session, key: str, row_fields: dict[str, Any]) -> bool:
        """Write this process's claim. False when another writer got there first.

        The rollback is not optional. A session left needing one raises
        `PendingRollbackError` from every later statement, and the next statement
        on this session is the `drop_claim` that releases the lock — so
        swallowing the lost race would also wedge the winner's own release.
        """
        remember = self._seams.remember_held or self.remember_held
        with self.taking(key):
            session.add(self._columns.new_row(key, **row_fields))
            try:
                session.commit()
            except IntegrityError as exc:
                # Rolled back BEFORE anything else runs, the log included: a
                # handler on this session would raise `PendingRollbackError` out
                # of the one call whose job is to make the failure visible.
                session.rollback()
                logger.warning(
                    "Lost the race to take the %s claim on %s; re-reading who holds it now: %s",
                    self.wording.kind,
                    key,
                    exc.orig,
                )
                return False
            # Inside the window still, so the key is never unclaimed between the
            # two: the take stops saying "taking" only once it says "held".
            remember(key)
            return True

    def write_claim(self, session: Session, key: str, **row_fields: Any) -> ClaimHeld | None:
        """Take the claim on ``key`` for this process. None when it is taken.

        Answers `ClaimHeld` when another live process holds it, having written
        nothing — the refusal's whole value is saying how long the holder has
        held it, and a take that stamps the row before refusing reports zero
        seconds every time.

        Losing the insert is a refusal too, not a failure: the read above it
        cannot be atomic with the write below it, and two actors dispatched
        together both read "free". Reported as the holder the row names, never
        raised — the caller reads a raised `SQLAlchemyError` as "the ledger
        could not be written, carry on", which is this lock failing open on the
        one race it exists for.
        """
        holder_or_steal = self._seams.holder_or_steal or self.holder_or_steal
        for _ in range(_TAKE_ATTEMPTS):
            held = holder_or_steal(session, key)
            if held is TakeVerdict.ROW_CHANGED:
                # The row this pass read was replaced before it could be stolen
                # or named, so nothing is known about who holds the key now:
                # read again rather than act on a row nobody here has looked at.
                continue
            if held is not None:
                return held
            if self.insert_claim(session, key, row_fields):
                return None
            # Another actor's take committed between our read and ours. Who holds
            # it now is the next pass's first question: that winner may already
            # have finished, or may have been a process that died holding it.
        logger.warning(
            "Refusing to %s %s: its claim was taken and dropped again under every one of %s "
            "reads, so no holder can be named. %s",
            self.wording.verb,
            key,
            _TAKE_ATTEMPTS,
            self.wording.no_holder_tail,
        )
        return ClaimHeld(key=key, pid=HOLDER_UNKNOWN, started_at=utcnow(), wording=self.wording)

    def drop_claim(self, session: Session, key: str) -> None:
        """Forget this actor's claim on ``key``. Any other row is left where it is.

        Only the actor that took the row releases it. The pid cannot decide
        that: a live holder's row carries THIS pid, so a second actor on the same
        key — one that took nothing and carried on anyway — ran this release in
        its own `finally` and deleted the working actor's row
        (lg-findings-triage-3591). The next taker then found no row and was
        handed a key still in use.

        The in-process record is dropped whatever the database does, for the
        actor that owns it. A failed delete — the session needing a rollback,
        SQLite's one writer busy — leaves the row, and the row names a pid that
        is still alive; forgetting here is what lets the next taker recognise it
        as stale and steal it instead of being refused for the life of the server.
        """
        if not self.held_by_this_actor(key):
            return
        try:
            row = session.get(self._columns.table, key)
            if row is not None and self._columns.pid_of(row) == os.getpid():
                session.delete(row)
                session.commit()
        finally:
            self.forget_held(key)

    @contextmanager
    def holding(self, session: Session, key: str, **row_fields: Any) -> Iterator[ClaimHeld | None]:
        """Hold ``key`` for the body, or yield the holder that refused it.

        Re-entrant for the actor that already holds it: it yields None and drops
        nothing, because an actor that took nothing here must not release what
        its own outer frame is still holding.
        """
        if self.held_by_this_actor(key):
            yield None
            return
        held = self.write_claim(session, key, **row_fields)
        if held is not None:
            yield held
            return
        try:
            yield None
        finally:
            self.drop_claim(session, key)
