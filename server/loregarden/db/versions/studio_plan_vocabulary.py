"""The plan vocabulary Ticket Studio sessions gained (lg-carry-product-820).

A session scoped from a brief spans several workspaces, approves a
planning-document index, commits through a resumable ledger, and expands one ref of its draft at a
time rather than replacing it whole. The draft
items' own new fields (`workspace_slug`, `depends_on`, `related_to`) live inside
`draft_json` and need no migration; these three are session-level and do.

Every existing row starts on the empty default, which is what
`PLAN-COMMIT-FIDELITY`'s "a draft stored before this change loads unchanged"
means at the column level. Nothing is back-filled: no session written before
this had a plan set, a document index or a commit ledger to recover.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection

_TABLE = "ticket_studio_sessions"
_TURNS = "ticket_studio_messages"


@migration("20261213_studio_plan_vocabulary", after="20261212_ticket_source_ref")
def m_studio_plan_vocabulary(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        _TABLE,
        {
            "plan_workspaces_json": (
                f"ALTER TABLE {_TABLE} ADD COLUMN plan_workspaces_json "
                "VARCHAR NOT NULL DEFAULT '[]'"
            ),
            "documents_json": (
                f"ALTER TABLE {_TABLE} ADD COLUMN documents_json VARCHAR NOT NULL DEFAULT '[]'"
            ),
            "commit_ledger_json": (
                f"ALTER TABLE {_TABLE} ADD COLUMN commit_ledger_json VARCHAR NOT NULL DEFAULT '{{}}'"
            ),
        },
    )
    # A scope turn now records whether it expands one ref or replaces the draft.
    add_columns_if_missing(
        conn,
        _TURNS,
        {"expand_ref": (f"ALTER TABLE {_TURNS} ADD COLUMN expand_ref VARCHAR NOT NULL DEFAULT ''")},
    )
