"""Carry the placeholder edits into the rows an agent actually reads (AC1).

`seed_builtin_skills` skips an existing slug (`services/skill_service.py:236`),
and `seed_builtin_agents` skips an existing agent, so editing a `SKILL.md` or a
role file reaches no database that already holds them. Without this migration
every agent would keep being told the old number while the file beside it
carries a placeholder — this ticket's own defect, committed by the fix for it.

`db/versions/plan_skills_name_their_files.py` is the pattern, with its two
guards. A row an operator owns is LEFT ALONE and counted by the audit as a
document nothing evaluated: nothing in this ticket rewrites an author's text.
Ownership is read two ways, because `0137` got it wrong in both directions —
`built_in = 0`, and a person's row in the version history even while `built_in`
stays 1.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4

from loregarden.db.migration_utils import table_exists
from loregarden.db.migrations_role_refresh import snapshot_agent_version
from loregarden.db.versions import migration
from loregarden.services.thresholds.documents import MACHINE_AUTHORS
from sqlalchemy import Connection, text

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BodyEdit:
    """One substitution, and the authoring file it is held against.

    `test_thresholds_in_skill_bodies_migration.py::test_migration_text_matches_the_skill_files`
    asserts `after` is in the file and `before` is not, so a later edit to one
    without the other fails there rather than in a live prompt.
    """

    slug: str
    source_path: str
    before: str
    after: str


SKILL_BODY_EDITS: tuple[BodyEdit, ...] = (
    BodyEdit(
        slug="absorb-adapt",
        source_path="agent_context/skills/absorb-adapt/SKILL.md",
        before="`SKILL_PROMPT_CAP` (3000 chars) when rendered into a prompt",
        after=(
            "`SKILL_PROMPT_CAP` ({{lg:threshold:SKILL_PROMPT_CAP}} chars) when rendered "
            "into a prompt"
        ),
    ),
)

ROLE_BODY_EDITS: tuple[BodyEdit, ...] = (
    BodyEdit(
        slug="visual_qa",
        source_path="agent_context/agents/misc_agents/visual_qa_v1.md",
        before="At most 12 screenshots, 10 MB each, PNG/JPEG/GIF/WebP.",
        after=(
            "At most {{lg:threshold:MAX_SCREENSHOTS}} screenshots (`MAX_SCREENSHOTS`), "
            "{{lg:threshold:MAX_CAPTURE_BYTES}} MB each (`MAX_CAPTURE_BYTES`), "
            "PNG/JPEG/GIF/WebP."
        ),
    ),
    BodyEdit(
        slug="ui-design-decision",
        source_path="agent_context/agents/misc_agents/ui_design_decision_v1.md",
        before="- **Cards**: a few summaries of equal weight, about 12 at most.",
        after=(
            "- **Cards**: a few summaries of equal weight, about "
            "{{lg:threshold:CARDS_AT_MOST}} at most (`CARDS_AT_MOST`; no constant "
            "enforces it)."
        ),
    ),
    BodyEdit(
        slug="ui-design-decision",
        source_path="agent_context/agents/misc_agents/ui_design_decision_v1.md",
        before=(
            "say what groups the rows (over ~12 near-identical rows) and what filters "
            "them (over ~50)."
        ),
        after=(
            "say what groups the rows (over ~{{lg:threshold:REPEATED}} near-identical rows, "
            "`REPEATED`) and what filters them (over ~{{lg:threshold:LONG_LIST}}, "
            "`LONG_LIST`)."
        ),
    ),
    BodyEdit(
        slug="ui-design-decision",
        source_path="agent_context/agents/misc_agents/ui_design_decision_v1.md",
        before="nothing at all where the wait is under ~200ms.",
        after=(
            "nothing at all where the wait is under ~{{lg:threshold:SKELETON_WAIT_MS}}ms "
            "(`SKELETON_WAIT_MS`; no constant enforces it)."
        ),
    ),
)

#: The prose half of the same sweep: a measurement AC2 requires be dated, and a
#: sentence whose number was rewritten. These install no placeholder, so the
#: placeholder test covers the two lists above and not this one — but they must
#: be carried for exactly the same reason, since the row an agent reads is the
#: database's and not the file's.
PROSE_BODY_EDITS: tuple[BodyEdit, ...] = (
    BodyEdit(
        slug="gatekeeper",
        source_path="agent_context/agents/15_gatekeeper_review/gatekeeper_review_v1.md",
        # The narrowest needle that is unique on each side, rather than a
        # wrapped multi-line sentence: this paragraph has now been rewrapped
        # twice by unrelated prose edits, and each rewrap silently stopped the
        # UPDATE from matching anything.
        before="budget: two gate runs were killed mid-suite and lost the review with it.",
        after=(
            "budget: measured 2026-07-24, the server suite serially takes ~640s against "
            "~110s under `-n auto`.\nTwo gate runs have already been killed mid-suite by "
            "the run timeout, losing the review with them."
        ),
    ),
    BodyEdit(
        slug="ui-design-decision",
        source_path="agent_context/agents/misc_agents/ui_design_decision_v1.md",
        before="Measured here: the\nMonitor tab handled all five states",
        after="Measured 2026-09-28 on the live database: the\nMonitor tab handled all five states",
    ),
    BodyEdit(
        slug="ui-design-decision",
        source_path="agent_context/agents/misc_agents/ui_design_decision_v1.md",
        before="The Memory map drew a force graph over 33 records and 0 links.",
        after="Measured 2026-09-28, the Memory map drew a force graph over 33 records and 0 links.",
    ),
)

#: The read instruction that routes `ticket_template_v1.md` to the three roles
#: whose rule it is. A mention by another document routes nothing, so this is the
#: edit that makes the document reachable at all.
_TEMPLATE_LINE = (
    "**Ticket template:** Every ticket is written against "
    "`agent_context/agents/common_assets/ticket_template_v1.md` — read it before writing, "
    "specifying or re-scoping one, so a ticket this stage touches carries the sections every "
    "later stage expects to find."
)

_WORKFLOW_LINE = (
    "**Workflow compliance:** All execution must comply with the Workflow Enforcement Module "
    "(`agent_context/agents/common_assets/workflow_enforcement_v1.md`) in addition to this "
    "agent's role definition. Read that module before acting on any ticket."
)

_MEMORY_LINE = (
    "**Memory protocol:** When persisting or searching memory, learnings, or blog posts, read "
    "`agent_context/agents/common_assets/memory_protocol_v1.md` — use MCP memory tools with the "
    "run `workspace_slug`; never write Obsidian files directly."
)

ROUTING_BODY_EDITS: tuple[BodyEdit, ...] = (
    BodyEdit(
        slug="spec",
        source_path="agent_context/agents/2_spec/spec_v1.md",
        before=_WORKFLOW_LINE,
        after=f"{_WORKFLOW_LINE}\n\n{_TEMPLATE_LINE}",
    ),
    BodyEdit(
        slug="planner",
        source_path="agent_context/agents/1_planner/planner_v1.md",
        before=_WORKFLOW_LINE,
        after=f"{_WORKFLOW_LINE}\n\n{_TEMPLATE_LINE}",
    ),
    BodyEdit(
        slug="ticket_scoper",
        source_path="agent_context/agents/misc_agents/ticket_scoper_v1.md",
        before=_MEMORY_LINE,
        after=f"{_MEMORY_LINE}\n\n{_TEMPLATE_LINE}",
    ),
)

#: Every edit the migration applies to a role body, as ONE list.
#:
#: The set was enumerated in three places (the apply loop and two test sites),
#: and `test_the_migration_carries_every_file_edit_into_the_row` was red because
#: one of those enumerations held two of the four lists: the prose correction
#: that dates the sentence quoting 33 never reached the row it reconstructed.
#: A fifth list is a visible omission here rather than a silent one, and
#: `test_no_role_body_edit_escapes_the_applied_list` asserts nothing stays out.
ROLE_BODY_ALL_EDITS: tuple[BodyEdit, ...] = (
    *ROLE_BODY_EDITS,
    *PROSE_BODY_EDITS,
    *ROUTING_BODY_EDITS,
)


_SKILL_SNAPSHOT_FIELDS = (
    "slug",
    "name",
    "description",
    "body",
    "required_capabilities_json",
    "pack_id",
    "pack_commit",
    "upstream_name",
    "built_in",
)

#: Read from `services/thresholds/documents.py`, which is the module the audit
#: reads ownership with: a body this migration rewrites must not be the same
#: body the audit publishes as operator-owned, so the two share one vocabulary.
_MACHINE_AUTHORS = MACHINE_AUTHORS


@migration("20261126_thresholds_in_skill_bodies", after="20261126_person_judgment_roles_again")
def m_thresholds_in_skill_bodies(conn: Connection) -> None:
    if not table_exists(conn, "skills") or not table_exists(conn, "skill_versions"):
        logger.warning(
            "no skills tables; threshold placeholders were not carried into skill bodies"
        )
        return
    for edit in SKILL_BODY_EDITS:
        _edit_skill(conn, edit)
    if not table_exists(conn, "studio_agents") or not table_exists(conn, "studio_agent_versions"):
        logger.warning(
            "no studio_agents tables; threshold placeholders were not carried into role bodies"
        )
        return
    for edit in ROLE_BODY_ALL_EDITS:
        _edit_role(conn, edit)


def _person_owns_skill(conn: Connection, skill_id: str) -> bool:
    return _a_person_edited(conn, "skill_versions", "skill_id", skill_id)


def _person_owns_role(conn: Connection, agent_id: str) -> bool:
    """Whether a person's edit is in this agent's version history.

    `built_in` alone is not ownership: an operator who edits a built-in role
    body in Studio leaves the flag at 1 and appends a version. `0137` got this
    wrong in both directions, which is why both halves are asked here and in
    `services/thresholds/documents.py:db_bodies`.
    """
    return _a_person_edited(conn, "studio_agent_versions", "agent_id", agent_id)


def _a_person_edited(conn: Connection, table: str, owner_column: str, owner_id: str) -> bool:
    placeholders = ", ".join(f"'{author}'" for author in _MACHINE_AUTHORS)
    rows = conn.execute(
        text(
            f"SELECT 1 FROM {table} WHERE {owner_column} = :id AND "
            f"created_by NOT IN ({placeholders}) LIMIT 1"
        ),
        {"id": owner_id},
    ).fetchall()
    return bool(rows)


def _edit_skill(conn: Connection, edit: BodyEdit) -> None:
    row = (
        conn.execute(
            text(
                f"SELECT id, version, {', '.join(_SKILL_SNAPSHOT_FIELDS)} "
                "FROM skills WHERE slug = :slug"
            ),
            {"slug": edit.slug},
        )
        .mappings()
        .fetchone()
    )
    if row is None or not row["built_in"]:
        return
    if _person_owns_skill(conn, row["id"]):
        logger.warning(
            "skill %r carries a person's edit; its threshold numbers were left as written",
            edit.slug,
        )
        return
    # Idempotence is asked of `after`, not of `before`: a routing edit APPENDS a
    # line, so its `after` still contains its `before`, and a second run would
    # otherwise append the line twice.
    if edit.after in row["body"] or edit.before not in row["body"]:
        return
    body = row["body"].replace(edit.before, edit.after)
    version = row["version"] + 1
    now = datetime.now(timezone.utc)
    conn.execute(
        text(
            "UPDATE skills SET body = :body, version = :version, updated_at = :now WHERE id = :id"
        ),
        {"body": body, "version": version, "now": now, "id": row["id"]},
    )
    snapshot = {field: row[field] for field in _SKILL_SNAPSHOT_FIELDS} | {
        "body": body,
        "built_in": bool(row["built_in"]),
    }
    conn.execute(
        text(
            "INSERT INTO skill_versions "
            "(id, skill_id, version, snapshot_json, created_by, change_note, created_at) "
            "VALUES (:id, :skill_id, :version, :snapshot, 'migration', :note, :now)"
        ),
        {
            "id": str(uuid4()),
            "skill_id": row["id"],
            "version": version,
            "snapshot": json.dumps(snapshot),
            "note": "Thresholds are interpolated, not copied (lg-code-knowledge-1354)",
            "now": now,
        },
    )


def _edit_role(conn: Connection, edit: BodyEdit) -> None:
    row = (
        conn.execute(
            text("SELECT id, version, role_body, built_in FROM studio_agents WHERE slug = :slug"),
            {"slug": edit.slug},
        )
        .mappings()
        .fetchone()
    )
    if row is None or not row["built_in"]:
        return
    if _person_owns_role(conn, row["id"]):
        logger.warning(
            "role body %r carries a person's edit; its threshold numbers were left as written",
            edit.slug,
        )
        return
    if edit.after in row["role_body"] or edit.before not in row["role_body"]:
        return
    now = datetime.now(timezone.utc)
    version = row["version"] + 1
    conn.execute(
        text(
            "UPDATE studio_agents SET role_body = :body, version = :version, updated_at = :now "
            "WHERE id = :id"
        ),
        {
            "body": row["role_body"].replace(edit.before, edit.after),
            "version": version,
            "now": now,
            "id": row["id"],
        },
    )
    # A version bump with no history row leaves the write with no record of
    # itself, which is what every other role-body migration here avoids.
    snapshot_agent_version(
        conn,
        agent_id=row["id"],
        version=version,
        note="Thresholds are interpolated, not copied (lg-code-knowledge-1354)",
        now=now,
    )
