"""Background CI poll: each workspace's open pull requests, into `CIService.observe`.

One `gh pr list` per workspace per tick (`settings.ci_poll_tick_seconds`).
Each open PR whose branch a ticket publishes is observed. A PR no ticket owns
(one opened by hand from a session branch, say) is not ours to fix — no ticket,
no fix turn — but it is asked once whether GitHub refused to run its checks,
because that answer belongs to the commit and the workspace rather than to a
ticket, and the Pull requests table lists it either way.

Nothing here is silent. Every failure on the tick (a workspace whose PRs could
not be listed, a ticket whose observation raised, the merge queue's own errors,
the server not following main) lands in its `WorkspacePoll.errors`, and
`report_tick_errors` logs each at warning when it starts and again when it
clears. Before that the list was returned to a loop that discarded it, so a
push the queue kept failing, or a landed PR whose ticket it could not close,
was reported nowhere. The loop outlives a bad tick, as the GitHub sync loop does.

**The merge queue between ticks.** An entry whose checks went green waited up
to a whole tick to land (#980: green at 11:37:48, merged 11:39:55), and every
entry behind it paid the same. While a workspace's head entry is testing or
merging, `run_merge_queue_fast_tick` advances that queue every
`merge_queue_fast_poll_seconds`: the head's own PR and checks are read (no
`gh pr list`), so an idle queue costs one database read per tick. The
`workflow_run` webhook advances the queue too (`advance_merge_queue_now`), for
a server GitHub can reach; locally there is rarely a tunnel, so the short poll
is the path that holds. A per-workspace lock keeps two cycles from running one
queue at once; the fast tick skips a workspace whose cycle is already running.

Not started when `ci_enabled` is off, and not in a sandboxed branch server: a
snapshot reopening its stale copies of done tickets would dispatch agents
against work that has already moved on.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from dataclasses import dataclass, field

from loregarden.config import settings
from loregarden.core.periodic import run_every
from loregarden.db.session import engine
from loregarden.models.domain import MergeQueueState, PrListingState, Workspace
from loregarden.services.active_workspaces import active_workspaces
from loregarden.services.awaited_pull_requests import check_awaited_pull_requests
from loregarden.services.ci_checks import list_open_pull_requests
from loregarden.services.ci_service import CIService
from loregarden.services.follow_main import follow_main, is_server_checkout
from loregarden.services.follow_main_status import STUCK_STATES
from loregarden.services.github_pr_listing import GitHubReadError
from loregarden.services.merge_queue import head_entry
from loregarden.services.merge_queue_loop import advance_workspace
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session

logger = logging.getLogger(__name__)


#: Each workspace's errors on its last tick. Most failures stand (a repository
#: `gh` cannot see, a push GitHub keeps refusing) and fail the same way every
#: tick; each is logged when it starts and when it clears, not every two minutes.
_standing_errors: dict[str, frozenset[str]] = {}

#: One merge queue cycle per workspace at a time, whichever loop asked for it.
_queue_locks: dict[str, threading.Lock] = {}
_queue_locks_guard = threading.Lock()

#: A head in one of these is waiting on GitHub, which the fast tick re-reads.
_FAST_POLL_STATES = frozenset({MergeQueueState.TESTING, MergeQueueState.MERGING})


def _queue_lock(workspace_id: str) -> threading.Lock:
    with _queue_locks_guard:
        return _queue_locks.setdefault(workspace_id, threading.Lock())


@dataclass
class WorkspacePoll:
    """One workspace's tick: what was observed, and what failed."""

    slug: str
    observed: list[str] = field(default_factory=list)
    dispatched: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def poll_workspace(session: Session, workspace: Workspace) -> WorkspacePoll:
    """Observe every open PR in ``workspace`` that a ticket publishes.

    A PR no ticket publishes is still asked one question — did GitHub refuse to
    run its failing checks? — because that answer is the Checks column's and the
    inbox card's, neither of which is scoped to a ticket (`observe_commit`).
    """
    poll = WorkspacePoll(slug=workspace.slug)
    repo_root = resolve_workspace_root(workspace)
    if not (repo_root / ".git").exists():
        return poll
    try:
        listing = list_open_pull_requests(repo_root)
    except GitHubReadError as exc:
        poll.errors.append(f"could not list pull requests: {exc}")
        return poll
    if listing.state is not PrListingState.COMPLETE:
        # The PRs that were read are still observed; the ones past the last
        # page are not, and that is reported rather than read as "no more PRs".
        partial = (
            f"GitHub reported more open pull requests after the last page; "
            f"only {len(listing.pull_requests)} were observed"
        )
        poll.errors.append(f"could not list pull requests: {partial}")
    service = CIService(session)
    for pr in listing.pull_requests:
        ticket = service.ticket_for_branch(workspace, pr.branch)
        if ticket is None:
            # Not ours to fix — a fix turn needs a ticket to run in — but a
            # refusal is an account fact about a commit, and the Pull requests
            # table lists this PR. Judged once per commit and recorded by
            # commit, so the Checks column can answer `Never ran` for it without
            # asking GitHub on the request (lg-carry-product-3563).
            try:
                service.observe_commit(workspace, pr)
            except Exception as exc:  # noqa: BLE001 — one PR must not starve the rest
                session.rollback()
                logger.exception(
                    "CI poll for %s: judging unowned PR #%s failed", workspace.slug, pr.number
                )
                poll.errors.append(f"PR #{pr.number} (no ticket): {exc}")
            continue
        try:
            _, outcome = service.observe(ticket, workspace, pr)
        except Exception as exc:  # noqa: BLE001 — one PR must not starve the rest; reported below
            session.rollback()
            logger.exception("CI poll for %s: observing PR #%s failed", workspace.slug, pr.number)
            poll.errors.append(f"PR #{pr.number} ({ticket.external_id}): {exc}")
            continue
        poll.observed.append(ticket.external_id)
        if outcome is not None and outcome.dispatched:
            poll.dispatched.append(ticket.external_id)
    return poll


def run_ci_poll(session: Session) -> list[WorkspacePoll]:
    """One tick: every active workspace, its merge queue, the pull requests its parked
    tickets wait for, then the log-retention prune."""
    polls: list[WorkspacePoll] = []
    for workspace in active_workspaces(session):
        poll = poll_workspace(session, workspace)
        advance_merge_queue_now(session, workspace, poll)
        _check_awaited(session, workspace, poll)
        if is_server_checkout(workspace):
            _follow_main(session, workspace, poll)
        polls.append(poll)
    CIService(session).prune_logs()
    report_tick_errors(polls)
    return polls


def _check_awaited(session: Session, workspace: Workspace, poll: WorkspacePoll) -> None:
    """The pull requests elsewhere that parked tickets wait for (`awaited_pull_requests`)."""
    try:
        check = check_awaited_pull_requests(session, workspace, resolve_workspace_root(workspace))
    except Exception as exc:  # noqa: BLE001 — one workspace's waits must not stop the tick; reported below
        session.rollback()
        logger.exception("Checking awaited pull requests for %s failed", workspace.slug)
        poll.errors.append(f"awaited pull requests: {exc}")
        return
    poll.errors.extend(check.errors)


def report_tick_errors(polls: list[WorkspacePoll]) -> None:
    """Log each workspace's errors at warning when they start and when they clear."""
    for poll in polls:
        current = frozenset(poll.errors)
        before = _standing_errors.get(poll.slug, frozenset())
        for error in sorted(current - before):
            logger.warning("CI poll for %s: %s", poll.slug, error)
        if cleared := before - current:
            logger.warning("CI poll for %s: cleared: %s", poll.slug, "; ".join(sorted(cleared)))
        if current:
            _standing_errors[poll.slug] = current
        else:
            _standing_errors.pop(poll.slug, None)


def advance_merge_queue_now(session: Session, workspace: Workspace, poll: WorkspacePoll) -> None:
    """One merge queue cycle (`merge_queue_loop`), after any already running for it.

    The CI tick calls it after reading the PRs; the webhook, when a run finishes.
    """
    with _queue_lock(workspace.id):
        _run_cycle(session, workspace, poll)


def _run_cycle(session: Session, workspace: Workspace, poll: WorkspacePoll) -> None:
    try:
        cycle = advance_workspace(session, workspace)
    except Exception as exc:  # noqa: BLE001 — one workspace's queue must not starve the rest; reported below
        session.rollback()
        logger.exception("Merge queue for %s: the cycle failed", workspace.slug)
        poll.errors.append(f"merge queue: {exc}")
        return
    poll.errors.extend(f"merge queue: {error}" for error in cycle.errors)


def run_merge_queue_fast_tick(session: Session) -> list[WorkspacePoll]:
    """Advance each queue whose head is testing or merging; the rest wait for the CI tick."""
    polls: list[WorkspacePoll] = []
    for workspace in active_workspaces(session):
        head = head_entry(session, workspace.id)
        if head is None or head.state not in _FAST_POLL_STATES:
            continue
        lock = _queue_lock(workspace.id)
        if not lock.acquire(blocking=False):
            continue  # the CI tick or the webhook is running this queue's cycle now
        poll = WorkspacePoll(slug=workspace.slug)
        try:
            _run_cycle(session, workspace, poll)
        finally:
            lock.release()
        polls.append(poll)
    report_tick_errors(polls)
    return polls


def _follow_main(session: Session, workspace: Workspace, poll: WorkspacePoll) -> None:
    """After the queue: pull what it landed into the server's checkout (`follow_main`)."""
    try:
        status = follow_main(session, workspace)
    except Exception as exc:  # noqa: BLE001 — following main must not stop the tick; reported below
        session.rollback()
        logger.exception("Follow main for %s failed", workspace.slug)
        poll.errors.append(f"follow main: {exc}")
        return
    if status.state in STUCK_STATES:
        poll.errors.append(f"follow main: {status.state.value}: {status.detail}")


def _tick() -> list[WorkspacePoll]:
    with Session(engine) as session:
        return run_ci_poll(session)


def _fast_tick() -> list[WorkspacePoll]:
    with Session(engine) as session:
        return run_merge_queue_fast_tick(session)


def start_ci_poll_loop(tick_seconds: float | None = None) -> asyncio.Task | None:
    """Start the poller, or return None when CI is off or the tick disables it."""
    if tick_seconds is None:
        tick_seconds = settings.ci_poll_tick_seconds
    if not settings.ci_enabled or tick_seconds <= 0:
        logger.warning(
            "CI poll not started (ci_enabled=%s, tick=%s): failing checks on tickets' "
            "pull requests will not be recorded or fixed",
            settings.ci_enabled,
            tick_seconds,
        )
        return None
    return asyncio.create_task(run_every(tick_seconds, _tick, logger=logger, what="CI poll tick"))


def start_merge_queue_fast_loop(tick_seconds: float | None = None) -> asyncio.Task | None:
    """Start the fast merge queue tick, or return None when CI is off or it is disabled."""
    if tick_seconds is None:
        tick_seconds = settings.merge_queue_fast_poll_seconds
    if not settings.ci_enabled or tick_seconds <= 0:
        logger.warning(
            "Merge queue fast tick not started (ci_enabled=%s, tick=%s): a queue entry "
            "whose checks pass waits for the next CI poll tick to land",
            settings.ci_enabled,
            tick_seconds,
        )
        return None
    return asyncio.create_task(
        run_every(tick_seconds, _fast_tick, logger=logger, what="Merge queue fast tick")
    )
