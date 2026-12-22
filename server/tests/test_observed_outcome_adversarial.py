"""Adversarial cover for the run-level observed ladder (lg-verdict-outcome-137).

The 120 tests this stage inherited are good, and they are *example*-shaped: one
signal set per assertion, one rung per test, one boundary measured in minutes.
What they leave open is everything between the examples. This module attacks the
gaps, in the dimensions a worked example cannot reach:

- **combinatorial** — the worst-rung rule over all 15 non-empty rung sets, not
  the one pair that happened to be written down;
- **totality** — `derive_outcome` over the whole cross product of its five
  inputs, asserting it is a total function into three dispositions and never
  raises, returns `None`, or invents a fourth state;
- **the forbidden state** — `Graded(rung=None)` and `Undetermined(reason=None)`
  must be *unrepresentable*. S2 exists because a null rung meant two different
  facts; a contract that merely declines to build one is the same contract
  again with a convention on top;
- **boundaries** — the window is `[started_at, next_started_at)`. Every
  inherited test clears it by minutes or hours, so nothing holds the two
  instants where an off-by-one lives;
- **the rule nothing pins** — a FAILED run whose stage re-ran grades
  `rerouted`, with no artifact and no event. That is `derive_settlement`'s
  `status is FAILED and end is not None` branch, it is where the bulk of live
  non-clean grades come from (711 failed runs), and **no test in the tree —
  inherited or new — asserts it**. Drop it in the lift and those runs become
  Undetermined: every agent's posterior silently loses its denominator and its
  commonest rung at once, with four green suites;
- **starvation** — the inherited suite pins `SETTLE_BATCH == 200` and one
  limit=1 case. It does not pin that the pass makes *progress* at its bound, and
  the bound it replaced starved for seven weeks. `test_every_way_a_run_concludes`
  covers six conclusions for the learning-level candidate query; the run-level
  pass has no equivalent, and a conclusion it misses starves silently.

Determinism: no clock reads, no randomness, no ordering left to chance. The
fuzz passes enumerate their grids rather than sampling them, so a failure here
reproduces on the first re-run.
"""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError, fields, is_dataclass
from datetime import timedelta
from itertools import combinations, permutations, product
from pathlib import Path

import pytest
from loregarden.models.domain import (
    AgentRun,
    DomainEvent,
    EventType,
    GateFixTier,
    GateOutcome,
    OrchestratorDecision,
    OutcomeRung,
    RunStatus,
    TicketState,
    UndeterminedReason,
    utcnow,
)
from loregarden.services import observed_outcome
from loregarden.services.observed_outcome import (
    Graded,
    ObservedSignals,
    Pending,
    Undetermined,
    collect_signals,
    derive_outcome,
)
from sqlmodel import Session, col, select
from tests.factories import make_ticket, make_workspace
from tests.import_scan import imported_names
from tests.test_observed_outcome import _run

T0 = utcnow() - timedelta(days=2)
STAGE = "implement"

#: The ladder, worst last. `derive_outcome` must pick the worst member of a set,
#: and this order is the ladder's own declaration order (S1 pins the values).
LADDER = list(OutcomeRung)


def _signals(**overrides) -> ObservedSignals:
    """A clean pass, unless an override says otherwise."""
    fields_: dict[str, object] = {
        "status": RunStatus.SUCCEEDED,
        "rungs": frozenset(),
        "window_closed": True,
        "ticket_finished": False,
        "measurable": True,
    }
    fields_.update(overrides)
    return ObservedSignals(**fields_)


# ---------------------------------------------------------------------------
# Combinatorial: the worst rung wins over EVERY set, not one written-down pair.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "found",
    [subset for size in range(1, len(LADDER) + 1) for subset in combinations(LADDER, size)],
    ids=lambda found: "+".join(rung.value for rung in found),
)
def test_the_worst_rung_wins_over_every_combination_of_rungs(found):
    """All 15 non-empty subsets. The inherited test covers one pair, which a
    `min`, a `sorted()[0]`, an insertion-order pick or a two-rung special case
    all survive. A run really does earn several at once: a gate fixed by an
    agent and then a reroute is `{passed_after_autofix, rerouted}`."""
    expected = max(found, key=LADDER.index)

    assert derive_outcome(_signals(rungs=frozenset(found))) == Graded(rung=expected)


@pytest.mark.parametrize("order", list(permutations(LADDER[1:])))
def test_the_order_the_rungs_were_found_in_never_changes_the_grade(order):
    """A `frozenset` of enum members iterates in hash order, and an `Enum`
    hashes by identity, so that order is **not stable across processes**. A
    derivation that read `next(iter(rungs))` would grade one way today and
    another tomorrow, with nothing in the suite to show it. Every permutation
    must land on the same rung."""
    graded = derive_outcome(_signals(rungs=frozenset(order)))

    assert graded == Graded(rung=OutcomeRung.BLOCKED)


# ---------------------------------------------------------------------------
# Totality: three dispositions, over the whole cross product, never an escape.
# ---------------------------------------------------------------------------

_RUNG_SETS = [
    frozenset(),
    frozenset({OutcomeRung.PASSED_AFTER_AUTOFIX}),
    frozenset({OutcomeRung.REROUTED}),
    frozenset({OutcomeRung.BLOCKED}),
    frozenset({OutcomeRung.REROUTED, OutcomeRung.BLOCKED}),
]
_GRID = list(product(list(RunStatus), _RUNG_SETS, (True, False), (True, False), (True, False)))


@pytest.mark.parametrize(("status", "rungs", "closed", "finished", "measurable"), _GRID)
def test_every_input_derives_exactly_one_of_the_three_dispositions(
    status, rungs, closed, finished, measurable
):
    """240 combinations, enumerated rather than sampled. `derive_outcome` is a
    total function into a closed three-member set: it may not raise, may not
    return `None`, and may not reach a fourth state. `AWAITING_PERMISSION` is in
    the grid on purpose — it is a `RunStatus` member that is neither terminal
    nor obviously running, and it is exactly the value an `in (QUEUED, RUNNING)`
    test for Pending would drop on the floor."""
    disposition = derive_outcome(
        _signals(
            status=status,
            rungs=rungs,
            window_closed=closed,
            ticket_finished=finished,
            measurable=measurable,
        )
    )

    assert type(disposition) in (Pending, Graded, Undetermined)
    if type(disposition) is Graded:
        assert disposition.rung in OutcomeRung
    if type(disposition) is Undetermined:
        assert disposition.reason in UndeterminedReason


@pytest.mark.parametrize(("status", "rungs", "closed", "finished", "measurable"), _GRID)
def test_deriving_the_same_signals_twice_gives_the_same_answer(
    status, rungs, closed, finished, measurable
):
    """Pure, and idempotent: the reconcile pass derives on a timer, and a
    derivation that read a clock or mutated its input would regrade a settled
    run differently on the next tick."""
    signals = _signals(
        status=status,
        rungs=rungs,
        window_closed=closed,
        ticket_finished=finished,
        measurable=measurable,
    )
    before = derive_outcome(signals)

    assert derive_outcome(signals) == before
    assert signals == _signals(
        status=status,
        rungs=rungs,
        window_closed=closed,
        ticket_finished=finished,
        measurable=measurable,
    )


# ---------------------------------------------------------------------------
# The forbidden state: a null rung must be unrepresentable, not merely unused.
# ---------------------------------------------------------------------------


def test_a_graded_disposition_cannot_be_built_without_a_rung():
    """`Settlement(settled=True, rung=None)` meaning two different facts is the
    defect S2 exists to end. A `Graded` that accepts `None` has not ended it —
    it has moved the convention one type along, where the next reader writes
    `Graded(rung=None)` for 'settled, nothing to say' and the posterior counts
    it. Refuse it at construction."""
    with pytest.raises((TypeError, ValueError)):
        Graded(rung=None)


def test_an_undetermined_disposition_cannot_be_built_without_a_reason():
    """The mirror: Undetermined is a *reason*, per the criterion. An
    `Undetermined(reason=None)` is the null rung again under a new name."""
    with pytest.raises((TypeError, ValueError)):
        Undetermined(reason=None)


@pytest.mark.parametrize(
    "wrong",
    [
        UndeterminedReason.NO_SIGNAL_IN_WINDOW,
        UndeterminedReason.NOTHING_TO_MEASURE,
        "no_signal_in_window",
        "unscored",
        3,
        True,
    ],
    ids=repr,
)
def test_a_graded_disposition_cannot_be_built_from_something_that_is_not_a_rung(wrong):
    """Structure mutation. Both enums are persisted as strings on the same row,
    one column apart, so a swapped assignment is a plausible slip and a reason
    in the rung slot has to be refused where it is built rather than discovered
    by a reader calling `.value` on it three modules later.

    A string that is value-EQUAL to a rung (`'blocked'`) is deliberately not in
    this list: `OutcomeRung` is a `str` enum because S1 pins its four values as
    the strings already in the database, so `'blocked' == OutcomeRung.BLOCKED`
    is true by construction and refusing it would buy nothing. A string that is
    not one of the four is a different matter, and is here."""
    with pytest.raises((TypeError, ValueError)):
        Graded(rung=wrong)


DISPOSITIONS = [
    Pending(),
    Graded(rung=OutcomeRung.BLOCKED),
    Undetermined(reason=UndeterminedReason.NOTHING_TO_MEASURE),
]


@pytest.mark.parametrize("disposition", DISPOSITIONS, ids=lambda d: type(d).__name__)
def test_a_disposition_is_frozen_and_hashable(disposition):
    """Frozen, because the settle pass carries one across a copy onto the run
    and then onto its learnings; a mutable disposition is a grade that can be
    edited after it was recorded. Hashable, because a caller tallying grades
    reaches for a set or a dict key and a list of unhashable rows is a silent
    rewrite into something slower."""
    assert hash(disposition) == hash(disposition)
    with pytest.raises((FrozenInstanceError, AttributeError, TypeError, ValueError)):
        disposition.rung = OutcomeRung.CLEAN_PASS  # type: ignore[misc]


@pytest.mark.parametrize("disposition", DISPOSITIONS, ids=lambda d: type(d).__name__)
def test_a_disposition_is_equal_by_value_and_not_by_identity(disposition):
    """Every assertion in this suite and the inherited one compares with `==`.
    Under identity equality they would all still pass where the expected value
    came from the same call, and all fail where it did not — so the suite's
    verdict would depend on how each test happened to be written."""
    assert is_dataclass(disposition), "the contract is dataclass-shaped (S2)"
    twin = type(disposition)(**{f.name: getattr(disposition, f.name) for f in fields(disposition)})

    assert disposition == twin
    assert disposition is not twin


def test_two_dispositions_of_different_kinds_are_never_equal():
    """A `Graded` that compared equal to a `Pending` would make the inherited
    `cancelled != unexplained` assertion vacuous."""
    for left, right in combinations(DISPOSITIONS, 2):
        assert left != right


def test_the_signals_cannot_be_edited_by_the_derivation_that_reads_them():
    signals = _signals()

    with pytest.raises((FrozenInstanceError, AttributeError, TypeError, ValueError)):
        signals.status = RunStatus.FAILED  # type: ignore[misc]


# ---------------------------------------------------------------------------
# The rule nothing pins: a FAILED run whose stage re-ran is a reroute.
# ---------------------------------------------------------------------------


def test_a_failed_run_whose_stage_reran_is_rerouted_with_no_artifact_at_all():
    """`derive_settlement`'s `status is FAILED and end is not None` branch, and
    the single most load-bearing rule in the lift: live, 711 of 7,334 finished
    runs are FAILED, and most carry no rework artifact of their own — the
    reroute is inferred from the stage having run again.

    Drop it and every one of them becomes Undetermined, which removes them from
    the posterior's denominator AND from the dominant-rung column, so the table
    reports fewer runs and a cleaner record than the control plane observed.
    Nothing else in the tree asserts this: the inherited test for a terminal
    failure sets `window_closed=False`, which is the other branch."""
    disposition = derive_outcome(
        _signals(status=RunStatus.FAILED, rungs=frozenset(), window_closed=True)
    )

    assert disposition == Graded(rung=OutcomeRung.REROUTED)


def test_a_failed_run_is_never_graded_a_clean_pass_however_its_window_stands():
    """The top rung is for a run that succeeded. A FAILED run may be a reroute,
    a block, or Undetermined, and never the rung above all three."""
    for closed, finished in product((True, False), (True, False)):
        disposition = derive_outcome(
            _signals(status=RunStatus.FAILED, window_closed=closed, ticket_finished=finished)
        )

        assert disposition != Graded(rung=OutcomeRung.CLEAN_PASS)


def test_a_recorded_block_outranks_a_failed_runs_inferred_reroute():
    """Order dependency: the block is matched before the window gate, so a
    failed run that was also classified as blocked grades `blocked`. A
    derivation that added the inferred reroute first and then took the worst
    still gets this right; one that returned early on FAILED does not."""
    disposition = derive_outcome(
        _signals(
            status=RunStatus.FAILED, rungs=frozenset({OutcomeRung.BLOCKED}), window_closed=True
        )
    )

    assert disposition == Graded(rung=OutcomeRung.BLOCKED)


# ---------------------------------------------------------------------------
# The seam, widened: the stage-report reader is forbidden too.
# ---------------------------------------------------------------------------


def test_observed_outcome_reads_no_stage_report_module():
    """S2 forbids `stage_verdict.py` **or any stage-report reader**, and the
    inherited assertion names only `stage_verdict` and `stage_attempt_stats`.
    `services/stages/stage_report.py` is the reader those two sit on, and it is the
    module an implementer reaches for first when a rung looks hard to observe —
    the self-report is right there and it already says `pass`.

    Direct imports only, deliberately. A transitive assertion is unprovable
    here: the closure from any service in this package is 782 modules and
    already contains `stage_verdict`, so a transitive rule would fail for every
    implementation, correct ones included. `imported_names` walks the whole AST,
    so a function-local import does not dodge this."""
    source = Path(observed_outcome.__file__).read_text(encoding="utf-8")
    forbidden = (
        "loregarden.services.stages.stage_report",
        "loregarden.services.stages.stage_verdict",
        "loregarden.services.stages.stage_attempt_stats",
    )

    reached = sorted(
        name
        for name in imported_names(source)
        for banned in forbidden
        if name == banned or name.startswith(banned + ".")
    )

    assert reached == []


# ---------------------------------------------------------------------------
# Boundaries: the window is [started_at, next_started_at).
# ---------------------------------------------------------------------------


def _world(session: Session, slug: str, state: TicketState = TicketState.IN_PROGRESS):
    workspace = make_workspace(session, slug=slug)
    ticket = make_ticket(session, workspace_id=workspace.id, ticket_id=f"t-{slug}", state=state)
    return workspace, ticket


def _gate_event(session, ticket, at, *, stage=STAGE):
    session.add(
        DomainEvent(
            type=EventType.GATE_EVALUATED,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            payload_json=json.dumps(
                {
                    "stage_key": stage,
                    "outcome": GateOutcome.PASSED.value,
                    "fix_tier": GateFixTier.MECHANICAL.value,
                }
            ),
            created_at=at,
        )
    )
    session.commit()


def test_a_signal_at_the_very_instant_the_run_started_is_inside_its_window(db_session: Session):
    """The window opens inclusively at `started_at`. Every inherited test clears
    this edge by ten minutes, so a `>` where the code needs `>=` is invisible —
    and the two timestamps really do coincide: a gate evaluated by the stage's
    own entry is written with the run's start."""
    workspace, ticket = _world(db_session, "edge-open")
    run = _run(db_session, workspace, ticket, started=T0)
    _gate_event(db_session, ticket, T0)
    _run(db_session, workspace, ticket, started=T0 + timedelta(hours=1), code="R2")

    assert OutcomeRung.PASSED_AFTER_AUTOFIX in collect_signals(db_session, run).rungs


def test_a_signal_at_the_very_instant_the_stage_reran_belongs_to_the_rerun(db_session: Session):
    """The window closes exclusively at the next run's `started_at`, so a signal
    at that instant is the rerun's. A `<=` here double-counts one event against
    two runs, which is how one agent's reroute becomes two."""
    workspace, ticket = _world(db_session, "edge-close")
    run = _run(db_session, workspace, ticket, started=T0)
    reran_at = T0 + timedelta(hours=1)
    _run(db_session, workspace, ticket, started=reran_at, code="R2")
    _gate_event(db_session, ticket, reran_at)

    assert collect_signals(db_session, run).rungs == frozenset()


def test_a_signal_from_before_the_run_started_is_not_this_runs(db_session: Session):
    """The stage's previous attempt left its own events behind. Reading them
    grades this run for work it did not do."""
    workspace, ticket = _world(db_session, "edge-before", state=TicketState.DONE)
    run = _run(db_session, workspace, ticket, started=T0)
    _gate_event(db_session, ticket, T0 - timedelta(minutes=1))

    assert collect_signals(db_session, run).rungs == frozenset()
    assert derive_outcome(collect_signals(db_session, run)) == Graded(rung=OutcomeRung.CLEAN_PASS)


# ---------------------------------------------------------------------------
# `measurable` is produced, not only accepted.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("missing", ["started_at", "ticket_id"])
def test_a_run_with_nothing_to_measure_against_is_reported_as_unmeasurable(
    db_session: Session, missing
):
    """`derive_settlement` collapsed three facts into one branch — cancelled, no
    start time, no ticket — and the inherited suite only ever hands
    `measurable=False` to the derivation by hand. Nothing proves `collect_signals`
    ever *produces* it, so a reader that defaulted it to True would send a run
    with no ticket down the clean-pass path with every test green."""
    workspace, ticket = _world(db_session, f"unmeasurable-{missing}")
    run = _run(db_session, workspace, ticket, started=T0)
    setattr(run, missing, None)
    db_session.add(run)
    db_session.commit()

    signals = collect_signals(db_session, run)

    assert signals.measurable is False
    assert derive_outcome(signals) == Undetermined(reason=UndeterminedReason.NOTHING_TO_MEASURE)


# ---------------------------------------------------------------------------
# Starvation: every conclusion is graded, and the bound makes progress.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "conclude",
    ["cancelled", "never_started", "ticket_done", "ticket_wont_do", "reran", "blocked"],
)
def test_every_way_a_run_concludes_is_graded_by_the_settle_pass(db_session: Session, conclude):
    """The run-level counterpart of `test_every_way_a_run_concludes_is_found`,
    which covers these six for the *learning*-level candidate query only. S5
    moves candidate selection onto `agent_runs.observed_outcome_at IS NULL` plus
    the window test, and a conclusion that selection misses is not a wrong
    grade — it is a run that is never graded at all, which is precisely the
    seven-week starvation S5 names. Silent, and invisible to every test that
    asserts a rung on a run it concluded itself."""
    workspace, ticket = _world(db_session, f"concludes-{conclude}")
    run = _run(db_session, workspace, ticket, started=T0)
    assert observed_outcome.settle_observed_outcomes(db_session) == 0

    if conclude == "cancelled":
        run.status = RunStatus.CANCELLED
    elif conclude == "never_started":
        run.started_at = None
    elif conclude == "ticket_done":
        ticket.state = TicketState.DONE
    elif conclude == "ticket_wont_do":
        ticket.state = TicketState.WONT_DO
    elif conclude == "reran":
        _run(db_session, workspace, ticket, started=T0 + timedelta(hours=1), code="R2")
    else:
        db_session.add(
            DomainEvent(
                type=EventType.ORCHESTRATOR_DECISION,
                workspace_id=workspace.id,
                ticket_id=ticket.id,
                payload_json=json.dumps(
                    {
                        "stage_key": STAGE,
                        "decision": OrchestratorDecision.CLASSIFIED_BLOCK.value,
                    }
                ),
                created_at=T0 + timedelta(minutes=1),
            )
        )
    db_session.add(run)
    db_session.add(ticket)
    db_session.commit()

    assert observed_outcome.settle_observed_outcomes(db_session) >= 1
    db_session.commit()
    db_session.refresh(run)

    assert run.observed_outcome_at is not None


def test_the_bound_grades_its_limit_and_the_rest_on_the_following_passes(db_session: Session):
    """`SETTLE_BATCH` bounds runs *graded*. The inherited suite pins the constant
    and one limit=1 case with a single candidate, which a pass that grades
    everything it looked at also satisfies. This pins the bound AND the
    progress: five gradable runs at a limit of two drain 2, 2, 1, then 0."""
    workspace, ticket = _world(db_session, "drains", state=TicketState.DONE)
    for index in range(5):
        _run(
            db_session,
            workspace,
            ticket,
            started=T0 + timedelta(minutes=index),
            code=f"D{index}",
        )

    drained = []
    for _ in range(4):
        drained.append(observed_outcome.settle_observed_outcomes(db_session, limit=2))
        db_session.commit()

    assert drained == [2, 2, 1, 0]


def test_a_limit_of_zero_grades_nothing_rather_than_everything(db_session: Session):
    """`limit or SETTLE_BATCH` turns an explicit zero into two hundred. The
    caller that passes zero is a caller asking for a dry pass — a reconcile tick
    under a lock, a probe — and silently giving it the full batch is an
    unbounded write where the caller asked for none."""
    workspace, ticket = _world(db_session, "limit-zero", state=TicketState.DONE)
    run = _run(db_session, workspace, ticket, started=T0)

    assert observed_outcome.settle_observed_outcomes(db_session, limit=0) == 0
    db_session.commit()
    db_session.refresh(run)

    assert run.observed_outcome_at is None


def test_a_run_graded_undetermined_is_never_looked_at_again(db_session: Session):
    """Re-entry on the Undetermined path. The inherited idempotence test grades a
    clean pass, where `observed_outcome` is non-NULL and any reasonable gate
    skips it. An Undetermined run has a NULL rung, so a candidate query that
    read `observed_outcome IS NULL` instead of `observed_outcome_at IS NULL`
    re-grades it on every single pass — forever, and at the head of the queue,
    which starves the runs behind it."""
    workspace, ticket = _world(db_session, "undetermined-reentry")
    run = _run(db_session, workspace, ticket, started=T0, status=RunStatus.CANCELLED)
    observed_outcome.settle_observed_outcomes(db_session)
    db_session.commit()
    db_session.refresh(run)
    stamped = run.observed_outcome_at
    assert run.observed_undetermined is not None

    assert observed_outcome.settle_observed_outcomes(db_session) == 0
    db_session.commit()
    db_session.refresh(run)

    assert run.observed_outcome_at == stamped


def test_a_run_is_graded_with_one_half_of_the_disposition_and_never_both(db_session: Session):
    """The disposition is one closed type, but S4 persists it across two
    nullable columns, so the ROW can hold a state the type cannot: a rung and a
    reason at once. Such a row reads as graded to the posterior and as
    undeterminable to the reporter, and the two answers never reconcile. Asserted
    over three runs that take three different paths through the pass, because the
    both-halves write is the kind of slip a single-path test never reaches."""
    workspace, ticket = _world(db_session, "one-half", state=TicketState.DONE)
    _run(db_session, workspace, ticket, started=T0, code="OK")
    _run(
        db_session,
        workspace,
        ticket,
        started=T0 + timedelta(minutes=1),
        status=RunStatus.CANCELLED,
        code="NO",
    )
    _run(
        db_session,
        workspace,
        ticket,
        started=T0 + timedelta(minutes=2),
        status=RunStatus.FAILED,
        code="BAD",
    )

    observed_outcome.settle_observed_outcomes(db_session)
    db_session.commit()

    graded = db_session.exec(
        select(AgentRun).where(col(AgentRun.observed_outcome_at).is_not(None))
    ).all()
    assert len(graded) == 3
    for run in graded:
        carried = [run.observed_outcome is not None, run.observed_undetermined is not None]
        assert carried.count(True) == 1, (
            f"{run.run_code} carries rung={run.observed_outcome} and "
            f"reason={run.observed_undetermined}: a row in a state the type forbids"
        )


def test_a_run_the_candidate_query_admits_but_cannot_grade_is_left_unstamped(
    db_session: Session,
):
    """The sharp end of "`SETTLE_BATCH` bounds runs *graded*, never runs looked
    at", and the one case where stamping a Pending run is reachable.

    Candidate selection is a SQL superset — it has to be, or every pass costs a
    query per run — and its block clause matches any `CLASSIFIED_BLOCK` event on
    the ticket, blind to which stage the block was for. So a run whose ticket was
    blocked at *review* is selected, `collect_signals` then finds nothing for
    *its* stage, its own window is still open and its ticket is unfinished: the
    disposition is Pending. The pass must put it back.

    Stamp it and the run leaves the candidate set forever while still ungraded —
    the run is now invisible to every later pass, which is the seven-week
    starvation S5 names, written by the grader itself rather than by the bound.
    The simple version of this test cannot catch it: a run with an open window
    and no block event is never selected at all, so the write is unreachable."""
    workspace, ticket = _world(db_session, "superset-false-positive")
    run = _run(db_session, workspace, ticket, started=T0)
    db_session.add(
        DomainEvent(
            type=EventType.ORCHESTRATOR_DECISION,
            workspace_id=workspace.id,
            ticket_id=ticket.id,
            payload_json=json.dumps(
                {"stage_key": "review", "decision": OrchestratorDecision.CLASSIFIED_BLOCK.value}
            ),
            created_at=T0 + timedelta(minutes=1),
        )
    )
    db_session.commit()
    assert derive_outcome(collect_signals(db_session, run)) == Pending()

    assert observed_outcome.settle_observed_outcomes(db_session) == 0
    db_session.commit()
    db_session.refresh(run)

    assert (run.observed_outcome, run.observed_undetermined, run.observed_outcome_at) == (
        None,
        None,
        None,
    )


def test_an_ungraded_run_carries_neither_half_and_no_stamp(db_session: Session):
    """The plain case, for the reader: a run still inside its window is not a
    candidate, is not graded, and is left exactly as it was."""
    workspace, ticket = _world(db_session, "ungraded-clean")
    run = _run(db_session, workspace, ticket, started=T0)

    assert observed_outcome.settle_observed_outcomes(db_session) == 0
    db_session.commit()
    db_session.refresh(run)

    assert (run.observed_outcome, run.observed_undetermined, run.observed_outcome_at) == (
        None,
        None,
        None,
    )
