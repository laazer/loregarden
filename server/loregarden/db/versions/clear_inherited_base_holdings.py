"""Clear the base holdings a settled root answered for, which it could not.

`_tree_holdings` briefly read an integration root's ``on_base_sha`` as the
answer for every child its ``landed_sha`` contained (lg-carry-product-3335).
The root's ``landed_sha`` tracks the branch tip, which every later landing
advances, so "contained in the root's landing" says nothing about which
publish carried it: five landings were settled against publishes that predate
them (lmkr-dockerbox-runs-19/20/140, lmkr-execution-leaves-15/81). The rule is
reverted (lg-carry-product-3337); these are the rows it wrote.

Identified without git: a non-root ticket on an integration branch whose
``on_base_sha`` is exactly that branch's root's. Clearing it is safe either
way — ``record_base_holdings`` re-settles, next pass, anything the base is
shown to hold.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_columns, table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text


@migration("20261214_clear_inherited_base_holdings", after="20261214_chat_waits_per_child")
def m_clear_inherited_base_holdings(conn: Connection) -> None:
    if not table_exists(conn, "tickets"):
        return
    # An older schema has none of these columns, and so none of these rows:
    # the rule that wrote them is younger than every one of them.
    if not {"on_base_sha", "landed_branch", "external_id"} <= table_columns(conn, "tickets"):
        return
    conn.execute(
        text(
            """
            UPDATE tickets SET on_base_sha = ''
            WHERE on_base_sha != ''
              AND landed_branch LIKE 'integration/%'
              AND EXISTS (
                SELECT 1 FROM tickets AS root
                WHERE root.landed_branch = tickets.landed_branch
                  AND root.id != tickets.id
                  AND 'integration/' || root.external_id = tickets.landed_branch
                  AND root.on_base_sha = tickets.on_base_sha
              )
            """
        )
    )
