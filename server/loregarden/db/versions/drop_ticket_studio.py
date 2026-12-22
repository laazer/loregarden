"""Drop Ticket Studio's two tables, now its code is gone.

Baxter chat proposes a ticket tree as a plan (`ticket_plans`), which replaced
Ticket Studio's scoping sessions. On the live database on 2026-12-18 the two
tables held 12 sessions and 116 messages, the last written 2026-08-08; the
operator chose to drop them rather than keep rows nothing can read. Nothing
else references either table, and no chat row carries the `ticket_studio`
surface the code no longer knows.

Messages before sessions: `ticket_studio_messages.session_id` references
`ticket_studio_sessions`. Their indexes go with them. Idempotent: a rerun, or a
database that never had them, drops nothing.
"""

from __future__ import annotations

from loregarden.db.versions import migration
from sqlalchemy import Connection, text

#: Children before parents.
TICKET_STUDIO_TABLES = ("ticket_studio_messages", "ticket_studio_sessions")


@migration("20261218_drop_ticket_studio", after="20261213_studio_plan_vocabulary")
def m_drop_ticket_studio(conn: Connection) -> None:
    for table in TICKET_STUDIO_TABLES:
        conn.execute(text(f'DROP TABLE IF EXISTS "{table}"'))
