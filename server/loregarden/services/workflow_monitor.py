"""Look across runs for the failure modes nothing currently watches for.

Both bugs found while shipping PR #203 had been latent for an unknown period and
were found by reading code, not by any alarm. This is the alarm.

Three decisions worth knowing before changing anything here.

**The substrate is `agent_runs`, not `domain_events`.** `EventBus.list_recent` is
the event log's only query and takes no filters, `GET /api/events` has no client
consumer, and `EventBus.subscribe` is dead code. Its coverage is a strict subset
of what `agent_runs` already indexes.

**Thresholds are relative to the observed baseline**, from
`run_duration_stats.load_duration_stats`, which returns None rather than
inventing a default when there is no history. An absolute constant would be a
lie the day the pipeline improves — and this codebase's own numbers move fast:
`testing` fails 36 times in 50 runs today.

**`scan` decides nothing.** It is read-only and returns findings. Whether a
thrashing stage is a converging rework loop is `rework_feedback`'s ledger to
judge, and that module holds `MAX_REWORK_REROUTES`. A second retry cap here
would be a competing authority on the same question.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from loregarden.core.stage_groups import emptied_groups, group_members
from loregarden.core.workflow_loader import get_template_stages_at_version
from loregarden.models.domain import (
    AUTO_FIXABLE_CONDITIONS,
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    Artifact,
    MonitorArtifactKind,
    MonitorCondition,
    MonitorMode,
    OrchestrationRun,
    OrchestrationRunStatus,
    RunStatus,
    StageStatus,
    Ticket,
    WorkflowInstance,
    WorkflowTemplate,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.models.domain.workflow_monitor import (
    AUTOFIX_REFUSED_TITLE,
    MonitorFinding,
    MonitorFindingView,
)
from loregarden.services.active_workspaces import active_workspaces
from loregarden.services.escalation_lifecycle import (
    ESCALATION_QUIET_DAYS,
    close_settled,
    recurring_settlements,
)
from loregarden.services.integration_merge_budget import INTEGRATION_MERGE_STAGE
from loregarden.services.interruption_messages import CONTROL_PLANE_DEATH_MESSAGES
from loregarden.services.monitor_escalation import escalate_recurring_findings
from loregarden.services.monitor_harness_cluster import detect_harness_failure_clusters
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_profile import (
    MonitorConfig,
    resolve_orchestration_profile,
)
from loregarden.services.runs.run_duration_stats import (
    MIN_SAMPLES,
    DurationStats,
    cached_duration_stats,
    load_stage_duration_profiles,
)
from loregarden.services.stages.stage_timeouts import STAGE_TIMEOUT_BUDGETS
from loregarden.services.studio_drift import detect_all_drift
from loregarden.services.studio_routing import SKIP_CONDITIONS
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.triage_service import TRIAGE_AGENT_ID
from loregarden.services.workflow_state import parse_stage_map, set_stage_status
from sqlalchemy.orm import load_only
from sqlmodel import Session, col, select

#: A stage is thrashing at twice the observed re-run rate, but never below four
#: attempts. The floor matters: `attempts_per_stage` is ~1.4 across this
#: database, and 2.8 attempts is an ordinary rework round, not a defect.
THRASH_FLOOR = 4

#: Repeats on the standalone path, which had no counter at all before 560.
#: Lower than THRASH_FLOOR because nothing else is watching this path.
UNBUDGETED_REPEAT_FLOOR = 3

#: A stage is a failure cluster at twice the workspace failure rate, over a
#: sample big enough for the rate to mean anything.
FAILURE_CLUSTER_MULTIPLE = 2.0
FAILURE_CLUSTER_MIN_RUNS = 10

#: A run is stalled at four times what that stage has ever taken. Falls back to
#: a flat bound only when the stage has no history to be multiplied.
STALL_MULTIPLE = 4.0
STALL_FALLBACK = timedelta(hours=6)


#: Blocking texts that this process wrote about ITSELF, so a stage carrying one
#: is blocked by plumbing rather than by a verdict. `INTERRUPTION_MESSAGES`
#: already curates the reload artifacts; the orphan sentinel is added because a
#: parent going terminal underneath a live run is the same kind of event.
#: Anything an agent wrote is deliberately excluded — see `_detect_unsettled_stages`.
SETTLEABLE_BLOCKING_MESSAGES = CONTROL_PLANE_DEATH_MESSAGES


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _as_aware(value: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes; comparing one to an aware `now` raises."""
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _runs(session: Session, ticket_id: str | None) -> list[AgentRun]:
    """Stage dispatches only.

    Two exclusions, both load-bearing. Rows with `agent_id == TRIAGE_AGENT_ID`
    are operator chat turns built by hand in
    `agent_turn_runner._start_run`; they never went through `start_run`, are not
    stage dispatches, and `RunService.list_runs` filters them out for the same
    reason. Counting them is precisely the wrong exhibit that made an earlier
    reading of this data claim one ticket had 28 runaway `triage` attempts.

    Rows with no `ticket_id` are workspace-scoped chat runs with no workflow to
    report a finding against.
    """
    statement = (
        select(AgentRun)
        .where(
            col(AgentRun.agent_id) != TRIAGE_AGENT_ID,
            col(AgentRun.ticket_id).is_not(None),
        )
        # The sweep reads seven small columns, and `agent_runs` stores
        # `stdout`/`stderr` inline — 277MB across 1224 rows on the installation
        # this was measured on. Loading the whole entity pulled every byte of it
        # into memory on each pass, at startup and then on the reconcile timer
        # forever after; unscoped, that read alone kept the app from serving.
        #
        # `raiseload` rather than plain deferral: a future reader who reaches for
        # `run.stdout` here should get an error naming the problem, not 1224
        # silent follow-up queries that reintroduce the cost invisibly.
        .options(
            load_only(
                AgentRun.id,
                AgentRun.agent_id,
                AgentRun.ticket_id,
                AgentRun.orchestration_run_id,
                AgentRun.stage_key,
                AgentRun.started_at,
                AgentRun.status,
                raiseload=True,
            )
        )
    )
    if ticket_id:
        statement = statement.where(col(AgentRun.ticket_id) == ticket_id)
    return list(session.exec(statement).all())


def _runs_of_open_tickets(session: Session, runs: list[AgentRun]) -> list[AgentRun]:
    """The runs whose ticket is still open.

    Thrash and repeat counts are lifetime tallies, so a finished ticket that once
    thrashed would hold its finding forever, and its escalation bug could never
    read clear: 84 of the 111 findings on the live database (2026-12-22) were
    on closed tickets, some done 105 days. Like the cursor, group and block
    detectors, these report only work that can still go wrong.
    """
    closed = set(
        session.exec(
            select(Ticket.id).where(col(Ticket.state).in_(list(CLOSED_TICKET_STATES)))
        ).all()
    )
    return [run for run in runs if run.ticket_id not in closed]


def _orchestrations_active_since(runs: list[AgentRun], cutoff: datetime) -> set[str]:
    """The orchestration runs with a dispatch at or after `cutoff`, or one not yet started."""
    active: set[str] = set()
    for run in runs:
        started = _as_aware(run.started_at)
        if run.orchestration_run_id and (started is None or started >= cutoff):
            active.add(run.orchestration_run_id)
    return active


def _detect_stage_thrash(runs: list[AgentRun], stats: DurationStats) -> list[MonitorFinding]:
    """One agent attempted one stage of one orchestration run far more than the baseline.

    Counted per agent: a parallel stage dispatches each of its lanes once in the
    same second, and counting the lanes together called four reviewers running
    once each "Stage 'review' ran 4 times".

    Only an orchestration run that dispatched within `ESCALATION_QUIET_DAYS` is
    counted. A loop that ended is history, and the ticket it left open is the
    idle and blocked detectors' to report: on the live database (2026-12-22)
    every thrash finding was 8 to 96 days old, on tickets nothing was running,
    so the escalation bugs they held could never close.
    """
    threshold = max(THRASH_FLOOR, round(stats.attempts_per_stage * 2))
    recent = _orchestrations_active_since(runs, _utcnow() - timedelta(days=ESCALATION_QUIET_DAYS))
    attempts: dict[tuple[str, str, str, str], int] = defaultdict(int)
    for run in runs:
        if run.orchestration_run_id not in recent or not run.stage_key:
            continue
        attempts[(run.ticket_id, run.orchestration_run_id, run.stage_key, run.agent_id)] += 1

    return [
        MonitorFinding(
            condition=MonitorCondition.STAGE_THRASH,
            ticket_id=ticket_id,
            stage_key=stage_key,
            summary=(
                f"Stage '{stage_key}' ran {agent_id} {count} times in one orchestration run "
                f"(baseline {stats.attempts_per_stage:.2f} attempts per stage)."
            ),
            evidence={
                "attempts": str(count),
                "threshold": str(threshold),
                "baseline_attempts_per_stage": f"{stats.attempts_per_stage:.2f}",
                "orchestration_run_id": orch_id,
                "agent_id": agent_id,
            },
        )
        for (ticket_id, orch_id, stage_key, agent_id), count in sorted(attempts.items())
        if count >= threshold
    ]


def _detect_unbudgeted_repeats(runs: list[AgentRun]) -> list[MonitorFinding]:
    """Repeat attempts with no orchestration run behind them.

    These are the runs the retry budget could not see before 560, which is how
    one ticket accumulated 28 attempts at a single stage across five days.

    Integration merge turns are not counted: they never run inside an
    orchestration, a milestone takes one per child that lands, and
    `integration_merge_budget` already bounds the retries on one tip. Counting
    them reported every milestone with three landings as a repeat.
    """
    attempts: dict[tuple[str, str], int] = defaultdict(int)
    for run in runs:
        if (
            run.orchestration_run_id
            or not run.stage_key
            or run.stage_key == INTEGRATION_MERGE_STAGE
        ):
            continue
        attempts[(run.ticket_id, run.stage_key)] += 1

    return [
        MonitorFinding(
            condition=MonitorCondition.UNBUDGETED_REPEAT,
            ticket_id=ticket_id,
            stage_key=stage_key,
            summary=(
                f"Stage '{stage_key}' was dispatched {count} times outside any orchestration run."
            ),
            evidence={"attempts": str(count), "threshold": str(UNBUDGETED_REPEAT_FLOOR)},
        )
        for (ticket_id, stage_key), count in sorted(attempts.items())
        if count >= UNBUDGETED_REPEAT_FLOOR
    ]


def _detect_failure_clusters(runs: list[AgentRun]) -> list[MonitorFinding]:
    """A stage failing far more often than the workspace as a whole.

    Workspace-relative, not absolute: a 30% failure rate is alarming in a healthy
    pipeline and unremarkable in one where everything fails.
    """
    finished = [run for run in runs if run.status in (RunStatus.SUCCEEDED, RunStatus.FAILED)]
    if not finished:
        return []
    overall = sum(1 for run in finished if run.status is RunStatus.FAILED) / len(finished)
    if overall <= 0:
        return []

    totals: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for run in finished:
        if not run.stage_key:
            continue
        bucket = totals[run.stage_key]
        bucket[0] += 1
        bucket[1] += 1 if run.status is RunStatus.FAILED else 0

    findings = []
    for stage_key, (total, failed) in sorted(totals.items()):
        if total < FAILURE_CLUSTER_MIN_RUNS:
            continue
        rate = failed / total
        if rate < overall * FAILURE_CLUSTER_MULTIPLE:
            continue
        findings.append(
            MonitorFinding(
                condition=MonitorCondition.FAILURE_CLUSTER,
                stage_key=stage_key,
                summary=(
                    f"Stage '{stage_key}' failed {failed} of {total} runs "
                    f"({rate:.0%}) against a workspace rate of {overall:.0%}."
                ),
                evidence={
                    "failed": str(failed),
                    "total": str(total),
                    "stage_rate": f"{rate:.2f}",
                    "workspace_rate": f"{overall:.2f}",
                },
            )
        )
    return findings


def _detect_stalled_runs(runs: list[AgentRun], stats: DurationStats) -> list[MonitorFinding]:
    """A run still RUNNING long past what its stage has ever taken."""
    now = _utcnow()
    findings = []
    for run in runs:
        if run.status is not RunStatus.RUNNING:
            continue
        started = _as_aware(run.started_at)
        if started is None:
            continue
        median = stats.stage_seconds(run.stage_key, run.agent_id)
        bound = timedelta(seconds=median * STALL_MULTIPLE) if median else STALL_FALLBACK
        elapsed = now - started
        if elapsed <= bound:
            continue
        findings.append(
            MonitorFinding(
                condition=MonitorCondition.STALLED_RUN,
                ticket_id=run.ticket_id,
                stage_key=run.stage_key or "",
                # Stated as the start, not the elapsed time. Text that grows on
                # every sweep rewrote the finding and its escalation Bug's
                # description every 30s for as long as the run stayed stalled;
                # the page already shows how long the finding has stood.
                summary=(
                    f"Run started {started:%Y-%m-%d %H:%M} UTC is still RUNNING, "
                    f"past the {bound.total_seconds() / 3600:.1f}h bound for this stage."
                ),
                evidence={
                    "run_id": run.id,
                    "started_at": started.isoformat(),
                    "bound_seconds": str(int(bound.total_seconds())),
                    "basis": "stage median" if median else "fallback",
                },
            )
        )
    return findings


def _detect_draft_drift(session: Session) -> list[MonitorFinding]:
    """Studio drafts that would roll back the template they publish to."""
    return [
        MonitorFinding(
            condition=MonitorCondition.DRAFT_DRIFT,
            summary=(
                f"Studio draft '{drift.slug}' differs from "
                f"{drift.published_template_slug}; publishing would overwrite the "
                "live workflow."
            ),
            evidence={
                "slug": drift.slug,
                "stages_added": ", ".join(drift.stages_added) or "-",
                "stages_removed": ", ".join(drift.stages_removed) or "-",
                "stages_changed": ", ".join(sorted(drift.stages_changed)) or "-",
                "workflow_gates_changed": str(
                    drift.draft_gate_commands != drift.template_gate_commands
                ).lower(),
                "stranded_tickets": str(drift.stranded.count),
            },
        )
        for drift in detect_all_drift(session)
        if drift.drifted
    ]


def _detect_skip_condition_rot(session: Session) -> list[MonitorFinding]:
    """A `skip_when` naming a condition no resolver knows.

    `should_skip_stage` fails open on an unknown condition, which is right at
    runtime — a typo must not prune a stage. But it means a stage carrying
    `has_acceptance_critera` never prunes and nothing anywhere says so. This is
    the only thing that would notice.
    """
    findings = []
    for template in session.exec(select(WorkflowTemplate)).all():
        for stage in json.loads(template.stages_json or "[]"):
            condition = stage.get("skip_when") or ""
            if not condition or condition in SKIP_CONDITIONS:
                continue
            findings.append(
                MonitorFinding(
                    condition=MonitorCondition.SKIP_CONDITION_ROT,
                    stage_key=stage.get("key", ""),
                    summary=(
                        f"Template '{template.slug}' stage '{stage.get('key')}' declares "
                        f"skip_when '{condition}', which no resolver knows — the stage "
                        "will never be pruned."
                    ),
                    evidence={
                        "template": template.slug,
                        "skip_when": condition,
                        "known": ", ".join(SKIP_CONDITIONS),
                    },
                )
            )
    return findings


#: Right-censoring note for every trusted p95 comparison. The sample only
#: contains runs that finished under whatever ceiling was in force then, so the
#: measured tail can sit below the true one. Every presentation of the number
#: carries this — the monitor is a reader, not a recalibrator.
_RIGHT_CENSORING_CAVEAT = (
    "The sample consists only of runs that completed under the ceiling then in "
    "force, so the measured p95 may understate the true tail."
)


def _detect_timeout_floor_stale(session: Session) -> list[MonitorFinding]:
    """Configured stage timeout floors that sit below measured successful p95.

    Report-only. Compares `STAGE_TIMEOUT_BUDGETS` against per-workspace
    successful wall-clock durations; never mutates the budget table or the
    dispatch path that reads it. Thin samples are visible as insufficient-data
    findings rather than trusted p95 comparisons. Stages absent from the budget
    table are ignored — this ticket watches configured floors going stale, not
    unconfigured stages going unnoticed.

    Evaluated per workspace so one workspace's thick history cannot launder
    another's thin sample into a trusted p95.
    """
    findings: list[MonitorFinding] = []
    for workspace in active_workspaces(session):
        profiles = load_stage_duration_profiles(session, workspace_id=workspace.id)
        for stage_key, floor_seconds in sorted(STAGE_TIMEOUT_BUDGETS.items()):
            profile = profiles.get(stage_key)
            sample_count = profile.sample_count if profile else 0
            if sample_count < MIN_SAMPLES:
                findings.append(
                    MonitorFinding(
                        condition=MonitorCondition.TIMEOUT_FLOOR_STALE,
                        stage_key=stage_key,
                        summary=(
                            f"Stage '{stage_key}' has {sample_count} successful duration "
                            f"sample{'s' if sample_count != 1 else ''} "
                            f"(need {MIN_SAMPLES}); configured floor is {floor_seconds}s. "
                            "Not enough data to compare against the timeout floor."
                        ),
                        evidence={
                            "configured_floor_seconds": str(floor_seconds),
                            "sample_count": str(sample_count),
                            "min_samples": str(MIN_SAMPLES),
                            "workspace_slug": workspace.slug,
                        },
                    )
                )
                continue
            measured = profile.p95_seconds if profile is not None else None
            if measured is None or floor_seconds >= measured:
                continue
            findings.append(
                MonitorFinding(
                    condition=MonitorCondition.TIMEOUT_FLOOR_STALE,
                    stage_key=stage_key,
                    summary=(
                        f"Stage '{stage_key}' configured timeout floor is {floor_seconds}s "
                        f"but measured p95 is {measured:g}s over {sample_count} successful "
                        f"runs. {_RIGHT_CENSORING_CAVEAT}"
                    ),
                    evidence={
                        "configured_floor_seconds": str(floor_seconds),
                        "measured_p95_seconds": f"{measured:g}",
                        "sample_count": str(sample_count),
                        "right_censoring_caveat": _RIGHT_CENSORING_CAVEAT,
                        "workspace_slug": workspace.slug,
                    },
                )
            )
    return findings


#: Re-exported from the enum module, which owns it so `orchestration_profile`
#: can validate against it without importing this service.
AUTO_FIXABLE = AUTO_FIXABLE_CONDITIONS


def _detect_stale_cursors(session: Session, ticket_id: str | None) -> list[MonitorFinding]:
    """A ticket sitting on a stage its own workflow does not have.

    Reported by comparing the cursor to the instance's stage map rather than to
    the live template: an instance pinned to an older template version is not
    stale, it is pinned, and calling that a defect would report most of the
    database.
    """
    statement = select(Ticket, WorkflowInstance).join(
        WorkflowInstance, col(WorkflowInstance.ticket_id) == col(Ticket.id)
    )
    if ticket_id:
        statement = statement.where(col(Ticket.id) == ticket_id)

    findings = []
    for ticket, instance in session.exec(statement).all():
        if ticket.state in CLOSED_TICKET_STATES:
            continue
        stages = _instance_stages(session, instance)
        if not stages or not ticket.workflow_stage_key:
            continue
        # Read through parse_stage_map rather than the raw JSON: stages_json is a
        # list of stage records, not a key->status map, so `in` on the decoded
        # value silently answers the wrong question.
        stage_map = parse_stage_map(instance, stages)
        if ticket.workflow_stage_key in stage_map:
            continue
        findings.append(
            MonitorFinding(
                condition=MonitorCondition.STALE_CURSOR,
                ticket_id=ticket.id,
                stage_key=ticket.workflow_stage_key,
                summary=(
                    f"Ticket cursor is on '{ticket.workflow_stage_key}', which this "
                    "workflow instance does not have."
                ),
                evidence={
                    "cursor": ticket.workflow_stage_key,
                    "known_stages": ", ".join(sorted(stage_map)),
                },
            )
        )
    return findings


def _detect_emptied_groups(session: Session, ticket_id: str | None) -> list[MonitorFinding]:
    """An alternative group with every member pruned.

    `_derive_ticket_state` already refuses to call such a ticket DONE (562), so
    this is not a correctness hole — it is a ticket that will never finish and
    has nothing saying why.
    """
    statement = select(Ticket, WorkflowInstance).join(
        WorkflowInstance, col(WorkflowInstance.ticket_id) == col(Ticket.id)
    )
    if ticket_id:
        statement = statement.where(col(Ticket.id) == ticket_id)

    findings = []
    for ticket, instance in session.exec(statement).all():
        if ticket.state in CLOSED_TICKET_STATES:
            continue
        stages = _instance_stages(session, instance)
        if not stages:
            continue
        stage_map = parse_stage_map(instance, stages)
        for group in emptied_groups(stages, stage_map):
            members = [member.key for member in group_members(stages, group)]
            findings.append(
                MonitorFinding(
                    condition=MonitorCondition.EMPTIED_GROUP,
                    ticket_id=ticket.id,
                    stage_key=members[0] if members else "",
                    summary=(
                        f"Every member of alternative group '{group}' is won't-do "
                        f"({', '.join(members)}); none of that work will be done."
                    ),
                    evidence={"group": group, "members": ", ".join(members)},
                )
            )
    return findings


def _instance_stages(session: Session, instance: WorkflowInstance) -> list:
    """The stage definitions this instance actually runs, honouring its pin."""
    template = session.get(WorkflowTemplate, instance.template_id)
    if template is None:
        return []
    return get_template_stages_at_version(session, template, instance.template_version)


def _detect_unsettled_stages(session: Session, ticket_id: str | None) -> list[MonitorFinding]:
    """A stage left blocked while its own agent run recorded success.

    Observed live (lg-workflow-integrity-692): run_2a77c3 recorded `succeeded`
    and the stage it ran still sat `blocked`, and a human reconciled the two by
    hand. `complete_run` commits the run's terminal status before it touches the
    ticket, so any failure in between leaves exactly this residue — and under a
    starved gateway that gap is where write-backs die.

    `settle_stranded_stages` does not cover it: that one selects stages stuck
    RUNNING and settles them TO blocked. A stage already blocked is invisible to
    it, and it never advances anything.

    THE DISCRIMINATOR IS THE WHOLE DESIGN. "The run succeeded" and "the stage
    should pass" are different claims: outcome lives on the stage transition, so
    a reviewer that ran fine and rejected the work also produces a succeeded run
    against a blocked stage. Reporting that as a lost write-back would invite
    advancing a ticket past a rejection nobody overruled.

    So only stages blocked by a message this process wrote about ITSELF are
    reported — `INTERRUPTION_MESSAGES` plus the orphan sentinel. An agent's own
    blocking reason is left alone, because it is a verdict rather than a
    plumbing failure.
    """
    statement = select(Ticket).where(
        col(Ticket.workflow_stage_status) == StageStatus.BLOCKED,
        col(Ticket.state).not_in(list(CLOSED_TICKET_STATES)),
    )
    if ticket_id:
        statement = statement.where(col(Ticket.id) == ticket_id)

    findings = []
    for ticket in session.exec(statement).all():
        if ticket.blocking_issues not in SETTLEABLE_BLOCKING_MESSAGES:
            continue
        stage_key = ticket.workflow_stage_key
        if not stage_key:
            continue
        succeeded = session.exec(
            select(AgentRun)
            .where(
                col(AgentRun.ticket_id) == ticket.id,
                col(AgentRun.stage_key) == stage_key,
                col(AgentRun.status) == RunStatus.SUCCEEDED,
            )
            .order_by(col(AgentRun.created_at).desc())
        ).first()
        if not succeeded:
            continue
        findings.append(
            MonitorFinding(
                condition=MonitorCondition.UNSETTLED_STAGE,
                ticket_id=ticket.id,
                stage_key=stage_key,
                summary=(
                    f"Stage '{stage_key}' is blocked, but run {succeeded.run_code} "
                    "for that stage recorded success — the write-back was lost, "
                    "not the work."
                ),
                evidence={
                    "run_code": succeeded.run_code,
                    "run_status": succeeded.status.value,
                    "blocking_issues": ticket.blocking_issues,
                },
            )
        )
    return findings


def scan(session: Session, *, ticket_id: str | None = None) -> list[MonitorFinding]:
    """Every condition, read-only. Mutates nothing, decides nothing.

    `ticket_id` narrows the run-derived detections to one ticket. The
    workspace-wide ones (failure clusters, draft drift, skip-condition rot) are
    properties of the templates and the pipeline rather than of a ticket, so
    they are skipped when scanning a single one rather than reported against a
    ticket that did not cause them.
    """
    runs = _runs(session, ticket_id)
    stats = cached_duration_stats(session)
    open_runs = _runs_of_open_tickets(session, runs)

    findings = [
        *_detect_stage_thrash(open_runs, stats),
        *_detect_unbudgeted_repeats(open_runs),
        *_detect_stalled_runs(runs, stats),
        *_detect_stale_cursors(session, ticket_id),
        *_detect_emptied_groups(session, ticket_id),
        *_detect_unsettled_stages(session, ticket_id),
    ]
    if ticket_id is None:
        findings.extend(_detect_failure_clusters(runs))
        findings.extend(_detect_draft_drift(session))
        findings.extend(_detect_skip_condition_rot(session))
        findings.extend(_detect_timeout_floor_stale(session))
        findings.extend(detect_harness_failure_clusters(session))
    return findings


#: Conditions that are properties of the pipeline or the templates rather than
#: of any one ticket. They have no `ticket_id`, and `artifacts.ticket_id` is NOT
#: NULL behind an enforced foreign key — so rather than invent a ticket to hang
#: them on, they are recomputed on read. The cost is that they carry no
#: occurrence count; the alternative was a schema change for a report-only
#: feature, or a fabricated row that every later join would have to know about.
WORKSPACE_SCOPED = frozenset(
    {
        MonitorCondition.FAILURE_CLUSTER,
        MonitorCondition.DRAFT_DRIFT,
        MonitorCondition.SKIP_CONDITION_ROT,
        MonitorCondition.TIMEOUT_FLOOR_STALE,
        MonitorCondition.HARNESS_FAILURE_CLUSTER,
    }
)


#: The ticket-scoped conditions `scan` itself detects, so a full sweep is the
#: authority on whether each still holds. Invariant findings are written by
#: `services.invariants` and escalate over their whole history; they are not ours
#: to clear.
SWEPT_TICKET_CONDITIONS = frozenset(
    {
        MonitorCondition.STAGE_THRASH,
        MonitorCondition.UNBUDGETED_REPEAT,
        MonitorCondition.STALLED_RUN,
        MonitorCondition.STALE_CURSOR,
        MonitorCondition.EMPTIED_GROUP,
        MonitorCondition.UNSETTLED_STAGE,
    }
)


def _finding_title(finding: MonitorFinding) -> str:
    """The artifact title, which is also the upsert key.

    Encoded in the title because `artifacts` has no column for it. Stable across
    sweeps by construction: condition, ticket and stage are exactly the tuple
    the ticket asks findings to be deduplicated on.
    """
    return f"{finding.condition.value}:{finding.stage_key or '-'}"


def record_findings(session: Session, findings: list[MonitorFinding]) -> int:
    """Upsert ticket-scoped findings, returning how many rows were touched.

    Upserted, not appended. `record_gate_evaluation` appends, which is why
    `context` is the largest artifact kind in the database at 1765 rows; a sweep
    that runs on the reconcile timer would beat that inside a week.
    """
    touched = 0
    for finding in findings:
        if finding.condition in WORKSPACE_SCOPED or not finding.ticket_id:
            continue
        title = _finding_title(finding)
        existing = session.exec(
            select(Artifact).where(
                col(Artifact.ticket_id) == finding.ticket_id,
                col(Artifact.kind) == MonitorArtifactKind.FINDING.value,
                col(Artifact.title) == title,
            )
        ).first()
        now = _utcnow()
        payload = {
            "condition": finding.condition.value,
            "stage_key": finding.stage_key,
            "summary": finding.summary,
            "evidence": finding.evidence,
            "last_seen": now.isoformat(),
        }
        if existing is None:
            payload["occurrences"] = 1
            payload["first_seen"] = now.isoformat()
            session.add(
                Artifact(
                    ticket_id=finding.ticket_id,
                    kind=MonitorArtifactKind.FINDING.value,
                    title=title,
                    content_json=json.dumps(payload),
                )
            )
        else:
            prior = json.loads(existing.content_json or "{}")
            payload["occurrences"] = int(prior.get("occurrences", 0)) + 1
            payload["first_seen"] = prior.get("first_seen", now.isoformat())
            existing.content_json = json.dumps(payload)
            session.add(existing)
        touched += 1
    session.commit()
    return touched


def clear_resolved_findings(session: Session, findings: list[MonitorFinding]) -> int:
    """Delete swept findings this scan no longer reproduces. Returns how many.

    A finding is "needs attention" on the ticket page. Kept after its condition
    cleared, a run that stalled once at 21:13 still read "stalled run" the next
    day on a ticket that had long since moved on. The record survives the sweep
    that saw it (and any repair that sweep made); it goes on the next one.
    """
    current = {
        (finding.ticket_id, _finding_title(finding))
        for finding in findings
        if finding.condition in SWEPT_TICKET_CONDITIONS and finding.ticket_id
    }
    swept_prefixes = tuple(f"{condition.value}:" for condition in SWEPT_TICKET_CONDITIONS)
    rows = session.exec(
        select(Artifact).where(col(Artifact.kind) == MonitorArtifactKind.FINDING.value)
    ).all()
    cleared = 0
    for row in rows:
        title = row.title or ""
        if not title.startswith(swept_prefixes) or (row.ticket_id, title) in current:
            continue
        session.delete(row)
        cleared += 1
    if cleared:
        session.commit()
    return cleared


def _held_titles(session: Session, findings: list[MonitorFinding]) -> set[tuple[str, str]]:
    """``(workspace_id, title)`` for each swept condition some ticket holds this sweep."""
    swept = [f for f in findings if f.condition in SWEPT_TICKET_CONDITIONS and f.ticket_id]
    workspace_of = dict(
        session.exec(
            select(Ticket.id, Ticket.workspace_id).where(
                col(Ticket.id).in_(list({f.ticket_id for f in swept}))
            )
        ).all()
    )
    return {
        (workspace_of[f.ticket_id], _finding_title(f)) for f in swept if f.ticket_id in workspace_of
    }


def sweep(session: Session) -> int:
    """Scan, persist, escalate recurring titles, then repair whatever the config allows.

    Registered as a reconciliation step, not its own loop: `reconcile_once`
    already runs on a worker thread and already wraps each step so a bad pass
    cannot end the loop. A second `while True` would be a second way to wedge
    the process.

    Findings are recorded BEFORE any repair, so the record of what was wrong
    survives the fix. A monitor that repaired first and reported after would
    erase its own evidence. Escalation runs after record and before autofix so
    currency (`last_seen >= sweep_started_at`) reflects this sweep's upserts.
    """
    sweep_started_at = _utcnow()
    findings = scan(session)
    touched = record_findings(session, findings)
    escalate_recurring_findings(session, sweep_started_at=sweep_started_at)
    close_settled(
        session,
        recurring_settlements(
            session,
            swept_conditions=[condition.value for condition in SWEPT_TICKET_CONDITIONS],
            current=_held_titles(session, findings),
        ),
    )
    apply_autofixes(session, findings)
    clear_resolved_findings(session, findings)
    return touched


def list_findings(session: Session, *, ticket_id: str | None = None) -> list[MonitorFindingView]:
    """Persisted ticket findings, plus the workspace-scoped ones recomputed now.

    See `WORKSPACE_SCOPED` for why the two halves are sourced differently.
    """
    statement = select(Artifact).where(col(Artifact.kind) == MonitorArtifactKind.FINDING.value)
    if ticket_id:
        statement = statement.where(col(Artifact.ticket_id) == ticket_id)

    views = []
    for row in session.exec(statement).all():
        payload = json.loads(row.content_json or "{}")
        views.append(
            MonitorFindingView(
                condition=MonitorCondition(payload["condition"]),
                ticket_id=row.ticket_id,
                stage_key=payload.get("stage_key", ""),
                summary=payload.get("summary", ""),
                evidence=payload.get("evidence", {}),
                occurrences=int(payload.get("occurrences", 1)),
                first_seen=_parse_iso(payload.get("first_seen")),
                last_seen=_parse_iso(payload.get("last_seen")),
            )
        )

    if ticket_id is None:
        views.extend(
            MonitorFindingView(
                condition=finding.condition,
                stage_key=finding.stage_key,
                summary=finding.summary,
                evidence=finding.evidence,
            )
            for finding in scan(session)
            if finding.condition in WORKSPACE_SCOPED
        )
    return views


def _parse_iso(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def resolve_monitor_mode(
    session: Session, ticket: Ticket
) -> tuple[MonitorMode, MonitorConfig | None]:
    """The mode and config in force for this ticket, run override winning.

    `OrchestrationRun.monitor_mode` is the per-run dial, inherited by nested
    subtree runs because a child orchestration carries its parent's value at
    creation. Null there means the run made no choice, so the workspace profile
    decides — which is not the same as choosing `report`.
    """
    workspace = workspace_for_ticket(session, ticket)
    profile = resolve_orchestration_profile(workspace) if workspace else None
    config = profile.monitor if profile else None

    run = session.exec(
        select(OrchestrationRun)
        .where(
            col(OrchestrationRun.ticket_id) == ticket.id,
            col(OrchestrationRun.status) == OrchestrationRunStatus.RUNNING,
        )
        .order_by(col(OrchestrationRun.created_at).desc())
    ).first()
    if run is not None and run.monitor_mode is not None:
        return run.monitor_mode, config
    return (config.mode if config else MonitorMode.REPORT), config


def _repair_stale_cursor(session: Session, ticket: Ticket) -> bool:
    """Recompute the cursor from the stage map. Idempotent by construction.

    Returns whether the cursor actually moved. `reconcile_ticket` returns early
    when the instance or stage list does not resolve, so a repair that reported
    its own success would report one it had not made.
    """
    before = ticket.workflow_stage_key
    OrchestrationService(session).reconcile_ticket(ticket, commit=True)
    return ticket.workflow_stage_key != before


def _repair_emptied_group(session: Session, ticket: Ticket, group: str) -> bool:
    """Restore the earliest member of an emptied group to PENDING.

    The earliest rather than a chosen one: order is the only signal available
    without asking an agent, and asking an agent is the thing this must never do.
    """
    instance = session.exec(
        select(WorkflowInstance).where(col(WorkflowInstance.ticket_id) == ticket.id)
    ).first()
    if instance is None:
        return False
    stages = _instance_stages(session, instance)
    members = group_members(stages, group)
    if not members:
        return False
    set_stage_status(
        ticket,
        instance,
        stages,
        members[0].key,
        StageStatus.PENDING,
        note=(
            f"Restored by the workflow monitor: every member of alternative group "
            f"'{group}' had been pruned, which leaves that work undone."
        ),
    )
    session.add_all([ticket, instance])
    session.commit()
    return True


def _finding_still_holds(session: Session, ticket: Ticket, finding: MonitorFinding) -> bool:
    """Whether the condition that produced this finding is still true.

    A repair is judged by re-asking the detector's own question rather than by a
    second rule written alongside it. Two predicates for one condition is how a
    sweep ends up re-finding forever what the repair keeps calling fixed.

    An instance or stage list that does not resolve answers "still true": there
    is nothing to reconcile against, so nothing was repaired
    (lg-workflow-integrity-678).
    """
    instance = session.exec(
        select(WorkflowInstance).where(col(WorkflowInstance.ticket_id) == ticket.id)
    ).first()
    if instance is None:
        return True
    stages = _instance_stages(session, instance)
    if not stages:
        return True
    stage_map = parse_stage_map(instance, stages)
    if finding.condition is MonitorCondition.STALE_CURSOR:
        return bool(ticket.workflow_stage_key) and ticket.workflow_stage_key not in stage_map
    if finding.condition is MonitorCondition.EMPTIED_GROUP:
        return finding.evidence.get("group", "") in set(emptied_groups(stages, stage_map))
    return False


def _apply_one(session: Session, finding: MonitorFinding) -> bool:
    """Attempt the repair, then report whether the condition actually cleared.

    The return value is what `apply_autofixes` counts as repaired and what
    decides whether a refusal reaches a human, so it has to be an observation
    rather than the repair's own opinion of itself.
    """
    ticket = session.get(Ticket, finding.ticket_id)
    if ticket is None:
        return False
    if finding.condition is MonitorCondition.STALE_CURSOR:
        wrote = _repair_stale_cursor(session, ticket)
    elif finding.condition is MonitorCondition.EMPTIED_GROUP:
        wrote = _repair_emptied_group(session, ticket, finding.evidence.get("group", ""))
    else:
        return False
    # Both halves are required. "The condition no longer holds" alone would count
    # a condition that was never true — a finding for a group this workflow does
    # not have clears trivially without anything being repaired. "I wrote
    # something" alone would count a write that failed to resolve the finding.
    if not wrote:
        return False
    session.refresh(ticket)
    return not _finding_still_holds(session, ticket, finding)


def _raise_refusal_approval(session: Session, finding: MonitorFinding) -> None:
    """One approval per (ticket, condition), never one per sweep."""
    existing = session.exec(
        select(Approval).where(
            col(Approval.ticket_id) == finding.ticket_id,
            col(Approval.title) == AUTOFIX_REFUSED_TITLE,
            col(Approval.status) == ApprovalStatus.PENDING,
        )
    ).first()
    if existing is not None:
        return
    ticket = session.get(Ticket, finding.ticket_id)
    if ticket is None:
        return
    session.add(
        Approval(
            ticket_id=finding.ticket_id,
            workspace_id=ticket.workspace_id,
            # HUMAN_ACTION, not a gate: this is work only a person can finish,
            # handed over with what the monitor managed to establish about it.
            kind=ApprovalKind.HUMAN_ACTION,
            status=ApprovalStatus.PENDING,
            title=AUTOFIX_REFUSED_TITLE,
            stage_key=finding.stage_key,
            impact=(
                f"{finding.summary} The monitor was configured to repair this and "
                "could not. It will not try again without a person looking."
            ),
        )
    )
    session.commit()


def apply_autofixes(session: Session, findings: list[MonitorFinding]) -> list[MonitorFinding]:
    """Repair what the config allows, and return what was repaired.

    Two gates, both required. The mode must be `autofix` for this ticket, AND the
    condition must be named in that config's `autofix` list — turning the mode on
    does not opt into every repair. A condition outside `AUTO_FIXABLE` cannot get
    here at all; the profile refuses to load with one in the list.

    No branch of this dispatches an agent run. That is the whole point of the
    milestone: an auto-fixer that spends runs is a loop generator.
    """
    repaired = []
    for finding in findings:
        if finding.condition not in AUTO_FIXABLE or not finding.ticket_id:
            continue
        ticket = session.get(Ticket, finding.ticket_id)
        if ticket is None:
            continue
        mode, config = resolve_monitor_mode(session, ticket)
        if mode is not MonitorMode.AUTOFIX or config is None:
            continue
        if finding.condition not in config.autofix:
            continue
        if _apply_one(session, finding):
            repaired.append(finding)
        else:
            _raise_refusal_approval(session, finding)
    return repaired
