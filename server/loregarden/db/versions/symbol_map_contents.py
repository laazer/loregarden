"""Store each file's symbols once per content, not once per checkout.

See `models.domain.symbol_map_tables`. Three new tables replace
`symbol_map_files` and `symbol_map_symbols`:

- `symbol_map_contents`: one extraction result, keyed by its own hash;
- `symbol_map_content_symbols`: that result's definitions;
- `symbol_map_checkout_files`: one row per (partition, path), naming a content.

New names rather than a rebuild in place: `init_db` runs `create_all` before
the migrations, and the applied `20261117_symbol_map` and
`20261118_symbol_map_fingerprint` build indexes over `partition_id` and
`file_id` on the OLD table names. Reusing those names would hand them a table
without those columns on every fresh database.

**No backfill: the partitions are dropped with the old rows.** The map is a
derived index. Converting the 2.2 M old rows would mean re-deriving content
keys in a frozen copy of the extractor's serialisation, and a partition kept
without its files would read MATCHES with no symbols, which is a confident
NOT-FOUND for every name. With no partition, a checkout reads ABSENT, its
readers degrade to live grep, and the next dispatch into it builds the map
again (the first full build, then each later worktree seeds from it).

Each statement guards itself. The old tables are dropped only when they are
still there, so a second run deletes no partition the new tables already hold.
"""

from __future__ import annotations

from loregarden.db.migration_utils import index_exists, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

_TABLES = {
    "symbol_map_contents": (
        "CREATE TABLE symbol_map_contents ("
        "id VARCHAR NOT NULL PRIMARY KEY, "
        "language VARCHAR NOT NULL, "
        "extractor_tier VARCHAR NOT NULL, "
        "parse_status VARCHAR NOT NULL, "
        "parse_error VARCHAR NOT NULL DEFAULT '')"
    ),
    "symbol_map_checkout_files": (
        "CREATE TABLE symbol_map_checkout_files ("
        "id VARCHAR NOT NULL PRIMARY KEY, "
        "partition_id VARCHAR NOT NULL REFERENCES symbol_map_partitions(id), "
        "path VARCHAR NOT NULL, "
        "content_id VARCHAR NOT NULL REFERENCES symbol_map_contents(id), "
        "indexed_sha VARCHAR NOT NULL DEFAULT '', "
        "index_built_at DATETIME NOT NULL)"
    ),
    "symbol_map_content_symbols": (
        "CREATE TABLE symbol_map_content_symbols ("
        "id VARCHAR NOT NULL PRIMARY KEY, "
        "content_id VARCHAR NOT NULL REFERENCES symbol_map_contents(id), "
        "name VARCHAR NOT NULL, "
        "qualified_name VARCHAR NOT NULL, "
        "kind VARCHAR NOT NULL, "
        "line INTEGER NOT NULL, "
        "parent VARCHAR NOT NULL DEFAULT '', "
        "fingerprint VARCHAR NOT NULL DEFAULT '')"
    ),
}

#: The same names the models declare; `test_symbol_map` asserts the two sets
#: are equal, because a model index no migration builds exists in every test
#: database and in no live one.
_INDEXES = {
    "uq_symbol_map_checkout_file_path": (
        "CREATE UNIQUE INDEX uq_symbol_map_checkout_file_path "
        "ON symbol_map_checkout_files (partition_id, path)"
    ),
    "ix_symbol_map_checkout_file_content": (
        "CREATE INDEX ix_symbol_map_checkout_file_content "
        "ON symbol_map_checkout_files (content_id, partition_id)"
    ),
    "ix_symbol_map_content_symbol_name": (
        "CREATE INDEX ix_symbol_map_content_symbol_name "
        "ON symbol_map_content_symbols (name, content_id)"
    ),
    "ix_symbol_map_content_symbol_qname": (
        "CREATE INDEX ix_symbol_map_content_symbol_qname "
        "ON symbol_map_content_symbols (qualified_name, content_id)"
    ),
    "ix_symbol_map_content_symbol_fingerprint": (
        "CREATE INDEX ix_symbol_map_content_symbol_fingerprint "
        "ON symbol_map_content_symbols (fingerprint, content_id)"
    ),
    "ix_symbol_map_content_symbol_content": (
        "CREATE INDEX ix_symbol_map_content_symbol_content "
        "ON symbol_map_content_symbols (content_id)"
    ),
}

#: Children first: `symbol_map_symbols.file_id` references `symbol_map_files`.
RETIRED_SYMBOL_MAP_TABLES = ("symbol_map_symbols", "symbol_map_files")


@migration("20261208_symbol_map_contents", after="20261207_artifacts_ticket_kind_index")
def m_symbol_map_contents(conn: Connection) -> None:
    for name, ddl in _TABLES.items():
        if not table_exists(conn, name):
            conn.execute(text(ddl))
    for name, ddl in _INDEXES.items():
        if not index_exists(conn, name):
            conn.execute(text(ddl))
    retired = [name for name in RETIRED_SYMBOL_MAP_TABLES if table_exists(conn, name)]
    if not retired:
        return
    for name in retired:
        conn.execute(text(f"DROP TABLE {name}"))
    # Every partition described rows that are now gone. Their new-shape files
    # are dropped with them; a fresh database has none.
    conn.execute(text("DELETE FROM symbol_map_checkout_files"))
    conn.execute(text("DELETE FROM symbol_map_partitions"))
