"""`product-tdd`'s review stage dispatches `visual_qa` only when the diff touches a UI.

The same change `visual_qa_dispatch_paths` made for loregarden's template
(lg-adopt-from-3448), for the template loremaker, tinkercg and the lg898 canvas
workspaces share. One list serves repositories laid out differently, so it is
the union of where each keeps what renders:

- loremaker: `client/src` (components, liquid-glass, common, stories, theme,
  styles, hooks, color, images, the entry and global CSS) and `client/public`.
- the lg898 canvas workspaces: a root `src` and `index.html`.
- tinkercg has no UI today (a render-engine spike) and no `visual_qa` run ever,
  so nothing it does now calls for the lane; a UI it grows elsewhere needs its
  path added here or on the template.

Replayed against every `product-tdd` `visual_qa` run to 2026-12-19: loremaker's
10 runs on backend-, CI- or doc-only tickets would not have been dispatched,
its other 7 would (their diff was not fully recorded), and all 6 canvas runs
would. Version-pinned tickets keep their snapshot.
"""

from __future__ import annotations

from loregarden.db.versions import migration
from loregarden.db.versions.visual_qa_dispatch_paths import declare_visual_qa_dispatch_paths
from sqlalchemy import Connection

MIGRATION_ID = "20261219_product_tdd_visual_qa_dispatch_paths"
TEMPLATE = "product-tdd"

#: Repo-relative prefixes; see `ParallelAgentSpec.dispatch_when_paths`.
PRODUCT_TDD_VISUAL_QA_DISPATCH_PATHS = [
    "client/src/components",
    "client/src/liquid-glass",
    "client/src/common",
    "client/src/stories",
    "client/src/theme",
    "client/src/styles",
    "client/src/hooks",
    "client/src/color",
    "client/src/images",
    "client/src/index.tsx",
    "client/src/index.css",
    "client/public",
    "src",
    "index.html",
]


@migration(
    "20261219_product_tdd_visual_qa_dispatch_paths", after="20261219_visual_qa_dispatch_paths"
)
def m_product_tdd_visual_qa_dispatch_paths(conn: Connection) -> None:
    declare_visual_qa_dispatch_paths(
        conn,
        template=TEMPLATE,
        paths=PRODUCT_TDD_VISUAL_QA_DISPATCH_PATHS,
        migration_id=MIGRATION_ID,
        change_note="visual_qa dispatched only when the diff touches a UI",
    )
