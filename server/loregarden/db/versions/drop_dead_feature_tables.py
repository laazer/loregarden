"""Drop the tables of three features that never held a row, now their code is gone.

Measured on the live database on 2026-12-09, every one of these was empty:

- `queue_operations`, `queue_operation_comments`, `run_output_reviews`: queue
  operation review. Nothing ever created an operation (lg-review-surface-843),
  and nobody reviewed a run's output.
- `queue_snapshots`: saved queue states, behind a router `main` never mounted.
- `file_git_signals`, `file_co_change_pairs`: code signals, built for
  lg-code-knowledge-299, which closed wont_do. Nothing read or wrote them.

A table that holds rows by the time this runs is kept, and the warning names it:
the code that read it is gone either way, but rows nobody can read are still
not this migration's to destroy.
"""

from __future__ import annotations

import logging

from loregarden.db.migration_utils import table_exists
from loregarden.db.versions import migration
from sqlalchemy import Connection, text

logger = logging.getLogger(__name__)

#: Children before parents: `queue_operation_comments` references `queue_operations`.
DEAD_TABLES = (
    "queue_operation_comments",
    "queue_operations",
    "run_output_reviews",
    "queue_snapshots",
    "file_co_change_pairs",
    "file_git_signals",
)


@migration("20261210_drop_dead_feature_tables", after="20261209_survey_pass_first_in_line")
def m_drop_dead_feature_tables(conn: Connection) -> None:
    for table in DEAD_TABLES:
        if not table_exists(conn, table):
            continue
        rows = conn.execute(text(f'SELECT COUNT(*) FROM "{table}"')).scalar_one()
        if rows:
            logger.warning(
                "Kept table %s: its feature was removed, but it holds %d row(s)", table, rows
            )
            continue
        conn.execute(text(f'DROP TABLE "{table}"'))
