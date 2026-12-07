"""A merge queue entry records why it stopped and how many automatic retries it spent.

Measured before this landed (live database, read-only, 2026-12-04): 86
"Merge queue stopped" cards in 30 days, every one with an empty checklist and
its cause readable only from the prose in ``detail``. ``stop_reason`` codes it
(`MergeQueueStopReason`); ``auto_retries`` bounds the retries the loop now makes
on its own for a recoverable stop (`merge_queue_stop_reasons`).

Existing rows start at "" and 0: their stops were never coded, and inventing a
code from old prose here would record a guess as a fact. The distribution of
those stops is on lg-tickets-reach-2978 as a finding.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection

_COLUMNS = {
    "stop_reason": (
        "ALTER TABLE merge_queue_entries ADD COLUMN stop_reason VARCHAR NOT NULL DEFAULT ''"
    ),
    "auto_retries": (
        "ALTER TABLE merge_queue_entries ADD COLUMN auto_retries INTEGER NOT NULL DEFAULT 0"
    ),
}


@migration("20261204_merge_queue_stop_reason", after="20261204_chat_checkout_owner")
def m_merge_queue_stop_reason(conn: Connection) -> None:
    add_columns_if_missing(conn, "merge_queue_entries", _COLUMNS)
