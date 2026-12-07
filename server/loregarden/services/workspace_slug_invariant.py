"""Every workspace slug in the live database is a single bare path segment.

A slug becomes a directory name — `<memory root>/<slug>/memory.db` — so one
that is not a bare segment is a persisted bad state, not just a bad argument.
`WorkspaceCreateRequest` now refuses such a slug at creation
(lg-carry-product-2951), which makes this the re-entry detector for a row that
got written anyway: by a writer that bypasses the operation, or before the
guard landed.

Reported, never repaired. The repair a reader expects is a rename, and renaming
a live workspace's slug moves the directory its memory graph lives in — which
is exactly the silent relocation `require_bare_segment` refuses to perform. So
only a person can resolve one, and `unrepaired_action` says what they do.

Archived rows count. Restoring a workspace clears `archived_at`, and the slug is
a directory name either way, so filtering them would go quiet on a row that is
one click away from being live again.
"""

from __future__ import annotations

from datetime import date

from loregarden.models.domain import InvariantReentry, Workspace
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.memory_scope import require_bare_segment
from sqlmodel import Session, select


def _non_segment_slugs(session: Session) -> list[Violation]:
    """`entered_at` is the row's `created_at`: the slug is written once, at
    creation, and no later edit can put a row into this state without writing
    the column itself."""
    violations = []
    for workspace in session.exec(select(Workspace).order_by(Workspace.created_at)).all():
        try:
            require_bare_segment(workspace.slug)
        except ValueError:
            # The detail is what a person reads in the finding, so the slug is
            # named — `!r`, because an unescaped newline or NUL in it would
            # break the line the finding is read on.
            violations.append(
                Violation(
                    subject_id=workspace.id,
                    ticket_id=None,
                    entered_at=workspace.created_at,
                    detail=(
                        f"workspace {workspace.name!r} has slug {workspace.slug!r}, which is "
                        "not a single path segment, so it cannot be its memory graph directory"
                    ),
                )
            )
    return violations


WORKSPACE_SLUGS_ARE_BARE_PATH_SEGMENTS = Invariant(
    name="workspace_slugs_are_bare_path_segments",
    ticket="lg-carry-product-2951",
    statement="every workspace slug in the live database is a single bare path segment",
    detect=_non_segment_slugs,
    repair=None,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 7),
    prevented_by=(
        "server/tests/test_workspace_create_slug.py"
        "::test_every_writer_of_a_workspace_row_refuses_a_non_bare_slug"
    ),
    unrepaired_action=(
        "Archive the workspace and re-register it under a bare slug, moving its memory "
        "graph directory by hand. A rename here would relocate a live workspace's graph "
        "file silently, which is the refusal this rule exists to make"
    ),
)
