"""Notice an integration branch that can no longer take its base, when the base moves.

Before this, a conflict between a tree's integration branch and `main` was
found only when something next cut a ticket from it. Nothing watched `main`,
so the first sign was a stage refusing to start, or a chat turn answering
"Baxter unavailable" (lg-durable-remote-335, after #560 changed a file the tree
had also changed). This sweep rides the reconcile timer and dry-runs the
refresh for every live tree, filing (and later closing) the inbox card in
`integration_conflict_card`.

The sweep itself writes nothing to git: `merge_preview` is a `merge-tree` and
an ancestry check. A conflicted tree is handed to the agent's merge turn
(`integration_merge_agent`) on a thread of its own, under the same switch and
per-tip budget a dispatch uses, and a card goes to a person only when no
further turn may settle it (`integration_conflict_card`). Before that, only a dispatch gave a
conflict a turn, so a tree with nothing to dispatch — every one the conflict had
already blocked — kept its card until a person merged by hand
(lg-run-durability-314, 2026-10-12: two import lines on each side).

The turn runs off the reconcile thread because it lasts as long as an agent
turn does; one conflicted tree must not hold up the pass for every other. It uses the same base ref the refresh does (the workspace profile's
`base_branch`, local), so what it reports is exactly what the next cut would
hit. Results are cached by the pair of tips, which fully determines them, so a
pass with nothing moved runs one `for-each-ref` per workspace and no merges.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path

from loregarden.core.background import start_in_background
from loregarden.db.session import engine
from loregarden.models.domain import Approval, ApprovalKind, Ticket, Workspace
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.active_workspaces import active_workspaces
from loregarden.services.drain import is_draining, refuse_reason
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_merge_noco import MergeOutcome, merge_preview
from loregarden.services.git.integration_tips import integration_tips
from loregarden.services.integration_conflict_card import (
    CONFLICT_CARD_PREFIX,
    clear_integration_conflict,
    conflict_card_title,
    report_integration_conflict,
)
from loregarden.services.integration_merge_agent import merge_base_by_agent
from loregarden.services.integration_merge_budget import merge_turn_refusal
from loregarden.services.publish_cards import pending_publish_card
from loregarden.services.publish_ref import INTEGRATION_PREFIX
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tree_publish_scheduler import schedule_tree_publish
from loregarden.services.work_landed import work_is_on
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: (integration tip, base tip) → the preview for that pair. A pair's answer
#: never changes, so this cannot go stale; it only saves the `merge-tree`.
_PREVIEWS: dict[tuple[str, str], MergeOutcome] = {}

#: (repo root, branch) of every merge turn this process has handed off and not
#: yet finished, so the next pass does not start a second one behind it.
_IN_FLIGHT: set[tuple[str, str]] = set()
_IN_FLIGHT_GUARD = threading.Lock()


@dataclass(frozen=True)
class BranchHealth:
    branch: str
    root: str
    conflicted_files: tuple[str, ...]


def tree_roots(session: Session, workspace: Workspace, slugs: list[str]) -> dict[str, Ticket]:
    """Each slug's root ticket. `integration_branch_for` uses the external id,
    or the first 8 characters of the id when there is none."""
    found: dict[str, Ticket] = {}
    by_external = session.exec(
        select(Ticket).where(
            Ticket.workspace_id == workspace.id, col(Ticket.external_id).in_(slugs)
        )
    ).all()
    for ticket in by_external:
        found[ticket.external_id] = ticket
    for slug in slugs:
        if slug in found:
            continue
        by_id = session.exec(
            select(Ticket).where(
                Ticket.workspace_id == workspace.id, col(Ticket.id).startswith(slug)
            )
        ).first()
        if by_id is not None and not by_id.external_id.strip():
            found[slug] = by_id
    return found


@dataclass(frozen=True)
class LiveTrees:
    """A workspace's integration branches, read with its base at one instant."""

    repo_root: Path
    base: str
    base_sha: str
    #: ``(branch, tip, root)`` by branch name, for each branch a root ticket
    #: here is keyed by: a branch with none is not a tree this control plane runs.
    trees: tuple[tuple[str, str, Ticket], ...]


def live_trees(session: Session, workspace: Workspace) -> LiveTrees | None:
    """The trees in ``workspace`` to compare with its base; None when there are none.

    None too when the workspace is not a git repository or its base has no
    local tip: there is nothing to compare against.
    """
    repo_root = resolve_workspace_root(workspace)
    if not (repo_root / ".git").exists():
        return None
    base = base_branch(workspace)
    tips = integration_tips(repo_root, base)
    base_sha = tips.pop(base, "")
    if not base_sha or not tips:
        return None
    roots = tree_roots(session, workspace, [b.removeprefix(INTEGRATION_PREFIX) for b in tips])
    trees = tuple(
        (branch, sha, root)
        for branch, sha in sorted(tips.items())
        if (root := roots.get(branch.removeprefix(INTEGRATION_PREFIX))) is not None
    )
    return LiveTrees(repo_root, base, base_sha, trees)


def preview_refresh(repo_root: Path, branch_sha: str, base_sha: str) -> MergeOutcome:
    """Whether ``branch_sha`` takes ``base_sha``, as the next cut would find; cached by the pair."""
    key = (branch_sha, base_sha)
    cached = _PREVIEWS.get(key)
    if cached is None:
        cached = merge_preview(repo_root, branch_sha, base_sha)
        if cached.conflicted and work_is_on(repo_root, branch_sha, base_sha):
            # The base already holds the branch's work (a squash merge); the next
            # cut moves the branch to the base tip instead of merging, so there
            # is nothing for a person to resolve.
            cached = MergeOutcome(ok=True, sha=base_sha, already_contained=True)
        # A failed preview (git could not merge at all) is not cached: it may be
        # transient, and caching it would hide a recovery.
        if cached.ok or cached.conflicted:
            _PREVIEWS[key] = cached
    return cached


def refuse_closing_conflicted(session: Session, approval: Approval) -> None:
    """Raise `ValueError` when ``approval`` is a conflict card whose branch still conflicts.

    The card closes itself once the branch takes its base, so closing it by hand
    only ever hides a conflict that is still there. lor-shared-groundwork-52's
    card was closed six times in ninety minutes with the conflict unresolved;
    each close was followed by the next child's cut filing it again, and the
    tree's children stayed blocked behind it the whole time. A card whose
    branch is gone is closable: deleting the branch is how a tree is abandoned.
    """
    if approval.kind is not ApprovalKind.HUMAN_ACTION or not approval.title.startswith(
        CONFLICT_CARD_PREFIX
    ):
        return
    root = session.get(Ticket, approval.ticket_id) if approval.ticket_id else None
    workspace = workspace_for_ticket(session, root) if root else None
    if root is None or workspace is None:
        logger.warning(
            "Conflict card %s names no ticket or workspace; not checking it", approval.id
        )
        return
    repo_root = resolve_workspace_root(workspace)
    if not (repo_root / ".git").exists():
        return
    base = base_branch(workspace)
    tips = integration_tips(repo_root, base)
    base_sha = tips.pop(base, "")
    branch = next((name for name in tips if conflict_card_title(name, base) == approval.title), "")
    if not branch or not base_sha:
        return
    outcome = preview_refresh(repo_root, tips[branch], base_sha)
    if outcome.conflicted:
        raise ValueError(
            f"`{branch}` still cannot take `{base}` (conflicts in "
            f"{', '.join(outcome.conflicted_files) or 'files git did not name'}), so closing "
            "this card would leave every stage run in the tree refusing to start with nothing "
            f"saying why. Run `loregarden_repair_integration_branch` on a ticket in the tree, "
            f"or merge `{base}` into `{branch}`, and the card closes by itself; to abandon "
            f"the tree, delete `{branch}` first."
        )
    if not outcome.ok:
        raise ValueError(
            f"Could not check whether `{branch}` takes `{base}` yet ({outcome.detail}), so this "
            "card stays open. Try again once git can read the repository."
        )


def check_workspace(session: Session, workspace: Workspace) -> list[BranchHealth]:
    """Preview every live tree's refresh in ``workspace``; file or close cards."""
    found = live_trees(session, workspace)
    if found is None:
        return []
    repo_root, base, base_sha = found.repo_root, found.base, found.base_sha

    report: list[BranchHealth] = []
    for branch, branch_sha, root in found.trees:
        # A finished tree's branch is never cut from again.
        if root.state in CLOSED_TICKET_STATES:
            continue
        outcome = preview_refresh(repo_root, branch_sha, base_sha)
        if outcome.conflicted:
            refusal = merge_turn_refusal(session, workspace, root, branch_sha=branch_sha)
            if refusal:
                report_integration_conflict(
                    session,
                    root,
                    branch=branch,
                    base=base,
                    files=outcome.conflicted_files,
                    automatic=refusal,
                )
            else:
                schedule_merge_turn(
                    MergeTurn(
                        workspace.id, root.id, repo_root, branch, base, outcome.conflicted_files
                    )
                )
        elif outcome.ok:
            clear_integration_conflict(session, root, branch=branch, base=base)
        else:
            logger.warning(
                "Could not preview %s taking %s in %s: %s",
                branch,
                base,
                repo_root,
                outcome.detail,
            )
            continue
        report.append(BranchHealth(branch, root.external_id, outcome.conflicted_files))
    return report


@dataclass(frozen=True)
class MergeTurn:
    """A conflicted tree handed to the merge turn, by id: the turn opens its own session."""

    workspace_id: str
    root_id: str
    repo_root: Path
    branch: str
    base: str
    files: tuple[str, ...]

    @property
    def key(self) -> tuple[str, str]:
        return (str(self.repo_root), self.branch)


def schedule_merge_turn(turn: MergeTurn) -> None:
    """Start ``turn`` on its own thread, unless one is already running for its branch.

    Inline under ``LOREGARDEN_SYNC_RUNS``, like every other background turn.
    Nothing starts while the process drains; the next process's sweep sees the
    same conflict and starts it there.
    """
    if is_draining():
        logger.warning("Not starting a merge turn for %s: %s", turn.branch, refuse_reason())
        return
    with _IN_FLIGHT_GUARD:
        if turn.key in _IN_FLIGHT:
            return
        _IN_FLIGHT.add(turn.key)
    try:
        start_in_background(
            run_merge_turn, (turn,), name=f"loregarden-integration-merge-{turn.branch}"
        )
    except RuntimeError:
        _finished(turn)
        raise


def _finished(turn: MergeTurn) -> None:
    with _IN_FLIGHT_GUARD:
        _IN_FLIGHT.discard(turn.key)


def run_merge_turn(turn: MergeTurn) -> None:
    """Run the merge turn for ``turn``, then close its card or say why it stays open."""
    try:
        with Session(engine) as session:
            workspace = session.get(Workspace, turn.workspace_id)
            root = session.get(Ticket, turn.root_id)
            if workspace is None or root is None:
                logger.warning(
                    "Merge turn for %s skipped: workspace %s or root %s no longer exists",
                    turn.branch,
                    turn.workspace_id,
                    turn.root_id,
                )
                return
            resolution = merge_base_by_agent(
                session,
                workspace,
                root,
                repo_root=turn.repo_root,
                branch=turn.branch,
                base=turn.base,
                files=turn.files,
            )
            if resolution.ok:
                clear_integration_conflict(session, root, branch=turn.branch, base=turn.base)
                _republish_if_carded(session, root, workspace)
            else:
                report_integration_conflict(
                    session,
                    root,
                    branch=turn.branch,
                    base=turn.base,
                    files=turn.files,
                    automatic=resolution.detail,
                )
    except Exception as exc:  # noqa: BLE001 — a thread's crash must reach the card, not vanish
        logger.exception("Merge turn for %s crashed", turn.branch)
        _report_crash(turn, exc)
    finally:
        _finished(turn)


def _republish_if_carded(session: Session, root: Ticket, workspace: Workspace) -> None:
    """Publish a tree whose last publish failed, now that its branch takes the base.

    A publish that hits a conflict files a card saying the tree publishes once the
    branch takes the base, and the card holds off the `landed_work_reaches_the_base`
    sweep. Nothing else publishes again until the next landing, so before this the
    resolved tree sat unpublished behind a card whose cause was gone
    (lg-code-knowledge-273, 2026-12-10: 1342 and 1354 stranded after their merge turn).
    """
    if pending_publish_card(session, root) is None:
        return
    logger.warning(
        "Publishing %s again: its merge turn resolved the conflict its publish card names",
        root.external_id,
    )
    schedule_tree_publish(root.id, workspace.id)


def _report_crash(turn: MergeTurn, exc: Exception) -> None:
    """Put a crashed turn on the card, so the conflict does not look untried."""
    try:
        with Session(engine) as session:
            root = session.get(Ticket, turn.root_id)
            if root is not None:
                report_integration_conflict(
                    session,
                    root,
                    branch=turn.branch,
                    base=turn.base,
                    files=turn.files,
                    automatic=f"the merge turn crashed: {exc}",
                    crashed=True,
                )
    except Exception:  # noqa: BLE001 — logged with traceback; the crash above is already logged too
        logger.exception("Could not record the crashed merge turn for %s", turn.branch)


def check_integration_branches(session: Session) -> list[BranchHealth]:
    """The reconcile step: every active workspace. A workspace that fails is
    logged and the rest still run; the step itself raises only if every one did,
    so `reconcile_once` names it as failed."""
    workspaces = active_workspaces(session)
    report: list[BranchHealth] = []
    failures = 0
    for workspace in workspaces:
        try:
            report.extend(check_workspace(session, workspace))
        except Exception:  # logged with traceback; one bad repo must not hide the others
            failures += 1
            logger.exception("Integration-branch check failed for workspace %s", workspace.slug)
    if workspaces and failures == len(workspaces):
        raise RuntimeError("integration-branch check failed for every workspace")
    return report
