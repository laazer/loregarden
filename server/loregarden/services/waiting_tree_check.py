"""Re-test a tree waiting on its PR against the base as it is now (lg-intervention-guards-3083).

A tree's PR is proven against the base it last took. The base takes several
merges a day, and a merge git makes cleanly can still fail: on 2026-12-07 all
three merge-queue failures were that, each on a tree that had waited days.
#1166 kept a fixture #1183 had made stale, #1136 a ledger test #1171/#1172 had
contradicted, #1162 an import from a shim #1188 had outgrown. The queue found
each one when it staged the tree on the current tip, the most expensive point,
and nothing looked earlier. `integration_branch_health` previews a tree taking
the base, but only as a textual merge, and only for trees still running.

So this reconcile step takes one published tree at a time (its root's landed
tip is the branch tip, the base does not hold its work, and no merge-queue
entry is running it) and runs the workspace's land verification on the
candidate merge with the current base, moving nothing. The candidate's first
parent is the branch, so the nearest-tests selection reaches what the base
changed: the collision surface.

A verdict is recorded as a writer-owned artifact on the root, which is also
what spaces the checks: one per (branch, base) pair, and at most one per
`CHECK_INTERVAL` while only the base moves. The server reloads on every landed
server change (`follow_main`), so an in-memory record would re-run a whole
suite each time the base moved. A FAILED verdict an agent can fix goes to the
repair agent's merge turn (`integration_merge_agent`) with the failing output:
it merges the base, fixes what failed, and the branch moves only when the
workspace gates pass, after which `unpublished_trees` republishes the PR. A
card goes to a person only when no further turn may fix it; until then a red
tree is checked again after `RETRY`, which also catches a turn that fixed the
cause outside the code. A later passing check closes the card, and so does the
tree no longer waiting.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from loregarden.core.background import start_in_background
from loregarden.core.event_bus import event_bus
from loregarden.db.session import engine
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    Artifact,
    EventType,
    GateOutcome,
    HumanActionTier,
    MergeQueueEntry,
    Ticket,
    WaitingTreeArtifactKind,
    Workspace,
    utcnow,
)
from loregarden.models.domain.merge_queue_enums import MERGE_QUEUE_TERMINAL_STATES
from loregarden.services.active_workspaces import active_workspaces
from loregarden.services.base_delivery import base_shas, holder
from loregarden.services.drain import is_draining, refuse_reason
from loregarden.services.git.git_automation_config import base_branch, resolve_git_automation
from loregarden.services.git.git_merge_noco import is_ancestor, merge_candidate
from loregarden.services.git.integration_tips import integration_tips
from loregarden.services.integration_branch_health import live_trees
from loregarden.services.integration_merge_agent import merge_base_by_agent
from loregarden.services.land_verification import VerifyOutcome, land_verifier
from loregarden.services.landing_holds import person_needed
from loregarden.services.prepared_action import PreparedAction
from loregarden.services.root_cards import close_cards, file_card, pending_cards
from loregarden.services.work_landed import work_is_on
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

# One heavy suite per waiting tree per interval while only the base moves: at ~5
# waiting trees and a ~15-minute suite, ~5 host-hours a day.
# ceiling: ~5 waiting trees at 6 hours each — upgrade: check only when the base's new commits reach the tree's files
CHECK_INTERVAL = timedelta(hours=6)
#: How soon a check that could not run (a missing toolchain, no lease), or a red
#: one a repair turn may still fix, is tried again.
RETRY = timedelta(minutes=30)
#: The output a verdict's artifact keeps: the end, where a run puts its failures.
_OUTPUT_ROOM = 20_000

CARD_PREFIX = "Waiting tree fails on its base: "

#: The check running in this process, if any: one heavy suite at a time.
_RUNNING: set[str] = set()
_RUNNING_GUARD = threading.Lock()


@dataclass(frozen=True)
class WaitingTree:
    """A published tree whose base has moved, by id: the check opens its own session."""

    workspace_id: str
    root_id: str
    repo_root: Path
    branch: str
    branch_sha: str
    base: str
    base_sha: str


def card_title(branch: str, base: str) -> str:
    """The card's title, and the key that keeps it to one per branch."""
    return f"{CARD_PREFIX}{branch} on {base}"


def _queued(session: Session, root: Ticket) -> bool:
    """Whether a merge-queue entry is running the tree: the queue tests it itself."""
    entry = session.exec(
        select(MergeQueueEntry.id).where(
            MergeQueueEntry.ticket_id == root.id,
            col(MergeQueueEntry.state).not_in(MERGE_QUEUE_TERMINAL_STATES),
        )
    ).first()
    return entry is not None


def waiting_trees(session: Session, workspace: Workspace) -> list[WaitingTree]:
    """The published trees in ``workspace`` the base has moved past, unqueued."""
    live = live_trees(session, workspace)
    if live is None:
        return []
    repo_root, base, base_sha = live.repo_root, live.base, live.base_sha
    found: list[WaitingTree] = []
    for branch, branch_sha, root in live.trees:
        if root.landed_branch != branch or root.landed_sha != branch_sha:
            continue  # not published at this tip: the publish, not this check, is next
        if not resolve_git_automation(workspace, root).land_verify_commands:
            continue  # nothing to run; the landing says so on its own result
        if is_ancestor(repo_root, base_sha, branch_sha) or _queued(session, root):
            continue
        if work_is_on(repo_root, branch_sha, base_sha):
            continue  # the PR merged (as a squash): nothing is waiting
        found.append(
            WaitingTree(workspace.id, root.id, repo_root, branch, branch_sha, base, base_sha)
        )
    return found


def _last_check(session: Session, tree: WaitingTree) -> Artifact | None:
    return session.exec(
        select(Artifact)
        .where(
            Artifact.ticket_id == tree.root_id,
            Artifact.kind == WaitingTreeArtifactKind.CHECK,
            col(Artifact.title).endswith(f" — {tree.branch}"),
        )
        .order_by(col(Artifact.created_at).desc())
    ).first()


def is_due(session: Session, tree: WaitingTree, *, now: datetime) -> bool:
    """Whether ``tree`` should be checked now, from the last verdict recorded on it."""
    last = _last_check(session, tree)
    if last is None:
        return True
    body = json.loads(last.content_json or "{}")
    # Stored naive UTC (`utcnow`'s note); ``now`` may be aware.
    age = now.replace(tzinfo=None) - last.created_at.replace(tzinfo=None)
    if body.get("outcome") == GateOutcome.UNAVAILABLE:
        return age >= RETRY
    if body.get("branch_sha") != tree.branch_sha:
        return True  # the branch moved (a repair, a landing): its new tip is unproven
    if body.get("outcome") == GateOutcome.FAILED and _repairable(session, tree):
        return age >= RETRY
    if body.get("base_sha") == tree.base_sha:
        return False
    return age >= CHECK_INTERVAL


def _was_red(session: Session, tree: WaitingTree) -> bool:
    """Whether the last check of this branch tip failed: a red in doubt has had its rerun."""
    last = _last_check(session, tree)
    if last is None:
        return False
    body = json.loads(last.content_json or "{}")
    return body.get("branch_sha") == tree.branch_sha and body.get("outcome") == GateOutcome.FAILED


def _repairable(session: Session, tree: WaitingTree) -> bool:
    workspace = session.get(Workspace, tree.workspace_id)
    root = session.get(Ticket, tree.root_id)
    if workspace is None or root is None:
        return False
    return not person_needed(session, workspace, root, branch_sha=tree.branch_sha)


def close_settled_cards(session: Session, workspace: Workspace) -> int:
    """Close each card whose tree no longer waits on the base it failed on.

    A passing check closes a card, and nothing is checked once the PR merges or
    the branch takes the base: lg-run-durability-314's card outlived its merged
    PR #1622. An unreadable repository closes nothing.
    """
    cards = session.exec(
        select(Approval)
        .where(Approval.workspace_id == workspace.id)
        .where(Approval.kind == ApprovalKind.HUMAN_ACTION)
        .where(Approval.status == ApprovalStatus.PENDING)
        .where(col(Approval.title).startswith(CARD_PREFIX))
    ).all()
    if not cards:
        return 0
    repo_root = resolve_workspace_root(workspace)
    base = base_branch(workspace)
    tips = integration_tips(repo_root, base)
    base_sha = tips.pop(base, "")
    if not base_sha:
        logger.warning("Not closing waiting-tree cards in %s: no %s tip", workspace.slug, base)
        return 0
    closed = 0
    for card in cards:
        root = session.get(Ticket, card.ticket_id) if card.ticket_id else None
        branch = card.title.removeprefix(CARD_PREFIX).removesuffix(f" on {base}")
        tip = tips.get(branch, "")
        settled = (
            not tip
            or is_ancestor(repo_root, base_sha, tip)
            or holder(repo_root, tip, base_shas(repo_root, base))
        )
        if root is not None and settled:
            closed += _close(session, root, branch, base)
    return closed


def check_waiting_trees(session: Session) -> list[WaitingTree]:
    """The reconcile step: start one due check, unless one is already running.

    Returns the trees found due. A workspace that cannot be read is logged and
    the rest still run; the step raises only when every one failed.
    """
    workspaces = active_workspaces(session)
    due: list[WaitingTree] = []
    failures = 0
    now = utcnow()
    for workspace in workspaces:
        try:
            close_settled_cards(session, workspace)
            due.extend(t for t in waiting_trees(session, workspace) if is_due(session, t, now=now))
        except Exception:  # logged with traceback; one bad repo must not hide the others
            failures += 1
            logger.exception("Waiting-tree check failed for workspace %s", workspace.slug)
    if workspaces and failures == len(workspaces):
        raise RuntimeError("waiting-tree check failed for every workspace")
    if due:
        schedule_check(due[0])
    return due


def schedule_check(tree: WaitingTree) -> None:
    """Run ``tree``'s check on a thread of its own, unless any check is running."""
    if is_draining():
        logger.warning("Not checking waiting tree %s: %s", tree.branch, refuse_reason())
        return
    with _RUNNING_GUARD:
        if _RUNNING:
            return
        _RUNNING.add(tree.branch)
    try:
        start_in_background(run_check, (tree,), name=f"loregarden-waiting-tree-{tree.branch}")
    except RuntimeError:
        _finished(tree)
        raise


def _finished(tree: WaitingTree) -> None:
    with _RUNNING_GUARD:
        _RUNNING.discard(tree.branch)


def run_check(tree: WaitingTree) -> VerifyOutcome | None:
    """Verify ``tree`` on its base, record the verdict, and repair a red one.

    None when nothing was verified: the tree or its root is gone, the base
    already holds the branch, or git could not merge them (said at warning).
    """
    try:
        with Session(engine) as session:
            workspace = session.get(Workspace, tree.workspace_id)
            root = session.get(Ticket, tree.root_id)
            if workspace is None or root is None:
                logger.warning("Waiting-tree check for %s skipped: its root is gone", tree.branch)
                return None
            return _check(session, workspace, root, tree)
    finally:
        _finished(tree)


def _check(
    session: Session, workspace: Workspace, root: Ticket, tree: WaitingTree
) -> VerifyOutcome | None:
    candidate = merge_candidate(
        tree.repo_root,
        tree.branch_sha,
        tree.base_sha,
        subject=f"Check {tree.branch} on {tree.base}",
    )
    if candidate.already_contained:
        return None
    if not candidate.ok:
        # A conflict is `integration_branch_health`'s for a running tree, and the
        # queue's otherwise; anything else is git failing, retried next pass.
        logger.warning(
            "Waiting tree %s cannot be merged with %s to check it: %s",
            tree.branch,
            tree.base,
            ", ".join(candidate.conflicted_files) or candidate.detail,
        )
        return None
    verdict = land_verifier(session, root, workspace)(candidate.sha)
    runs_again = verdict.in_doubt and not _was_red(session, tree)
    record_check(session, root, tree, candidate_sha=candidate.sha, verdict=verdict)
    if verdict.outcome is GateOutcome.PASSED:
        clear_card(session, root, tree)
    elif verdict.agent_fixable and not runs_again:
        _repair(session, workspace, root, tree, verdict)
    else:
        logger.warning(
            "Waiting tree %s could not be verified on %s (%s): %s",
            tree.branch,
            tree.base,
            verdict.outcome.value,
            verdict.detail,
        )
    return verdict


def record_check(
    session: Session,
    root: Ticket,
    tree: WaitingTree,
    *,
    candidate_sha: str,
    verdict: VerifyOutcome,
) -> Artifact:
    """The one writer of `WaitingTreeArtifactKind.CHECK`: a verdict on one pair of tips."""
    output = verdict.output.strip()
    artifact = Artifact(
        ticket_id=root.id,
        kind=WaitingTreeArtifactKind.CHECK,
        title=f"Waiting tree check — {verdict.outcome.value} — {tree.branch}",
        content_json=json.dumps(
            {
                "outcome": verdict.outcome.value,
                "branch": tree.branch,
                "branch_sha": tree.branch_sha,
                "base": tree.base,
                "base_sha": tree.base_sha,
                "candidate_sha": candidate_sha,
                "command": verdict.command,
                "exit_code": verdict.exit_code,
                "detail": verdict.detail,
                "output": output[-_OUTPUT_ROOM:],
            }
        ),
    )
    session.add(artifact)
    session.commit()
    session.refresh(artifact)
    return artifact


def _repair(
    session: Session, workspace: Workspace, root: Ticket, tree: WaitingTree, verdict: VerifyOutcome
) -> None:
    logger.warning(
        "Waiting tree %s fails on %s (%s, exit %s); handing it to the merge turn",
        tree.branch,
        tree.base,
        verdict.command,
        verdict.exit_code,
    )
    about = (
        f"`{tree.branch}` is the integration branch of {root.external_id} ({root.title}). Its "
        f"PR is published and waiting to merge. It passed on the `{tree.base}` it last took; "
        f"`{tree.base}` has moved since, and the merge queue will stage it on the new tip."
    )
    resolution = merge_base_by_agent(
        session,
        workspace,
        root,
        repo_root=tree.repo_root,
        branch=tree.branch,
        base=tree.base,
        files=(),
        about=about,
        failing=verdict.output or verdict.detail,
    )
    if resolution.ok:
        logger.warning(
            "Merge turn fixed waiting tree %s on %s; the next check verifies its new tip",
            tree.branch,
            tree.base,
        )
        return
    needs_person = person_needed(session, workspace, root, branch_sha=tree.branch_sha)
    if needs_person:
        report_card(session, root, tree, verdict=verdict, automatic=needs_person)
        return
    logger.warning(
        "The merge turn on waiting tree %s did not fix it (%s); it is checked again in %s",
        tree.branch,
        resolution.detail,
        RETRY,
    )


def _message(tree: WaitingTree, verdict: VerifyOutcome, automatic: str) -> str:
    return (
        f"`{tree.branch}` merges into `{tree.base}` ({tree.base_sha[:12]}) without conflicts, "
        f"but `{verdict.command}` fails on the result (exit {verdict.exit_code}). The merge "
        f"queue would fail it the same way.\n\n"
        f"An agent tried to fix it and could not: {automatic}\n\n"
        f'The full output is on the root\'s "Waiting tree check — failed — {tree.branch}" '
        f"output. Fix it by merging `{tree.base}` into `{tree.branch}` in a throwaway "
        f"worktree and making that command pass. This card closes itself once a check on "
        f"`{tree.base}` passes."
    )


def report_card(
    session: Session, root: Ticket, tree: WaitingTree, *, verdict: VerifyOutcome, automatic: str
) -> Approval:
    """File the card, or refresh the one already pending. Returns it."""
    title = card_title(tree.branch, tree.base)
    message = _message(tree, verdict, automatic)
    existing = pending_cards(session, root, title)
    if existing:
        card = existing[0]
        if card.impact != message:
            card.impact = message
            session.add(card)
            session.commit()
        return card
    worktree = f"/tmp/{tree.branch.replace('/', '-')}"
    action = PreparedAction(
        tier=HumanActionTier.MANUAL,
        attempted=f"Verified {tree.branch} merged with {tree.base}; {verdict.command} failed.",
        command=f"git worktree add {worktree} {tree.branch} && git -C {worktree} merge {tree.base}",
    )
    card = file_card(session, root, title=title, level="high", impact=message, action=action)
    logger.warning(
        "Waiting tree %s fails on %s and the merge turn did not fix it; filed card %s on %s",
        tree.branch,
        tree.base,
        card.id,
        root.external_id,
    )
    event_bus.publish(
        session,
        EventType.APPROVAL_REQUESTED,
        workspace_id=root.workspace_id,
        ticket_id=root.id,
        payload={"approval_id": card.id, "branch": tree.branch, "base": tree.base},
    )
    return card


def clear_card(session: Session, root: Ticket, tree: WaitingTree) -> int:
    """Close the pending card for ``tree``, if any. Returns how many closed."""
    return _close(session, root, tree.branch, tree.base)


def _close(session: Session, root: Ticket, branch: str, base: str) -> int:
    closed = close_cards(
        session,
        root,
        card_title(branch, base),
        caller="waiting_tree_check.clear_card",
        resolved_by="automation",
        payload={"branch": branch, "base": base},
    )
    return len(closed)
