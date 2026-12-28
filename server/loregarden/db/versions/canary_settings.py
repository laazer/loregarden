"""The operator's runtime switch for nightly canaries, replacing a restart-only setting.

See `models.domain.canary_tables.CanarySettings`. No row is written: a missing
row reads as `settings.nightly_canary_enabled`, which is exactly what every
database ran with before.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text


@migration("20261219_canary_settings", after="20261218_ticket_plans")
def m_canary_settings(conn: Connection) -> None:
    if table_exists(conn, "canary_settings"):
        return
    conn.execute(
        text(
            "CREATE TABLE canary_settings ("
            "id VARCHAR NOT NULL PRIMARY KEY, "
            "enabled BOOLEAN NOT NULL, "
            "updated_at DATETIME NOT NULL)"
        )
    )
