"""Per-agent run stats: the observed four-rung ladder, as a Beta posterior.

lg-verdict-outcome-137, S8. What changed and why:

- the rate is the **not-clean share over graded runs**, read from
  `agent_runs.observed_outcome` — the oracle the control plane recorded — and
  not `failed / runs` over `RunStatus`, which is two levels and undamped;
- the interval is the **exact 2.5th and 97.5th Beta quantiles** under a
  Jeffreys prior, never the one-sided normal approximation
  `learning_confidence.lower_bound` uses. Reusing that approximation is the
  trap: for an agent with 0 not-clean runs out of 1 it returns 0.740 where the
  exact quantile is 0.853254, and that 85pp width is the whole reason the
  client's `MIN_RUNS_FOR_RATE` fade can be deleted;
- `AgentRunStats.failed` is **gone**. Posture is internal; both consumers
  (`client/src/lib/agentIndex.ts`, `client/src/components/studio/AgentIndex.tsx`)
  move in the same change.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from loregarden.models.domain import OutcomeRung, RunStatus, utcnow
from loregarden.services.agent_run_stats import AgentRunStats, agent_run_stats
from sqlalchemy import event
from sqlmodel import Session
from tests.factories import make_agent_run, make_workspace

#: The two pinned posteriors, to 1e-5. Jeffreys prior Beta(not_clean + .5,
#: clean_pass + .5), exact quantiles. The normal approximation returns 0.740
#: for the first, so it fails this.
THIN_INTERVAL = (0.000386, 0.853254)
WIDE_INTERVAL = (0.393380, 0.506255)
TOLERANCE = 1e-5


def _runs(
    session: Session,
    agent_id: str,
    *statuses: RunStatus,
    at: datetime | None = None,
    slug: str = "run-stats",
) -> None:
    workspace = make_workspace(session, slug=slug)
    for index, status in enumerate(statuses):
        fields = {"created_at": at} if at else {}
        make_agent_run(
            session,
            workspace_id=workspace.id,
            agent_id=agent_id,
            run_code=f"{agent_id}-{index}",
            status=status,
            **fields,
        )


def _graded(
    session: Session,
    agent_id: str,
    *,
    clean: int = 0,
    autofix: int = 0,
    rerouted: int = 0,
    blocked: int = 0,
    ungraded: int = 0,
    slug: str = "run-stats",
) -> None:
    """Finished runs carrying the rung the control plane observed.

    `ungraded` runs are finished and carry none — Pending or Undetermined; the
    index does not distinguish them and neither does the posterior.
    """
    workspace = make_workspace(session, slug=slug)
    rungs = (
        [OutcomeRung.CLEAN_PASS] * clean
        + [OutcomeRung.PASSED_AFTER_AUTOFIX] * autofix
        + [OutcomeRung.REROUTED] * rerouted
        + [OutcomeRung.BLOCKED] * blocked
        + [None] * ungraded
    )
    for index, rung in enumerate(rungs):
        make_agent_run(
            session,
            workspace_id=workspace.id,
            agent_id=agent_id,
            run_code=f"{agent_id}-g{index}",
            status=RunStatus.SUCCEEDED,
            observed_outcome=rung,
            observed_outcome_at=utcnow() if rung is not None else None,
        )


def _by_agent(client: TestClient) -> dict[str, dict]:
    response = client.get("/api/studio/agent-run-stats")
    assert response.status_code == 200
    return {row["agent_id"]: row for row in response.json()}


# ---------------------------------------------------------------------------
# The shape of the answer.
# ---------------------------------------------------------------------------


def test_the_stats_no_longer_carry_a_failed_count():
    """`failed / runs` is the two-level, undamped oracle this ticket replaces.
    Leaving the field would leave a second answer on the same screen."""
    assert "failed" not in AgentRunStats.model_fields


def test_the_stats_carry_the_posterior_and_the_dominant_rung():
    expected = {
        "graded",
        "ungraded",
        "not_clean",
        "observed_rate",
        "lower_bound",
        "upper_bound",
        "dominant_rung",
        "dominant_rung_count",
    }

    assert expected <= set(AgentRunStats.model_fields)


def test_graded_and_ungraded_account_for_every_finished_run(
    client: TestClient, db_session: Session
) -> None:
    """The denominator must be stated, not implied: an agent whose runs are
    mostly ungraded has a rate over few runs, and the table says so."""
    _graded(db_session, "repair", clean=4, rerouted=3, ungraded=5)
    _runs(db_session, "repair", RunStatus.RUNNING, slug="run-stats")

    row = _by_agent(client)["repair"]

    assert (row["graded"], row["ungraded"], row["runs"]) == (7, 5, 12)
    assert row["graded"] + row["ungraded"] == row["runs"]


def test_a_run_still_going_is_in_no_count_at_all(client: TestClient, db_session: Session) -> None:
    _graded(db_session, "static_qa", clean=1)
    _runs(db_session, "static_qa", RunStatus.RUNNING, RunStatus.QUEUED)

    row = _by_agent(client)["static_qa"]

    assert (row["runs"], row["graded"], row["ungraded"]) == (1, 1, 0)


def test_an_agent_with_only_unfinished_runs_is_listed_with_its_last_run(
    client: TestClient, db_session: Session
) -> None:
    started = datetime(2026, 10, 28, 12, 0, 0)
    _runs(db_session, "triage", RunStatus.RUNNING, at=started)

    row = _by_agent(client)["triage"]

    assert (row["runs"], row["graded"], row["ungraded"]) == (0, 0, 0)
    assert row["observed_rate"] is None
    assert row["last_run_at"].startswith("2026-10-28T12:00:00")


def test_leaves_out_runs_with_no_agent_id(client: TestClient, db_session: Session) -> None:
    _runs(db_session, "", RunStatus.FAILED)

    assert "" not in _by_agent(client)


def test_is_not_shadowed_by_the_agent_detail_route(client: TestClient) -> None:
    # `/agents/{slug}` would answer 404 "Agent not found" for a sibling path.
    assert client.get("/api/studio/agent-run-stats").json() == []


# ---------------------------------------------------------------------------
# The rate: not-clean over graded, all four rungs inside one number.
# ---------------------------------------------------------------------------


def test_not_clean_is_the_three_rungs_other_than_a_clean_pass(
    client: TestClient, db_session: Session
) -> None:
    """`passed_after_autofix` is 0.2% of graded rows so it barely moves the
    figure, but including it keeps all four levels inside one number."""
    _graded(db_session, "repair", clean=4, autofix=1, rerouted=2, blocked=1)

    row = _by_agent(client)["repair"]

    assert (row["graded"], row["not_clean"]) == (8, 4)
    assert row["observed_rate"] == pytest.approx(0.5)


def test_ungraded_runs_are_outside_the_denominator(client: TestClient, db_session: Session) -> None:
    """Counting them clean would flatter the agent unrecoverably — 8% of live
    rows carry no rung."""
    _graded(db_session, "planner", clean=5, rerouted=5, ungraded=90)

    row = _by_agent(client)["planner"]

    assert row["observed_rate"] == pytest.approx(0.5)
    assert row["graded"] == 10


def test_an_agent_whose_every_finished_run_is_ungraded_has_no_rate(
    client: TestClient, db_session: Session
) -> None:
    """Never 0%: "nothing measured" and "measured, nothing wrong" are different
    answers, and collapsing them is the defect the disposition contract ends."""
    _graded(db_session, "gatekeeper", ungraded=6)

    row = _by_agent(client)["gatekeeper"]

    assert (row["graded"], row["ungraded"]) == (0, 6)
    assert row["observed_rate"] is None
    assert row["lower_bound"] is None
    assert row["upper_bound"] is None


# ---------------------------------------------------------------------------
# The interval: EXACT Beta quantiles, not the normal approximation.
# ---------------------------------------------------------------------------


def test_one_clean_run_gets_the_exact_upper_quantile_not_the_normal_one(
    client: TestClient, db_session: Session
) -> None:
    """Beta(0.5, 1.5) q0.975 = 0.853254. The one-sided normal approximation
    `learning_confidence.lower_bound` uses returns 0.740 here, which is the
    whole point: the 85pp width is what replaces `MIN_RUNS_FOR_RATE`."""
    _graded(db_session, "python_reviewer", clean=1)

    row = _by_agent(client)["python_reviewer"]

    assert (row["lower_bound"], row["upper_bound"]) == pytest.approx(THIN_INTERVAL, abs=TOLERANCE)
    assert row["observed_rate"] == pytest.approx(0.0)


def test_a_large_sample_gets_the_exact_two_sided_interval(
    client: TestClient, db_session: Session
) -> None:
    """Beta(133.5, 163.5) = (0.393380, 0.506255) — 133 not-clean of 296 graded."""
    _graded(db_session, "repair", clean=163, rerouted=133)

    row = _by_agent(client)["repair"]

    assert (row["graded"], row["not_clean"]) == (296, 133)
    assert (row["lower_bound"], row["upper_bound"]) == pytest.approx(WIDE_INTERVAL, abs=TOLERANCE)


def test_the_interval_brackets_the_rate_and_narrows_with_evidence(
    client: TestClient, db_session: Session
) -> None:
    """A mutation guard: an interval that ignored its sample size would pass the
    two pinned cases if they were special-cased, and fail this."""
    _graded(db_session, "thin", clean=8, rerouted=2, slug="w-thin")
    _graded(db_session, "thick", clean=80, rerouted=20, slug="w-thick")

    rows = _by_agent(client)
    thin, thick = rows["thin"], rows["thick"]

    for row in (thin, thick):
        assert row["lower_bound"] <= row["observed_rate"] <= row["upper_bound"]
    assert thick["upper_bound"] - thick["lower_bound"] < thin["upper_bound"] - thin["lower_bound"]


def test_an_agent_with_no_clean_run_at_all_keeps_a_bounded_interval(
    client: TestClient, db_session: Session
) -> None:
    """Beta's quantiles stay inside [0, 1] at the edges, where a normal
    approximation runs off the end."""
    _graded(db_session, "doomed", blocked=3)

    row = _by_agent(client)["doomed"]

    assert row["observed_rate"] == pytest.approx(1.0)
    assert 0.0 < row["lower_bound"] < 1.0
    assert row["upper_bound"] == pytest.approx(1.0, abs=0.05)


# ---------------------------------------------------------------------------
# The dominant non-clean rung, with its count.
# ---------------------------------------------------------------------------


def test_the_dominant_rung_is_the_most_common_non_clean_one_with_its_count(
    client: TestClient, db_session: Session
) -> None:
    _graded(db_session, "repair", clean=10, rerouted=4, blocked=7, autofix=1)

    row = _by_agent(client)["repair"]

    assert (row["dominant_rung"], row["dominant_rung_count"]) == (OutcomeRung.BLOCKED.value, 7)


def test_a_clean_pass_is_never_the_dominant_rung(client: TestClient, db_session: Session) -> None:
    """The column names where an agent goes wrong. Naming `clean_pass` there
    would print the same label on nearly every row."""
    _graded(db_session, "planner", clean=50, rerouted=1)

    row = _by_agent(client)["planner"]

    assert (row["dominant_rung"], row["dominant_rung_count"]) == (OutcomeRung.REROUTED.value, 1)


def test_an_agent_with_no_non_clean_run_names_no_dominant_rung(
    client: TestClient, db_session: Session
) -> None:
    _graded(db_session, "spotless", clean=12)

    row = _by_agent(client)["spotless"]

    assert (row["dominant_rung"], row["dominant_rung_count"]) == (None, 0)


def test_a_tie_goes_to_the_worse_rung_so_the_answer_is_stable(
    client: TestClient, db_session: Session
) -> None:
    """Deterministic, and it names the worse of two equal hotspots: a block
    needed a person, a reroute did not."""
    _graded(db_session, "tied", rerouted=3, blocked=3)

    row = _by_agent(client)["tied"]

    assert (row["dominant_rung"], row["dominant_rung_count"]) == (OutcomeRung.BLOCKED.value, 3)


def test_the_stage_each_agent_fails_at_most_is_still_named(
    client: TestClient, db_session: Session
) -> None:
    """`worst_stage` stays on `RunStatus` in this ticket — re-basing it on the
    rung is sibling lg-verdict-outcome-3009. It must not be dropped here."""
    workspace = make_workspace(db_session, slug="run-stats-worst")
    for index, (stage, status) in enumerate(
        [
            ("integration-merge", RunStatus.FAILED),
            ("integration-merge", RunStatus.FAILED),
            ("triage", RunStatus.FAILED),
            ("implement", RunStatus.SUCCEEDED),
        ]
    ):
        make_agent_run(
            db_session,
            workspace_id=workspace.id,
            agent_id="repair",
            run_code=f"worst-{index}",
            stage_key=stage,
            status=status,
        )
    _graded(db_session, "planner", clean=1, slug="run-stats-worst")

    stats = _by_agent(client)

    assert (stats["repair"]["worst_stage"], stats["repair"]["worst_stage_failed"]) == (
        "integration-merge",
        2,
    )
    assert (stats["planner"]["worst_stage"], stats["planner"]["worst_stage_failed"]) == (None, 0)


# ---------------------------------------------------------------------------
# One grouped scan, however many agents there are.
# ---------------------------------------------------------------------------


def _count_queries(session: Session) -> tuple[list[AgentRunStats], int]:
    statements: list[str] = []

    def record(_conn, _cursor, statement, *_rest):
        statements.append(statement)

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        rows = agent_run_stats(session)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    selects = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
    return rows, len(selects)


def test_the_cost_is_one_grouped_scan_however_many_agents_there_are(
    db_session: Session,
) -> None:
    """Why the rung is PERSISTED rather than derived on read. A per-agent query
    is invisible at 34 agents and is the whole cost at 340."""
    for index in range(3):
        _graded(db_session, f"few-{index}", clean=2, rerouted=1, slug="scan-few")
    _, few = _count_queries(db_session)

    for index in range(27):
        _graded(db_session, f"many-{index}", clean=2, rerouted=1, slug="scan-many")
    rows, many = _count_queries(db_session)

    assert len(rows) == 30
    assert many == few
    assert many <= 2, f"{many} statements: the posterior must not query per agent"
