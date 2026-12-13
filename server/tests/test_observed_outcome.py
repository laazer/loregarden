"""The observed four-rung ladder at run level (lg-verdict-outcome-137).

The ladder itself is not new — `services/learning_outcomes` has graded it since
lg-improved-memory-178. What is new is *where* it lives and *who* can read it:

- `models/domain/outcome_enums.OutcomeRung` is the vocabulary, with the four
  string values the database already holds (S1);
- `services/observed_outcome` is the contract: a closed three-member
  disposition (Pending | Graded | Undetermined), split at the seam between the
  one database reader (`collect_signals`) and the pure derivation
  (`derive_outcome`) (S2);
- every rung is reachable from *recorded* inputs rather than a hand-built
  signal (S3);
- the grade is persisted on `agent_runs`, for every finished run, whether or
  not it carried learnings (S5);
- Undetermined and Pending carry no weight in any posterior (S7).

Why the existing four tests at `test_learning_outcomes.py` do not cover S3:
each constructs exactly the signal it asserts, so all four pass against the
`GateFixTier.AGENT` mis-grading this ticket fixes. The tests here drive the
settle pass over the production-shaped scenario instead.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import timedelta
from inspect import signature
from pathlib import Path
from types import MappingProxyType
from typing import get_args

import pytest
from loregarden.models.domain import (
    AgentRun,
    Artifact,
    ArtifactKind,
    DomainEvent,
    EventType,
    GateFixTier,
    GateOutcome,
    LearningApplication,
    OrchestratorDecision,
    OutcomeRung,
    RunStatus,
    TicketState,
    UndeterminedReason,
    utcnow,
)
from loregarden.services import observed_outcome
from loregarden.services.observed_outcome import (
    Disposition,
    Graded,
    ObservedSignals,
    Pending,
    Undetermined,
    collect_signals,
    derive_outcome,
)
from loregarden.services.rework_feedback import (
    REWORK_FEEDBACK_KIND,
    rework_feedback_artifact_title,
)
from sqlalchemy import text
from sqlmodel import Session, col, create_engine, select
from tests.db_templates import copy_database
from tests.factories import make_agent_run, make_ticket, make_workspace
from tests.import_scan import imported_names
from tests.prod_shape_templates import build_prod_shape_template
from tests.repo_paths import OWN_CHECKOUT_ROOT

T0 = utcnow() - timedelta(days=2)
STAGE = "implement"


# ---------------------------------------------------------------------------
# S1 — Vocabulary. Four members, and the persisted strings are byte-identical.
# ---------------------------------------------------------------------------


def test_the_ladder_has_exactly_four_rungs():
    assert len(OutcomeRung) == 4


def test_the_four_values_are_the_strings_already_in_the_database():
    """Renaming the symbol must not rename a value: `learning_applications.outcome`
    holds these as raw strings in 14,533 live rows."""
    assert [rung.value for rung in OutcomeRung] == [
        "clean_pass",
        "passed_after_autofix",
        "rerouted",
        "blocked",
    ]


def test_a_raw_string_written_by_an_older_build_reads_back_onto_the_enum(db_session: Session):
    """An existing row, written before the rename, must still read as a rung."""
    workspace = make_workspace(db_session, slug="rung-readback")
    ticket = make_ticket(db_session, workspace_id=workspace.id, ticket_id="t-readback")
    run = make_agent_run(
        db_session, workspace_id=workspace.id, ticket_id=ticket.id, run_code="READBACK"
    )
    db_session.execute(
        text(
            "INSERT INTO learning_applications "
            "(id, run_id, node_id, workspace_id, ticket_id, stage_key, position, outcome, "
            " created_at) "
            "VALUES ('la-raw', :run, 'n-raw', :ws, :ticket, 'implement', 0, 'rerouted', :now)"
        ),
        {"run": run.id, "ws": workspace.id, "ticket": ticket.id, "now": utcnow()},
    )
    db_session.commit()
    db_session.expire_all()

    row = db_session.get(LearningApplication, "la-raw")

    assert row.outcome is OutcomeRung.REROUTED


def test_the_old_symbol_is_gone_from_the_tree():
    """No alias and no shim: posture is internal, so every caller moved.

    The searched name is assembled rather than written out, so this test is not
    itself the last occurrence it would find.
    """
    retired = "Learning" + "OutcomeRung"
    # This branch's own tree, not whatever checkout `LOREGARDEN_REPO_ROOT`
    # names: the symbol is retired *here*, and reading another checkout would
    # report its occurrences as this branch's (`tests.repo_paths`).
    root = OWN_CHECKOUT_ROOT / "server"
    offenders = sorted(
        str(path.relative_to(root))
        for pattern in ("loregarden/**/*.py", "tests/**/*.py")
        for path in root.glob(pattern)
        if retired in path.read_text(encoding="utf-8")
    )
    assert offenders == []


# ---------------------------------------------------------------------------
# S2 — The disposition contract. Three members, and Undetermined has a reason.
# ---------------------------------------------------------------------------


def _signals(**overrides) -> ObservedSignals:
    """A hand-built signal set: `derive_outcome` reads nothing else."""
    fields: dict[str, object] = {
        "status": RunStatus.SUCCEEDED,
        "rungs": frozenset(),
        "window_closed": True,
        "ticket_finished": False,
        "measurable": True,
    }
    fields.update(overrides)
    return ObservedSignals(**fields)


def test_the_disposition_set_is_closed_at_three_members():
    """Pending | Graded | Undetermined, and nothing else. A fourth state is how
    'settled with no rung' came to mean two different facts."""
    assert set(get_args(Disposition)) == {Pending, Graded, Undetermined}


def test_undetermined_carries_exactly_two_reasons():
    assert [reason.value for reason in UndeterminedReason] == [
        "nothing_to_measure",
        "no_signal_in_window",
    ]


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"rungs": frozenset()}, Graded(rung=OutcomeRung.CLEAN_PASS)),
        (
            {"rungs": frozenset({OutcomeRung.PASSED_AFTER_AUTOFIX})},
            Graded(rung=OutcomeRung.PASSED_AFTER_AUTOFIX),
        ),
        ({"rungs": frozenset({OutcomeRung.REROUTED})}, Graded(rung=OutcomeRung.REROUTED)),
        ({"rungs": frozenset({OutcomeRung.BLOCKED})}, Graded(rung=OutcomeRung.BLOCKED)),
    ],
)
def test_every_rung_derives_from_signals_alone_with_no_database(overrides, expected):
    assert derive_outcome(_signals(**overrides)) == expected


def test_the_worst_rung_wins_when_a_run_earns_several():
    found = frozenset({OutcomeRung.PASSED_AFTER_AUTOFIX, OutcomeRung.REROUTED})

    assert derive_outcome(_signals(rungs=found)) == Graded(rung=OutcomeRung.REROUTED)


def test_a_cancelled_run_is_undetermined_with_nothing_to_measure():
    """It says nothing about the run's work; grading it would be a measurement
    nobody took. Distinct from `no_signal_in_window`, which it used to share a
    null rung with (learning_outcomes.py:220 and :234)."""
    disposition = derive_outcome(_signals(status=RunStatus.CANCELLED))

    assert disposition == Undetermined(reason=UndeterminedReason.NOTHING_TO_MEASURE)


def test_a_run_with_no_window_to_measure_against_is_nothing_to_measure():
    assert derive_outcome(_signals(measurable=False)) == Undetermined(
        reason=UndeterminedReason.NOTHING_TO_MEASURE
    )


def test_a_terminal_failure_nothing_explains_is_no_signal_in_window():
    """Terminal, not succeeded, its stage never re-ran, and its ticket has
    finished, so no later signal can arrive: nothing recorded explains how the
    run ended. Not a null rung, and never a clean pass."""
    disposition = derive_outcome(
        _signals(
            status=RunStatus.FAILED, rungs=frozenset(), window_closed=False, ticket_finished=True
        )
    )

    assert disposition == Undetermined(reason=UndeterminedReason.NO_SIGNAL_IN_WINDOW)


def test_a_run_still_going_is_pending():
    assert derive_outcome(_signals(status=RunStatus.RUNNING)) == Pending()


def test_an_open_window_on_an_unfinished_ticket_is_pending():
    """Still gradable later: the rung is not yet decided, which is not the same
    as undeterminable."""
    disposition = derive_outcome(_signals(window_closed=False, ticket_finished=False))

    assert disposition == Pending()


def test_the_two_undetermined_reasons_are_never_the_same_disposition():
    """The defect this contract exists to end: two sites both returned
    `Settlement(settled=True, rung=None)` for two different facts."""
    cancelled = derive_outcome(_signals(status=RunStatus.CANCELLED))
    unexplained = derive_outcome(
        _signals(status=RunStatus.FAILED, window_closed=False, ticket_finished=True)
    )

    assert cancelled != unexplained


def test_observed_outcome_reads_no_stage_report_and_no_verdict():
    """A docstring comment is not enforcement. `stage_verdict` answers a
    routing-time question from live signals including self-report; this module
    answers a retrospective one from recorded events, and the next reader will
    reach for the wrong one unless the boundary is asserted."""
    source = Path(observed_outcome.__file__).read_text(encoding="utf-8")
    forbidden = (
        "loregarden.services.stages.stage_verdict",
        "loregarden.services.stages.stage_attempt_stats",
    )

    imports = imported_names(source)

    reached = [
        name
        for name in imports
        for banned in forbidden
        if name == banned or name.startswith(banned + ".")
    ]
    assert reached == []


def test_derive_outcome_takes_the_signals_and_nothing_else():
    """The seam, as a signature: a derivation that can also be handed a session
    is one that will grow a second read, and the rungs stop being testable
    without a database."""
    assert list(signature(derive_outcome).parameters) == ["signals"]
    assert list(signature(collect_signals).parameters) == ["session", "run"]


# ---------------------------------------------------------------------------
# S3 — Each rung reachable from recorded inputs on the prod-shape scenario.
# ---------------------------------------------------------------------------


@pytest.fixture(name="prod_shape_template", scope="module")
def prod_shape_template_fixture(tmp_path_factory, schema_template):
    return build_prod_shape_template(tmp_path_factory.mktemp("observed-outcome"), schema_template)


@pytest.fixture(name="graded_rung_counts", scope="module")
def graded_rung_counts_fixture(
    tmp_path_factory, prod_shape_template
) -> Mapping[OutcomeRung | None, int]:
    """The scenario, settled once: how many finished runs carry each observed grade.

    Each rung's test reads only these counts, so the settle pass over the whole
    scenario runs once per module rather than once per rung. Settled on a copy
    of the template, on its own engine (the pass reads and writes only the
    session it is handed), and handed out read-only.
    """
    database = tmp_path_factory.mktemp("observed-outcome-graded") / "graded.db"
    copy_database(prod_shape_template.database, database)
    engine = create_engine(f"sqlite:///{database}")
    try:
        with Session(engine) as session:
            graded = 0
            while True:
                pass_graded = observed_outcome.settle_observed_outcomes(session)
                session.commit()
                if pass_graded == 0:
                    break
                graded += pass_graded
            assert graded > 0, "the settle pass graded nothing on the scenario"
            return MappingProxyType(_rung_counts(session))
    finally:
        engine.dispose()


def _rung_counts(session: Session) -> dict[OutcomeRung | None, int]:
    counts: dict[OutcomeRung | None, int] = {}
    for rung in session.exec(
        select(AgentRun.observed_outcome).where(col(AgentRun.observed_outcome_at).is_not(None))
    ).all():
        counts[rung] = counts.get(rung, 0) + 1
    return counts


@pytest.mark.parametrize("rung", list(OutcomeRung))
def test_every_rung_is_reached_from_the_scenarios_recorded_inputs(graded_rung_counts, rung):
    """Not a hand-built signal: events, artifacts, runs and ticket states as the
    scenario recorded them. If a rung is unreachable, grow
    `testing/prod_shape_activity.py` — do not weaken this."""
    assert graded_rung_counts.get(rung, 0) > 0, f"no run on the scenario grades {rung.value}"


def test_a_gate_that_passed_with_an_agent_fix_is_not_a_clean_pass(db_session: Session):
    """The regression this lift exists to fix. `_signals` matched only
    `GateFixTier.MECHANICAL`, so a passed/AGENT gate fell through to the TOP
    rung — 39 AGENT events against 40 MECHANICAL, the same order as the whole
    rung. `GateFixTier.AGENT`'s own docstring calls it a fix before the pass."""
    session, workspace, ticket = _world(db_session, "agent-fix")
    run = _run(session, workspace, ticket, started=T0)
    _event(
        session,
        ticket,
        EventType.GATE_EVALUATED,
        T0 + timedelta(minutes=10),
        outcome=GateOutcome.PASSED.value,
        fix_tier=GateFixTier.AGENT.value,
    )
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    disposition = derive_outcome(collect_signals(session, run))

    assert disposition == Graded(rung=OutcomeRung.PASSED_AFTER_AUTOFIX)


def test_a_cancelled_run_never_persists_a_null_rung(db_session: Session):
    """The other named regression: a cancelled run is Undetermined with a
    reason, never a graded row whose rung happens to be NULL."""
    session, workspace, ticket = _world(db_session, "cancelled-rung")
    run = _run(session, workspace, ticket, started=T0, status=RunStatus.CANCELLED)

    observed_outcome.settle_observed_outcomes(session)
    session.commit()
    session.refresh(run)

    assert run.observed_outcome is None
    assert run.observed_undetermined is UndeterminedReason.NOTHING_TO_MEASURE
    assert run.observed_outcome_at is not None


# ---------------------------------------------------------------------------
# S5 — A finished run is graded whether or not it carried learnings.
# ---------------------------------------------------------------------------


def _world(session: Session, slug: str):
    workspace = make_workspace(session, slug=slug)
    ticket = make_ticket(
        session, workspace_id=workspace.id, ticket_id=f"t-{slug}", state=TicketState.IN_PROGRESS
    )
    return session, workspace, ticket


def _run(session, workspace, ticket, *, started, status=RunStatus.SUCCEEDED, code="R1"):
    return make_agent_run(
        session,
        workspace_id=workspace.id,
        ticket_id=ticket.id,
        run_code=code,
        stage_key=STAGE,
        status=status,
        started_at=started,
        finished_at=started + timedelta(minutes=5),
    )


def _link(session, run, node_id: str) -> None:
    """One `learning_applications` row, as `record_applications` would write it."""
    session.add(
        LearningApplication(
            run_id=run.id, node_id=node_id, workspace_id=run.workspace_id, ticket_id=run.ticket_id
        )
    )
    session.commit()


def _event(session, ticket, event_type, at, **payload):
    session.add(
        DomainEvent(
            type=event_type,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            payload_json=json.dumps({"stage_key": STAGE, **payload}),
            created_at=at,
        )
    )
    session.commit()


def test_a_run_that_carried_no_learnings_still_gets_a_persisted_rung(db_session: Session):
    """Candidate selection is `observed_outcome_at IS NULL` plus the window test.
    Gating it on ungraded `LearningApplication` rows is why a run carrying no
    learnings was graded nowhere."""
    session, workspace, ticket = _world(db_session, "no-learnings")
    run = _run(session, workspace, ticket, started=T0)
    _run(session, workspace, ticket, started=T0 + timedelta(hours=1), code="R2")
    assert session.exec(select(LearningApplication)).all() == []

    assert observed_outcome.settle_observed_outcomes(session) == 1
    session.commit()
    session.refresh(run)

    assert run.observed_outcome is OutcomeRung.CLEAN_PASS


def test_a_graded_run_is_not_looked_at_twice(db_session: Session):
    """`observed_outcome_at IS NULL` is the gate, so a second pass finds nothing
    and the stamp is not rewritten."""
    session, workspace, ticket = _world(db_session, "graded-once")
    run = _run(session, workspace, ticket, started=T0)
    _run(session, workspace, ticket, started=T0 + timedelta(hours=1), code="R2")
    observed_outcome.settle_observed_outcomes(session)
    session.commit()
    session.refresh(run)
    stamped = run.observed_outcome_at

    assert observed_outcome.settle_observed_outcomes(session) == 0
    session.commit()
    session.refresh(run)

    assert run.observed_outcome_at == stamped


def test_a_pending_run_is_passed_over_and_never_takes_a_place_in_the_batch(db_session: Session):
    """`SETTLE_BATCH` bounds runs *graded*, never runs looked at. The bound it
    replaced took the oldest rows and starved for seven weeks with 8,853
    gradable rows waiting behind runs that could not be graded yet."""
    session, workspace, ticket = _world(db_session, "batch-bound")
    for index in range(4):
        open_ticket = make_ticket(
            session,
            workspace_id=workspace.id,
            ticket_id=f"t-open-{index}",
            state=TicketState.IN_PROGRESS,
        )
        _run(session, workspace, open_ticket, started=T0, code=f"OPEN{index}")
    ready = _run(session, workspace, ticket, started=T0, code="READY")
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()

    assert observed_outcome.settle_observed_outcomes(session, limit=1) == 1
    session.commit()
    session.refresh(ready)

    assert ready.observed_outcome_at is not None


def test_the_batch_bound_is_the_one_the_starved_pass_kept():
    assert observed_outcome.SETTLE_BATCH == 200


# ---------------------------------------------------------------------------
# S7 — Undetermined and Pending carry no weight in any posterior.
# ---------------------------------------------------------------------------


def test_adding_undetermined_and_pending_runs_leaves_score_bit_identical(db_session: Session):
    """Counting either would flatter the subject unrecoverably: an Undetermined
    run is a measurement nobody took, and a Pending one is not in yet. Asserted
    over the real write path, because the arithmetic cannot see a row the
    reader should never have handed it."""
    from loregarden.services import learning_outcomes

    session, workspace, ticket = _world(db_session, "no-weight")
    graded_run = _run(session, workspace, ticket, started=T0, code="GRADED")
    _run(session, workspace, ticket, started=T0 + timedelta(hours=1), code="NEXT")
    _link(session, graded_run, "n-weighed")
    observed_outcome.settle_observed_outcomes(session)
    learning_outcomes.settle_runs(session, [graded_run.id])
    session.commit()
    before = learning_outcomes.confidence_for(session, ["n-weighed"])["n-weighed"]

    undetermined = _run(
        session, workspace, ticket, started=T0, status=RunStatus.CANCELLED, code="CANCELLED"
    )
    pending = _run(
        session, workspace, ticket, started=utcnow(), status=RunStatus.RUNNING, code="RUNNING"
    )
    _link(session, undetermined, "n-weighed")
    _link(session, pending, "n-weighed")
    observed_outcome.settle_observed_outcomes(session)
    learning_outcomes.settle_runs(session, [undetermined.id, pending.id])
    session.commit()

    after = learning_outcomes.confidence_for(session, ["n-weighed"])["n-weighed"]
    assert (after.alpha, after.beta, after.observations) == (
        before.alpha,
        before.beta,
        before.observations,
    )


def test_an_undetermined_run_contributes_no_ladder_row(db_session: Session):
    """End to end, over the real write path rather than the arithmetic: a
    cancelled run's learnings settle with no rung, so `ladder_counts` and
    `confidence_for` see nothing."""
    from loregarden.services import learning_outcomes

    session, workspace, ticket = _world(db_session, "undetermined-weight")
    run = _run(session, workspace, ticket, started=T0, status=RunStatus.CANCELLED)
    session.add(
        LearningApplication(
            run_id=run.id, node_id="n-undetermined", workspace_id=workspace.id, ticket_id=ticket.id
        )
    )
    session.commit()

    observed_outcome.settle_observed_outcomes(session)
    learning_outcomes.settle_runs(session, [run.id])
    session.commit()

    assert learning_outcomes.ladder_counts(session, "n-undetermined") == dict.fromkeys(
        OutcomeRung, 0
    )
    assert (
        learning_outcomes.confidence_for(session, ["n-undetermined"])["n-undetermined"].observations
        == 0
    )


def test_a_reroute_artifact_in_the_window_is_read_from_the_record(db_session: Session):
    """`collect_signals` is the only database reader, so its read is worth one
    behavioural test rather than only hand-built signals."""
    session, workspace, ticket = _world(db_session, "reroute-read")
    run = _run(session, workspace, ticket, started=T0)
    session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=REWORK_FEEDBACK_KIND,
            title=rework_feedback_artifact_title(STAGE),
            created_at=T0 + timedelta(minutes=30),
        )
    )
    session.commit()
    _run(session, workspace, ticket, started=T0 + timedelta(hours=1), code="R2")

    signals = collect_signals(session, run)

    assert OutcomeRung.REROUTED in signals.rungs
    assert derive_outcome(signals) == Graded(rung=OutcomeRung.REROUTED)


def test_a_block_classified_for_another_stage_is_not_this_runs(db_session: Session):
    session, workspace, ticket = _world(db_session, "other-stage-block")
    run = _run(session, workspace, ticket, started=T0)
    session.add(
        DomainEvent(
            type=EventType.ORCHESTRATOR_DECISION,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            payload_json=json.dumps(
                {"stage_key": "review", "decision": OrchestratorDecision.CLASSIFIED_BLOCK.value}
            ),
            created_at=T0 + timedelta(minutes=1),
        )
    )
    session.commit()

    assert OutcomeRung.BLOCKED not in collect_signals(session, run).rungs


def test_an_artifact_of_the_wrong_kind_with_the_right_title_is_not_a_reroute(db_session: Session):
    """The ledger is (kind, title), not title alone: a log named like the
    feedback artifact must not grade a run."""
    session, workspace, ticket = _world(db_session, "wrong-kind")
    run = _run(session, workspace, ticket, started=T0)
    session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=ArtifactKind.LOG,
            title=rework_feedback_artifact_title(STAGE),
            created_at=T0 + timedelta(minutes=30),
        )
    )
    session.commit()
    _run(session, workspace, ticket, started=T0 + timedelta(hours=1), code="R2")

    assert collect_signals(session, run).rungs == frozenset()
