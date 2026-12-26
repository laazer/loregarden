"""Act on the landings the machine still owes a move (`landing_holds`).

A reconcile step. Each pass it drops every hold something has answered since
(the branch moved, the base holds the work, the queue entry was replaced), and
for each one that is due:

- **retry**: runs the failed step again, the publish or the queue entry.
- **repair**: gives the branch a turn of the repair agent
  (`integration_merge_agent`) on a thread of its own, with the failing output.
  A fix moves the branch, which publishes it and so queues it. A turn that
  left the code alone may still have fixed the cause elsewhere (a stale ticket
  record, corrected over MCP), so the failed step is asked again: before this,
  that turn's reward was a card saying it "changed nothing".

The card a failure earned on its first red is filed here instead, once `hold`
says the machine has no move left, and it says what was tried.
"""

from __future__ import annotations

import logging
import threading

from loregarden.core.background import start_in_background
from loregarden.db.session import engine
from loregarden.models.domain import (
    LandingHold,
    LandingHoldAction,
    LandingHoldSource,
    MergeQueueEntry,
    MergeQueueState,
    MergeQueueStopReason,
    MergeQueueWait,
    Ticket,
    Workspace,
)
from loregarden.models.domain.enums import comparable_utc, utcnow
from loregarden.services.base_delivery import base_shas, holder
from loregarden.services.drain import is_draining, refuse_reason
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_merge_noco import rev
from loregarden.services.integration_merge_agent import merge_base_by_agent
from loregarden.services.landing_holds import LandingFailure, defer, failure_of, hold, release
from loregarden.services.merge_queue import QueueRefusal, is_superseded, retry, transition
from loregarden.services.merge_queue_reports import file_conflict_artifact, file_stopped_card
from loregarden.services.publish_cards import pending_publish_card
from loregarden.services.publish_ref import INTEGRATION_PREFIX
from loregarden.services.publish_tree import PublishOutcome
from loregarden.services.tree_publish_scheduler import (
    publish_in_flight,
    report_publish_failure,
    schedule_tree_publish,
)
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

#: Repair turns running at once. Each is an agent and, after it, a suite.
MAX_CONCURRENT = 2

#: Root ids whose repair turn is running in this process.
_IN_FLIGHT: set[str] = set()
_GUARD = threading.Lock()

_STOPPED = (MergeQueueState.FAILED, MergeQueueState.TIMED_OUT)
_ENDED = (MergeQueueState.MERGED, MergeQueueState.WITHDRAWN)


def settle_landing_holds(session: Session) -> int:
    """The reconcile step. Returns how many holds it acted on or dropped.

    One hold that cannot be read is logged and the rest still run; the step
    raises only when every one failed, so `reconcile_once` names it.
    """
    root_ids = session.exec(select(LandingHold.root_id)).all()
    acted = failures = 0
    for root_id in root_ids:
        try:
            acted += _settle(session, root_id)
        except Exception:  # logged with traceback; one bad repo must not hide the others
            failures += 1
            session.rollback()
            logger.exception("Could not act on the held landing of root %s", root_id)
    if root_ids and failures == len(root_ids):
        raise RuntimeError("every held landing failed to be acted on")
    return acted


def _load(session: Session, root_id: str) -> tuple[Workspace, Ticket, LandingHold] | None:
    """``root_id``'s hold with its root and workspace; None once any of them is gone."""
    held = session.get(LandingHold, root_id)
    root = session.get(Ticket, root_id)
    workspace = session.get(Workspace, held.workspace_id) if held else None
    if held is None or root is None or workspace is None:
        return None
    return workspace, root, held


def _settle(session: Session, root_id: str) -> bool:
    found = _load(session, root_id)
    if found is None or _running(root_id):
        return False
    workspace, root, held = found
    failure = failure_of(held)
    answered = _answered(session, workspace, failure)
    if answered:
        logger.warning("Dropping the hold on %s: %s", held.branch, answered)
        return release(session, root)
    if comparable_utc(held.due_at) > utcnow() or publish_in_flight(root_id):
        return False
    if failure.source is LandingHoldSource.MERGE_QUEUE and not _is_stopped(session, failure):
        return False  # retried, and running again: its next stop is what counts
    if failure.action is LandingHoldAction.RETRY:
        run_step_again(session, workspace, root, failure)
        return True
    return schedule_repair(root_id)


def _answered(session: Session, workspace: Workspace, failure: LandingFailure) -> str:
    """What has already settled ``failure``; "" while it stands."""
    repo_root = resolve_workspace_root(workspace)
    tip = rev(repo_root, f"refs/heads/{failure.branch}")
    if not tip:
        return "the branch is gone, which is how a tree is abandoned"
    if tip != failure.tip:
        return f"the branch moved to {tip[:12]}, which publishes for itself"
    base = base_branch(workspace)
    if holder(repo_root, tip, base_shas(repo_root, base)):
        return f"{base} holds its work"
    if failure.source is LandingHoldSource.MERGE_QUEUE:
        entry = session.get(MergeQueueEntry, failure.entry_id)
        if entry is None or entry.state in _ENDED or is_superseded(session, entry):
            return "its merge-queue entry ended or was queued again"
    return ""


def _is_stopped(session: Session, failure: LandingFailure) -> bool:
    entry = session.get(MergeQueueEntry, failure.entry_id)
    return entry is not None and entry.state in _STOPPED


def run_step_again(
    session: Session, workspace: Workspace, root: Ticket, failure: LandingFailure
) -> None:
    """Ask the step that failed again. Its own outcome settles or renews the hold."""
    logger.warning(
        "Running the failed %s of %s at %s again",
        failure.source.value,
        failure.branch,
        failure.tip[:12],
    )
    if failure.source is LandingHoldSource.PUBLISH:
        schedule_tree_publish(root.id, workspace.id)
        return
    try:
        retry(session, failure.entry_id)
    except QueueRefusal as exc:
        file_the_card(session, root, failure, f"the queue would not retry it: {exc}")
        release(session, root)


def file_the_card(
    session: Session, root: Ticket, failure: LandingFailure, needs_person: str
) -> None:
    """Put ``failure`` in front of a person, saying what the machine tried first."""
    if failure.source is LandingHoldSource.PUBLISH:
        report_publish_failure(
            session,
            root,
            PublishOutcome(ok=False, branch=failure.branch, tip=failure.tip, detail=failure.detail),
            automatic=needs_person,
        )
        return
    entry = session.get(MergeQueueEntry, failure.entry_id)
    if entry is None:
        logger.warning("No card for %s: its merge-queue entry is gone", failure.branch)
        return
    if entry.stop_reason is MergeQueueStopReason.CONFLICT and not entry.artifact_ref:
        _file_artifact(session, entry, root)
    file_stopped_card(session, entry, entry.stop_reason, automatic=needs_person)


def _file_artifact(session: Session, entry: MergeQueueEntry, root: Ticket) -> None:
    """The conflict ticket a person resolves it through, held back while a turn was owed."""
    artifact = file_conflict_artifact(session, entry, root)
    if artifact is not None and transition(
        session,
        entry,
        entry.state,
        wait=MergeQueueWait.CONFLICT_ARTIFACT_OPEN,
        artifact_ref=artifact.external_id,
    ):
        session.refresh(entry)


def _running(root_id: str) -> bool:
    with _GUARD:
        return root_id in _IN_FLIGHT


def schedule_repair(root_id: str) -> bool:
    """Start the repair turn on its own thread; False when it must wait its turn."""
    if is_draining():
        logger.warning("Not starting a landing repair: %s", refuse_reason())
        return False
    with _GUARD:
        if root_id in _IN_FLIGHT or len(_IN_FLIGHT) >= MAX_CONCURRENT:
            return False
        _IN_FLIGHT.add(root_id)
    try:
        start_in_background(run_repair, (root_id,), name=f"loregarden-landing-repair-{root_id[:8]}")
    except RuntimeError:
        _finished(root_id)
        raise
    return True


def _finished(root_id: str) -> None:
    with _GUARD:
        _IN_FLIGHT.discard(root_id)


def run_repair(root_id: str) -> None:
    """One repair turn on ``root_id``'s held landing, and what follows from it."""
    try:
        with Session(engine) as session:
            found = _load(session, root_id)
            if found is None:
                logger.warning("Landing repair of root %s skipped: its hold is gone", root_id)
                return
            _repair(session, *found)
    except Exception as exc:  # noqa: BLE001 — a thread's crash is held or carded, not lost
        logger.exception("Landing repair of root %s crashed", root_id)
        _report_crash(root_id, exc)
    finally:
        _finished(root_id)


def _repair(session: Session, workspace: Workspace, root: Ticket, held: LandingHold) -> None:
    failure = failure_of(held)
    resolution = merge_base_by_agent(
        session,
        workspace,
        root,
        repo_root=resolve_workspace_root(workspace),
        branch=failure.branch,
        base=base_branch(workspace),
        files=failure.files,
        about=_about(root, failure, base_branch(workspace)),
        failing=failure.failing,
        failing_at=failure.tip,
    )
    if resolution.ok:
        _fixed(session, workspace, root, failure)
        return
    needs_person = hold(session, workspace, root, failure)
    if resolution.unchanged:
        # Asked again even with no turn left: what it corrected outside the code
        # may be the whole fix. A step that fails again files the card itself.
        run_step_again(session, workspace, root, failure)
    elif needs_person:
        file_the_card(session, root, failure, needs_person)


def _fixed(session: Session, workspace: Workspace, root: Ticket, failure: LandingFailure) -> None:
    """The branch took the fix; make sure the landing goes on from it."""
    release(session, root)
    moved = rev(resolve_workspace_root(workspace), f"refs/heads/{failure.branch}") != failure.tip
    if not moved:
        run_step_again(session, workspace, root, failure)
    elif (
        not failure.branch.startswith(INTEGRATION_PREFIX)
        or pending_publish_card(session, root) is not None
    ):
        # The move publishes an integration branch itself (`publish_after_move`),
        # except past a publish card, and never publishes a ticket's own branch.
        schedule_tree_publish(root.id, workspace.id)


def _about(root: Ticket, failure: LandingFailure, base: str) -> str:
    """What the turn is told about the failure it was handed."""
    step = (
        "its publish, which squashes the branch onto the base and runs the land verification"
        if failure.source is LandingHoldSource.PUBLISH
        else "the merge queue, which squashes the branch onto the base and runs CI's required "
        "checks"
    )
    return (
        f"`{failure.branch}` carries the finished work of {root.external_id} ({root.title}) to "
        f"`{base}`. It failed in {step}. Once the branch passes, it is published and queued "
        "again without anyone asking."
    )


def _report_crash(root_id: str, exc: Exception) -> None:
    """Count a crashed turn, so a turn that always crashes reaches a person."""
    try:
        with Session(engine) as session:
            found = _load(session, root_id)
            if found is None:
                logger.warning("The crashed repair of root %s has no hold left to count", root_id)
                return
            workspace, root, held = found
            failure = failure_of(held)
            needs_person = defer(
                session, workspace, root, failure, f"the repair turn crashed: {exc}"
            )
            if needs_person:
                file_the_card(session, root, failure, needs_person)
    except Exception:  # noqa: BLE001 — logged with traceback; the crash above is already logged too
        logger.exception("Could not record the crashed landing repair of root %s", root_id)
