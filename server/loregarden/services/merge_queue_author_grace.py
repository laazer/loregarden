"""The card for a pull request its author has not queued again.

A red or conflicted PR admitted by number belongs to whoever opened it, and the
queue comments on it as it stops (`MergeQueueLoop._tell_author`). A card at that
moment asked the operator to do what the author was already doing: over 30 days
145 of 156 were closed inside the hour by the PR being queued again. So the
card waits `GRACE` and is filed only for a PR still stopped then: abandoned, or
opened by a session that ended.
"""

from __future__ import annotations

from datetime import timedelta

from loregarden.models.domain import (
    Approval,
    MergeQueueEntry,
    MergeQueueState,
    comparable_utc,
    utcnow,
)
from loregarden.services.merge_queue import superseded_ids
from loregarden.services.merge_queue_cards import queue_card_title
from loregarden.services.merge_queue_reports import CHANGE_AT_FAULT, file_stopped_card
from sqlmodel import Session, col, select

GRACE = timedelta(minutes=60)
#: How far back a stop is still looked at. A server down longer than this has
#: more to say than one PR's card; without it, every stop in history is read.
LOOK_BACK = timedelta(days=7)


def report_unanswered_author_stops(session: Session) -> int:
    """The reconcile step: a card for each author's stop past its grace. Returns how many."""
    now = utcnow()
    stopped = [
        entry
        for entry in session.exec(
            select(MergeQueueEntry)
            .where(col(MergeQueueEntry.ticket_id).is_(None))
            .where(col(MergeQueueEntry.state) == MergeQueueState.FAILED)
            .where(col(MergeQueueEntry.stop_reason).in_(CHANGE_AT_FAULT))
        ).all()
        if GRACE <= now - comparable_utc(entry.state_changed_at) <= LOOK_BACK
    ]
    answered = superseded_ids(session, stopped)
    due = [e for e in stopped if e.id not in answered and not _was_carded(session, e)]
    for entry in due:
        file_stopped_card(session, entry, entry.stop_reason)
    return len(due)


def _was_carded(session: Session, entry: MergeQueueEntry) -> bool:
    """Whether this stop has had its card, pending or answered: one stop asks once."""
    return (
        session.exec(
            select(Approval.id)
            .where(Approval.workspace_id == entry.workspace_id)
            .where(Approval.title == queue_card_title(entry))
            .where(col(Approval.created_at) >= entry.state_changed_at)
        ).first()
        is not None
    )
