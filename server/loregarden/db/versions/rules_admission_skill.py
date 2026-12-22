"""Bring the live `absorb-adapt` row in step with its file (rule admission).

The skill now says when a rule may enter a rules file and where one session's
lesson goes instead. `seed_builtin_skills` never updates a row that exists, so
the edit reaches no live database without this.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_exists
from loregarden.db.versions import migration
from loregarden.db.versions.resync_method_skills import resync_skill
from sqlalchemy import Connection


@migration("20261221_rules_admission_skill", after="20261221_retrieval_budget")
def m_rules_admission_skill(conn: Connection) -> None:
    if table_exists(conn, "skills") and table_exists(conn, "skill_versions"):
        resync_skill(conn, "absorb-adapt", "Resynced to agent_context/skills (rule admission)")
