"""Whether a pending chat turn's agent outlived the server that started it.

A chat turn's CLI is a plain child of this server, but nothing kills it when the
server goes down: `./scripts/reload-backend.sh` replaces the process, the child
is reparented, and it keeps making tool calls. The startup reapers
(`fail_interrupted_baxter_chat_turns`, `fail_interrupted_branch_triage_turns`)
used to settle every `pending` row with no liveness test, so a turn that was
still working was shown to the operator as interrupted, and
`loregarden_register_chat_wait` refused for the rest of it with
`no_in_flight_turn` — a push started in that turn became unwatchable
(lg-carry-product-3340).

The direction of the fail-closed is inherited from `process_identity.liveness`
and differs from `run_reattach`'s: a *reaper* must not settle a turn it cannot
prove is dead, so ALIVE and UNKNOWN are both spared. A turn spared on UNKNOWN is
not stranded — `chat_turn_liveness_invariant` asks again every reconcile pass
and settles it once `ps` answers that the pid is gone.

The same refusal had a second cause with nothing to do with a restart: a turn's
run is RUNNING before its CLI exists, so a reaper pass in the seconds before the
pid is recorded read "no pid" as "no process" and settled a turn that was about
to work. `PID_RECORD_WINDOW_SECONDS` spares that window; nothing else about an
absent pid changed.

That window measured the wrong thing. A turn's work outlasts its agent on both
sides, and a read-only one-shot never records a pid at all, so a reaper on the
timer could end a turn this very server was still running, and its reply was
then dropped as late. All five Home turns marked "interrupted by a server
restart" from 2026-12-22 to 12-25 were that, each within 50 ms of starting and
none across a restart. `work_turn_here` records which thread runs a turn, and a
turn with a live thread here is never gone. A QUEUED turn is never gone either:
nothing ran, so nothing was cut off, and `chat_turn_resume.start_queued` starts it.

Sparing a live turn does NOT adopt it: no new server can read the pipes the old
one held, so `run_reattach` deliberately excludes chat-surface runs. What
survives is the row the agent's own MCP calls key on, which is all those calls
need.
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta

from loregarden.models.domain import AgentRun, ProcessState, RunStatus
from loregarden.models.domain.enums import utcnow
from loregarden.services.process_identity import liveness
from sqlmodel import Session

logger = logging.getLogger(__name__)

#: How long a RUNNING turn may hold no recorded pid before it reads as gone.
#: A turn's run goes RUNNING before its CLI is spawned, and the pid lands a
#: second or two later; a reaper pass inside that window read the absent pid as
#: proof of death and settled a turn that was about to start working. Measured:
#: the wake turn of 2026-12-22 19:33:48.395 was failed at .399 and recorded its
#: pid at .50 — 2 s. The window is generous because the cost of over-sparing is
#: only a delayed "interrupted" message (the liveness invariant asks again every
#: reconcile pass), while the cost of under-sparing is a live turn killed.
PID_RECORD_WINDOW_SECONDS = 120


#: The thread of this process running each chat turn, by run id.
_working: dict[str, threading.Thread] = {}
_working_lock = threading.Lock()


def work_turn_here(run_id: str) -> None:
    """Record that this thread runs the turn, before its run is claimed RUNNING.

    Needs no matching release: a thread that ends stops vouching for its turn.
    """
    with _working_lock:
        for ended in [key for key, thread in _working.items() if not thread.is_alive()]:
            del _working[ended]
        _working[run_id] = threading.current_thread()


def turn_is_worked_here(run_id: str) -> bool:
    """Whether a live thread of this process is running the turn."""
    with _working_lock:
        thread = _working.get(run_id)
    return thread is not None and thread.is_alive()


def turn_agent_is_gone(session: Session, run_id: str | None) -> bool:
    """True when this turn's recorded agent process is provably not running.

    A turn a thread here is running, or one still QUEUED, is not. A turn with no
    run reads as gone. So does a run with no recorded pid once it
    is past `PID_RECORD_WINDOW_SECONDS`: that is every turn from before the pid
    was recorded and every read-only one-shot, which really does die with the
    server's thread. Inside that window the absent pid is not evidence — the run
    goes RUNNING before its CLI is spawned.
    """
    if not run_id:
        return True
    run = session.get(AgentRun, run_id)
    if run is None:
        return True
    if run.status is RunStatus.QUEUED or turn_is_worked_here(run.id):
        return False
    if run.agent_pid is None and _inside_the_spawn_window(run):
        logger.warning(
            "Chat run %s has recorded no agent pid yet (started %s); leaving the turn "
            "pending for up to %ss — the chat-turn liveness invariant will ask again",
            run.run_code,
            run.started_at,
            PID_RECORD_WINDOW_SECONDS,
        )
        return False
    state = liveness(run.agent_pid, run.agent_pid_identity)
    if state is ProcessState.UNKNOWN:
        logger.warning(
            "Chat run %s (pid %s): could not tell whether its agent survived the restart; "
            "leaving the turn pending — the chat-turn liveness invariant will ask again",
            run.run_code,
            run.agent_pid,
        )
        return False
    return state is ProcessState.GONE


def _inside_the_spawn_window(run: AgentRun) -> bool:
    """True while this RUNNING run is young enough that its pid may still be coming.

    Only RUNNING: a settled run is not mid-spawn, and a turn from
    before the pid was recorded at all is older than any window.
    """
    if run.status is not RunStatus.RUNNING:
        return False
    began = run.started_at or run.created_at
    if began is None:
        return False
    # Stored naive UTC (`utcnow`); a row a writer just stamped may still be aware.
    return _naive(utcnow()) - _naive(began) < timedelta(seconds=PID_RECORD_WINDOW_SECONDS)


def _naive(moment: datetime) -> datetime:
    return moment.replace(tzinfo=None)
