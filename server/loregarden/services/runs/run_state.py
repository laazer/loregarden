"""The one place `agent_runs.status` moves, and the table it moves by.

Eleven modules set a run's status, five of them by assigning `run.status`
themselves, the rest through `run_failure.set_run_status`, which stamped the
failure kind but checked nothing, and `run_finality.claim_completion`, whose
compare-and-swap refused a second verdict but allowed any unfinished status to
take any other. A chat turn's starter set ``running`` on a row whatever it
held, so a turn cancelled before its background task ran was started anyway
and then settled over its cancel. This module is the `worktree_state` /
`approval_state` shape applied to agent runs: a table, one function that checks
a move against it and stamps the fields that move with it, a compare-and-swap
for a writer racing another process, a typed refusal, and
`test_run_state.py::test_no_module_writes_run_status_directly` forbidding a
write anywhere else.

**The table, and the evidence for each entry** (read off origin/main at
f3cfd1a16, and the live database read-only on 2026-12-12: 7719 ``succeeded``,
763 ``failed``, 57 ``cancelled``, 2 ``running``; no ``queued`` or
``awaiting_permission`` at rest. Every terminal row has `finished_at`, every
``failed`` row a `failure_kind` and no other row one; the 16 failed rows with
no `started_at` are turns failed before they started, the ``queued ->
failed`` edge. 61 rows whose `AgentRunCompleted` event disagrees with their
status are the double completions `run_finality` stopped on 2026-11-03, none
since, and already reported by its invariant):

=======================  =======================  ===============================================
from                     to                       writer (evidence)
=======================  =======================  ===============================================
(insert)                 ``queued``               The chat turns, which exist before they start so
                                                  their approvals have a parent: ticket triage
                                                  (`triage_run_service`), branch triage
                                                  (`branch_triage_run_service`), Home chat
                                                  (`baxter_chat_run_service`).
(insert)                 ``running``              A stage run (`orchestration_run_start`), an
                                                  integration merge turn, a stage ask
                                                  (`stages/stage_ask`), an agent turn
                                                  (`agent_turn_runner`).
``queued``               ``running``              Each chat turn's background starter.
``queued``               ``failed``               `fail_run_in_place` (the triage orphan reaper);
                                                  `complete_run` (a dispatch that failed before
                                                  its run started).
``queued``               ``cancelled``            `run_cancellation.request_cancel` settles a
                                                  never-started row through `complete_run`.
``running``              ``awaiting_permission``  `bridge_cards._file_waiting_card`.
``awaiting_permission``  ``running``              `permission_bridge._resume_after_approval`.
``running`` or           ``succeeded``,           `OrchestrationService.complete_run` (every stage
``awaiting_permission``  ``failed``,              executor, the lease and boot reapers, the stop
                         ``cancelled``            sweep, the handoff settle, the external harness);
                                                  `run_resupervise._complete`; the chat settles;
                                                  the merge turn; the stage ask. The bridge's
                                                  rejection and scope denial report ``failed``
                                                  to these rather than write it.
=======================  =======================  ===============================================

What the table refuses:

- **Anything out of a final status**, including a self-edge. A verdict has
  been read: by the stage it routed, by the completion event, by a person on
  the run page. `run_finality` already refused a second verdict at
  `complete_run`; the chat settles and the bridge wrote theirs unguarded.
- **``queued -> succeeded``** and **``queued -> awaiting_permission``**. A run
  succeeds by running; nothing marks a queued row succeeded, and no live
  succeeded row lacks `started_at`. A permission card is filed by a live CLI.
- **Every self-edge.** No writer means one: a starter that finds its run
  already ``running`` has lost a race, and saying so is the point.

So ``queued``, ``running`` and ``awaiting_permission`` are the unfinished
statuses (`UNFINISHED_RUN_STATUSES`), and ``succeeded``, ``failed`` and
``cancelled`` are terminal (`TERMINAL_RUN_STATUSES`); a test holds the two
groups and the table to each other.

**Dependent fields.** A ``failed`` run carries the `failure_kind` its writer
names, or the one its failure text supports (`run_failure.classify_run_failure`);
any other status clears it, so a row never reads as succeeded and failed of
something. A final status closes the run's waiting approval cards in the same
transaction (`run_approvals`): no process is left to read their answer. A
final status stamps `finished_at`, and ``running`` stamps `started_at`, when
the writer has not: writers that stamp their own keep doing so.

**Prior art.** django-fsm (`django-commons/django-fsm-2`,
`django_fsm/__init__.py` at ddb3385f) checks ``source -> target`` in
`change_state` and raises `TransitionNotAllowed`; that is `transition`. Its
``protected`` descriptor, which refuses a direct assignment at runtime, is
replaced by the source scan, as for tickets, worktrees, merge-queue entries and
approvals, because a descriptor would still miss `update(AgentRun)` and raw
SQL. Its `ConcurrentTransitionMixin` guards the UPDATE on the state the
instance was loaded in; `claim` guards it on the state it reads just before,
because the racing writers here (a reaper and the executor) do not share a
loaded instance, and an instance's status may be stale by the time it is
completed.
"""

from __future__ import annotations

import logging

from loregarden.agents.usage_absent import ensure_terminal_usage_status
from loregarden.models.domain import AgentRun, BlockKind, RunStatus
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.status_groups import TERMINAL_RUN_STATUSES
from loregarden.services.runs.run_approvals import RUN_ENDED, close_waiting_approvals
from loregarden.services.runs.run_failure import classify_run_failure
from sqlalchemy.orm import object_session
from sqlalchemy.orm.attributes import set_committed_value
from sqlmodel import Session, col, select, update

logger = logging.getLogger(__name__)

_S = RunStatus
_FINAL = frozenset({_S.SUCCEEDED, _S.FAILED, _S.CANCELLED})

#: Every legal move. See the module docstring for the writer behind each.
RUN_TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    _S.QUEUED: frozenset({_S.RUNNING, _S.FAILED, _S.CANCELLED}),
    _S.RUNNING: frozenset({_S.AWAITING_PERMISSION}) | _FINAL,
    _S.AWAITING_PERMISSION: frozenset({_S.RUNNING}) | _FINAL,
    _S.SUCCEEDED: frozenset(),
    _S.FAILED: frozenset(),
    _S.CANCELLED: frozenset(),
}

#: The statuses a row may be inserted in.
INITIAL_RUN_STATUSES: frozenset[RunStatus] = frozenset({_S.QUEUED, _S.RUNNING})


class IllegalRunTransition(ValueError):
    """A move `RUN_TRANSITIONS` does not allow. Nothing was written.

    A `ValueError`, as the other state tables' refusals are, so a route that
    answers a refused run move with a 409 answers this the same way.
    """

    def __init__(
        self,
        *,
        run_id: str,
        run_code: str,
        current: RunStatus,
        target: RunStatus,
        caller: str,
    ) -> None:
        self.run_id = run_id
        self.run_code = run_code
        self.current = current
        self.target = target
        self.caller = caller
        legal = sorted(status.value for status in RUN_TRANSITIONS.get(current, frozenset()))
        super().__init__(
            f"run {run_code} ({run_id}): {_label(current)} -> {_label(target)} is not a "
            f"legal transition, refused for {caller}; "
            f"legal from {_label(current)}: {', '.join(legal) or 'nothing'}"
        )


#: How a status is named in a refusal; a non-member is named by its repr.
_LABELS = {status: status.value for status in RunStatus}


def _label(status: RunStatus) -> str:
    return _LABELS.get(status, repr(status))


def can_transition(current: RunStatus, target: RunStatus) -> bool:
    """True when ``current -> target`` is in the table; nothing leaves a non-member."""
    return target in RUN_TRANSITIONS.get(current, frozenset())


def sources_of(target: RunStatus) -> frozenset[RunStatus]:
    """Every status ``target`` may be reached from."""
    return frozenset(source for source, exits in RUN_TRANSITIONS.items() if target in exits)


def _stamp(
    run: AgentRun, target: RunStatus, *, failure_text: str, failure_kind: BlockKind | None
) -> None:
    if target is _S.FAILED:
        run.failure_kind = failure_kind or classify_run_failure(failure_text)
    else:
        run.failure_kind = None
    if target is _S.RUNNING and run.started_at is None:
        run.started_at = utcnow()
    if target in TERMINAL_RUN_STATUSES and run.finished_at is None:
        run.finished_at = utcnow()


def transition(
    run: AgentRun,
    target: RunStatus,
    *,
    caller: str,
    failure_text: str = "",
    failure_kind: BlockKind | None = None,
) -> None:
    """Move ``run`` to ``target``, stamping the fields that move with it.

    Raises `IllegalRunTransition`, naming the run, the edge and ``caller``, and
    writes nothing, when the table does not allow the move. With ``failed``,
    ``failure_kind`` is for a writer that knows better than the text (the merge
    turn names its own); otherwise ``failure_text``, the reason the run will
    carry in `stderr`, decides. Mutates only, plus closing the run's waiting
    cards when it ends: committing is the caller's transaction, exactly as each
    writer committed before it was routed here. A run not attached to a
    session cannot reach its cards; the `finished_runs_leave_no_waiting_approval`
    invariant closes and reports those.
    """
    current = run.status
    if not can_transition(current, target):
        raise IllegalRunTransition(
            run_id=run.id, run_code=run.run_code, current=current, target=target, caller=caller
        )
    run.status = target
    _stamp(run, target, failure_text=failure_text, failure_kind=failure_kind)
    session = object_session(run)
    if target in TERMINAL_RUN_STATUSES and session is not None:
        close_waiting_approvals(session, run.id, resolved_by=RUN_ENDED)
    logger.info("Run %s: %s -> %s (%s)", run.run_code, _label(current), target.value, caller)


def settle(
    run: AgentRun,
    target: RunStatus,
    *,
    caller: str,
    failure_text: str = "",
    failure_kind: BlockKind | None = None,
) -> bool:
    """End ``run`` as ``target`` unless something already ended it; True when this call did.

    For the chat settles, which end their run outside `complete_run` and so
    outside its first-verdict guard (`run_finality`). Two of them end one row
    by design: an interactive Home turn is ended by `agent_turn_runner` and
    again by the Home chat's own settle; a stop ends a live triage turn before
    its CLI exits. The first verdict stands, as it does at `complete_run`: a
    later one is refused at warning and writes nothing. Every other illegal
    edge raises, as `transition` does. The same verdict twice is the designed
    double settle, logged at info; a different one is a verdict lost, at warning.
    """
    if target in TERMINAL_RUN_STATUSES and run.status in TERMINAL_RUN_STATUSES:
        logger.log(
            logging.INFO if target is run.status else logging.WARNING,
            "Run %s: late settle refused for %s: reported %s after it was already %s, which stands",
            run.run_code,
            caller,
            target.value,
            run.status.value,
        )
        return False
    transition(run, target, caller=caller, failure_text=failure_text, failure_kind=failure_kind)
    return True


#: How many times `claim` re-reads a row whose status moved under it before
#: saying so. Each retry means another writer moved the run in between, and
#: only ``running`` and ``awaiting_permission`` alternate, at the pace of a
#: person answering a card.
CLAIM_ATTEMPTS = 5


def claim(session: Session, run: AgentRun, target: RunStatus, *, caller: str) -> bool:
    """Move the stored row to ``target`` by compare-and-swap; True when this call moved it.

    For writers racing another process (a reaper and the executor both
    finishing one run): a read-then-write would let both see ``running``. Reads
    the stored status, checks the edge against the table, and moves the row
    with one UPDATE guarded on that status, re-reading when another writer got
    there first (django-fsm's `ConcurrentTransitionMixin`, guarded on the read
    status rather than the instance's). False when the row is gone or already
    final, which is a late completion: `run_finality` records it. A stored
    unfinished status ``target`` is not legal from raises `IllegalRunTransition`.

    Writes the status column, and sets the instance to match without marking it
    dirty. The dependent fields are the caller's next call, `stamp_claimed`,
    once it knows the failure text. `no_autoflush`, so a caller's unflushed
    edit cannot reach the database ahead of the guard.
    """
    with session.no_autoflush:
        for _ in range(CLAIM_ATTEMPTS):
            stored = session.exec(select(AgentRun.status).where(col(AgentRun.id) == run.id)).first()
            if stored is None or stored in TERMINAL_RUN_STATUSES:
                return False
            if not can_transition(stored, target):
                raise IllegalRunTransition(
                    run_id=run.id,
                    run_code=run.run_code,
                    current=stored,
                    target=target,
                    caller=caller,
                )
            result = session.exec(
                update(AgentRun)
                .where(col(AgentRun.id) == run.id, col(AgentRun.status) == stored)
                .values(status=target)
                .execution_options(synchronize_session=False)
            )
            if result.rowcount == 1:
                set_committed_value(run, "status", target)
                logger.info(
                    "Run %s: %s -> %s (%s)", run.run_code, stored.value, target.value, caller
                )
                return True
    raise RuntimeError(
        f"run {run.run_code} ({run.id}): its status moved under {caller} "
        f"{CLAIM_ATTEMPTS} times running; nothing was claimed"
    )


def stamp_claimed(
    run: AgentRun,
    *,
    caller: str,
    failure_text: str = "",
    failure_kind: BlockKind | None = None,
) -> None:
    """Stamp the fields that move with the status a winning `claim` wrote.

    The other half of `transition`, for a writer that moved the row by `claim`.
    Raises `IllegalRunTransition` when ``run`` is not final: a status no claim
    could have written, so the caller skipped one.
    """
    target = run.status
    if target not in TERMINAL_RUN_STATUSES:
        raise IllegalRunTransition(
            run_id=run.id, run_code=run.run_code, current=target, target=target, caller=caller
        )
    _stamp(run, target, failure_text=failure_text, failure_kind=failure_kind)
    session = object_session(run)
    if session is not None:
        close_waiting_approvals(session, run.id, resolved_by=RUN_ENDED)


def fail_run_in_place(session: Session, run: AgentRun, message: str, *, caller: str) -> bool:
    """Fail `run` now, without `OrchestrationService.complete_run`; True when this call did.

    For a run whose failure must not move a workflow. A chat turn (Baxter,
    branch triage, ticket triage) shares the run table with stage runs, but
    routing it through `complete_run` would advance the ticket's stage off a
    chat message. This does the rest of what `complete_run` does to the row:
    marks its usage interrupted, sets FAILED with its kind, and stamps `stderr`
    and `finished_at`. The caller adds whatever reply the surface shows and commits.

    A run something already ended keeps that verdict, as at `settle`. Two boot
    reapers reach one row by design: `fail_interrupted_triage_turns` fails every
    unfinished `triage` run, Home chat's included, and the Home chat reaper then
    settles its pending reply and that same run. Raising there failed the whole
    boot, four restarts in a row on 2026-12-12, with nothing serving.
    """
    if run.status in TERMINAL_RUN_STATUSES:
        logger.log(
            logging.INFO if run.status is RunStatus.FAILED else logging.WARNING,
            "Run %s: %s did not fail it: it was already %s, which stands",
            run.run_code,
            caller,
            run.status.value,
        )
        return False
    ensure_terminal_usage_status(session, run, interrupted=True)
    transition(run, RunStatus.FAILED, caller=caller, failure_text=message)
    run.stderr = message[:4000]
    run.finished_at = utcnow()
    session.add(run)
    return True
