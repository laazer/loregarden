"""Stop a detached agent from a server process that may not have spawned it.

Before 317, a stop reached the agent because the supervising process owned the
pipe: `permission_bridge._check_cancel` polled `cancel_requested_at` and killed
its own child. A detached child in its own session is no longer reachable that
way, and after 470 a run can outlive the process that started it entirely — so
stop would become a flag nobody acts on. That is the failure #170 fixed for
external-harness runs, reintroduced by detachment (471).

Every guard here exists to answer one question: is this pid still the process we
think it is? Signalling a reused pid is worse than failing to stop, and the blast
radius is a process *group*, so a wrong answer takes out a stranger and its
children rather than one stray process.

Three checks, and none is redundant:

1. `liveness(pid, identity)` is ALIVE — the pid is alive and its start-time
   fingerprint matches. Fails closed with no recorded identity, and a `ps` that
   could not answer is never read as either answer (862).
2. `os.getpgid(pid) == pid` — every agent this control plane spawns is a session
   leader (`start_new_session=True` in `cli._spawn_print_process`), so a live pid
   that is *not* its own group leader cannot be one of ours, whatever the
   fingerprint says.
3. The identity is re-read immediately before each signal, to keep the window
   between deciding and signalling as small as it can be made.

That window cannot be closed on POSIX without `pidfd`, which is Linux-only and
this control plane runs on macOS too. What is left is a race between the last
check and the `killpg` a few microseconds later, in which the process would have
to exit *and* its pid be reused *and* the new holder be a session leader. Stated
rather than hidden, because a reader deserves to know the guarantee is "as
narrow as POSIX allows", not "impossible".
"""

from __future__ import annotations

import logging
import os
import signal
import time

from loregarden.models.domain import AgentRun
from loregarden.models.domain.process_enums import DetachedStopOutcome, ProcessState
from loregarden.services.process_identity import identify, liveness

logger = logging.getLogger(__name__)

#: How long SIGTERM gets before SIGKILL. Long enough for a CLI to flush its
#: output and exit cleanly — that output is the run's durable record (468) —
#: short enough that an operator pressing stop sees it happen.
GRACE_SECONDS = 5.0

_POLL_SECONDS = 0.1

#: How long a SIGKILLed group leader gets to leave its pid before the stop is
#: reported failed. SIGKILL cannot be caught; this only covers the kernel reaping it.
_KILL_SETTLE_SECONDS = 2.0


def _is_ours(run: AgentRun) -> bool:
    """Whether this pid is still this run's process, and still one we spawned."""
    if liveness(run.agent_pid, run.agent_pid_identity) is not ProcessState.ALIVE:
        return False
    try:
        return os.getpgid(run.agent_pid) == run.agent_pid
    except (OSError, ProcessLookupError):
        # silent-ok: "no such process" IS this predicate's False answer — the pid
        # is gone, so it is certainly not still ours
        return False


def stop_detached_process(
    run: AgentRun, *, grace_seconds: float = GRACE_SECONDS
) -> DetachedStopOutcome:
    """Signal a detached agent's process group. Never raises.

    Returns what happened rather than a bool: an operator whose stop signalled
    nothing needs to know whether the run had already finished or whether this
    control plane refused to signal something it could not vouch for.
    """
    if run.agent_pid is None:
        return DetachedStopOutcome.ALREADY_GONE
    reading = identify(run.agent_pid)
    if reading.state is ProcessState.GONE:
        # Nothing holds the pid at all. This is the only reading under which
        # "already gone" is true — `liveness` also answers GONE for a live pid
        # whose fingerprint does not match, and reporting *that* as gone would
        # tell an operator the run finished when in fact a stranger holds the
        # number and this run's fate is unknown.
        return DetachedStopOutcome.ALREADY_GONE
    if reading.state is ProcessState.UNKNOWN:
        # `ps` could not answer. Nothing can vouch for the pid, so nothing is
        # signalled — and the run is not reported as finished either (862).
        logger.warning(
            "Refusing to signal pid %s for run %s: could not tell what holds it",
            run.agent_pid,
            run.run_code,
        )
        return DetachedStopOutcome.NOT_OURS
    if not _is_ours(run):
        logger.warning(
            "Refusing to signal pid %s for run %s: it is alive but not this run's process",
            run.agent_pid,
            run.run_code,
        )
        return DetachedStopOutcome.NOT_OURS

    pgid = run.agent_pid
    if not _signal_group(run, pgid, signal.SIGTERM):
        return DetachedStopOutcome.FAILED
    if _gone_within(run, grace_seconds):
        return DetachedStopOutcome.SIGNALLED

    # Still there after the grace period. Re-check ownership rather than
    # assuming it held: the process may have exited and its pid been reused
    # while we waited, which is exactly the case SIGKILL must not hit.
    if not _is_ours(run):
        return DetachedStopOutcome.SIGNALLED
    if not _signal_group(run, pgid, signal.SIGKILL) or not _gone_within(run, _KILL_SETTLE_SECONDS):
        logger.warning(
            "Process group %s for run %s survived SIGKILL; the run is still alive",
            pgid,
            run.run_code,
        )
        return DetachedStopOutcome.FAILED
    return DetachedStopOutcome.SIGNALLED


def _gone_within(run: AgentRun, seconds: float) -> bool:
    """Whether the run's process leaves its pid within ``seconds``."""
    deadline = time.monotonic() + seconds
    while True:
        if liveness(run.agent_pid, run.agent_pid_identity) is ProcessState.GONE:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(_POLL_SECONDS)


def _signal_group(run: AgentRun, pgid: int, sig: signal.Signals) -> bool:
    """Signal the group; False when the signal could not be delivered.

    A process that exited between the check and the signal is the outcome the
    caller wanted, so that is True.
    """
    try:
        os.killpg(pgid, sig)
    except ProcessLookupError:
        return True
    except OSError as exc:
        logger.warning(
            "Could not %s process group %s for run %s: %s", sig.name, pgid, run.run_code, exc
        )
        return False
    return True
