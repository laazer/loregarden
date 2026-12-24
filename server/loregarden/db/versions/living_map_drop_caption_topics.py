"""Re-file every chat map without the ticket-list captions it filed as topics.

Chat maps filed each ticket-list card's title as a topic, and those titles are
captions of what a turn did ("Filed this turn", "Cleared this turn"): most of
a chat's rows named nothing, and the questions after them hung off a caption.
The filer no longer files them, but filing keeps an item forever, so the rows
already drawn would stay. Every chat item is `source=record`, derived from the
chat's messages, so dropping them is lossless: the next read files them again,
without the captions, and under the topic each really follows.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text


@migration(
    "20261214_living_map_drop_caption_topics", after="20261214_clear_inherited_base_holdings"
)
def m_living_map_drop_caption_topics(conn: Connection) -> None:
    if not table_exists(conn, "living_map_items"):
        return
    conn.execute(text("DELETE FROM living_map_items WHERE scope = 'chat' AND source = 'record'"))
