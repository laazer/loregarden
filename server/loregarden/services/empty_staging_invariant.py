"""A live merge-queue entry that stages a tree the base tip already has.

Such an entry can only pass or fail a full CI run over a diff of nothing, and
it holds the head slot while it does: #1406 cost eleven checks including four
server shards, #1437 the same, and both were withdrawn by hand.

The guard sits where the tree is cut: the queue's own staging
(`MergeQueueLoop._nothing_to_land`) withdraws such an entry before pushing
anything, whoever enqueued it (lg-monitor-escalations-3432). The publish asks
first too (`publish_tree._nothing_to_publish`), and again after verifying its
cut, but its answer is about the base as it was then: 817's #1508 was admitted
after its base took the same work by #1505 while the publish waited to verify,
and staged empty twice on 2026-12-18. So a row in this state is a defect, and
the repair withdraws it.

The equality is read on tree object ids: the staged commit's own
``staged_tree`` against the tree of the base tip it was cut on. A diff of paths
would answer the same question less exactly, and the commit ids always differ.

`invariant_registry` lists it in `INVARIANTS`.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date
from pathlib import Path

from loregarden.models.domain import InvariantReentry, MergeQueueEntry, MergeQueueState, Workspace
from loregarden.models.domain.merge_queue_enums import MERGE_QUEUE_TERMINAL_STATES
from loregarden.services.git.git_merge_noco import tree_of
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.merge_queue import transition
from loregarden.services.merge_queue_cards import close_card
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


def _live_staged_entries(session: Session) -> list[MergeQueueEntry]:
    return list(
        session.exec(
            select(MergeQueueEntry)
            .where(col(MergeQueueEntry.state).not_in(list(MERGE_QUEUE_TERMINAL_STATES)))
            .where(MergeQueueEntry.staged_tree != "")
            .where(MergeQueueEntry.staged_base_sha != "")
            .order_by(col(MergeQueueEntry.position))
        ).all()
    )


def _repo_root(session: Session, entry: MergeQueueEntry, roots: dict[str, Path]) -> Path | None:
    cached = roots.get(entry.workspace_id)
    if cached is not None:
        return cached
    workspace = session.get(Workspace, entry.workspace_id)
    if workspace is None:
        return None  # workspace FK; a deleted workspace takes its entries with it
    root = resolve_workspace_root(workspace)
    roots[entry.workspace_id] = root
    return root


def empty_diff_detail(pr_number: int, staged_sha: str, staged_tree: str, base_sha: str) -> str:
    """The sentence for a cut whose tree is its base tip's: the detector's and the queue's."""
    return (
        f"PR #{pr_number} stages {staged_sha[:12]}, whose tree {staged_tree[:12]} is the "
        f"tree of the base tip {base_sha[:12]} it was cut on: the diff is empty"
    )


def entries_staging_their_base_tree(session: Session) -> list[Violation]:
    """Live entries whose staged tree is the tree of the base tip they were cut on."""
    violations: list[Violation] = []
    roots: dict[str, Path] = {}
    for entry in _live_staged_entries(session):
        root = _repo_root(session, entry, roots)
        if root is None or not (root / ".git").exists():
            continue
        base_tree = tree_of(root, entry.staged_base_sha)
        if not base_tree:
            # retryable: a base commit this checkout has not fetched yet; asked again next pass
            logger.warning(
                "Merge queue: could not read the tree of %s for entry %s",
                entry.staged_base_sha[:12],
                entry.id,
            )
            continue
        if base_tree != entry.staged_tree:
            continue
        violations.append(
            Violation(
                subject_id=entry.id,
                ticket_id=entry.ticket_id,
                entered_at=entry.state_changed_at,
                detail=empty_diff_detail(
                    entry.pr_number, entry.staged_sha, entry.staged_tree, entry.staged_base_sha
                ),
            )
        )
    return violations


def withdraw_empty_stagings(session: Session, violations: Sequence[Violation]) -> int:
    """Withdraw each entry, and close its card: an empty diff has nothing to land."""
    withdrawn = 0
    for violation in violations:
        entry = session.get(MergeQueueEntry, violation.subject_id)
        if entry is None or entry.state in MERGE_QUEUE_TERMINAL_STATES:
            continue  # merged or stopped since detection
        if not transition(
            session,
            entry,
            entry.state,
            state=MergeQueueState.WITHDRAWN,
            detail=f"withdrawn: {violation.detail}",
        ):
            continue  # someone moved it first; the next pass re-detects if it is still live
        session.refresh(entry)
        close_card(session, entry, reason=f"PR #{entry.pr_number} stages an empty diff; withdrawn")
        withdrawn += 1
    return withdrawn


NO_LIVE_ENTRY_STAGES_AN_EMPTY_DIFF = Invariant(
    name="no_live_entry_stages_an_empty_diff",
    ticket="lg-monitor-escalations-3432",
    statement=(
        "no live merge-queue entry stages a tree equal to the tree of the base tip it was cut on"
    ),
    detect=entries_staging_their_base_tree,
    repair=withdraw_empty_stagings,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 19),
    prevented_by=(
        "server/tests/test_merge_queue_empty_staging.py::"
        "test_an_entry_whose_cut_is_the_base_tips_own_tree_is_withdrawn_unpushed"
    ),
)
