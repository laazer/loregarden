"""An operator's message sent while a chat turn runs: kept, and started when it ends.

A thread that is busy used to refuse the operator ("still working on this
conversation — wait for the reply"). On 2026-12-15 a Drive thread was busy
nearly all the time, and its question card could not be answered at all. Now
the message waits in `chat_queued_messages` and the thread's next free moment
starts it, oldest first, one turn at a time.

Each surface registers how to tell it is busy and how to start an operator turn
(`register_surface`, called by its run service at import). Every turn-ending
path of a surface calls `start_next_queued`; `poll_chat_waits` sweeps every
thread on each tick as well, so a message whose turn-ending path was missed, or
whose process died between the settle and the start, still starts.

`EXEMPT_SURFACES` names the surfaces that never queue, each with why;
`tests/test_chat_busy_send_conformance.py` fails for a surface in neither.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from loregarden.core.background import InlineSwitch, runs_inline
from loregarden.models.domain.chat_queue_tables import ChatQueuedMessage
from loregarden.models.domain.enums import ChatSurface
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: Starts an operator turn on the thread and commits it; returns what schedules it.
TurnStarter = Callable[[Session, str, str], Callable[[], None]]


class ChatThreadGoneError(ValueError):
    """The thread a message was queued for no longer exists (deleted chat, ticket, workspace)."""


@dataclass(frozen=True)
class QueueSurface:
    #: Whether a turn on the thread is running (an outstanding wait is not one).
    #: Both raise `ChatThreadGoneError` for a thread that no longer exists.
    busy: Callable[[Session, str], bool]
    #: Start the operator's turn with this text, as their own send would.
    start: TurnStarter


#: Surfaces that never keep a message, and why. A surface here is a decision
#: someone made, not one nobody made: the conformance test refuses a surface
#: that is neither registered nor named here.
EXEMPT_SURFACES: dict[ChatSurface, str] = {
    ChatSurface.TICKET_STUDIO: (
        "no question cards and no background waits: its composer is the only sender, "
        "and the composer waits for the reply"
    ),
    ChatSurface.INITIATIVE_PLANNER: (
        "no question cards and no background waits: its composer is the only sender, "
        "and the composer waits for the reply"
    ),
}

_SURFACES: dict[ChatSurface, QueueSurface] = {}


def register_surface(surface: ChatSurface, handlers: QueueSurface) -> None:
    _SURFACES[surface] = handlers


def registered_surfaces() -> frozenset[ChatSurface]:
    return frozenset(_SURFACES)


def is_busy(session: Session, surface: ChatSurface, thread_key: str) -> bool:
    """A turn is running on the thread. False for a surface that does not queue."""
    handlers = _SURFACES.get(surface)
    return handlers is not None and handlers.busy(session, thread_key)


def has_queued(session: Session, surface: ChatSurface, thread_key: str) -> bool:
    return _oldest(session, surface, thread_key) is not None


def queued_for(session: Session, surface: ChatSurface, thread_key: str) -> list[ChatQueuedMessage]:
    return list(
        session.exec(
            select(ChatQueuedMessage)
            .where(ChatQueuedMessage.surface == surface, ChatQueuedMessage.thread_key == thread_key)
            .order_by(col(ChatQueuedMessage.created_at).asc())
        ).all()
    )


def queued_view(message: ChatQueuedMessage) -> dict:
    """A queued row, shaped as the thread's own user messages are, marked queued."""
    return {
        "id": message.id,
        "role": "user",
        "content": message.content,
        "created_at": message.created_at.isoformat(),
        "queued": True,
    }


def queued_since(session: Session, surface: ChatSurface, thread_key: str, since: datetime) -> bool:
    """A message queued on the thread after ``since``: it answers a card asked then."""
    return (
        session.exec(
            select(ChatQueuedMessage.id).where(
                ChatQueuedMessage.surface == surface,
                ChatQueuedMessage.thread_key == thread_key,
                col(ChatQueuedMessage.created_at) > since,
            )
        ).first()
        is not None
    )


def queue_message(
    session: Session,
    surface: ChatSurface,
    thread_key: str,
    content: str,
) -> ChatQueuedMessage:
    """Keep the message, then start it at once if the turn already ended."""
    if surface not in _SURFACES:
        raise ValueError(f"{surface} does not keep a message for a running turn")
    text = content.strip()
    if not text:
        raise ValueError("Message content is required")
    row = ChatQueuedMessage(surface=surface, thread_key=thread_key, content=text)
    session.add(row)
    session.commit()
    session.refresh(row)
    # The caller saw a turn; it may have ended before this write, and then
    # nothing else would start the row until the next sweep.
    start_next_queued(session, surface, thread_key)
    return row


def start_next_queued(session: Session, surface: ChatSurface, thread_key: str) -> bool:
    """Start the thread's oldest queued message if no turn is running. True when started.

    Called after a turn's end is committed. A turn that another starter won
    the thread with first (a wait's continuation, a Drive wake) leaves the row
    queued; that turn's own end starts it.
    """
    handlers = _SURFACES.get(surface)
    if handlers is None:
        return False
    try:
        if handlers.busy(session, thread_key):
            return False
        row = _oldest(session, surface, thread_key)
        if row is None:
            return False
        content = row.content
        session.delete(row)
        schedule = handlers.start(session, thread_key, content)
    except ChatThreadGoneError as exc:
        session.rollback()
        dropped = _drop_orphans(session, surface, thread_key)
        logger.warning(
            "Dropped %d queued %s message(s) for %s: %s", dropped, surface.value, thread_key, exc
        )
        return False
    except ValueError:
        # A conflict (busy after all) or a thread that is gone: the row stays,
        # and the next turn end or sweep tries again.
        session.rollback()
        logger.warning(
            "Queued %s message on %s could not start yet", surface.value, thread_key, exc_info=True
        )
        return False
    if not runs_inline(InlineSwitch.RUNS):
        schedule()
    return True


def start_idle_queued(session: Session) -> int:
    """Start every queued message whose thread is idle; the sweep `poll_chat_waits` runs."""
    keys = session.exec(
        select(ChatQueuedMessage.surface, ChatQueuedMessage.thread_key).distinct()
    ).all()
    return sum(start_next_queued(session, surface, key) for surface, key in keys)


def _drop_orphans(session: Session, surface: ChatSurface, thread_key: str) -> int:
    """Delete what was queued for a thread that is gone: nothing could ever start it."""
    rows = queued_for(session, surface, thread_key)
    for row in rows:
        session.delete(row)
    session.commit()
    return len(rows)


def _oldest(session: Session, surface: ChatSurface, thread_key: str) -> ChatQueuedMessage | None:
    return session.exec(
        select(ChatQueuedMessage)
        .where(ChatQueuedMessage.surface == surface, ChatQueuedMessage.thread_key == thread_key)
        .order_by(col(ChatQueuedMessage.created_at).asc())
        .limit(1)
    ).first()
