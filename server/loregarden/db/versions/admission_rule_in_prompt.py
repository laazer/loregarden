"""Resync `absorb-adapt` again: its rule-admission paragraph moved inside the prompt cap.

`20261221_rules_admission_skill` synced a body whose admission rule sat past
`SKILL_PROMPT_CAP`, so an agent given the skill in its prompt never read it. The
paragraph now sits in the skill's opening.
"""

from __future__ import annotations

from loregarden.db.migration_utils import table_exists
from loregarden.db.versions import migration
from loregarden.db.versions.resync_method_skills import resync_skill
from sqlalchemy import Connection


@migration("20261222_admission_rule_in_prompt", after="20261221_rules_admission_skill")
def m_admission_rule_in_prompt(conn: Connection) -> None:
    if table_exists(conn, "skills") and table_exists(conn, "skill_versions"):
        resync_skill(conn, "absorb-adapt", "Resynced: rule admission moved inside the prompt cap")
