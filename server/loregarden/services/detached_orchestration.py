"""Turning a claimed orchestration run into a supervised detached worker.

Starting an orchestration is a request; running it is not. The builtin branch
of the start used to call `BuiltinOrchestrator(session).execute(...)` inline, so
`POST /mcp` and `POST /api/orchestration/tickets/{id}/start` did not answer
until the *whole pipeline* was over — hours. One worker thread parked per
running orchestration (anyio's default pool is 40), a client timeout that
detached the caller from a run it could no longer name, and a reload that killed
the run mid-turn because no boundary said "the request finished".

So a start claims a run, admits it to a lane, hands the pipeline to a
supervised detached worker, and returns the claim. That sequence existed in
three copies before this module and four by the time the census found them
(`work_admission`, `api/tickets.py`, `queue_dispatch`, `chat_feature_loop`),
each with its own undo — the half that is never exercised. It lives here once:

- `claim_for_start` opens the claim, and
- `start_detached` names it, commits, and hands the pipeline off.

Two rules this module exists to keep:

**It does not import `run_service`.** The background thread is reached through
`services/scheduling.py`, which imports nothing from loregarden. Importing
`run_service` would pull the builtin driver, and therefore most of the
orchestrator, under modules the queue and admission both import — the cycle
`scheduling` was written to keep open.

**The claim stays QUEUED, with `started_at` unset, until the worker adopts it.**
`parallel_queue.LIVE_ORCHESTRATION_STATUSES` already counts QUEUED as holding a
lane, so the board draws a waiting claim as waiting. Stamping it RUNNING at
admission would make a worker that never adopted the claim indistinguishable
from a healthy run.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from loregarden.db import session as db_session_module
from loregarden.models.domain import OrchestrationRun, Ticket
from loregarden.services.drain import DRAIN_REFUSED_REASON, is_draining
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.scheduling import schedule_orchestration
from loregarden.services.start_keys import name_run
from sqlmodel import Session

logger = logging.getLogger(__name__)

#: Built at import, never on first admission: the first request must not pay for
#: the registry, and a `None` registry assembled by whoever admits first is a
#: construction per process that nothing can read before it happens.
_lock = threading.Lock()

#: Engine identity -> {orchestration run id: ticket id}. Keyed by engine because
#: the worker binds its session to whatever `db/session.py` publishes, and a row
#: handed off against an engine the process has since replaced cannot be
#: reported on. A server never replaces it, so this never fires there; the test
#: suite gives every test its own engine, which is what keeps one test's
#: hand-offs out of the next one's snapshot.
_detached: dict[int, dict[str, str]] = {}


def claim_for_start(
    session: Session,
    ticket: Ticket,
    *,
    driver,
    profile_slug: str = "",
    **claim_options: Any,
) -> OrchestrationRun:
    """Open the claim a start is about to hand off, or hand back the live one.

    The other half of `start_detached`, and here rather than at each start site
    so that claim-then-schedule has one home: the undo on a refused hand-off is
    the half nobody exercises, and three copies meant three differently-wrong
    undos. The caller keeps the claim because only it can bind its own slot
    reservation to it, and the external driver claims through here too — it
    adopts the same row instead of opening a second one.
    """
    return OrchestrationCallbackService(session).claim_orchestration_run(
        ticket, driver=driver, profile_slug=profile_slug, **claim_options
    )


def start_detached(
    session: Session,
    ticket: Ticket,
    *,
    claim: OrchestrationRun,
    driver,
    idempotency_key: str = "",
    **run_options: Any,
) -> OrchestrationRun:
    """Hand this claim's pipeline to a detached worker and return the claim.

    Asks the drain itself rather than letting the scheduler decline: while
    draining, `run_service.schedule_orchestration` logs and returns `None` — a
    deliberate quiet refusal, because a queued entry refused during drain must
    keep its place — so a caller that simply called it would answer with a
    QUEUED claim holding a lane nothing will ever adopt, and every start site's
    `except ValueError` would be dead code. Raising here is what reaches those
    abandon paths. Abandoning is left to them: each one already knows which slot
    reservation, entry or response goes with the claim.
    """
    if is_draining():
        raise ValueError(DRAIN_REFUSED_REASON)

    # The key goes on the claim before the hand-off, so a caller whose socket
    # died mid-start finds the run by retrying with the same key rather than
    # re-reading the ticket by hand. A no-op when the claim was opened with it.
    name_run(session, claim, idempotency_key)
    session.commit()

    # Registered before the hand-off, not after: under `InlineSwitch.ORCHESTRATION`
    # the pipeline runs inside the call below and deregisters on its way out, so
    # registering afterwards would re-add a run that had already finished.
    _register(claim.id, ticket.id)
    try:
        schedule_orchestration(ticket.id, driver=driver, **run_options)
    except Exception:
        _forget(claim.id)
        raise
    return claim


def _register(run_id: str, ticket_id: str) -> None:
    with _lock:
        _prune_other_engines()
        _detached.setdefault(_engine_key(), {})[run_id] = ticket_id


def _forget(run_id: str) -> None:
    with _lock:
        for rows in _detached.values():
            rows.pop(run_id, None)


def forget_detached(run_id: str) -> None:
    """Deregister a run. Idempotent, because more than one thing may notice.

    The worker deregisters its own run on the way out; a reaper that finds the
    run already terminal may get there first.
    """
    _forget(run_id)


def forget_detached_for_ticket(ticket_id: str) -> None:
    """Deregister whatever was detached for this ticket — the worker's own exit.

    The worker is handed a ticket id, not a run id: the run it adopts is the
    claim this module registered against that ticket.
    """
    with _lock:
        for rows in _detached.values():
            for run_id in [run_id for run_id, owner in rows.items() if owner == ticket_id]:
                rows.pop(run_id, None)


def detached_snapshot() -> dict[str, Any]:
    """What the detached path is currently holding. Reads; repairs nothing.

    `engine_count` is the instrument the criterion asks for: one engine for the
    whole process, however many runs are detached. It is the engine the next
    hand-off will bind plus the engines the surviving rows are held against —
    and because the read prunes rows bound to an engine this process no longer
    publishes *before* it counts (test isolation: each test has its own engine,
    and a stale row would otherwise leak into the next test's snapshot), that
    sum is 1 by construction for as long as `db/session.py` publishes one
    engine. The number is a statement of that invariant, not a detector for a
    second engine; what moves with load is `pool_checked_out`.

    # ceiling: one engine — this sees only what `db/session.py` publishes at
    # each hand-off; a worker that built an engine inside its own `Session(...)`
    # would not be counted. upgrade: count from SQLAlchemy pool events if a
    # second engine is ever introduced (`db/session.py` assumption 2 says there
    # is one).
    """
    engine = db_session_module.engine
    with _lock:
        _prune_other_engines()
        rows = dict(_detached.get(_engine_key(), {}))
        # Distinct engines the registry is holding rows against, plus the one
        # the next hand-off will bind.
        engines = len({_engine_key()} | set(_detached))
    return {
        "detached_run_ids": sorted(rows),
        # One worker per registered run: the registry *is* the worker count,
        # because a row is written when the pipeline is handed off and removed
        # when that worker leaves.
        "detached_worker_count": len(rows),
        "engine_count": engines,
        "pool_checked_out": engine.pool.checkedout(),
    }


def _engine_key() -> int:
    """Identity of the engine the detached worker binds its session to."""
    return id(db_session_module.engine)


def _prune_other_engines() -> None:
    """Drop rows handed off against an engine this process no longer publishes.

    Caller holds `_lock`.
    """
    current = _engine_key()
    for key in [key for key in _detached if key != current]:
        rows = _detached.pop(key)
        if rows:
            logger.debug("Dropping %d detached row(s) bound to a replaced engine", len(rows))
