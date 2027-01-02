"""Shared active-run lookups: what is in flight for a ticket, and what that means.

The three lookups here differ only in what they count as "in flight", and the
difference is the point — a triage turn is a live CLI but never a stage, so a
caller asking "is anything running" and one asking "will this stage be picked
up" must not share an answer.
"""

from __future__ import annotations

import os
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol

from loregarden.core.driver_presence import driver_is_registered, is_driver_host
from loregarden.models.domain import (
    AgentRun,
    BaxterChatMessage,
    OrchestrationDriver,
    OrchestrationRun,
    OrchestrationRunStatus,
    RunStatus,
    Ticket,
    Workspace,
)
from loregarden.models.domain.git_tables import Worktree, WorktreeState
from loregarden.models.domain.status_groups import IN_PROGRESS_RUN_STATUSES, UNFINISHED_RUN_STATUSES
from loregarden.services import hierarchy_service
from loregarden.services.capacity.capacity_line import orchestration_lease_is_held
from sqlalchemy import or_
from sqlmodel import Session, col, select

#: An orchestration that owns its ticket: claimed (QUEUED) or driving (RUNNING).
ACTIVE_ORCHESTRATION_STATUSES = (OrchestrationRunStatus.QUEUED, OrchestrationRunStatus.RUNNING)

#: Stage key recorded on a ticket triage turn. Not a workflow stage: Baxter is
#: the operator's conversation about a ticket, and no gate waits on it. It is
#: the only conversational channel whose runs carry a ticket_id — Home chat and
#: branch triage are workspace-scoped and have none — so it is the only one a
#: ticket-keyed lookup can see. Canonical here because this module is the lowest
#: one that has to tell conversation apart from work.
TRIAGE_STAGE_KEY = "triage"


class WritingRun(Protocol):
    """What `runs_writing_tree` hands back: four fields off `agent_runs`, not a row.

    The select is narrowed to what the function and its caller read — the whole
    `AgentRun` would drag a 70-column table with `stdout` inline through a
    query the gate issues twice per command — so the result is a SQLAlchemy
    `Row`, not an ORM object. `gate_runner._writers_of` reads `run_code` and
    nothing else; this states that contract rather than claiming an `AgentRun`
    the caller would be wrong to treat as one.
    """

    id: str
    run_code: str
    started_at: datetime | None
    finished_at: datetime | None


def new_run_code() -> str:
    return f"run_{secrets.token_hex(3)}"


def find_active_workspace_chat_run(
    session: Session, workspace_id: str, *, stage_key: str
) -> AgentRun | None:
    """In-flight ticket-less run for a workspace-scoped chat channel.

    ``find_active_run`` keys on a ticket, which Home chat does not have; its
    turns still hold a live CLI against the workspace checkout, so they need
    the same one-at-a-time guard.
    """
    return session.exec(
        select(AgentRun).where(
            col(AgentRun.ticket_id).is_(None),
            AgentRun.workspace_id == workspace_id,
            AgentRun.stage_key == stage_key,
            col(AgentRun.status).in_(IN_PROGRESS_RUN_STATUSES),
        )
    ).first()


def find_active_chat_thread_run(session: Session, chat_session_id: str) -> AgentRun | None:
    """In-flight run of one chat thread: the run its pending assistant row is stamped with."""
    return session.exec(
        select(AgentRun)
        .join(BaxterChatMessage, col(BaxterChatMessage.run_id) == AgentRun.id)
        .where(
            BaxterChatMessage.session_id == chat_session_id,
            col(AgentRun.status).in_(IN_PROGRESS_RUN_STATUSES),
        )
    ).first()


def find_unclaimed_chat_run(
    session: Session, workspace_id: str, *, stage_key: str
) -> AgentRun | None:
    """In-flight run of the channel that no thread's message is stamped with: one
    that died before `_bind_home_turn_run`, which only a workspace-wide Stop reaches."""
    claimed = select(BaxterChatMessage.run_id).where(col(BaxterChatMessage.run_id).is_not(None))
    return session.exec(
        select(AgentRun).where(
            col(AgentRun.ticket_id).is_(None),
            AgentRun.workspace_id == workspace_id,
            AgentRun.stage_key == stage_key,
            col(AgentRun.status).in_(IN_PROGRESS_RUN_STATUSES),
            col(AgentRun.id).not_in(claimed),
        )
    ).first()


def find_blocking_chat_run(
    session: Session, workspace_id: str, *, stage_key: str, chat_session_id: str
) -> AgentRun | None:
    """What stops a new turn in this chat thread: its own in-flight run, or any
    run of the channel not isolated in a worktree.

    Threads run in parallel because an acting turn executes in its thread's own
    worktree. A run with no `worktree_id` is, or may yet be, in the shared
    checkout: a read-only turn, one whose tree could not be cut, or one whose
    tree is not stamped yet. Those still hold the checkout for the workspace.
    """
    own = find_active_chat_thread_run(session, chat_session_id)
    if own is not None:
        return own
    return session.exec(
        select(AgentRun).where(
            col(AgentRun.ticket_id).is_(None),
            AgentRun.workspace_id == workspace_id,
            AgentRun.stage_key == stage_key,
            col(AgentRun.worktree_id).is_(None),
            col(AgentRun.status).in_(IN_PROGRESS_RUN_STATUSES),
        )
    ).first()


def find_active_run(
    session: Session, ticket_id: str, *, only_agent_id: str | None = None
) -> AgentRun | None:
    """Return the first in-flight AgentRun for a ticket, if any.

    "In-flight" means RUNNING or AWAITING_PERMISSION — both hold a live CLI
    subprocess against the workspace's on-disk checkout, which is not
    worktree-isolated on the default execution path. The exception is a
    terminal-handoff run, which has no supervising process — callers that must
    not block on a phantom should reap provably dead ones first via
    ``run_service.fail_stale_handoff_runs``.
    """
    query = select(AgentRun).where(
        AgentRun.ticket_id == ticket_id,
        col(AgentRun.status).in_(IN_PROGRESS_RUN_STATUSES),
    )
    if only_agent_id is not None:
        query = query.where(AgentRun.agent_id == only_agent_id)
    return session.exec(query).first()


def gated_run(
    session: Session,
    ticket_id: str,
    *,
    orchestration_run_id: str | None = None,
    stage_key: str = "",
) -> AgentRun | None:
    """The in-flight run a gate is running FOR — what `excluding_run_id` wants.

    `find_active_run` answers a different question: "is anything in flight for
    this ticket", `.first()` with no ORDER BY, so on a ticket with more than
    one in-flight run it returns an arbitrary row. A transition gate that
    excluded an arbitrary run would count its own caller as a contender,
    discard both guarded attempts and report UNAVAILABLE forever — the wedge
    `runs_writing_tree`'s "the caller passes the run the gate is running for"
    exists to stop. More than one is ordinary, not a corner: parallel review
    lanes, fan-out groups and unreaped AWAITING_PERMISSION handoff runs (the
    phantoms above) gave 3,950 overlapping run pairs across 399 tickets on the
    live database.

    So the run is IDENTIFIED rather than guessed, from what the orchestrator
    already holds: its orchestration run, then the stage being left. Each
    narrowing is applied only while it leaves a candidate, because a caller
    with no orchestration (a land verification, a standalone transition) must
    still get an answer.

    The tiebreak when nothing identifies it is the most recently started
    RUNNING row: a gate runs at the end of the run it belongs to, and a
    phantom left behind by an earlier stage is both older and not RUNNING.
    That is a heuristic and is the LAST resort, not the mechanism — widening
    it to "every run of this ticket" is wrong, because a sibling run reusing
    the ticket's tree genuinely is contention.
    """
    runs = session.exec(
        select(AgentRun).where(
            AgentRun.ticket_id == ticket_id,
            col(AgentRun.status).in_(IN_PROGRESS_RUN_STATUSES),
        )
    ).all()
    for narrowing in (
        lambda run: (
            orchestration_run_id is not None and run.orchestration_run_id == orchestration_run_id
        ),
        lambda run: bool(stage_key) and run.stage_key == stage_key,
    ):
        narrowed = [run for run in runs if narrowing(run)]
        if narrowed:
            runs = narrowed
    return max(runs, key=_gate_run_recency, default=None)


def _gate_run_recency(run: AgentRun) -> tuple[bool, float]:
    """RUNNING before AWAITING_PERMISSION, then most recently started.

    Ranked on a timestamp rather than on the datetime, so a row with no
    `started_at` sorts last without putting a tz-aware sentinel next to
    whatever awareness the driver handed back.
    """
    return (run.status == RunStatus.RUNNING, run.started_at.timestamp() if run.started_at else -1.0)


def runs_writing_tree(
    session: Session,
    *,
    workspace_id: str,
    repo_root: Path,
    since: datetime,
    until: datetime,
    excluding_run_id: str | None = None,
) -> list[WritingRun]:
    """Agent runs that held a live CLI against ``repo_root`` at any point in the window.

    The attribution `gate_tree_guard` needs. A gate fingerprints the worktree
    before and after its command; without this, every change in that window is
    charged to the gate, so an agent writing the same checkout concurrently
    reads as the gate rewriting it. ``find_active_run``'s docstring is where
    the hazard is written down: an in-flight run holds "a live CLI subprocess
    against the workspace's on-disk checkout, which is not worktree-isolated on
    the default execution path".

    An OVERLAP, not a point sample: a run that started and finished entirely
    inside the window wrote the tree just as much as one still going, and
    either end sampled alone misses it.

    ``QUEUED`` never counts — it has no supervisor yet, so nothing of it is
    executing — but every other status does, judged on its window rather than
    on being live now.

    ``excluding_run_id`` is not optional in practice, and nothing works without
    it: a transition gate runs at a stage boundary while that stage's OWN run
    is still in flight, so a query counting every in-flight run in the
    workspace counts the gate's own caller and discards every result it ever
    computes. The caller passes the run the gate is running for.

    Scoped to the tree each run actually writes: its own worktree when it has
    one, and the workspace's shared checkout when it does not.

    Costed by the WINDOW, not by the workspace's history. The gate calls this
    twice per command, so the window narrows the rows in SQL over
    `ix_agent_runs_workspace_started` rather than after every row is loaded,
    only the four columns below are selected off a 70-column table carrying
    `stdout` inline, and `_trees_by_run` therefore binds one parameter per
    OVERLAPPING run — past SQLite's variable limit that was an
    `OperationalError`, which arrives as a gate that can compute no verdict at
    all. `_overlaps` stays the pure statement of the predicate: the `where`
    below must agree with it, and A4.5's five window cases read it through
    here.
    """
    workspace = session.get(Workspace, workspace_id)
    shared = _resolved(Path(workspace.repo_path)) if workspace is not None else None
    target = _resolved(repo_root)
    overlapping = session.exec(
        select(AgentRun.id, AgentRun.run_code, AgentRun.started_at, AgentRun.finished_at).where(
            AgentRun.workspace_id == workspace_id,
            AgentRun.status != RunStatus.QUEUED,
            col(AgentRun.started_at).is_not(None),
            col(AgentRun.started_at) <= until,
            or_(col(AgentRun.finished_at).is_(None), col(AgentRun.finished_at) >= since),
        )
    ).all()
    candidates = [run for run in overlapping if run.id != excluding_run_id]
    trees = _trees_by_run(session, [run.id for run in candidates])
    return [run for run in candidates if (trees.get(run.id) or shared) == target]


def _trees_by_run(session: Session, run_ids: list[str]) -> dict[str, Path]:
    """The tree each run is writing, for the runs that are not in the shared checkout.

    Resolved the way every other reader of this table resolves it, because a
    lookup keyed on `agent_run_id` alone is inert on the live path. That column
    is provenance for whichever run CUT the tree (`git_tables.py:80-85`); the
    REUSE key is `ticket_id`, which is what `worktree_service.active_worktree_for_ticket`
    matches on and therefore what the gate's own `repo_root` resolves through
    (`resolve_ticket_root`). A ticket's stages share one tree, so every run
    after the cutter has no row of its own — on this ticket, 20-odd agent runs
    and exactly one `worktrees` row — and keying on the cutter resolved all of
    them to `workspace.repo_path`: the concurrent writer this guard exists to
    see was invisible at the tree it was writing, and was counted against a
    checkout it was nowhere near.

    So: the ticket's active tree first, then a row the run owns outright (the
    fan-out and parallel-queue runs, which genuinely do), then the caller's
    fallback to the shared checkout. `ACTIVE` and newest-first mirror
    `active_worktree_for_ticket` exactly, so the two cannot answer differently
    about the same ticket.

    Keyed on run ids rather than on `AgentRun` rows, and the ticket side
    reaches the ticket by JOIN rather than by a second pass over the rows: the
    caller selects only the four columns it reads and `ticket_id` is not one of
    them, and binding one parameter per run in the WORKSPACE — rather than per
    run in the window — is what put this past SQLite's variable limit.
    """
    if not run_ids:
        return {}
    by_ticket: dict[str, Path] = {}
    rows = session.exec(
        select(AgentRun.id, Worktree.worktree_path)
        .select_from(Worktree)
        .join(AgentRun, col(AgentRun.ticket_id) == col(Worktree.ticket_id))
        .where(col(AgentRun.id).in_(run_ids))
        .where(Worktree.state == WorktreeState.ACTIVE)
        .order_by(col(Worktree.created_at).desc())
    ).all()
    # Newest first, so the first row for a run wins — the same worktree
    # `active_worktree_for_ticket` would hand back for that run's ticket.
    for run_id, path in rows:
        by_ticket.setdefault(run_id, _resolved(Path(path)))
    own = session.exec(
        select(Worktree.agent_run_id, Worktree.worktree_path).where(
            col(Worktree.agent_run_id).in_(run_ids)
        )
    ).all()
    by_run = {run_id: _resolved(Path(path)) for run_id, path in own}
    return {
        run_id: tree
        for run_id in run_ids
        if (tree := by_ticket.get(run_id) or by_run.get(run_id)) is not None
    }


def _resolved(path: Path) -> Path:
    """Compared as an absolute path, without requiring the directory to exist."""
    return Path(os.path.abspath(str(path)))


def _overlaps(run: AgentRun, *, since: datetime, until: datetime) -> bool:
    """Whether the run held a process at any point between ``since`` and ``until``."""
    started = _as_utc(run.started_at)
    if started is None or started > until:
        return False
    finished = _as_utc(run.finished_at)
    return finished is None or finished >= since


def find_active_stage_run(session: Session, ticket_id: str) -> AgentRun | None:
    """An in-flight run that will actually advance this ticket's workflow.

    Narrower than ``find_active_run`` on purpose, because it answers a different
    question. ``find_active_run`` asks "is a live CLI holding this ticket" — a
    triage turn does, so it counts there, and ``start_triage_run`` uses that to
    keep the chat rail itself one-at-a-time.

    This asks "will anything pick this stage up". A triage turn never will: it
    runs no stage and completes none. Answering that question with the broad
    lookup made a requeue report ``scheduled: true`` and withhold its
    ``start_with`` hint whenever an operator happened to be *talking about* the
    ticket in Baxter — which is exactly when a human requeues one. The ticket
    then sat pending with nothing driving it, and the response said it had been
    picked up.

    Dispatch draws the same line, and used to draw it the other way:
    ``OrchestrationService._reject_if_ticket_busy`` counted a triage turn as
    in-flight and refused the stage, so an open Baxter thread could refuse the
    ticket's own ``begin_external_stage``. That guard is gone; only work blocks
    work.
    """
    return session.exec(
        select(AgentRun).where(
            AgentRun.ticket_id == ticket_id,
            AgentRun.stage_key != TRIAGE_STAGE_KEY,
            col(AgentRun.status).in_(IN_PROGRESS_RUN_STATUSES),
        )
    ).first()


def find_stage_run_beside_chat(session: Session, ticket_id: str) -> AgentRun | None:
    """The in-flight stage run a ticket chat turn would collide with, if any.

    ``find_active_stage_run`` less the runs that chat checked out itself
    (`AgentRun.checked_out_by_run_id`): the chat is the writer behind those, so
    they are not something it could collide with. Every in-flight run counts,
    not only the first, so a chat-held member of a parallel stage cannot hide a
    real agent running beside it.
    """
    return session.exec(
        select(AgentRun).where(
            AgentRun.ticket_id == ticket_id,
            AgentRun.stage_key != TRIAGE_STAGE_KEY,
            col(AgentRun.status).in_(IN_PROGRESS_RUN_STATUSES),
            AgentRun.checked_out_by_run_id == "",
        )
    ).first()


def find_active_orchestration_run(session: Session, ticket_id: str) -> OrchestrationRun | None:
    """The orchestration in flight for this ticket, claimed or executing.

    QUEUED counts. A caller claims its run before handing the work to a
    background thread (see `claim_orchestration_run`), and between those two
    moments the ticket is already spoken for — treating only RUNNING as active
    would let a second start slip into that window.

    Lives here rather than on `OrchestrationCallbackService` because it is a
    plain query, and needing it was the only reason lower modules reached up to
    that service — which is one half of the orchestration/callbacks cycle.
    """
    return session.exec(
        select(OrchestrationRun)
        .where(OrchestrationRun.ticket_id == ticket_id)
        .where(col(OrchestrationRun.status).in_(ACTIVE_ORCHESTRATION_STATUSES))
        .order_by(col(OrchestrationRun.created_at).desc())
    ).first()


#: How a start refused for a live run begins; also how the block it left reads.
ALREADY_RUNNING_PREFIX = "Orchestration already running: "


class OrchestrationAlreadyRunning(ValueError):
    """A start refused because the ticket already has an orchestration executing.

    A ``ValueError`` so every caller that already reports a refused start keeps
    doing so; typed so the one caller that can *wait* for that run instead (a
    parent's child fanout) can tell it from every other refusal.
    """

    def __init__(self, run: OrchestrationRun) -> None:
        super().__init__(f"{ALREADY_RUNNING_PREFIX}{run.run_code}")
        self.run_code = run.run_code


def find_driving_ancestor(session: Session, ticket: Ticket) -> Ticket | None:
    """The nearest ancestor with its own orchestration active, if any.

    An ancestor's drive works through its children (`_orchestrate_incomplete_children`),
    so a ticket under one is that drive's to start. A second dispatcher starting
    it too races the parent to the same start, and the loser's refusal used to
    block the parent for a person (lg-milestone-that-1216, 2026-11-07).
    A cycle stops the walk.
    """
    seen = {ticket.id}
    parent_id = ticket.parent_ticket_id
    while parent_id and parent_id not in seen:
        seen.add(parent_id)
        if find_active_orchestration_run(session, parent_id) is not None:
            return session.get(Ticket, parent_id)
        parent = session.get(Ticket, parent_id)
        parent_id = parent.parent_ticket_id if parent else None
    return None


#: How long an orchestration may go without a single control-plane write before
#: its lane is reclaimable. Renewed by `OrchestrationCallbackService.touch_lease`
#: on every stage start, completion, skip and block — reached by the MCP callbacks,
#: the external harness, and `BuiltinOrchestrator._renew_lease` — so a session doing
#: real work renews many times over; only one that has stopped talking to us expires.
ORCHESTRATION_LEASE = timedelta(minutes=30)


def subtree_orchestration_ids(session: Session, run: OrchestrationRun) -> list[str]:
    """Every orchestration beneath this one, found through its ticket subtree.

    `OrchestrationRun` records no parent run, but the nesting is already in the
    data: the driver picks its children by `Ticket.parent_ticket_id`
    (`_orchestrate_incomplete_children`) and recurses, so the ticket tree *is*
    the orchestration tree. `hierarchy_service.descendants_by_root` walks it one
    query per level and refuses to revisit a node, so a parent cycle — a data
    bug — cannot spin the reconcile thread here.

    No status filter. A child orchestration this very sweep marked FAILED on an
    earlier pass can still have a live, renewing agent run under it (775's
    shape one level down), and filtering it out would reap the parent for
    exactly the reason this function exists.

    The subject run's own id is excluded: run 5 of a ticket is not work
    *beneath* run 4 of it, and counting a ticket's other attempts as nested
    work would let a re-run vouch for the attempt it replaced.
    """
    descendants = hierarchy_service.descendants_by_root(session, [run.ticket_id])[run.ticket_id]
    if not descendants:
        return []
    return list(
        session.exec(
            select(OrchestrationRun.id)
            .where(col(OrchestrationRun.ticket_id).in_([t.id for t in descendants]))
            .where(OrchestrationRun.id != run.id)
        ).all()
    )


def orchestration_lease_expired(
    session: Session, run: OrchestrationRun, *, lease: timedelta = ORCHESTRATION_LEASE
) -> bool:
    """Whether a run has gone quiet for longer than the lease allows.

    An agent run in flight beneath this orchestration is work in flight, and
    outranks the lease outright. The lease is only renewed at stage boundaries —
    start, completion, skip, block — so a single stage that runs longer than the
    lease has no renewal to give. Two agent runs on the day this was written took
    51 and 38 minutes against a 30-minute lease, so judging on the lease alone
    would have freed a lane out from under an agent that was working, and the
    pool would then have admitted past its own limit.

    That is not the activity-inference this lease exists to replace. For a run
    this server drives, a live agent run *is* its liveness; the lease is what
    covers the case with no agent runs at all — an external harness in someone
    else's terminal, which renews by talking to the control plane.

    A run that has never been renewed falls back to when it started, so a row
    written before the lease existed — or a claim whose driver died before it
    did anything — is reclaimable on the first sweep rather than needing a
    backfill.

    "Beneath this orchestration" means its ticket subtree, not just its own
    `orchestration_run_id`. A parent with child tickets runs no stages of its
    own: its driver blocks inside each child's `execute()` and renews nothing
    while it waits, so its work *is* its children's agent runs. Scoped to the
    run's own id, this predicate read a healthy parent waiting on a healthy
    child as a dead one and reaped it mid-run, lane and all — orch_2b5b48,
    2026-09-21, whose nested child's verifier was renewing at the time. The
    scope is descendant *orchestration* ids and never descendant ticket ids:
    a ticket-id scope would let a Baxter triage turn on a child ticket (see
    `TRIAGE_STAGE_KEY`) vouch for a driver that is genuinely gone.
    """
    orchestration_ids = [run.id, *subtree_orchestration_ids(session, run)]
    live_agent_run = session.exec(
        select(AgentRun.id)
        .where(col(AgentRun.orchestration_run_id).in_(orchestration_ids))
        .where(col(AgentRun.status).in_(UNFINISHED_RUN_STATUSES))
    ).first()
    if live_agent_run:
        return False

    stamp = _latest_activity(session, run, orchestration_ids)
    if stamp is None:
        return False
    return datetime.now(timezone.utc) - stamp > lease


def _latest_activity(
    session: Session, run: OrchestrationRun, orchestration_ids: list[str]
) -> datetime | None:
    """The most recent moment this orchestration is known to have been alive.

    The lease stamp alone answers for the driver's own writes. A child agent
    run that finished seconds ago answers for the handoff *between* stages: the
    in-flight veto above lapses the instant the last agent of a stage exits, and
    the gate evaluation and next dispatch that follow take seconds during which
    nothing holds the run up. A sweep landing in that window kills a healthy
    orchestration mid-stride — which is how orch_749069 died 345ms after its
    last reviewer passed, with every stage green. A just-finished child is
    activity, so it counts as one.

    Reads the same `orchestration_ids` the in-flight veto was scoped by, rather
    than recomputing them, so the two halves of the predicate cannot drift. The
    window they cover is the same one level down: a parent dispatches every
    runnable child inside one call and renews only at the top of its outer
    loop, so between child A finishing and child B's first run starting there
    is no in-flight descendant run and no parent renewal either.

    **Not for an external-harness orchestration.** That window is a dispatch this
    server is about to make, and there is no next dispatch coming for a harness:
    its child finished because the lapse sweep or a Stop press ended it, and the
    thing that would have asked for the next stage is the thing that stopped. The
    credit there re-armed the lease the sweep was letting expire, so settling the
    AgentRun held the lane for a further ORCHESTRATION_LEASE *after* the act meant
    to free it — measured 15:10:13 → 15:36:25 on 2026-12-24, with four tickets
    queued behind it. Narrowed to the driver rather than removed: without the
    credit at all, orch_749069 dies again 345ms after its last reviewer passes
    with every stage green.
    """
    if run.external_harness is not None:
        return _as_utc(run.last_seen_at or run.started_at or run.created_at)

    latest_child_finish = session.exec(
        select(AgentRun.finished_at)
        .where(col(AgentRun.orchestration_run_id).in_(orchestration_ids))
        .where(col(AgentRun.finished_at).is_not(None))
        .order_by(col(AgentRun.finished_at).desc())
        .limit(1)
    ).first()
    # Once a child has finished, the occupancy clock starts at that finish.
    # A later `last_seen_at` is often a leftover stamp from `touch_lease` or a
    # keep-alive that already stopped; only a hold still running in this
    # process, on this run or a descendant that shares the slot, is live.
    # The between-stage window is the lease from finished_at.
    if latest_child_finish is not None:
        # Nested children occupy no slot of their own. A land-verification
        # keep-alive or gate-capacity wait holds the descendant id, so the
        # occupying ancestor must treat any hold in this subtree as live.
        if any(orchestration_lease_is_held(oid) for oid in orchestration_ids):
            return datetime.now(timezone.utc)
        return _as_utc(latest_child_finish)
    return _as_utc(run.last_seen_at or run.started_at or run.created_at)


def _as_utc(stamp: datetime | None) -> datetime | None:
    """Naive timestamps are stored as UTC; compare them as such."""
    if stamp is None:
        return None
    return stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=timezone.utc)


#: How long after its last agent finished a builtin orchestration must stay
#: silent before its driver is judged gone. A live driver renews the moment a
#: stage's work returns (`_settle_finished_stage`), so this only waits out one
#: that is about to. Far shorter than `ORCHESTRATION_LEASE`, which it sits in
#: front of and never replaces: a harness renews by talking to the control
#: plane and has no driver thread of ours to look for.
DRIVER_GRACE = timedelta(minutes=2)


def quiet_since(session: Session, run: OrchestrationRun) -> datetime | None:
    """The most recent moment this orchestration is known to have been alive.

    The public read of what the lease is measured from, for a caller that has
    to *date* a judgement rather than make one — the orphan invariant's
    `entered_at`, which a person reads as "how long has it been so".
    """
    return _latest_activity(session, run, [run.id, *subtree_orchestration_ids(session, run)])


def builtin_driver_absent(session: Session, run: OrchestrationRun) -> bool:
    """Whether a builtin orchestration is RUNNING with no driver thread behind it.

    The one shared answer to "does this builtin orchestration still have a
    driver", asked by `orphaned_orchestrations._driverless` and by
    `slot_occupancy.orchestration_holds_slot` so the two cannot drift apart.
    It sits in FRONT of `orchestration_lease_expired` and never inside it:
    the 30-minute lease stays exactly as it is for an external harness, which
    has no thread of ours to look for (lg-carry-product-3507 rests on it).

    Every clause excludes a state that is alive, and each has cost a run here:

    * this process hosts no builtin drivers — then its registry is silent about
      every run and says nothing about any of them. `reconcile_slots` is
      reached from `QueueAdmissionService.reserve_orchestration`, so a
      `loregarden_start_orchestration` from `loregarden-cli.sh mcp call` or
      from the stdio MCP server runs this predicate in a process that drives
      nothing; without this clause each would free the lane of any builtin run
      quiet for two minutes while its driver worked in the server. First,
      because every clause below reads "absent" out of that same silence;
    * not a non-harness builtin — nothing of ours drives it, so its absence
      from the registry means nothing;
    * not RUNNING — a QUEUED claim is waiting for a lane and its driver has not
      entered `execute` yet, so the registry is silent about it by design;
    * cancel requested — a person's decision, not an orphan;
    * a driver registered for this run id — the fact, which outranks every
      clock below. A capacity waiter that gave its lane back can be quiet for
      hours by design (lg-carry-product-3560) and is spared by this alone;
    * inside its own adoption window — the row goes RUNNING a few statements
      before `execute` can register it (`orchestration_callbacks`), and the
      quiet clock reads from the latest *child* finish, which on a continuation
      is already old the instant it starts. Without this, the continuation the
      orphan repair queues is reaped by the next sweep, forever;
    * quiet for less than the grace, or with an agent run in flight beneath it,
      which `orchestration_lease_expired` answers.
    """
    if not is_driver_host():
        return False
    if run.driver is not OrchestrationDriver.BUILTIN_AUTOPILOT or run.external_harness:
        return False
    if run.status is not OrchestrationRunStatus.RUNNING:
        return False
    if run.cancel_requested_at is not None:
        return False
    if driver_is_registered(run.id):
        return False
    adopted = _as_utc(run.started_at or run.created_at)
    if adopted is not None and datetime.now(timezone.utc) - adopted <= DRIVER_GRACE:
        return False
    return orchestration_lease_expired(session, run, lease=DRIVER_GRACE)
