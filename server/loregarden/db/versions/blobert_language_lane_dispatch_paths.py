"""`blobert-tdd`'s language reviewers run only when the diff touches their language.

The same change `visual_qa_dispatch_paths` made for loregarden's visual lane
(lg-adopt-from-3448), for blobert's template. Its `script_review` stage has no `visual_qa`; the lanes a diff can rule out there
are the two bound to one language, `gdscript_reviewer` and `python_reviewer`.
`static_qa`, `architecture_reviewer` and `security_reviewer` apply to any diff
and declare nothing.

Taken from where blobert keeps each language (its tracked `.gd`, `.tscn`,
`.gdshader` and `.tres` files; its `.py` files), with `reference_projects`
left out because it holds other projects' copies:

- GDScript: `scripts`, `scenes`, `tests`, `addons`, `tools`, `assets`, and
  `project.godot`. `tests` also holds `tests/ci` and `tests/web_frontend`,
  which are Python; a prefix cannot exclude them, so a change there also
  dispatches the GDScript lane, the safe direction.
- Python: `asset_generation/python`, `asset_generation/web/backend` (the
  frontend beside it is TypeScript), `ci`, `tests/ci`, `tests/web_frontend`,
  the hook scripts, and four scripts at the repository root.

Replayed against blobert's 107 `script_review` rounds to 2026-12-19: the
GDScript lane would have skipped 19 and the Python lane 22, every one a round
whose diff was fully recorded and touched none of that lane's paths. Many more
rounds keep both lanes because an earlier run left no changed-path record
(an unknown diff dispatches). Version-pinned tickets keep their snapshot.
"""

from __future__ import annotations

from loregarden.db.versions import migration
from loregarden.db.versions.visual_qa_dispatch_paths import declare_lane_dispatch_paths
from sqlalchemy import Connection

MIGRATION_ID = "20261219_blobert_language_lane_dispatch_paths"
TEMPLATE = "blobert-tdd"
SCRIPT_REVIEW_STAGE = "script_review"
GDSCRIPT_REVIEWER = "gdscript_reviewer"
PYTHON_REVIEWER = "python_reviewer"

#: Repo-relative prefixes; see `ParallelAgentSpec.dispatch_when_paths`.
GDSCRIPT_DISPATCH_PATHS = [
    "scripts",
    "scenes",
    "tests",
    "addons",
    "tools",
    "assets",
    "project.godot",
]
PYTHON_DISPATCH_PATHS = [
    "asset_generation/python",
    "asset_generation/web/backend",
    "ci",
    "tests/ci",
    "tests/web_frontend",
    ".lefthook",
    ".claude/hooks",
    "check_syntax.py",
    "quick_test.py",
    "test_debug.py",
    "test_runner_simple.py",
]


@migration(
    "20261219_blobert_language_lane_dispatch_paths",
    after="20261219_visual_qa_dispatch_paths",
)
def m_blobert_language_lane_dispatch_paths(conn: Connection) -> None:
    declare_lane_dispatch_paths(
        conn,
        template=TEMPLATE,
        stage_key=SCRIPT_REVIEW_STAGE,
        lanes={
            GDSCRIPT_REVIEWER: GDSCRIPT_DISPATCH_PATHS,
            PYTHON_REVIEWER: PYTHON_DISPATCH_PATHS,
        },
        migration_id=MIGRATION_ID,
        change_note="GDScript and Python reviewers dispatched only when the diff touches them",
    )
