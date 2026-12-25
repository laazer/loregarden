"""A wait can name a pull request, in any repository, and keep what GitHub last said of it.

`ticket_waits.kind = 'external'` could say in prose that a ticket waits on
something outside loregarden, and nothing could check it. See
`services.awaited_pull_requests`. Every column is nullable: a wait that names no
pull request leaves all of them empty.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261224_ticket_waits_pull_request", after="20261222_ticket_waits")
def m_ticket_waits_pull_request(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "ticket_waits",
        {
            "waits_for_pr": "ALTER TABLE ticket_waits ADD COLUMN waits_for_pr VARCHAR",
            "pr_state": "ALTER TABLE ticket_waits ADD COLUMN pr_state VARCHAR(10)",
            "pr_url": "ALTER TABLE ticket_waits ADD COLUMN pr_url VARCHAR",
            "pr_title": "ALTER TABLE ticket_waits ADD COLUMN pr_title VARCHAR",
            "pr_detail": "ALTER TABLE ticket_waits ADD COLUMN pr_detail VARCHAR",
            "pr_checked_at": "ALTER TABLE ticket_waits ADD COLUMN pr_checked_at DATETIME",
        },
    )
