"""Register the MCP health-outcome column on the version chain.

The body lives in `db/migrations_mcp.py` with every other `mcp_servers`
column, so the registry's cluster stays together and the column is added the
same way its siblings were — `add_columns_if_missing`, with the explicit
not-recorded backfill and no cause read out of `last_health_error` prose.

Only the REGISTRATION is here. lg-code-knowledge-1335's criterion asked for
the numbered list in `db/migrations.py` instead, reasoning from the sibling
columns that were added that way; that list has since been closed
(`test_migration_ids.test_ledger_covers_every_frozen_migration` and
`test_migration_registry.test_migrations_is_the_frozen_list_then_the_chain`
both refuse an append, and the package docstring here says why), so this is
now the only legal path for a new migration. Registering the imported
function rather than a wrapper keeps `MIGRATIONS` holding the same callable
`services/mcp_health.py`'s tests import.
"""

from __future__ import annotations

from loregarden.db.migrations_mcp import m_mcp_server_health_outcome
from loregarden.db.versions import migration

migration("20261124_mcp_server_health_outcome", after="20261122_visual_qa_review_kit")(
    m_mcp_server_health_outcome
)

__all__ = ["m_mcp_server_health_outcome"]
