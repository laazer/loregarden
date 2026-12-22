"""Put a merge queue entry where a test needs it, without pretending the queue moved it.

`merge_queue.transition` refuses an edge `MERGE_QUEUE_TRANSITIONS` does not
allow, so a test that wants a ``failed`` or ``merged`` entry can no longer get
one by "transitioning" a fresh ``queued`` entry there: that skip is exactly
what the table forbids. This writes the row directly, as a fixture, and says
so by name. Never import it from `server/loregarden`; the scan in
`test_merge_queue_state.py` would refuse the write there.
"""

from __future__ import annotations

from typing import Any

from loregarden.models.domain import MergeQueueEntry, MergeQueueState, utcnow
from sqlmodel import Session


def place(
    session: Session, entry: MergeQueueEntry, state: MergeQueueState, **fields: Any
) -> MergeQueueEntry:
    """Set ``entry`` to ``state`` (and ``fields``) as test setup, committed."""
    unknown = set(fields) - set(MergeQueueEntry.model_fields)
    if unknown:
        raise TypeError(f"not merge queue entry columns: {sorted(unknown)}")
    # Stamped as `transition` stamps it, so a test reading when the entry
    # entered its state sees the same thing a real move would leave.
    entry.sqlmodel_update({"state": state, "state_changed_at": utcnow(), **fields})
    session.add(entry)
    session.commit()
    session.refresh(entry)
    return entry
