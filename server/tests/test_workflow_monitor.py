"""The monitor looks across runs for failure modes nothing else watches for.

Both bugs found while shipping PR #203 had been latent for an unknown period and
were found by reading code, not by any alarm.

Every threshold here is relative to the observed baseline rather than an absolute
constant, so the tests build the baseline they then measure against — a test that
hardcodes "4 attempts is thrash" would pass while the production threshold moved.
"""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from loregarden.models.domain import (
    AUTO_FIXABLE_CONDITIONS,
    AgentRun,
    Artifact,
    MonitorArtifactKind,
    MonitorCondition,
    OrchestrationRun,
    OrchestrationRunStatus,
    RunStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowTemplate,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.models.domain.workflow_monitor import MonitorFinding
from loregarden.services import workflow_monitor
from loregarden.services.builtin_orchestrator import STAGE_TIMEOUT_BUDGETS
from loregarden.services.escalation_lifecycle import ESCALATION_QUIET_DAYS
from loregarden.services.integration_merge_budget import INTEGRATION_MERGE_STAGE
from loregarden.services.runs.run_duration_stats import DEFAULT_LOOKBACK_DAYS, MIN_SAMPLES
from loregarden.services.triage_service import TRIAGE_AGENT_ID
from loregarden.services.workflow_monitor import (
    WORKSPACE_SCOPED,
    _runs,
    list_findings,
    record_findings,
    scan,
    sweep,
)
from sqlalchemy import event
from sqlalchemy.exc import InvalidRequestError
from sqlmodel import Session, select
from tests.factories import make_workspace, make_workspace_ticket


def _orchestration(db_session: Session, ticket: Ticket, code: str) -> str:
    """A real orchestration row: FKs are enforced on this engine (PR #165), so a
    made-up orchestration_run_id is rejected rather than quietly stored."""
    existing = db_session.exec(
        select(OrchestrationRun).where(OrchestrationRun.run_code == code)
    ).first()
    if existing:
        return existing.id
    run = OrchestrationRun(
        run_code=code,
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        status=OrchestrationRunStatus.RUNNING,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    return run.id


def _run(
    db_session: Session,
    ticket: Ticket,
    *,
    stage_key: str,
    orch_id: str | None = "orch-1",
    status: RunStatus = RunStatus.SUCCEEDED,
    agent_id: str = "backend_implementer",
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
) -> AgentRun:
    _run.counter = getattr(_run, "counter", 0) + 1
    run = AgentRun(
        run_code=f"run_{_run.counter}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id=agent_id,
        stage_key=stage_key,
        status=status,
        orchestration_run_id=_orchestration(db_session, ticket, orch_id) if orch_id else None,
        started_at=started_at,
        finished_at=finished_at,
    )
    db_session.add(run)
    db_session.commit()
    return run


def _conditions(findings) -> set[MonitorCondition]:
    return {f.condition for f in findings}


# --- AC1: scan mutates nothing ---------------------------------------------


def test_scan_mutates_nothing(db_session: Session):
    """AC1. Snapshotted across the scan, because a 'read-only' function that
    writes is the one defect this module cannot be allowed to have — it runs on
    the reconcile timer, against every ticket, unattended."""
    ticket = make_workspace_ticket(db_session, "monitor-readonly")
    template = WorkflowTemplate(slug="monitor-tpl", name="Monitor", stages_json="[]")
    db_session.add(template)
    db_session.commit()
    db_session.refresh(template)
    instance = WorkflowInstance(
        ticket_id=ticket.id,
        template_id=template.id,
        current_stage_key="implement",
        stages_json="{}",
    )
    db_session.add(instance)
    db_session.commit()
    for _ in range(8):
        _run(db_session, ticket, stage_key="implement")

    before_state = ticket.state
    before_stages = instance.stages_json
    before_artifacts = len(db_session.exec(select(Artifact)).all())

    scan(db_session)

    db_session.refresh(ticket)
    db_session.refresh(instance)
    assert ticket.state == before_state
    assert instance.stages_json == before_stages
    assert len(db_session.exec(select(Artifact)).all()) == before_artifacts


# --- AC3: the detections ----------------------------------------------------


def test_stage_thrash_fires_on_repeated_attempts_in_one_orchestration(db_session: Session):
    ticket = make_workspace_ticket(db_session, "monitor-thrash")
    for _ in range(9):
        _run(db_session, ticket, stage_key="implement", orch_id="orch-thrash")

    findings = [f for f in scan(db_session) if f.condition is MonitorCondition.STAGE_THRASH]
    assert len(findings) == 1
    assert findings[0].stage_key == "implement"
    assert findings[0].evidence["attempts"] == "9"


def test_a_normal_rework_round_is_not_thrash(db_session: Session):
    """The control. attempts_per_stage sits near 1.4 in this database, so two
    attempts is an ordinary reroute — a detector that fires on it reports every
    ticket and is therefore worth nothing."""
    ticket = make_workspace_ticket(db_session, "monitor-normal")
    for _ in range(2):
        _run(db_session, ticket, stage_key="implement", orch_id="orch-normal")

    assert MonitorCondition.STAGE_THRASH not in _conditions(scan(db_session))


def test_parallel_lanes_running_once_each_are_not_thrash(db_session: Session):
    """A parallel stage dispatches every lane in the same second. Counted
    together, four reviewers running once each read as "Stage 'review' ran 4
    times" on lg-machine-resource-1923, at THRASH_FLOOR exactly."""
    ticket = make_workspace_ticket(db_session, "monitor-lanes")
    for agent_id in ("architecture_reviewer", "static_qa", "security_reviewer", "visual_qa"):
        _run(db_session, ticket, stage_key="review", orch_id="orch-lanes", agent_id=agent_id)

    assert MonitorCondition.STAGE_THRASH not in _conditions(scan(db_session))


def test_one_lane_rerun_past_the_floor_is_thrash_and_names_its_agent(db_session: Session):
    ticket = make_workspace_ticket(db_session, "monitor-lane-thrash")
    _run(db_session, ticket, stage_key="review", orch_id="orch-lane-thrash", agent_id="static_qa")
    for _ in range(5):
        _run(
            db_session, ticket, stage_key="review", orch_id="orch-lane-thrash", agent_id="visual_qa"
        )

    findings = [f for f in scan(db_session) if f.condition is MonitorCondition.STAGE_THRASH]
    assert [(f.evidence["agent_id"], f.evidence["attempts"]) for f in findings] == [
        ("visual_qa", "5")
    ]


def test_unbudgeted_repeats_are_reported_separately(db_session: Session):
    """Runs with no orchestration run had no retry budget at all before 560."""
    ticket = make_workspace_ticket(db_session, "monitor-unbudgeted")
    for _ in range(4):
        _run(db_session, ticket, stage_key="triage-stage", orch_id=None)

    findings = [f for f in scan(db_session) if f.condition is MonitorCondition.UNBUDGETED_REPEAT]
    assert len(findings) == 1
    assert findings[0].evidence["attempts"] == "4"


def test_integration_merge_turns_are_not_unbudgeted_repeats(db_session: Session):
    """A milestone takes one merge turn per child that lands, never inside an
    orchestration, and `integration_merge_budget` bounds the retries on a tip.
    Counting them reported 15 milestones as repeats on the live database. The
    sibling stage in the same ticket is the control: the detector still fires."""
    ticket = make_workspace_ticket(db_session, "monitor-merge-turns")
    for _ in range(7):
        _run(db_session, ticket, stage_key=INTEGRATION_MERGE_STAGE, orch_id=None)
    for _ in range(3):
        _run(db_session, ticket, stage_key="triage-stage", orch_id=None)

    repeats = [f for f in scan(db_session) if f.condition is MonitorCondition.UNBUDGETED_REPEAT]
    assert [f.stage_key for f in repeats] == ["triage-stage"]


@pytest.mark.parametrize(
    ("days_ago", "thrashing"),
    [(ESCALATION_QUIET_DAYS + 1, False), (ESCALATION_QUIET_DAYS - 1, True)],
)
def test_thrash_counts_only_an_orchestration_that_dispatched_inside_the_quiet_window(
    db_session: Session, days_ago: int, thrashing: bool
):
    """A loop that ended is history: every live thrash finding was 8 to 96 days
    old on a ticket nothing was running, so its escalation bug could never close.
    One recent dispatch keeps the whole run's count, old attempts included."""
    ticket = make_workspace_ticket(db_session, f"monitor-thrash-age-{days_ago}")
    old = datetime.now(timezone.utc) - timedelta(days=ESCALATION_QUIET_DAYS + 30)
    for _ in range(3):
        _run(db_session, ticket, stage_key="implement", orch_id="orch-age", started_at=old)
    _run(
        db_session,
        ticket,
        stage_key="implement",
        orch_id="orch-age",
        started_at=datetime.now(timezone.utc) - timedelta(days=days_ago),
    )

    assert (MonitorCondition.STAGE_THRASH in _conditions(scan(db_session))) is thrashing


@pytest.mark.parametrize("closed_as", sorted(CLOSED_TICKET_STATES, key=lambda s: s.value))
def test_a_closed_ticket_holds_no_thrash_or_repeat_finding(db_session: Session, closed_as):
    """Both counts are lifetime tallies: a ticket that once thrashed and then
    finished would hold its finding forever, so its escalation bug could never
    read clear (84 of 111 live findings were on closed tickets)."""
    ticket = make_workspace_ticket(db_session, f"monitor-closed-{closed_as.value}")
    for _ in range(9):
        _run(db_session, ticket, stage_key="implement", orch_id=f"orch-{closed_as.value}")
    for _ in range(4):
        _run(db_session, ticket, stage_key="triage-stage", orch_id=None)
    ticket.state = closed_as
    db_session.add(ticket)
    db_session.commit()

    found = _conditions(scan(db_session))
    assert MonitorCondition.STAGE_THRASH not in found
    assert MonitorCondition.UNBUDGETED_REPEAT not in found


def test_a_blocked_ticket_still_holds_its_thrash_and_repeat_findings(db_session: Session):
    """The control: blocked is open work a person still has to settle."""
    ticket = make_workspace_ticket(db_session, "monitor-blocked-thrash")
    for _ in range(9):
        _run(db_session, ticket, stage_key="implement", orch_id="orch-blocked")
    for _ in range(4):
        _run(db_session, ticket, stage_key="triage-stage", orch_id=None)
    ticket.state = TicketState.BLOCKED
    db_session.add(ticket)
    db_session.commit()

    found = _conditions(scan(db_session))
    assert MonitorCondition.STAGE_THRASH in found
    assert MonitorCondition.UNBUDGETED_REPEAT in found


def test_chat_turns_are_not_counted_as_stage_dispatches(db_session: Session):
    """The wrong exhibit, made impossible.

    An earlier reading of this data reported one ticket with 28 runaway `triage`
    attempts. All 28 were Ticket Studio chat turns built by hand in
    agent_turn_runner._start_run — never stage dispatches, and filtered out of
    RunService.list_runs for the same reason. Counting them here would resurrect
    exactly that claim.
    """
    ticket = make_workspace_ticket(db_session, "monitor-chat")
    for _ in range(28):
        _run(db_session, ticket, stage_key="triage", orch_id=None, agent_id=TRIAGE_AGENT_ID)

    assert MonitorCondition.UNBUDGETED_REPEAT not in _conditions(scan(db_session))


def test_failure_clusters_are_relative_to_the_workspace_rate(db_session: Session):
    ticket = make_workspace_ticket(db_session, "monitor-cluster")
    for _ in range(12):
        _run(db_session, ticket, stage_key="testing", status=RunStatus.FAILED)
    for _ in range(40):
        _run(db_session, ticket, stage_key="implement", status=RunStatus.SUCCEEDED)

    findings = [f for f in scan(db_session) if f.condition is MonitorCondition.FAILURE_CLUSTER]
    assert [f.stage_key for f in findings] == ["testing"]


def test_a_uniformly_failing_pipeline_reports_no_cluster(db_session: Session):
    """The control for the test above, and the reason the rate is workspace-
    relative: when everything fails at the same rate, no stage is the outlier."""
    ticket = make_workspace_ticket(db_session, "monitor-uniform")
    for stage in ("testing", "implement"):
        for index in range(20):
            _run(
                db_session,
                ticket,
                stage_key=stage,
                status=RunStatus.FAILED if index % 2 else RunStatus.SUCCEEDED,
            )

    assert MonitorCondition.FAILURE_CLUSTER not in _conditions(scan(db_session))


def test_a_long_running_run_is_reported_as_stalled(db_session: Session):
    ticket = make_workspace_ticket(db_session, "monitor-stalled")
    _run(
        db_session,
        ticket,
        stage_key="implement",
        status=RunStatus.RUNNING,
        started_at=datetime.now(timezone.utc) - timedelta(hours=24),
    )

    findings = [f for f in scan(db_session) if f.condition is MonitorCondition.STALLED_RUN]
    assert len(findings) == 1
    assert findings[0].evidence["basis"] in {"stage median", "fallback"}


def test_a_stalled_run_reads_the_same_on_every_sweep(db_session: Session):
    """Text that counted elapsed time changed every 30s sweep, so the finding and
    its escalation Bug were rewritten for as long as the run stayed stalled."""
    ticket = make_workspace_ticket(db_session, "monitor-stalled-stable")
    _run(
        db_session,
        ticket,
        stage_key="implement",
        status=RunStatus.RUNNING,
        started_at=datetime.now(timezone.utc) - timedelta(hours=24),
    )

    def stalled():
        return next(f for f in scan(db_session) if f.condition is MonitorCondition.STALLED_RUN)

    first = stalled()
    with patch(
        "loregarden.services.workflow_monitor._utcnow",
        return_value=datetime.now(timezone.utc) + timedelta(hours=2),
    ):
        later = stalled()

    assert (later.summary, later.evidence) == (first.summary, first.evidence)


def test_a_run_that_just_started_is_not_stalled(db_session: Session):
    ticket = make_workspace_ticket(db_session, "monitor-fresh")
    _run(
        db_session,
        ticket,
        stage_key="implement",
        status=RunStatus.RUNNING,
        started_at=datetime.now(timezone.utc) - timedelta(minutes=2),
    )

    assert MonitorCondition.STALLED_RUN not in _conditions(scan(db_session))


def test_an_unknown_skip_when_is_reported_as_rot(db_session: Session):
    """`should_skip_stage` fails open on an unknown condition, which is right at
    runtime — a typo must not prune a stage. The cost is that the stage silently
    never prunes, and nothing anywhere said so."""
    db_session.add(
        WorkflowTemplate(
            slug="rot-template",
            name="Rot",
            stages_json=json.dumps(
                [
                    {"key": "ui", "name": "UI", "order": 1, "skip_when": "has_acceptance_critera"},
                    {"key": "ok", "name": "Ok", "order": 2, "skip_when": "has_description"},
                    {"key": "done", "name": "Done", "order": 3, "terminal": True},
                ]
            ),
        )
    )
    db_session.commit()

    findings = [f for f in scan(db_session) if f.condition is MonitorCondition.SKIP_CONDITION_ROT]
    assert [f.stage_key for f in findings] == ["ui"]
    assert findings[0].evidence["skip_when"] == "has_acceptance_critera"


def test_scanning_one_ticket_skips_workspace_wide_conditions(db_session: Session):
    """A failure cluster is a property of the pipeline, not of the ticket that
    happened to be scanned — reporting it against one would misattribute it."""
    ticket = make_workspace_ticket(db_session, "monitor-scoped")
    for _ in range(12):
        _run(db_session, ticket, stage_key="testing", status=RunStatus.FAILED)

    assert not _conditions(scan(db_session, ticket_id=ticket.id)) & WORKSPACE_SCOPED


def _completed_stage_run(
    db_session: Session,
    ticket: Ticket,
    *,
    stage_key: str,
    seconds: float,
    code: str,
    status: RunStatus = RunStatus.SUCCEEDED,
) -> AgentRun:
    started = datetime.now(timezone.utc) - timedelta(days=1)
    return _run(
        db_session,
        ticket,
        stage_key=stage_key,
        orch_id=f"orch-{code}",
        status=status,
        started_at=started,
        finished_at=started + timedelta(seconds=seconds),
    )


def _timeout_floor_findings(db_session: Session):
    return [
        finding
        for finding in scan(db_session)
        if finding.condition is MonitorCondition.TIMEOUT_FLOOR_STALE
    ]


def test_timeout_floor_stale_reports_configured_floor_below_measured_p95(
    db_session: Session,
):
    """AC2. A configured stage with enough successful wall-clock samples gets a
    report-only stale-floor finding when the measured p95 exceeds the floor."""
    ticket = make_workspace_ticket(db_session, "monitor-timeout-stale")
    for index in range(MIN_SAMPLES):
        _completed_stage_run(
            db_session,
            ticket,
            stage_key="implement",
            seconds=1000,
            code=f"stale-{index}",
        )

    with patch.dict(STAGE_TIMEOUT_BUDGETS, {"implement": 600}, clear=True):
        findings = _timeout_floor_findings(db_session)

    assert len(findings) == 1
    finding = findings[0]
    assert finding.ticket_id == ""
    assert finding.stage_key == "implement"
    assert finding.evidence["configured_floor_seconds"] == "600"
    assert float(finding.evidence["measured_p95_seconds"]) == 1000
    assert finding.evidence["sample_count"] == str(MIN_SAMPLES)
    assert "completed under the ceiling" in finding.summary
    assert "understate the true tail" in finding.summary
    assert "completed under the ceiling" in finding.evidence["right_censoring_caveat"]
    assert "understate the true tail" in finding.evidence["right_censoring_caveat"]


def test_timeout_floor_does_not_report_when_configured_floor_covers_p95(
    db_session: Session,
):
    """AC2 control. Enough samples alone is not a finding; the configured floor
    has to be below the measured p95."""
    ticket = make_workspace_ticket(db_session, "monitor-timeout-covered")
    for index in range(MIN_SAMPLES):
        _completed_stage_run(
            db_session,
            ticket,
            stage_key="implement",
            seconds=1000,
            code=f"covered-{index}",
        )

    with patch.dict(STAGE_TIMEOUT_BUDGETS, {"implement": 1200}, clear=True):
        assert _timeout_floor_findings(db_session) == []


def test_timeout_floor_uses_p95_per_configured_stage_not_average_or_max(
    db_session: Session,
):
    """AC2/AC4. A scan can evaluate several configured stages at once, and must
    use p95: not the mean, not the max, and not the first budgeted stage only."""
    ticket = make_workspace_ticket(db_session, "monitor-timeout-p95-shape")
    for index in range(99):
        _completed_stage_run(
            db_session,
            ticket,
            stage_key="implement",
            seconds=100,
            code=f"max-control-low-{index}",
        )
    _completed_stage_run(
        db_session,
        ticket,
        stage_key="implement",
        seconds=1000,
        code="max-control-high",
    )

    for index in range(18):
        _completed_stage_run(
            db_session,
            ticket,
            stage_key="test-design",
            seconds=100,
            code=f"mean-control-low-{index}",
        )
    for index in range(2):
        _completed_stage_run(
            db_session,
            ticket,
            stage_key="test-design",
            seconds=1000,
            code=f"mean-control-high-{index}",
        )

    for index in range(MIN_SAMPLES):
        _completed_stage_run(
            db_session,
            ticket,
            stage_key="spec",
            seconds=900,
            code=f"multi-stage-{index}",
        )

    with patch.dict(
        STAGE_TIMEOUT_BUDGETS,
        {"implement": 500, "test-design": 500, "spec": 600},
        clear=True,
    ):
        findings = _timeout_floor_findings(db_session)

    assert {finding.stage_key for finding in findings} == {"test-design", "spec"}
    by_stage = {finding.stage_key: finding for finding in findings}
    assert float(by_stage["test-design"].evidence["measured_p95_seconds"]) > 500
    assert by_stage["test-design"].evidence["sample_count"] == "20"
    assert by_stage["spec"].evidence["sample_count"] == str(MIN_SAMPLES)


def test_timeout_floor_reports_insufficient_samples_without_stale_wording(
    db_session: Session,
):
    """AC3. Thin samples are visible as monitor findings, but they must not
    present a trusted p95 comparison or imply the configured floor is stale."""
    ticket = make_workspace_ticket(db_session, "monitor-timeout-thin")
    _completed_stage_run(
        db_session,
        ticket,
        stage_key="implement",
        seconds=1000,
        code="thin",
    )

    with patch.dict(STAGE_TIMEOUT_BUDGETS, {"implement": 600}, clear=True):
        findings = _timeout_floor_findings(db_session)

    assert len(findings) == 1
    finding = findings[0]
    assert finding.stage_key == "implement"
    assert finding.evidence["configured_floor_seconds"] == "600"
    assert finding.evidence["sample_count"] == "1"
    assert finding.evidence["min_samples"] == str(MIN_SAMPLES)
    assert "measured_p95_seconds" not in finding.evidence
    assert "p95" not in finding.summary.lower()
    assert "stale" not in finding.summary.lower()


def test_timeout_floor_samples_only_valid_successful_budgeted_stage_runs(
    db_session: Session,
):
    """AC4. Failed, cancelled, running, queued, unfinished, malformed, and
    unbudgeted-stage rows must not contribute to the timeout-floor comparison."""
    ticket = make_workspace_ticket(db_session, "monitor-timeout-filters")
    started = datetime.now(timezone.utc) - timedelta(days=1)
    _completed_stage_run(
        db_session,
        ticket,
        stage_key="implement",
        seconds=1000,
        code="valid",
    )
    _completed_stage_run(
        db_session,
        ticket,
        stage_key="implement",
        seconds=9000,
        code="failed",
        status=RunStatus.FAILED,
    )
    _completed_stage_run(
        db_session,
        ticket,
        stage_key="implement",
        seconds=9000,
        code="cancelled",
        status=RunStatus.CANCELLED,
    )
    _run(
        db_session,
        ticket,
        stage_key="implement",
        orch_id="orch-running",
        status=RunStatus.RUNNING,
        started_at=started,
    )
    _run(
        db_session,
        ticket,
        stage_key="implement",
        orch_id="orch-queued",
        status=RunStatus.QUEUED,
    )
    _run(
        db_session,
        ticket,
        stage_key="implement",
        orch_id="orch-unfinished",
        status=RunStatus.SUCCEEDED,
        started_at=started,
    )
    _run(
        db_session,
        ticket,
        stage_key="implement",
        orch_id="orch-zero",
        status=RunStatus.SUCCEEDED,
        started_at=started,
        finished_at=started,
    )
    _run(
        db_session,
        ticket,
        stage_key="implement",
        orch_id="orch-negative",
        status=RunStatus.SUCCEEDED,
        started_at=started,
        finished_at=started - timedelta(seconds=1),
    )
    _run(
        db_session,
        ticket,
        stage_key="",
        orch_id="orch-empty-stage",
        status=RunStatus.SUCCEEDED,
        started_at=started,
        finished_at=started + timedelta(seconds=9000),
    )
    for index in range(MIN_SAMPLES):
        _completed_stage_run(
            db_session,
            ticket,
            stage_key="unbudgeted-stage",
            seconds=9000,
            code=f"unbudgeted-{index}",
        )

    with patch.dict(STAGE_TIMEOUT_BUDGETS, {"implement": 600}, clear=True):
        findings = _timeout_floor_findings(db_session)

    assert [finding.stage_key for finding in findings] == ["implement"]
    assert findings[0].evidence["sample_count"] == "1"
    assert "measured_p95_seconds" not in findings[0].evidence


def test_timeout_floor_samples_are_isolated_to_the_scanned_workspace(
    db_session: Session,
):
    """AC1/AC4. A workspace monitor scan must not borrow successful samples
    from another workspace and turn a thin local sample into a trusted p95."""
    local_ticket = make_workspace_ticket(db_session, "monitor-timeout-local")
    make_workspace(db_session, slug="other-timeout-workspace")
    other_ticket = make_workspace_ticket(
        db_session,
        "monitor-timeout-other",
        slug="other-timeout-workspace",
    )
    _completed_stage_run(
        db_session,
        local_ticket,
        stage_key="implement",
        seconds=1000,
        code="workspace-local",
    )
    for index in range(MIN_SAMPLES):
        _completed_stage_run(
            db_session,
            other_ticket,
            stage_key="implement",
            seconds=9000,
            code=f"workspace-other-{index}",
        )

    with patch.dict(STAGE_TIMEOUT_BUDGETS, {"implement": 600}, clear=True):
        findings = _timeout_floor_findings(db_session)

    by_workspace = {finding.evidence["workspace_slug"]: finding for finding in findings}
    assert set(by_workspace) == {"loregarden", "other-timeout-workspace"}
    local = by_workspace["loregarden"]
    assert local.stage_key == "implement"
    assert local.evidence["sample_count"] == "1"
    assert local.evidence["min_samples"] == str(MIN_SAMPLES)
    assert "measured_p95_seconds" not in local.evidence
    assert "stale" not in local.summary.lower()
    other = by_workspace["other-timeout-workspace"]
    assert other.evidence["sample_count"] == str(MIN_SAMPLES)
    assert "measured_p95_seconds" in other.evidence
    assert all(finding.evidence["sample_count"] != "4" for finding in findings)


def test_timeout_floor_ignores_successes_outside_duration_stats_lookback(
    db_session: Session,
):
    """AC2/AC3/AC4. Stale historical successes must not manufacture a trusted
    p95; the monitor uses the same recency window as run_duration_stats."""
    ticket = make_workspace_ticket(db_session, "monitor-timeout-lookback")
    old_finished = datetime.now(timezone.utc) - timedelta(days=DEFAULT_LOOKBACK_DAYS + 5)
    for index in range(MIN_SAMPLES):
        _run(
            db_session,
            ticket,
            stage_key="implement",
            orch_id=f"orch-old-timeout-{index}",
            status=RunStatus.SUCCEEDED,
            started_at=old_finished - timedelta(seconds=9000),
            finished_at=old_finished,
        )

    with patch.dict(STAGE_TIMEOUT_BUDGETS, {"implement": 600}, clear=True):
        findings = _timeout_floor_findings(db_session)

    assert len(findings) == 1
    finding = findings[0]
    assert finding.stage_key == "implement"
    assert finding.evidence["sample_count"] == "0"
    assert finding.evidence["min_samples"] == str(MIN_SAMPLES)
    assert "measured_p95_seconds" not in finding.evidence
    assert "stale" not in finding.summary.lower()


def test_timeout_floor_stale_is_workspace_scoped_report_only(db_session: Session):
    """AC1. Timeout-floor stale findings are recomputed for workspace views,
    skipped for ticket scans, not persisted to artifacts, and not auto-fixable."""
    ticket = make_workspace_ticket(db_session, "monitor-timeout-report-only")
    for index in range(MIN_SAMPLES):
        _completed_stage_run(
            db_session,
            ticket,
            stage_key="implement",
            seconds=1000,
            code=f"report-only-{index}",
        )

    assert MonitorCondition.TIMEOUT_FLOOR_STALE not in AUTO_FIXABLE_CONDITIONS
    with patch.dict(STAGE_TIMEOUT_BUDGETS, {"implement": 600}, clear=True):
        assert not _conditions(scan(db_session, ticket_id=ticket.id)) & {
            MonitorCondition.TIMEOUT_FLOOR_STALE
        }
        sweep(db_session)
        persisted = {json.loads(row.content_json)["condition"] for row in _finding_rows(db_session)}
        listed = _conditions(list_findings(db_session))

    assert MonitorCondition.TIMEOUT_FLOOR_STALE.value not in persisted
    assert MonitorCondition.TIMEOUT_FLOOR_STALE in listed


def test_timeout_floor_scan_never_recalibrates_configured_budget_table(
    db_session: Session,
):
    """AC1/AC5. The monitor is a reader: even an obviously stale floor must not
    rewrite STAGE_TIMEOUT_BUDGETS for future dispatches."""
    ticket = make_workspace_ticket(db_session, "monitor-timeout-no-recalibration")
    for index in range(MIN_SAMPLES):
        _completed_stage_run(
            db_session,
            ticket,
            stage_key="implement",
            seconds=9000,
            code=f"no-recalibration-{index}",
        )

    with patch.dict(STAGE_TIMEOUT_BUDGETS, {"implement": 600}, clear=True):
        findings = _timeout_floor_findings(db_session)
        assert STAGE_TIMEOUT_BUDGETS == {"implement": 600}

    assert [finding.stage_key for finding in findings] == ["implement"]


# --- AC4: findings persist, upserted ----------------------------------------


def _finding_rows(db_session: Session) -> list[Artifact]:
    return list(
        db_session.exec(
            select(Artifact).where(Artifact.kind == MonitorArtifactKind.FINDING.value)
        ).all()
    )


def test_a_repeated_finding_upserts_rather_than_appending(db_session: Session):
    """AC4. record_gate_evaluation appends, which is why `context` is the largest
    artifact kind in the database; on the reconcile timer this would beat that
    inside a week."""
    ticket = make_workspace_ticket(db_session, "monitor-upsert")
    for _ in range(9):
        _run(db_session, ticket, stage_key="implement", orch_id="orch-upsert")

    sweep(db_session)
    sweep(db_session)
    sweep(db_session)

    rows = _finding_rows(db_session)
    assert len(rows) == 1
    payload = json.loads(rows[0].content_json)
    assert payload["occurrences"] == 3
    assert payload["first_seen"] <= payload["last_seen"]


def test_a_finding_whose_condition_cleared_is_gone_after_the_next_sweep(db_session: Session):
    """The ticket page reads these as "needs attention". A run that stalled once
    still read "stalled run · implement" a day after it finished."""
    ticket = make_workspace_ticket(db_session, "monitor-cleared")
    run = _run(
        db_session,
        ticket,
        stage_key="implement",
        status=RunStatus.RUNNING,
        started_at=datetime.now(timezone.utc) - timedelta(hours=24),
    )
    sweep(db_session)
    assert MonitorCondition.STALLED_RUN in _conditions(
        list_findings(db_session, ticket_id=ticket.id)
    )

    run.status = RunStatus.SUCCEEDED
    db_session.add(run)
    db_session.commit()
    sweep(db_session)

    assert MonitorCondition.STALLED_RUN not in _conditions(
        list_findings(db_session, ticket_id=ticket.id)
    )


def test_clearing_leaves_findings_the_scan_does_not_own(db_session: Session):
    """Invariant findings escalate over their whole history, and the scan never
    reproduces them; a sweep that cleared them would erase that history."""
    ticket = make_workspace_ticket(db_session, "monitor-not-ours")
    title = f"{MonitorCondition.INVARIANT_REENTERED.value}:some-invariant"
    db_session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=MonitorArtifactKind.FINDING.value,
            title=title,
            content_json=json.dumps(
                {"condition": MonitorCondition.INVARIANT_REENTERED.value, "stage_key": ""}
            ),
        )
    )
    db_session.commit()

    sweep(db_session)

    assert [row.title for row in _finding_rows(db_session)] == [title]


def test_clearing_counts_and_commits_what_it_removed(db_session: Session):
    ticket = make_workspace_ticket(db_session, "monitor-count")
    stale = f"{MonitorCondition.STALLED_RUN.value}:implement"
    db_session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=MonitorArtifactKind.FINDING.value,
            title=stale,
            content_json=json.dumps(
                {"condition": MonitorCondition.STALLED_RUN.value, "stage_key": "implement"}
            ),
        )
    )
    db_session.commit()

    assert workflow_monitor.clear_resolved_findings(db_session, []) == 1
    with Session(db_session.get_bind()) as other:
        assert other.exec(select(Artifact).where(Artifact.title == stale)).all() == []
    assert workflow_monitor.clear_resolved_findings(db_session, []) == 0


def test_workspace_scoped_findings_are_not_persisted(db_session: Session):
    """They have no ticket_id, and artifacts.ticket_id is NOT NULL behind an
    enforced foreign key. Recomputed on read instead of hung on a invented row."""
    ticket = make_workspace_ticket(db_session, "monitor-ws")
    for _ in range(12):
        _run(db_session, ticket, stage_key="testing", status=RunStatus.FAILED)
    for _ in range(40):
        _run(db_session, ticket, stage_key="implement", status=RunStatus.SUCCEEDED)

    sweep(db_session)
    persisted = {json.loads(row.content_json)["condition"] for row in _finding_rows(db_session)}
    assert MonitorCondition.FAILURE_CLUSTER.value not in persisted

    # …but a reader still sees it.
    assert MonitorCondition.FAILURE_CLUSTER in _conditions(list_findings(db_session))


def test_record_findings_ignores_findings_with_no_ticket(db_session: Session):
    ticketless = MonitorFinding(
        condition=MonitorCondition.STALLED_RUN, stage_key="implement", summary="stalled"
    )
    assert record_findings(db_session, [ticketless]) == 0
    assert _finding_rows(db_session) == []


def test_a_recorded_finding_keeps_when_it_was_first_seen(db_session: Session):
    ticket = make_workspace_ticket(db_session, "monitor-first-seen")
    finding = MonitorFinding(
        condition=MonitorCondition.STALLED_RUN,
        ticket_id=ticket.id,
        stage_key="implement",
        summary="stalled",
    )
    first, later = (
        datetime(2026, 11, 1, tzinfo=timezone.utc),
        datetime(2026, 11, 2, tzinfo=timezone.utc),
    )

    with patch.object(workflow_monitor, "_utcnow", side_effect=[first, later]):
        touched = [record_findings(db_session, [finding]), record_findings(db_session, [finding])]

    assert touched == [1, 1]
    with Session(db_session.get_bind()) as fresh:
        (row,) = fresh.exec(
            select(Artifact).where(Artifact.kind == MonitorArtifactKind.FINDING.value)
        ).all()
    payload = json.loads(row.content_json)
    assert (payload["first_seen"], payload["last_seen"]) == (first.isoformat(), later.isoformat())
    assert payload["occurrences"] == 2


def test_an_empty_ticket_id_reads_as_every_ticket_not_as_a_half_answer(db_session: Session):
    """`list_findings` branches on `if ticket_id:` for the row filter and on
    `if ticket_id is None:` for the workspace-scoped half, so an empty string
    fell between them: every ticket's persisted findings, none of the recomputed
    workspace ones. A half-answer shaped exactly like a whole one.

    The client built that URL whenever its ticket id was empty, which is the
    state the workspace-wide view is *for*. The endpoint now normalises it.
    """
    from fastapi.testclient import TestClient
    from loregarden.db.session import get_session
    from loregarden.main import app

    ticket = make_workspace_ticket(db_session, "monitor-empty-id")
    for _ in range(12):
        _run(db_session, ticket, stage_key="testing", status=RunStatus.FAILED)
    for _ in range(40):
        _run(db_session, ticket, stage_key="implement", status=RunStatus.SUCCEEDED)
    sweep(db_session)

    app.dependency_overrides[get_session] = lambda: db_session
    try:
        client = TestClient(app)
        blank = client.get("/api/monitor/findings?ticket_id=").json()
        omitted = client.get("/api/monitor/findings").json()
    finally:
        app.dependency_overrides.pop(get_session, None)

    conditions = {row["condition"] for row in blank}
    assert MonitorCondition.FAILURE_CLUSTER.value in conditions, (
        "a workspace-scoped condition must survive an empty ticket_id"
    )
    assert blank == omitted


def test_list_findings_narrows_to_one_ticket(db_session: Session):
    first = make_workspace_ticket(db_session, "monitor-list-a")
    second = make_workspace_ticket(db_session, "monitor-list-b")
    for _ in range(9):
        _run(db_session, first, stage_key="implement", orch_id="orch-a")
    for _ in range(9):
        _run(db_session, second, stage_key="implement", orch_id="orch-b")
    sweep(db_session)

    scoped = list_findings(db_session, ticket_id=first.id)
    assert {f.ticket_id for f in scoped} == {first.id}


# --- AC5: cadence -----------------------------------------------------------


def test_the_sweep_is_registered_as_a_reconciliation_step():
    """AC5. reconcile_once already runs on a worker thread and already wraps each
    step so a bad pass cannot end the loop. A second `while True` would be a
    second way to wedge the process."""
    from loregarden.services.reconciliation import PERIODIC_STEPS

    assert "scan_workflow_monitor" in {step.name for step in PERIODIC_STEPS}


def test_a_failing_monitor_does_not_take_the_repair_sweeps_down(db_session: Session):
    """The monitor is report-only; the other steps are repair. If observing can
    break repairing, the observation is not worth having."""
    from unittest.mock import patch

    from loregarden.services import reconciliation, workflow_monitor

    # Patched inside workflow_monitor, NOT on reconciliation.monitor_sweep:
    # PERIODIC_STEPS holds a direct reference captured at import, so rebinding
    # the name in the importing module leaves the tuple pointing at the original
    # and the "control" would pass while proving nothing. `sweep` looks `scan`
    # up in its own module at call time, so this one actually takes.
    with patch.object(workflow_monitor, "scan", side_effect=RuntimeError("boom")):
        failed = reconciliation.reconcile_once(db_session)

    assert failed == ["scan_workflow_monitor"]


def test_the_sweep_does_not_load_run_output(db_session: Session):
    """`agent_runs` stores `stdout`/`stderr` inline, and the sweep never reads them.

    Loading the whole entity pulled every byte of every run's output into memory
    on each pass — 277MB across 1224 rows on the installation where this was
    found, at startup and then on the reconcile timer forever after. The sweep
    needs seven small columns; this pins that it asks for no more.

    Asserted against the SQL actually emitted rather than against attribute
    access: what costs the memory is the columns in the SELECT, and that is true
    of the statement regardless of what the identity map already happens to hold.
    """
    ticket = make_workspace_ticket(db_session, "monitor-payload")
    run = _run(db_session, ticket, stage_key="implement")
    run.stdout = "x" * 4096
    db_session.add(run)
    db_session.commit()

    selects: list[str] = []

    def record(_conn, _cursor, statement, _params, _context, _executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            selects.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        loaded = _runs(db_session, None)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert [r.id for r in loaded] == [run.id]
    assert loaded[0].stage_key == "implement"

    agent_run_selects = [sql for sql in selects if "agent_runs" in sql]
    assert agent_run_selects, "the sweep issued no query against agent_runs"
    for sql in agent_run_selects:
        assert "agent_runs.stdout" not in sql, sql
        assert "agent_runs.stderr" not in sql, sql


def test_reading_a_run_the_monitor_loaded_never_pulls_its_output(db_session: Session):
    """`agent_runs` stores output inline; a lazy load here was 277MB per sweep."""
    ticket = make_workspace_ticket(db_session, "monitor-no-output")
    ticket_id = ticket.id
    _run(db_session, ticket, stage_key="implement", orch_id=None)
    db_session.expunge_all()

    (run,) = _runs(db_session, ticket_id)

    with pytest.raises(InvalidRequestError):
        _ = run.stdout
    with pytest.raises(InvalidRequestError):
        _ = run.stderr


def test_a_sweep_records_before_it_escalates_and_escalates_before_it_repairs(
    db_session: Session,
):
    """Recording first keeps the evidence of what a repair removes; escalating
    from this sweep's start counts only findings this sweep saw again."""
    order: list[str] = []
    started: list[datetime] = []
    before = datetime.now(timezone.utc)

    def scanned(_session: Session) -> list[MonitorFinding]:
        order.append("scan")
        return []

    def escalated(_session: Session, *, sweep_started_at: datetime) -> None:
        order.append("escalate")
        started.append(sweep_started_at)

    def recorded(_session: Session, _findings: list[MonitorFinding]) -> int:
        order.append("record")
        return 7

    with (
        patch.object(workflow_monitor, "scan", side_effect=scanned),
        patch.object(workflow_monitor, "record_findings", side_effect=recorded),
        patch.object(workflow_monitor, "escalate_recurring_findings", side_effect=escalated),
        patch.object(
            workflow_monitor, "apply_autofixes", side_effect=lambda *_: order.append("repair")
        ),
        patch.object(
            workflow_monitor,
            "clear_resolved_findings",
            side_effect=lambda *_: order.append("clear"),
        ),
        patch.object(
            workflow_monitor, "_utcnow", side_effect=lambda: order.append("clock") or before
        ),
    ):
        assert sweep(db_session) == 7

    assert order == ["clock", "scan", "record", "escalate", "repair", "clear"]
    assert started == [before]
