"""An initiative's chosen structure archetype (lg-construction-view-2895).

NULLABLE, holding a `StructureArchetype` value or NULL. Not `NOT NULL DEFAULT
''`: UX-4 needs a third state, because the choice is written the first time the
initiative's parent subtree holds a piece and never before, and a `''` sentinel
in a column typed by a StrEnum makes every reader compare against a value the
enum does not carry. `block_kind` is the same shape.

NOTHING IS BACKFILLED. `services.archetype_choice.choose_archetype` fills the
column lazily on the first read at `pieces >= 1`, so every live initiative
reaches its archetype without a migration writing one — and a value written
here would be a choice made from no evidence that AC-3's freeze then holds
forever. Measured read-only on 2026-12-10: 6 of the 7 live initiatives hold at
least one subtree piece, and `init-pre-tinkercg-3` holds none.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection


@migration("20261210_initiative_archetype", after="20261210_drop_dead_feature_tables")
def m_initiative_archetype(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "tickets",
        {"archetype": "ALTER TABLE tickets ADD COLUMN archetype VARCHAR NULL"},
    )
