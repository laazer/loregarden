"""Integration branches holding landed work that nothing is taking to the base.

Every landing on a tree schedules its publish (`landing.land_before_done`, 958),
and a publish either succeeds or files a "Publish failed" card. So landed work
the base lacks should always have one of three things behind it: a publish
running, a publish of that very tip (its PR open, waiting on checks or a
merge), or a card in front of a person. A tree with none of them has work that
nothing will deliver.

`integration/lg-run-durability-314` was that, from 2026-10-12 to 2026-11-03:
679's tests landed, the publish never pushed, no card was ever filed, and every
ticket on it read done. It was found by hand during an audit and rescued as
PR #772. Until the card guard (`tree_publish_scheduler.refuse_closing_unpublished`),
closing a card by hand made the same state: the 5 cards people closed between
2026-10-01 and 2026-11-03 all left their work unpublished.

A card holds the tree off only for the tip it was filed against. A commit after
it is a tip nobody tried to publish: `integration/lg-code-knowledge-273` sat
behind a conflict card from 2026-12-10 23:56Z after its merge turn had resolved
that conflict, with 1342's and 1354's work on it and nothing to publish it
until the next landing. The merge turn now publishes a carded tree itself
(`integration_branch_health`); this catches every other writer.

The repair is the publish the tree should have had: `schedule_tree_publish`,
which ends in a pushed tip or a card. A tip that conflicts with the base cannot
be cut, so its publish fails fast and files the card saying so; the work then
waits on a person; dismissing the card brings the tree back here.
Each tip is attempted at most once per `RETRY_AFTER_SECONDS`, so a publish that
"succeeds" without recording itself cannot become a push every reconcile tick.

Only workspaces whose tree chain pushes are read: a chain that stops before
the push publishes nothing by design, and its branches are expected to stay put.
A PR closed without merging is not seen here: the root's `landed_sha` still names
the tip it published (`done_ticket_ship` reads PR states; this reads no GitHub).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from loregarden.models.domain import Approval, IntegrationBranchMove, Ticket, Workspace
from loregarden.services.active_workspaces import active_workspaces
from loregarden.services.base_delivery import base_shas, holder
from loregarden.services.git.git_automation_config import (
    base_branch,
    enabled_steps,
    resolve_git_automation,
)
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.invariants import Violation
from loregarden.services.publish_cards import card_tip, pending_publish_card
from loregarden.services.publish_ref import INTEGRATION_PREFIX
from loregarden.services.publish_tree import tree_chain
from loregarden.services.target_branch import subtree_root
from loregarden.services.tree_delivery import TreeDelivery, TreeFacts, classify, entry_for
from loregarden.services.tree_publish_owner import landing_in_progress
from loregarden.services.tree_publish_scheduler import publish_in_flight, schedule_tree_publish
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: How long before the same tip of the same tree is published again.
RETRY_AFTER_SECONDS = 3600.0

_GUARD = threading.Lock()
#: (root id, tip) → when this module last scheduled its publish (monotonic).
_ATTEMPTED: dict[tuple[str, str], float] = {}


@dataclass(frozen=True)
class UnpublishedTree:
    root: Ticket
    workspace: Workspace
    branch: str
    tip: str
    #: When the branch moved to the tip (`_arrived_at`).
    entered_at: datetime | None
    #: Whether one of loregarden's own writers moved the branch to this tip: the
    #: move ledger (`IntegrationBranchMove`) has a row ending at it. False is a
    #: write from outside, a person's commit or `update-ref` on the branch.
    moved_by_loregarden: bool = True


def unpublished_trees(session: Session) -> list[UnpublishedTree]:
    """Every tree whose landed work the base lacks, with nothing taking it there. Read-only.

    A workspace git cannot read is logged and skipped; the next pass reads it again.
    """
    found: list[UnpublishedTree] = []
    for workspace in active_workspaces(session):
        try:
            found.extend(_workspace_trees(session, workspace))
        except RuntimeError as exc:
            # read again on the next reconcile pass; a skipped workspace repairs nothing either
            logger.warning("Could not read %s's integration branches: %s", workspace.slug, exc)
    return found


def _workspace_trees(session: Session, workspace: Workspace) -> list[UnpublishedTree]:
    repo_root = resolve_workspace_root(workspace)
    if not (repo_root / ".git").exists():
        return []
    tips = _integration_tips(repo_root)
    if not tips:
        return []
    roots = _roots(session, workspace, list(tips))
    ours = _tips_moved_by_loregarden(session, workspace, list(tips))
    base = _Base(repo_root, base_branch(workspace))
    found: list[UnpublishedTree] = []
    for branch, tip in sorted(tips.items()):
        root = roots.get(branch)
        if root is None or not _pushes(workspace, root):
            continue
        try:
            state = _state(session, root, branch, tip, base)
        except RuntimeError as exc:
            # asked again next pass; one unreadable tip must not hide the other trees
            logger.warning("Could not tell whether the base holds %s: %s", branch, exc)
            continue
        if state is TreeDelivery.UNPUBLISHED:
            found.append(
                UnpublishedTree(
                    root,
                    workspace,
                    branch,
                    tip,
                    _arrived_at(repo_root, branch, tip),
                    moved_by_loregarden=(branch, tip) in ours,
                )
            )
    return found


def _tips_moved_by_loregarden(
    session: Session, workspace: Workspace, branches: list[str]
) -> set[tuple[str, str]]:
    """``(branch, tip)`` for every tip one of loregarden's writers moved a branch to.

    The ledger, not the reflog: `move_integration_branch` writes a row for every
    move, and the row outlives a deleted branch whose reflog went with it.
    """
    rows = session.exec(
        select(IntegrationBranchMove.branch, IntegrationBranchMove.new_tip)
        .where(IntegrationBranchMove.workspace_id == workspace.id)
        .where(col(IntegrationBranchMove.branch).in_(branches))
    ).all()
    return {(branch, tip) for branch, tip in rows if tip}


def tree_state(session: Session, workspace: Workspace, root: Ticket) -> TreeDelivery:
    """Where ``root``'s tree is on its way to the base (`tree_delivery`). Reads git."""
    repo_root = resolve_workspace_root(workspace)
    branch = f"{INTEGRATION_PREFIX}{root.external_id}"
    tip = _integration_tips(repo_root).get(branch, "")
    return _state(session, root, branch, tip, _Base(repo_root, base_branch(workspace)))


def publish_after_move(
    session: Session, workspace: Workspace, branch: str, *, repo_root: Path | None = None
) -> bool:
    """A moved tree's obligation: start its publish if the move left it unpublished.

    Only the landing started one (`tree_delivery.landed`), so every other writer
    that moved a tree's tip left it unpublished until this invariant's repair
    caught it on a later pass: about 52 of 90 December passes over 9 trees were
    `target_branch.refresh`, a merge turn with no card, or a repair. A move that
    only brought the base in reads `published` (`_Base.only_brought_in`), and a
    publish in flight reads `publishing`, so the publish's own moves start
    nothing, and a landing's own moves are its own (`landing_owns_its_publish`).
    Returns whether a publish was asked for. Raises `RuntimeError`
    when git cannot tell where the tree is.
    """
    if not branch.startswith(INTEGRATION_PREFIX):
        return False
    if landing_in_progress():
        return False
    root = _roots(session, workspace, [branch]).get(branch)
    if root is None or not _pushes(workspace, root):
        return False
    repo = repo_root or resolve_workspace_root(workspace)
    tip = _integration_tips(repo).get(branch, "")
    if _state(session, root, branch, tip, _Base(repo, base_branch(workspace))) is not (
        TreeDelivery.UNPUBLISHED
    ):
        return False
    schedule_tree_publish(root.id, workspace.id)
    return True


def _state(session: Session, root: Ticket, branch: str, tip: str, base: _Base) -> TreeDelivery:
    card = pending_publish_card(session, root)
    stands = (
        bool(tip)
        and card is not None
        and _card_stands_for(card, root, tip, _arrived_at(base.repo_root, branch, tip))
    )
    published = root.landed_sha if root.landed_branch == branch else ""
    return classify(
        TreeFacts(
            tip=tip,
            published_tip=published,
            publishing=publish_in_flight(root.id),
            card_stands=stands,
            entry=entry_for(session, branch, tip),
            base_holds=lambda: base.holds(tip),
            only_base_since_published=lambda: base.only_brought_in(published, tip),
        )
    )


@dataclass
class _Base:
    """The workspace's base, read once and only if a tip nothing owns asks for it."""

    repo_root: Path
    branch: str
    shas: tuple[str, ...] | None = None

    def holds(self, tip: str) -> bool:
        """Whether the base holds ``tip``'s work; no base to ask is read as holding it."""
        if self.shas is None:
            self.shas = base_shas(self.repo_root, self.branch)
        return not self.shas or bool(holder(self.repo_root, tip, self.shas))

    def only_brought_in(self, published: str, tip: str) -> bool:
        """Whether every commit from ``published`` to ``tip`` only brought the base in.

        A refresh from the base, or a merge turn taking it in cleanly, moves the
        tip without adding landed work: the open publish of ``published`` still
        carries all of it. Each commit since must be the base's own, or a merge
        whose other parent the base holds and whose tree is exactly the clean
        merge git makes of its parents. A merge that resolved a conflict
        (blob-rust-terrain-108, 2026-11-30) wrote content of its own, so it is
        landed work nobody has published. Raises `RuntimeError` when git cannot tell.
        """
        if not published or published == tip:
            return False
        if self.shas is None:
            self.shas = base_shas(self.repo_root, self.branch)
        if not self.shas or not _is_ancestor(self.repo_root, published, tip):
            return False
        span = f"{published}..{tip}"
        if _git_lines(self.repo_root, "rev-list", "--no-merges", span, "--not", *self.shas):
            return False
        for line in _git_lines(self.repo_root, "rev-list", "--merges", "--parents", span):
            merge, *parents = line.split()
            if len(parents) != 2 or not self._holds_commit(parents[1]):
                return False
            if not _clean_merge_of(self.repo_root, merge, *parents):
                return False
        return True

    def _holds_commit(self, sha: str) -> bool:
        return any(_is_ancestor(self.repo_root, sha, base) for base in self.shas or ())


def _card_stands_for(card: Approval, root: Ticket, tip: str, entered_at: datetime | None) -> bool:
    """Whether ``card`` answers for ``tip``, so nothing needs to publish it.

    The card answers for the tip whose publish failed. A later tip (the merge
    turn resolving the conflict the card names, a refresh from the base) is one
    nobody has tried to publish. The tip a failure was last filed for is known
    in the process that filed it; after a restart, a tip committed after the
    card was filed is the later one. Commit times are whole seconds, so a commit
    in the card's own second reads as before it; an unreadable one keeps the
    card standing, as before this check.
    """
    filed_for = card_tip(root.id)
    if filed_for is not None:
        return filed_for == tip
    if entered_at is None:
        return True
    return entered_at <= card.created_at.replace(tzinfo=timezone.utc)


def _pushes(workspace: Workspace, root: Ticket) -> bool:
    return "push" in enabled_steps(tree_chain(resolve_git_automation(workspace, root)))


def _integration_tips(repo_root: Path) -> dict[str, str]:
    result = run_git(
        [
            "for-each-ref",
            "--format=%(refname:short) %(objectname)",
            f"refs/heads/{INTEGRATION_PREFIX}",
        ],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"git for-each-ref failed in {repo_root}: {(result.stderr or result.stdout).strip()}"
        )
    tips: dict[str, str] = {}
    for line in result.stdout.splitlines():
        name, _, sha = line.rpartition(" ")
        if name:
            tips[name] = sha
    return tips


def _roots(session: Session, workspace: Workspace, branches: list[str]) -> dict[str, Ticket]:
    """Branch → the tree root it is keyed by. A branch no root here is keyed by is
    not a tree this control plane runs (a hand-made `…-signed-rebuild`, say)."""
    slugs = {branch.removeprefix(INTEGRATION_PREFIX): branch for branch in branches}
    tickets = session.exec(
        select(Ticket).where(
            col(Ticket.workspace_id) == workspace.id, col(Ticket.external_id).in_(list(slugs))
        )
    ).all()
    return {
        slugs[ticket.external_id]: ticket
        for ticket in tickets
        if subtree_root(session, ticket).id == ticket.id
    }


def _git_lines(repo_root: Path, *args: str) -> list[str]:
    result = run_git(list(args), cwd=str(repo_root), check=False, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(
            f"git {args[0]} failed in {repo_root}: {(result.stderr or result.stdout).strip()}"
        )
    return [line for line in result.stdout.splitlines() if line.strip()]


def _is_ancestor(repo_root: Path, ancestor: str, descendant: str) -> bool:
    result = run_git(
        ["merge-base", "--is-ancestor", ancestor, descendant],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode in (0, 1):
        return result.returncode == 0
    raise RuntimeError(
        f"git merge-base --is-ancestor failed in {repo_root}: "
        f"{(result.stderr or result.stdout).strip()}"
    )


def _clean_merge_of(repo_root: Path, merge: str, first: str, second: str) -> bool:
    """Whether ``merge``'s tree is the clean merge git makes of its two parents."""
    result = run_git(
        ["merge-tree", "--write-tree", first, second],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode == 1:
        return False  # conflicted: whatever the merge committed, a person or agent resolved it
    if result.returncode != 0:
        raise RuntimeError(
            f"git merge-tree failed in {repo_root}: {(result.stderr or result.stdout).strip()}"
        )
    [tree] = _git_lines(repo_root, "rev-parse", f"{merge}^{{tree}}")
    return result.stdout.splitlines()[0].strip() == tree


def _arrived_at(repo_root: Path, branch: str, tip: str) -> datetime | None:
    """When ``branch`` last moved, from its reflog; the tip's commit time without one.

    The commit time says when the work was written, not when it reached the
    tree: a merge of an old commit, or an `update-ref` by hand, dated the move
    days before it happened (817's 2026-12-19 move read as its tip's commit).
    The reflog records every move, the ones no code path makes included.
    """
    result = run_git(
        ["reflog", "show", "-n1", "--date=unix", "--format=%gd %H", f"refs/heads/{branch}"],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    entry, _, sha = (result.stdout or "").strip().partition(" ")
    stamp = entry.rpartition("@{")[2].rstrip("}")
    if result.returncode == 0 and sha == tip and stamp.isdigit():
        return datetime.fromtimestamp(int(stamp), tz=timezone.utc)
    return _commit_time(repo_root, tip)


def _commit_time(repo_root: Path, sha: str) -> datetime | None:
    result = run_git(
        ["log", "-1", "--format=%ct", sha],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    stamp = (result.stdout or "").strip()
    if result.returncode != 0 or not stamp.isdigit():
        logger.warning("Could not read the commit time of %s in %s", sha[:12], repo_root)
        return None  # an undated violation counts as re-entry, which errs towards reporting
    return datetime.fromtimestamp(int(stamp), tz=timezone.utc)


def violations(session: Session) -> list[Violation]:
    """`landed_work_reaches_the_base`'s detector: unpublished trees whose tip one of
    loregarden's own writers moved the branch to. `entered_at` is when it moved."""
    return _violations(session, moved_by_loregarden=True)


def hand_written_violations(session: Session) -> list[Violation]:
    """`hand_written_integration_tips_are_published`'s detector: unpublished trees
    whose tip came from outside loregarden, a person's commit or `update-ref`."""
    return _violations(session, moved_by_loregarden=False)


def _violations(session: Session, *, moved_by_loregarden: bool) -> list[Violation]:
    return [
        Violation(
            subject_id=tree.root.id,
            ticket_id=tree.root.id,
            entered_at=tree.entered_at,
            detail=(
                f"{tree.branch} at {tree.tip[:12]} holds landed work "
                f"{base_branch(tree.workspace)} does not, with no publish running, none of this "
                "tip, and no publish card filed since it"
            ),
        )
        for tree in unpublished_trees(session)
        if tree.moved_by_loregarden is moved_by_loregarden
    ]


def publish_trees(session: Session, found: Sequence[Violation]) -> int:
    """The repair: publish each tree still unpublished. Returns how many it scheduled."""
    wanted = {violation.subject_id for violation in found}
    scheduled = 0
    for tree in unpublished_trees(session):
        if tree.root.id not in wanted or not _may_attempt(tree.root.id, tree.tip):
            continue
        logger.warning(
            "Publishing %s for %s: landed work the base lacks had nothing taking it there",
            tree.branch,
            tree.root.external_id,
        )
        schedule_tree_publish(tree.root.id, tree.workspace.id)
        scheduled += 1
    return scheduled


def _may_attempt(root_id: str, tip: str) -> bool:
    now = time.monotonic()
    with _GUARD:
        last = _ATTEMPTED.get((root_id, tip))
        if last is not None and now - last < RETRY_AFTER_SECONDS:
            logger.warning(
                "Not publishing tree %s at %s again yet: attempted %.0fs ago",
                root_id,
                tip[:12],
                now - last,
            )
            return False
        _ATTEMPTED[(root_id, tip)] = now
    return True
