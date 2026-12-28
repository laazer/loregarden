"""`chat_queued_messages`: an operator's message kept until the running turn ends.

New table only; nothing existing changes. Guards itself, so a second run is a no-op.
"""

from __future__ import annotations

from loregarden.db.migration_utils import index_exists, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

_TABLE = (
    "CREATE TABLE chat_queued_messages ("
    "id VARCHAR NOT NULL PRIMARY KEY, "
    "surface VARCHAR NOT NULL, "
    "thread_key VARCHAR NOT NULL, "
    "content VARCHAR NOT NULL, "
    "created_at DATETIME NOT NULL"
    ")"
)

_INDEX = "ix_chat_queued_messages_thread_key"


@migration("20261215_chat_queued_messages", after="20261215_landing_deliveries_recorded")
def m_chat_queued_messages(conn: Connection) -> None:
    if not table_exists(conn, "chat_queued_messages"):
        conn.execute(text(_TABLE))
    if not index_exists(conn, _INDEX):
        conn.execute(text(f"CREATE INDEX {_INDEX} ON chat_queued_messages (thread_key)"))
