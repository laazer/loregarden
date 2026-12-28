"""A chat thread watches every child it started, not only the first.

`ux_chat_waits_outstanding_thread` made (surface, thread_key) unique among
outstanding waits, so the second detached child a turn started could not be
registered and nothing resumed the thread when it exited. The lookup the index
served stays, without the uniqueness.
"""

from __future__ import annotations

from loregarden.db.migration_utils import index_exists, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text


@migration("20261214_chat_waits_per_child", after="20261027_chat_wait_payload")
def m_chat_waits_per_child(conn: Connection) -> None:
    if not table_exists(conn, "chat_waits"):
        return
    if index_exists(conn, "ux_chat_waits_outstanding_thread"):
        conn.execute(text("DROP INDEX ux_chat_waits_outstanding_thread"))
    if not index_exists(conn, "ix_chat_waits_outstanding_thread"):
        conn.execute(
            text(
                "CREATE INDEX ix_chat_waits_outstanding_thread "
                "ON chat_waits (surface, thread_key) WHERE status = 'outstanding'"
            )
        )
