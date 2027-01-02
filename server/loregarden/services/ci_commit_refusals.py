"""What the poller learned about one commit's failing checks, by commit.

`ci_run_results` answers this for a commit a *ticket* publishes, and the CI poll
observes nothing else — so every PR opened by hand has no row, and the Pull
requests table rendered a check GitHub refused as red `Failing` for 7 of the 8
open loregarden PRs measured on 2027-01-01 (lg-carry-product-3563, criterion 5).

A refusal is a fact about a commit, not about a ticket, so it is written here
for every open PR the poll lists. Two things read it: the Checks column, which
must answer `Never ran` without asking GitHub on the request (criterion 11), and
the poll itself, which asks GitHub about a commit once and never again — a row
saying `refused=False` is the answer "GitHub ran these jobs", and recording it
is what keeps an unowned failing PR from costing three `gh` reads every two
minutes for ever.
"""

from __future__ import annotations

from collections.abc import Sequence

from loregarden.models.domain import CIRefusedCommit, Workspace
from loregarden.models.domain.enums import utcnow
from sqlmodel import Session, col, select


def judgment(session: Session, workspace: Workspace, head_sha: str) -> CIRefusedCommit | None:
    """The poller's judgment of ``head_sha``, or None when it has judged none."""
    return session.exec(
        select(CIRefusedCommit).where(
            CIRefusedCommit.workspace_id == workspace.id,
            CIRefusedCommit.head_sha == head_sha,
        )
    ).first()


def refused_head_shas(session: Session, workspace: Workspace, head_shas: Sequence[str]) -> set[str]:
    """Of ``head_shas``, those the poller recorded GitHub as having refused."""
    if not head_shas:
        return set()
    rows = session.exec(
        select(CIRefusedCommit).where(
            CIRefusedCommit.workspace_id == workspace.id,
            col(CIRefusedCommit.refused).is_(True),
            col(CIRefusedCommit.head_sha).in_(set(head_shas)),
        )
    ).all()
    return {row.head_sha for row in rows}


def record(
    session: Session,
    workspace: Workspace,
    *,
    head_sha: str,
    pr_number: int | None,
    refused: bool,
    checks: Sequence[str] = (),
    messages: Sequence[str] = (),
) -> CIRefusedCommit:
    """Write what GitHub said about ``head_sha``, or update the row already there.

    Updated in place rather than appended: a commit has one answer, and the
    answer only changes when a poll learns something the last one could not
    (an annotations read that did not answer leaves no row at all, so the next
    poll asks again).
    """
    existing = judgment(session, workspace, head_sha)
    row = existing or CIRefusedCommit(workspace_id=workspace.id, head_sha=head_sha)
    fields = (refused, "\n".join(checks), "\n".join(messages), pr_number)
    if existing is not None and (row.refused, row.checks, row.messages, row.pr_number) == fields:
        # Nothing new: no write, so no database lock. This runs on every poll of
        # every open PR, and touching the row each tick is a write per PR every
        # two minutes, each one a chance to queue behind another writer.
        return row
    row.refused, row.checks, row.messages, row.pr_number = fields
    row.updated_at = utcnow()
    session.add(row)
    session.commit()
    session.refresh(row)
    return row
