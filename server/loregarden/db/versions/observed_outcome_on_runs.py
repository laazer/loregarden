"""The observed outcome, on the run it grades (lg-verdict-outcome-137, S4).

`agent_runs` gains three nullable columns: the rung the control plane observed,
why there is none, and when the settle pass decided. Three rather than one
because "nobody has graded this run yet" and "graded, and undeterminable" are
different facts, and a single nullable rung cannot tell them apart — which is
exactly the collapse this ticket exists to end.

Additive only, and no index on any of the three. This table carries deferred
`stdout`/`stderr` inline and is scanned by every reaper, so a speculative index
is paid on every write for a read nobody has measured; the one index it does
carry was added against a measurement (277MB of I/O per pass at 1,224 rows,
0127). Measure first.
"""

from __future__ import annotations

from loregarden.db.migration_utils import add_columns_if_missing
from loregarden.db.versions import migration
from sqlalchemy import Connection

MIGRATION_ID = "20261206_observed_outcome_on_runs"


# The id is written out again rather than passed as `MIGRATION_ID`, and that is
# not a slip: `migration_registry.ids_declared_in_source` reads these modules
# with `ast` and matches only a literal first argument, so a `Name` node makes
# the whole module declare nothing. `db/shared_database_guard` builds
# `shipped_migration_ids(origin/main)` with that same reader, so the constant
# form would leave the guard refusing a worktree build over a migration main
# already ships — and `test_migration_registry` exists to catch exactly that.
# Every other module here does the same; `MIGRATION_ID` stays for importers.
@migration("20261206_observed_outcome_on_runs", after="20261205_workspace_canary_runs")
def m_observed_outcome_on_runs(conn: Connection) -> None:
    add_columns_if_missing(
        conn,
        "agent_runs",
        {
            "observed_outcome": "ALTER TABLE agent_runs ADD COLUMN observed_outcome VARCHAR",
            "observed_undetermined": (
                "ALTER TABLE agent_runs ADD COLUMN observed_undetermined VARCHAR"
            ),
            "observed_outcome_at": (
                "ALTER TABLE agent_runs ADD COLUMN observed_outcome_at DATETIME"
            ),
        },
    )
