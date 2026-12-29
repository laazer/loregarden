"""Bring the live `human-verification-brief` skill back in step with its file.

`SKILL.md` gained "Put the checks where the person is" with no migration to copy
it in, so agents writing a brief were never told to put its checks in the review
kit's steps. Nobody has edited the row, and `resync_skill` leaves one that
somebody has.
"""

from __future__ import annotations

import logging

from loregarden.db.migration_utils import table_exists
from loregarden.db.versions import migration
from loregarden.db.versions.resync_method_skills import resync_skill
from sqlalchemy import Connection

logger = logging.getLogger(__name__)

SKILL_SLUG = "human-verification-brief"


@migration("20261229_resync_verification_brief", after="20261229_stale_learning_and_debugger_roles")
def m_resync_verification_brief(conn: Connection) -> None:
    if not table_exists(conn, "skills") or not table_exists(conn, "skill_versions"):
        logger.warning("no skills tables; %s was not resynced", SKILL_SLUG)
        return
    resync_skill(conn, SKILL_SLUG, "Resynced to agent_context/skills (checks in the review kit)")
