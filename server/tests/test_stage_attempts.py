"""The nine attempt-counting rules — one named test each, each inverted-sensitive.

`lg-cycles-one-2852` AC1, second half. A cycle's numerator is "counted stage
attempts", and the counting is not obvious: four review lanes in one round are
*one* attempt, a harness failure is *none*, and an ask run answers an earlier
stage rather than attempting its own. The rule table is in the ticket
description and checkpointed on run `run_d904e3`.

Counted attempts of a stage = **max over that stage's agents of that agent's
counted run count on that stage**. `dispatch_key` is deliberately not read: it
is empty on 5270 of 6861 live rows, so a rule built on it would work on new
tickets and silently over-count every historical parallel stage.

Every test here is written so that *inverting its rule* fails it: the piece
always carries at least one run that does count, so a rule that drops
everything cannot pass by returning zero, and a rule that counts everything
cannot pass by returning the run total.

The `break` half of this suite is at the bottom, under
"Rules a wrong implementation would still satisfy" — each of those names the
mutation it kills.
"""

from __future__ import annotations

import json

import pytest
from loregarden.models.domain import (
    AgentRun,
    BlockKind,
    RunStatus,
    RunUsageStatus,
    TicketState,
    WorkflowTemplate,
    Workspace,
)
from loregarden.services.stages.stage_attempts import AttemptExclusion, stage_attempts
from sqlmodel import Session, select
from tests.cycle_fixtures import (
    DONE_STAGE,
    agent_stage,
    make_cycles_workspace,
    make_piece,
    make_run,
    make_template,
)

#: A workflow with the three shapes the rules distinguish: a classify stage, a
#: plain agent stage, a parallel stage with four lanes, and a gate. Plus the
#: agentless terminal marker, which names no agent and so is not attemptable.
STAGES = [
    agent_stage("triage", 1, agent_id="ticket_scoper", stage_type="classify"),
    agent_stage("implement", 2, agent_id="backend_implementer"),
    dict(
        agent_stage("review", 3, agent_id=""),
        stage_type="parallel",
        parallel_agents=[
            {"agent_id": "architecture_reviewer"},
            {"agent_id": "static_qa"},
            {"agent_id": "security_reviewer"},
            {"agent_id": "visual_qa"},
        ],
    ),
    agent_stage("gate", 4, agent_id="gatekeeper", stage_type="gate"),
    DONE_STAGE,
]

ATTEMPTABLE = ("triage", "implement", "review", "gate")

LANES = ("architecture_reviewer", "static_qa", "security_reviewer", "visual_qa")


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="world")
def world_fixture(session) -> tuple[Workspace, WorkflowTemplate]:
    template = make_template(session, slug="nine-rules", stages=STAGES)
    return make_cycles_workspace(session, template), template


@pytest.fixture(name="piece")
def piece_fixture(session, world):
    workspace, template = world
    return make_piece(
        session,
        workspace,
        template,
        external_id="rules-1",
        stages=STAGES,
        state=TicketState.IN_PROGRESS,
    )


def counts(session, piece, keys: tuple[str, ...] = ATTEMPTABLE):
    return stage_attempts(session, ticket_id=piece.id, attemptable_stage_keys=list(keys))


def _one_good_run(session, piece) -> None:
    """A run that unambiguously counts, so no test can pass by counting nothing."""
    make_run(session, piece, stage_key="implement", agent_id="backend_implementer")


# ---------------------------------------------------------------------------
# The nine rules
# ---------------------------------------------------------------------------


def test_a_run_outside_this_pieces_workflow_does_not_count(session, piece):
    """Rule 1. Membership in *this* piece's attemptable stage set is the filter.

    `stage_key` is never empty in 6861 live rows — chat runs carry
    `stage_key='home-chat'` and other templates contribute `survey`, `learning`,
    `script_review` — so emptiness cannot be the discriminator, and 154
    `home-chat` runs would otherwise read as cycles.
    """
    _one_good_run(session, piece)
    make_run(session, piece, stage_key="home-chat", agent_id="baxter")
    make_run(session, piece, stage_key="survey", agent_id="surveyor")
    make_run(session, piece, stage_key="learning", agent_id="learning_agent")

    result = counts(session, piece)

    assert result.total == 1
    assert result.attempts["implement"] == 1
    assert {d.stage_key for d in result.discarded} == {"home-chat", "survey", "learning"}
    assert {d.reason for d in result.discarded} == {AttemptExclusion.OUTSIDE_WORKFLOW}


def test_a_classify_stage_counts_one_per_round(session, piece):
    """Rule 2. Route resolution is not a run: two triage rounds are two attempts."""
    make_run(session, piece, stage_key="triage", agent_id="ticket_scoper", run_code="t-1")
    make_run(session, piece, stage_key="triage", agent_id="ticket_scoper", run_code="t-2")
    _one_good_run(session, piece)

    result = counts(session, piece)

    assert result.attempts["triage"] == 2
    assert result.total == 3


def test_a_skipped_stage_counts_no_attempts(session, piece):
    """Rule 3. A stage nobody ran reports 0 — and is still a key in the result.

    The key has to be there: the divisor is the attemptable stage *count*, and a
    result that only names stages with runs would make a skipped stage vanish
    from the arithmetic instead of making the piece cost less than 1.0.
    """
    _one_good_run(session, piece)

    result = counts(session, piece)

    assert result.attempts["gate"] == 0
    assert set(result.attempts) == set(ATTEMPTABLE)


def test_parallel_lanes_in_one_round_count_one(session, piece):
    """Rule 4. Four reviewers in one round are one trip through `review`.

    §4.2 counts work cycles, not what they consumed. Counting lanes would make a
    straight-through trip on the default 10-stage workflow 1.3 rather than AC1's
    pinned 1.0; tokens-per-cycle is the measure that notices an expensive stage.
    """
    for lane in LANES:
        make_run(session, piece, stage_key="review", agent_id=lane)
    _one_good_run(session, piece)

    result = counts(session, piece)

    assert result.attempts["review"] == 1
    # All four lanes did real work: none of them is discarded, they are grouped.
    assert result.discarded == []
    assert result.counted_runs == 5


def test_a_partial_recheck_rounds_up_to_a_full_attempt(session, piece):
    """Rule 5. A recheck of only the two lanes that objected is a whole attempt.

    A deliberate overstatement of cost, recorded so it is not later read as a
    defect: the max over agents is 2 because two lanes ran twice.
    """
    for lane in LANES:
        make_run(session, piece, stage_key="review", agent_id=lane, run_code=f"{lane}-1")
    for lane in LANES[:2]:
        make_run(session, piece, stage_key="review", agent_id=lane, run_code=f"{lane}-2")
    _one_good_run(session, piece)

    result = counts(session, piece)

    assert result.attempts["review"] == 2


def test_a_gate_autofix_rerun_counts_as_its_stages_attempt(session, piece):
    """Rule 6. The auto-fix re-runs a stage; that rerun is that stage's attempt."""
    make_run(session, piece, stage_key="implement", agent_id="backend_implementer", run_code="i-1")
    make_run(session, piece, stage_key="gate", agent_id="gatekeeper", run_code="g-1")
    # The gate failed and the auto-fix re-ran `implement`.
    make_run(session, piece, stage_key="implement", agent_id="backend_implementer", run_code="i-2")
    make_run(session, piece, stage_key="gate", agent_id="gatekeeper", run_code="g-2")

    result = counts(session, piece)

    assert result.attempts["implement"] == 2
    assert result.attempts["gate"] == 2
    assert result.total == 4


def test_an_ask_run_does_not_count(session, piece):
    """Rule 7. An ask answers an earlier stage; it is not an attempt of one.

    `asked_by_run_id` is non-empty on 5 live rows — real, and tiny.
    """
    asker = make_run(session, piece, stage_key="implement", agent_id="backend_implementer")
    make_run(
        session,
        piece,
        stage_key="triage",
        agent_id="ticket_scoper",
        run_code="ask-1",
        asked_by_run_id=asker.id,
        resumed_from_run_id=asker.id,
    )

    result = counts(session, piece)

    assert result.attempts["triage"] == 0
    assert result.total == 1
    assert [d.reason for d in result.discarded] == [AttemptExclusion.ASK_RUN]


def test_a_harness_failure_and_a_not_run_do_not_count_but_interrupted_does(session, piece):
    """Rule 8. A run that never got to do the work is not a trip; an interrupted one is.

    The fixture is a transient-retry pair: the harness-failed run is excluded and
    its successor is the round's single attempt. Live, 376 runs are
    `failure_kind=harness` and 59 are `usage_status=not_run` — including them
    would inflate every cycle figure by about 5%.
    """
    make_run(
        session,
        piece,
        stage_key="implement",
        agent_id="backend_implementer",
        run_code="harness",
        status=RunStatus.FAILED,
        failure_kind=BlockKind.HARNESS,
    )
    make_run(
        session,
        piece,
        stage_key="implement",
        agent_id="backend_implementer",
        run_code="retry",
    )
    make_run(
        session,
        piece,
        stage_key="gate",
        agent_id="gatekeeper",
        run_code="never-ran",
        usage_status=RunUsageStatus.NOT_RUN,
    )
    make_run(
        session,
        piece,
        stage_key="triage",
        agent_id="ticket_scoper",
        run_code="interrupted",
        usage_status=RunUsageStatus.INTERRUPTED,
    )

    result = counts(session, piece)

    assert result.attempts["implement"] == 1, "the retry is the round's one attempt"
    assert result.attempts["gate"] == 0
    assert result.attempts["triage"] == 1, "an interrupted run still did the work"
    assert {d.reason for d in result.discarded} == {
        AttemptExclusion.HARNESS_FAILURE,
        AttemptExclusion.USAGE_NOT_RUN,
    }


def test_a_grouped_run_counts_one_attempt_per_covered_stage_key(session, piece):
    """Rule 9. One run covering N stages is N attempts.

    DECLARED UNEXERCISED: `agent_group_key` is non-empty on 0 of 6861 live rows,
    so this rule rests on the column's docstring alone and is exercised
    synthetically here. A reviewer must not read this test as evidence from
    production.
    """
    make_run(
        session,
        piece,
        stage_key="triage",
        agent_id="ticket_scoper",
        run_code="grouped",
        agent_group_key="front-of-pipeline",
        covered_stage_keys_json=json.dumps(["triage", "implement"]),
    )

    result = counts(session, piece)

    assert result.attempts["triage"] == 1
    assert result.attempts["implement"] == 1
    assert result.total == 2


def test_every_discarded_run_carries_its_exclusion_rule(session, piece):
    """No silent drop: a reader can ask why any run did not count.

    The counter's version of *No silent failures*. The invariant is total —
    every run on the piece is either counted or discarded with a named reason —
    so a rule that drops a run it does not recognise fails here rather than
    deflating a cycle figure nobody re-derives.
    """
    _one_good_run(session, piece)
    make_run(session, piece, stage_key="home-chat", agent_id="baxter")
    make_run(
        session,
        piece,
        stage_key="gate",
        agent_id="gatekeeper",
        run_code="harness",
        status=RunStatus.FAILED,
        failure_kind=BlockKind.HARNESS,
    )
    make_run(
        session,
        piece,
        stage_key="triage",
        agent_id="ticket_scoper",
        run_code="ask",
        asked_by_run_id="whoever",
    )

    result = counts(session, piece)

    on_the_piece = _run_ids(session, piece)
    assert result.counted_runs + len(result.discarded) == len(on_the_piece)
    assert {d.run_id for d in result.discarded} <= on_the_piece
    assert all(isinstance(d.reason, AttemptExclusion) for d in result.discarded)
    assert all(d.reason for d in result.discarded), "a reason may not be empty"


# ---------------------------------------------------------------------------
# Rules a wrong implementation would still satisfy
#
# Each test below names the smallest change to a correct implementation that the
# ten tests above would not have caught.
# ---------------------------------------------------------------------------


def test_dispatch_key_is_not_read_for_round_grouping(session, piece):
    """Weakness: grouping rounds by `dispatch_key` passes every test above.

    It is empty on 5270 of 6861 live rows, so the rule would work on new tickets
    and under-count every historical rerun. Here two genuine `implement` rounds
    share one `dispatch_key` — a `dispatch_key`-grouped counter says 1.
    """
    for n in (1, 2):
        make_run(
            session,
            piece,
            stage_key="implement",
            agent_id="backend_implementer",
            run_code=f"i-{n}",
            dispatch_key="orch:x|implement|backend_implementer|skill||1",
        )

    assert counts(session, piece).attempts["implement"] == 2


def test_four_lanes_sharing_one_empty_dispatch_key_are_still_one_attempt(session, piece):
    """Weakness: the mirror of the above — an empty `dispatch_key` on every lane.

    A counter that grouped by `(stage_key, dispatch_key)` would see one group of
    four rows here and might report 4, or 1, depending on which way it folded.
    Max-over-agents answers 1 without reading the column at all.
    """
    for lane in LANES:
        make_run(session, piece, stage_key="review", agent_id=lane, dispatch_key="")

    assert counts(session, piece).attempts["review"] == 1


def test_a_work_failure_counts_as_an_attempt(session, piece):
    """Weakness: excluding every FAILED run, not just the harness ones.

    A run that did the work and had its result refused (`failure_kind=work`) is a
    trip through the stage — that is what a review bounce *is*. 266 of the 642
    live failures are not harness failures.
    """
    make_run(
        session,
        piece,
        stage_key="implement",
        agent_id="backend_implementer",
        status=RunStatus.FAILED,
        failure_kind=BlockKind.WORK,
    )

    assert counts(session, piece).attempts["implement"] == 1
    assert counts(session, piece).discarded == []


def test_a_failed_run_with_no_failure_kind_counts(session, piece):
    """Weakness: reading a null `failure_kind` as harness.

    Rule 8 names one conjunction — FAILED *and* HARNESS. A run whose kind was
    never recorded is unknown, and unknown is not harness.
    """
    make_run(
        session,
        piece,
        stage_key="implement",
        agent_id="backend_implementer",
        status=RunStatus.FAILED,
        failure_kind=None,
    )

    assert counts(session, piece).attempts["implement"] == 1


def test_a_harness_kind_on_a_succeeded_run_still_counts(session, piece):
    """Weakness: reading `failure_kind` without the status beside it.

    The conjunction runs both ways. `failure_kind` is only meaningful on a
    FAILED row, and a counter keyed on the kind alone would drop a succeeded run.
    """
    make_run(
        session,
        piece,
        stage_key="implement",
        agent_id="backend_implementer",
        status=RunStatus.SUCCEEDED,
        failure_kind=BlockKind.HARNESS,
    )

    assert counts(session, piece).attempts["implement"] == 1


def test_another_tickets_run_on_the_same_stage_does_not_count(session, world, piece):
    """Weakness: filtering by `stage_key` membership and forgetting the ticket.

    Both pieces share a template, so both have an `implement` stage. A query
    scoped only by stage key would add the neighbour's runs to this piece.
    """
    workspace, template = world
    neighbour = make_piece(session, workspace, template, external_id="rules-2", stages=STAGES)
    for n in (1, 2, 3):
        make_run(
            session,
            neighbour,
            stage_key="implement",
            agent_id="backend_implementer",
            run_code=f"n-{n}",
        )
    _one_good_run(session, piece)

    assert counts(session, piece).attempts["implement"] == 1


def test_a_grouped_run_ignores_covered_keys_outside_the_workflow(session, piece):
    """Weakness: counting `len(covered_stage_keys)` instead of the overlap.

    Rule 9 says "one per covered key **in the workflow**". A group listing a key
    this piece's workflow does not have must not invent an attempt for it.
    """
    make_run(
        session,
        piece,
        stage_key="triage",
        agent_id="ticket_scoper",
        run_code="grouped",
        agent_group_key="g",
        covered_stage_keys_json=json.dumps(["triage", "ui-design", "script_review"]),
    )

    result = counts(session, piece)

    assert result.total == 1
    assert result.attempts["triage"] == 1


def test_a_grouped_run_covering_nothing_in_this_workflow_is_discarded(session, piece):
    """Weakness: treating a non-empty `covered_stage_keys` as proof of membership.

    Caught a surviving mutant: dropping the membership filter from the fan-out
    left every assertion above green, because the result only names attemptable
    keys. A group covering ONLY another template's keys has to come back
    discarded with a reason, not counted as work on this piece.
    """
    _one_good_run(session, piece)
    make_run(
        session,
        piece,
        stage_key="implement",
        agent_id="backend_implementer",
        run_code="grouped-elsewhere",
        agent_group_key="g",
        covered_stage_keys_json=json.dumps(["ui-design", "script_review"]),
    )

    result = counts(session, piece)

    assert result.total == 1
    assert result.counted_runs == 1
    assert [d.reason for d in result.discarded] == [AttemptExclusion.OUTSIDE_WORKFLOW]


def test_a_grouped_ask_run_is_still_discarded(session, piece):
    """Weakness: applying rule 9 before rules 1, 7 and 8.

    Order matters: a grouped run that never did the work must not be fanned out
    into N attempts. The exclusions decide first, the fan-out second.
    """
    _one_good_run(session, piece)
    make_run(
        session,
        piece,
        stage_key="triage",
        agent_id="ticket_scoper",
        run_code="grouped-ask",
        agent_group_key="g",
        covered_stage_keys_json=json.dumps(["triage", "gate"]),
        asked_by_run_id="whoever",
    )

    result = counts(session, piece)

    assert result.attempts["triage"] == 0
    assert result.attempts["gate"] == 0
    assert [d.reason for d in result.discarded] == [AttemptExclusion.ASK_RUN]


def test_lanes_with_uneven_rerun_counts_take_the_max_not_the_mean(session, piece):
    """Weakness: averaging, summing, or counting distinct agents instead of max.

    Three lanes ran once and one ran three times. Max is 3; the sum is 6, the
    mean is 1.5, and the distinct-agent count is 4. Only one of those is a
    number of rounds.
    """
    for lane in LANES:
        make_run(session, piece, stage_key="review", agent_id=lane, run_code=f"{lane}-1")
    for n in (2, 3):
        make_run(session, piece, stage_key="review", agent_id=LANES[0], run_code=f"re-{n}")

    assert counts(session, piece).attempts["review"] == 3


def test_an_empty_attemptable_set_counts_nothing_and_raises_nothing(session, piece):
    """Weakness: assuming the caller always has stages.

    A workflow with no attemptable stage is a real case (AC1 reports None with a
    reason for it), and this counter is called before that branch is taken. It
    must answer, not divide or index.
    """
    _one_good_run(session, piece)

    result = stage_attempts(session, ticket_id=piece.id, attemptable_stage_keys=[])

    assert result.attempts == {}
    assert result.total == 0
    assert [d.reason for d in result.discarded] == [AttemptExclusion.OUTSIDE_WORKFLOW]


def test_a_piece_with_no_runs_reports_every_stage_at_zero(session, piece):
    """Weakness: returning an empty mapping for a piece nobody has run.

    AC1 pins an unstarted piece at 0.0 cycles, not None, so the numerator has to
    be an honest zero over a real divisor rather than an absence.
    """
    result = counts(session, piece)

    assert result.attempts == dict.fromkeys(ATTEMPTABLE, 0)
    assert result.total == 0
    assert result.counted_runs == 0
    assert result.discarded == []


def test_the_result_is_the_same_on_a_second_call(session, piece):
    """Weakness: an accumulating counter, or one that mutates its input.

    Determinism, stated: the same database answers the same way twice, and the
    caller's stage list comes back unmodified.
    """
    for lane in LANES:
        make_run(session, piece, stage_key="review", agent_id=lane)
    keys = list(ATTEMPTABLE)

    first = stage_attempts(session, ticket_id=piece.id, attemptable_stage_keys=keys)
    second = stage_attempts(session, ticket_id=piece.id, attemptable_stage_keys=keys)

    assert first.attempts == second.attempts
    assert keys == list(ATTEMPTABLE)


def _run_ids(session, piece) -> set[str]:
    return set(session.exec(select(AgentRun.id).where(AgentRun.ticket_id == piece.id)).all())
