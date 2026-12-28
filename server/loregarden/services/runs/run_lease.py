"""A lease an agent run has to renew, so `RUNNING` can be disproved.

`RunStatus.RUNNING` was never evidence that anything was running. A run is
committed `RUNNING` before its subprocess exists, and if the supervising thread
dies the row reads `RUNNING` forever with nothing left to notice. Because the
status could not be disproved, `fail_interrupted_runs` never tried: it fails
*every* in-flight run with no liveness test, which is sound only at startup,
where "in flight" is provably a lie. That is why the whole reconciliation layer
was startup-only.

**Renewal, not inferred activity.** PR #159 was closed for inferring liveness
from observed `agent_runs` activity — an externally-harnessed stage produces
none, so a live external run looked dead. Inferring liveness from activity is
still trusting a claim. This asks instead whether the thing that owns the run
has said so.

**Every kind now has a renewer, so no kind is exempt.** An externally-harnessed
run used to read as alive forever, because nothing here renewed it: the lease
asked who was supervising, and the answer for a harness in someone else's
terminal is nobody. That exemption made `RUNNING` undisprovable and cost
run_a4eeaf's execution slot 17.6 hours with four tickets queued behind it
(lg-carry-product-3507). Its renewer is now the harness's own run-attributed MCP
calls, stamped at the single dispatch choke point by
`renew_external_harness_lease`, and judged against `EXTERNAL_HARNESS_LEASE`
rather than the supervised kind's ten minutes — two hours, clear of the 29.2
minute p90 over 446 settled external-harness runs, because the signal is sparse
(0 to 5 calls in a stage) and a false reap discards real work.

**Renewed from the supervising thread, not from inside an adapter.** The obvious
place is each adapter's read loop, and it is the wrong one: there are three
execution paths (the CLI subprocess loop, the permission bridge's loop, and the
LM Studio HTTP runner), and a kind that renews in two of them is a kind whose
runs get killed on the third. The renewer here wraps `executor.execute` instead,
so it measures exactly what the lease is supposed to mean — the thread
supervising this run is still alive — for every adapter that exists now or later.

**Renewed while the run waits for capacity, too.** A run is committed `RUNNING`
before it queues for its host and docker leases, and that wait may last
`agent_run_capacity_wait_seconds` (30 minutes) — three times the lease. Renewing
only once capacity was granted let the sweep reap a run that was waiting its
turn, and the waiting thread then launched the agent on the settled row anyway
(run_f4bf51, 2026-11-03: 23 minutes in line, reaped at 10, a CLI spawned at 23).
`supervised` is the one shape for both: renew, then wait, then check the run is
still in flight before anything executes it.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager
from datetime import datetime, timedelta, timezone

from loregarden.core.process_liveness import pid_alive
from loregarden.db.session import engine
from loregarden.models.domain import AgentRun, ProcessState
from loregarden.models.domain.status_groups import IN_PROGRESS_RUN_STATUSES, UNFINISHED_RUN_STATUSES
from loregarden.services.capacity.capacity_errors import CapacityWaitStopped
from loregarden.services.process_identity import liveness
from loregarden.services.runs.run_resolution import resolve_run_ref
from sqlmodel import Session

logger = logging.getLogger(__name__)

#: How long a run may go unrenewed before its row stops counting as evidence.
#: Generous against the renewal interval below: a missed window costs a delay,
#: a false expiry kills work an agent is still doing.
AGENT_RUN_LEASE = timedelta(minutes=10)

#: How long an EXTERNALLY-HARNESSED run may go without a run-attributed MCP call
#: before its row stops counting as evidence. Two hours rather than the ten
#: minutes above, for a signal that is sparse rather than periodic: a harness
#: makes 0 to 5 run-attributed calls in a stage, and the measured distribution
#: over 446 settled external-harness runs is a 6.3 minute median and a 29.2
#: minute p90, so two hours reaps 0.9% of runs that would have come back — and
#: those meet `run_finality`'s existing late-completion refusal rather than
#: silent loss. Ten minutes here would be lg-workflow-integrity-625 again, which
#: killed four review runs mid-analysis.
#:
#: Coupled to copy: `run_service.EXTERNAL_LEASE_LAPSED_MESSAGE` hardcodes
#: "after 2h", and the two change together or the sentence lies
#: (`test_the_external_lease_is_two_hours_because_the_copy_says_so`).
EXTERNAL_HARNESS_LEASE = timedelta(hours=2)

#: How often the supervising thread stamps the lease while a run executes.
#: Five renewals per lease window: a missed one or two still never expires a
#: live run, and each renewal is a SQLite write lock per running agent (it was
#: every 30s, twenty per window).
RENEWAL_INTERVAL_SECONDS = 120.0


def run_has_local_supervisor(run: AgentRun) -> bool:
    """Whether a thread in this process is the thing working on `run`.

    Named for what it answers rather than for the exemption it used to justify.
    As `run_has_renewer` it read "this kind has nothing that renews its lease",
    and `agent_run_lease_expired` consulted it to spare the kind outright — the
    exemption lg-carry-product-3507 removed. Every kind has a renewer now (an
    externally-harnessed run's is its run-attributed MCP calls), so the question
    this body actually asks is the one its four remaining callers always wanted:
    is the work happening *here*, under a thread this process owns?

    They each read it for that, and each fails in its own direction on the
    answer — `drain` waits on it, `self_improve_restart` declines to reap on it,
    `stage_retry_budget` takes it as live dispatch evidence,
    `capacity/docker_reaper` keeps a container lease on it — so the body is
    unchanged and only the name moved. No alias: an alias would leave the
    question the exemption was written from still askable under its old name.
    """
    return run.external_harness is None


def lease_for(run: AgentRun) -> timedelta:
    """How long this run's kind may go unrenewed before its row stops counting.

    One function rather than a conditional at each call site, because the two
    leases are not interchangeable and a caller that picks the wrong one either
    reaps live work (625: ten minutes against a stage that takes hours) or holds
    a lane for hours (3507: no lease at all).
    """
    return EXTERNAL_HARNESS_LEASE if run.external_harness is not None else AGENT_RUN_LEASE


def agent_run_lease_expired(
    session: Session, run: AgentRun, *, lease: timedelta | None = None
) -> bool:
    """Whether this run has stopped being evidence that anything is running.

    Two decisive signals, in order:

    - **A recorded pid that is gone.** A terminal handoff stamps the shell pid
      it was pasted into; a pid that no longer exists settles the question
      outright, with no waiting.
    - **An expired lease**, against its own kind's lease (`lease_for`, unless the
      caller names one). A run that has never been renewed falls back to when it
      started, so a row written before the lease existed — and every one of the
      446 external-harness rows carrying a NULL `last_seen_at` — is judged
      rather than needing a backfill.

    Anything else reads as alive: a finished run is not this function's
    business.

    **No kind is exempt.** There used to be a third arm here, sparing any run
    `run_has_renewer` answered False for, which was every externally-harnessed
    run. It made `RunStatus.RUNNING` undisprovable for the one kind this process
    cannot see, and `settle_expired_agent_runs` therefore skipped the rows that
    hold lanes. `test_every_run_kind_that_can_be_in_flight_is_judgeable`
    enumerates `ExternalHarness` so that a harness added later fails rather than
    inheriting an exemption nobody wrote down.
    """
    if run.status not in IN_PROGRESS_RUN_STATUSES:
        return False

    if run.handoff_pid is not None:
        return not pid_alive(run.handoff_pid)

    # A recorded agent process that is verifiably still the same process is
    # alive whatever the lease says: a missed beat is a delay, and reaping a
    # run whose CLI is mid-answer costs the whole turn. Identity, not a bare
    # pid, so a reused pid cannot vouch for a run it never belonged to. A `ps`
    # that could not answer vouches for nothing: the lease decides (862).
    if liveness(run.agent_pid, run.agent_pid_identity) is ProcessState.ALIVE:
        return False

    stamp = run.last_seen_at or run.started_at or run.created_at
    if stamp is None:
        return False
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - stamp > (lease if lease is not None else lease_for(run))


def run_is_locally_supervised(run: AgentRun) -> bool:
    """Whether THIS process can see something working on this run.

    The third liveness policy in the codebase, and the one that used to be an
    inline clause in `drain.in_flight_runs` while its two siblings were named
    functions. Three policies is correct — the fail direction genuinely differs
    by purpose — but only two of them said so where a reader would look.

    FAILS OPEN, and that is the whole difference. `agent_run_lease_expired` fails
    CLOSED: a run it cannot judge reads as alive, because a reaper that guesses
    wrong kills work an agent is still doing. This one fails OPEN: a run it
    cannot judge is not waited on, because a drain that guesses wrong hangs a
    shutdown. Neither direction is safer in general; each is safer for its
    caller.

    It asks no lease question at all, which is the concrete consequence worth
    knowing: a CLI-kind run left RUNNING by an earlier crashed boot has a
    renewer and no pid, so this counts it and it can spend the whole drain
    window, where `stage_retry_budget._is_live_dispatch_evidence` would call it
    dead. Waiting on a run that has already stopped costs a slow shutdown; not
    waiting on one still working loses its output.

    The pid is asked separately from the renewer rather than folded into an
    `external_harness is not None` exclusion, because a recorded pid settles the
    question whatever the run's kind — that exclusion would drop the one external
    run whose process this machine can actually see. `pid_alive` rather than
    `handoff_pid is not None` for the same reason in reverse: a pid that is gone
    is the strongest evidence there is that nothing is running.
    """
    return run_has_local_supervisor(run) or (
        run.handoff_pid is not None and pid_alive(run.handoff_pid)
    )


def renew_agent_run_lease(run_id: str) -> None:
    """Stamp one run as still supervised.

    Its own short-lived session, for the reason `cancel_requested` uses one: the
    session driving the run may sit in a transaction old enough that its writes
    are not what a reader on another connection would see.
    """
    try:
        with Session(engine) as session:
            run = session.get(AgentRun, run_id)
            if run is None or run.status not in UNFINISHED_RUN_STATUSES:
                return
            run.last_seen_at = datetime.now(timezone.utc)
            session.add(run)
            session.commit()
    except Exception:  # noqa: BLE001 — a missed renewal is a delay, not a failure
        logger.warning("Could not renew lease for run %s", run_id, exc_info=True)


def _call_owns_run(session: Session, transport_run: str, agent_run_id: str) -> bool:
    """Whether a caller carrying `transport_run` may renew `agent_run_id`.

    Both sides are resolved before they are compared: one reference is a header
    loregarden wrote (often the UUID) and the other is what an agent typed (often
    the `run_...` code), so string equality refuses a run naming itself. A blank
    header is an absent header — a proxy that sends `X-Loregarden-Run:` with
    nothing after it must not stop a harness renewing — while a header that names
    something unresolvable is a claim that cannot be checked, and fails closed.
    """
    claimed = transport_run.strip()
    if not claimed:
        return True
    try:
        caller = resolve_run_ref(session, claimed)
    except Exception as exc:  # noqa: BLE001 — an unresolvable claim renews nothing
        # Worth a line: a transport run id loregarden did not issue means either
        # a proxy mangled the header or something is claiming a run it has not
        # got, and the refusal below is otherwise invisible.
        logger.warning("Transport run %s does not resolve, so it renews nothing: %s", claimed, exc)
        return False
    return caller.agent_run_id == agent_run_id


def renew_external_harness_lease(
    session: Session, named_run: str, *, transport_run: str = ""
) -> None:
    """Stamp the external-harness run a tool call named as still reporting.

    The renewer the exemption was missing. A harness in someone else's terminal
    has no thread here to run `lease_renewal`, so what vouches for it is the
    thing it does do: talk to this control plane about its own run. Called once,
    from `mcp.tools.execute_tool`, which is the single point every transport's
    `tools/call` passes through — the stdio server, the HTTP `/mcp` endpoint and
    the in-process CLI alike. Renewing inside individual handlers instead would
    cover the two stage-boundary tools and nothing in between, and the whole
    measured signal is in between: artifacts, evidence, checkpoints, the handoff.

    Three things deliberately do not renew, each because a measured run shows it
    vouching for an abandoned stage:

    - **A call naming no run.** The harness that stranded run_a4eeaf kept making
      calls from MCP session `mcp-session:7ec0f9f2` for fourteen hours after it
      abandoned the stage. A session-keyed lease never lapses.
    - **A call naming a settled run.** Reviving a terminal row makes a reaped run
      vouch for its own orchestration again, and the row is what an operator
      reads to find out what stopped it.
    - **A call naming a supervised run.** That kind's liveness is its supervising
      thread, renewed every 120 seconds by `supervised`. Stamping it from a tool
      call is exactly the activity inference PR #159 was closed for, re-entering
      through the tool path: an agent that keeps talking would renew a run whose
      thread has died.

    And one thing only this run may do, which is renew it. `named_run` is the
    caller's own word for which run is reporting; `transport_run` is the run id
    loregarden itself issued to the caller — the `X-Loregarden-Run` header on
    the HTTP endpoint, `LOREGARDEN_MCP_RUN_ID` on the stdio server, written only
    by loregarden's own invocation builders. So a call that carries one is a
    call from a run loregarden dispatched, and it may renew that run and no
    other; without that condition any local caller holds a foreign lane open for
    another two hours per call, which is the stranded lane this module exists to
    end, reached back through the write that ended it.

    A call carrying no transport run renews as before, because that is every
    external-harness call: nothing gives a harness that header, and those calls
    are the whole of the measured signal. The condition is therefore "no
    transport run OR it names this run" rather than "no transport run" — if a
    harness transport ever starts sending the header, its own calls must keep
    renewing. A transport run that is present and does NOT resolve is a claim
    this cannot check, so it stamps nothing: treating it as an absent header
    would hand the lane back to any caller willing to send a header naming
    nothing.

    Never raises, and never replaces the tool's own error. A `run_id` this cannot
    resolve is the called tool's to refuse, in its own words.
    """
    if not named_run:
        return
    try:
        ref = resolve_run_ref(session, named_run)
        # An orchestration ref names no single run, so there is nothing to stamp:
        # the lease belongs to the member, and crediting every member of a
        # parallel stage from one call would let one live lane vouch for its
        # abandoned siblings.
        if ref.agent_run_id is None:
            return
        if not _call_owns_run(session, transport_run, ref.agent_run_id):
            return
        run = session.get(AgentRun, ref.agent_run_id)
        if run is None or run.external_harness is None:
            return
        if run.status not in UNFINISHED_RUN_STATUSES:
            return
        run.last_seen_at = datetime.now(timezone.utc)
        session.add(run)
        session.commit()
    except Exception:  # noqa: BLE001 — a missed renewal is a delay, not a failure
        logger.warning("Could not renew external-harness lease from %s", named_run, exc_info=True)


@contextmanager
def lease_renewal(
    run_id: str, *, interval_seconds: float = RENEWAL_INTERVAL_SECONDS
) -> Iterator[None]:
    """Renew `run_id`'s lease for as long as the body is executing.

    A daemon thread, so a supervising process that dies takes the renewal with
    it — which is the whole point. Nothing here can fail the run: the renewer
    stamps a column and is not part of the work.
    """
    stop = threading.Event()

    def _beat() -> None:
        renew_agent_run_lease(run_id)
        while not stop.wait(interval_seconds):
            renew_agent_run_lease(run_id)

    thread = threading.Thread(target=_beat, name=f"lease-{run_id[:8]}", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=5)


class RunSettledBeforeStart(RuntimeError):
    """A run was settled while it waited to start, so nothing may execute it."""


class RunStoppedBeforeStart(RuntimeError):
    """An operator stopped a run while it waited to start, so nothing may execute it.

    Unlike `RunSettledBeforeStart` the row is still in flight: no agent ran, so
    no executor will settle it. The caller settles it CANCELLED, which this
    module cannot do itself (`OrchestrationService` already imports it).
    """


def ensure_still_in_flight(run_id: str) -> None:
    """Raise unless `run_id` is still in flight and nobody has asked it to stop.

    Its own short-lived session, like `renew_agent_run_lease`: whatever settled
    the run (a cancel, its orchestration ending) wrote on another connection,
    and the session driving the run may not see it yet.

    A stop that lands as capacity is granted is caught here rather than by the
    agent's own cancel poll, which would spawn the agent only to kill it.
    """
    with Session(engine) as session:
        run = session.get(AgentRun, run_id)
        status = run.status if run is not None else None
        stop_asked = run is not None and run.cancel_requested_at is not None
    if status in UNFINISHED_RUN_STATUSES and stop_asked:
        raise RunStoppedBeforeStart(
            f"Run {run_id} was stopped while it waited for capacity; no agent was started."
        )
    if status in UNFINISHED_RUN_STATUSES:
        return
    raise RunSettledBeforeStart(
        f"Run {run_id} was {status.value if status else 'deleted'} while it waited for "
        "capacity; not starting its agent on a settled run."
    )


@contextmanager
def supervised(run_id: str, capacity: AbstractContextManager[object]) -> Iterator[None]:
    """Renew `run_id`'s lease, hold `capacity`, and refuse a run settled meanwhile.

    The order is the point. The renewal wraps the capacity wait because the
    thread waiting is the run's supervisor and is alive; the in-flight check
    follows the wait because the run can be settled during it, and an agent
    spawned on a settled row works for nobody.

    Raises `RunStoppedBeforeStart` when the run was stopped in line or as its
    grant landed; the caller settles it.
    """
    with lease_renewal(run_id), ExitStack() as held:
        try:
            held.enter_context(capacity)
        except CapacityWaitStopped as exc:
            raise RunStoppedBeforeStart(str(exc)) from exc
        ensure_still_in_flight(run_id)
        yield
