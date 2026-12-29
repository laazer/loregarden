"""Bring the live `autopilot` and `reference-survey` skills up to their files.

`resync_skill` leaves both alone because their histories hold a version not
written by a machine (`retarget-pr-139`, `studio-ui`). Neither row holds an edit
of its own: each body is, byte for byte, a committed revision of its file, copied
in when that revision was written. The file has moved on since, and every
reference-survey run has gone without the survey tools and the coverage rule.

So exactly those two bodies are replaced, by hash. A row edited since then hashes
differently and is left as written.
"""

from __future__ import annotations

import logging

from loregarden.db.migration_utils import table_exists
from loregarden.db.versions import migration
from loregarden.db.versions.resync_method_skills import resync_skill
from sqlalchemy import Connection

logger = logging.getLogger(__name__)

#: slug -> sha256 of the body it replaces, and the commit whose file parses to it.
SUPERSEDED_BODIES = {
    # c8abbd728d (2026-08-09, #139)
    "autopilot": "a53c0876874d38e9fcd76d985f646063fa7fb58f9cfffd26061409cff35722f4",
    # 1a0df8b970 (2026-10-08, #524)
    "reference-survey": "92ed2447a223693317876026e912b2590c99f3e7c8c7ce13a41924e8c11771f3",
}


@migration("20261229_resync_edited_skills", after="20261229_resync_verification_brief")
def m_resync_edited_skills(conn: Connection) -> None:
    if not table_exists(conn, "skills") or not table_exists(conn, "skill_versions"):
        logger.warning("no skills tables; %s were not resynced", ", ".join(SUPERSEDED_BODIES))
        return
    for slug, body_hash in SUPERSEDED_BODIES.items():
        resync_skill(
            conn,
            slug,
            "Resynced to agent_context/skills; the replaced body was an older revision of it",
            superseded_bodies=frozenset({body_hash}),
        )
