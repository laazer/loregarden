"""Invariant: no live workspace is on a throwaway repository (lg-milestone-that-1319).

A workspace on a temp or cache directory, or on no path at all, is a test's
leftover written into the live database. `db.workspace_repo_guard` refuses the
write; this archives any that predate it or got past it.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from loregarden.db.workspace_repo_guard import throwaway_repo
from loregarden.models.domain import InvariantReentry
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.temp_workspaces import archive_workspaces, temp_workspaces
from sqlmodel import Session


def _temp_workspaces(session: Session) -> list[Violation]:
    return [
        Violation(
            subject_id=workspace.id,
            ticket_id=None,
            entered_at=workspace.created_at,
            detail=f"workspace {workspace.slug} is on {workspace.repo_path!r}: "
            f"{throwaway_repo(workspace.repo_path)}",
        )
        for workspace in temp_workspaces(session)
    ]


def _archive_temp_workspaces(session: Session, violations: Sequence[Violation]) -> int:
    wanted = {v.subject_id for v in violations}
    return archive_workspaces(session, [ws for ws in temp_workspaces(session) if ws.id in wanted])


LIVE_WORKSPACES_HAVE_REAL_REPOS = Invariant(
    name="live_workspaces_have_real_repositories",
    ticket="lg-milestone-that-1319",
    statement=(
        "no unarchived workspace in the live database is on a throwaway repo "
        "(a temp or cache directory, or no path)"
    ),
    detect=_temp_workspaces,
    repair=_archive_temp_workspaces,
    reentry=InvariantReentry.DEFECT,
    # The guard refused temp directories from 2026-10-20, and empty and cache
    # paths only from this date; `ws`, `other-tenant` and `fc1384` predate it.
    since=date(2026, 12, 7),
    prevented_by=(
        "server/tests/test_workspace_repo_guard.py"
        "::test_every_writer_of_a_temp_repo_to_the_live_database_is_refused"
    ),
)
