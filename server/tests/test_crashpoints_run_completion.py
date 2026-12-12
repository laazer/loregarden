"""Crash an agent run's completion at every write, then recover.

The flow: a builtin-autopilot drive has an agent run in flight on its ticket's
`implement` stage, with its live run log started (`bootstrap_run_log`). Then the
run completes, two ways:

- **reported:** the agent's process exits with a passing stage report and the
  executor hands it to `OrchestrationService.complete_run` as SUCCEEDED; the
  stage advances to done;
- **swept:** nothing renewed the run's lease, and the reconcile pass's
  `settle_expired_agent_runs` completes it FAILED, which re-arms the stage for a
  transient retry. This is how run_691cd4 (lg-milestone-that-1424, 2026-11-11)
  ended, and the server died inside it.

`complete_run` claims the final status, commits it with the run's stderr and
finish time, then runs `run_completion.complete_run_tail`: the stage advance,
the run's artifacts, the run log's finalization, the AgentRunCompleted event,
the fan-out settle. The agent process itself is stood in for: this drives the
completion it hands over, not the CLI. The database file is real.

Recovery is what a restarted server runs: the boot sequence
(`main._recover_previous_boot`, with the process's boot time marked as the
lifespan marks it), then one periodic reconcile pass (`reconcile_once`). A
drive it resumes is recorded rather than run: a resume starts an agent on a
thread, and the reserved orchestration row is what says it will.

Properties after crash + recovery:

- **final:** the run has a final status and a finish time;
- **nothing stranded:** the ticket's stage does not read running with nothing
  live behind it (`stage_liveness.stranded_running_tickets`);
- **a next action:** the ticket is done, driven or queued to be, or blocked
  with a reason a person reads;
- **recorded once:** exactly one AgentRunCompleted, carrying the run's status,
  and a run log ending in its terminal line;
- **no DEFECT invariant** reports a re-entry, neither left over after recovery
  nor recorded by recovery's own pass (a repaired re-entry still files a bug);
- **idempotent:** a second recovery changes nothing.

**A final run with no completion event is repaired, not accepted.** Decided
from the code: (1) the state is entered legitimately, since `complete_run` must
commit the verdict before its tail, which commits a succeeded run's worktree
through git hooks that take minutes and must not hold the write lock; (2) the
stage half is already repaired (`settle_stranded_stages`, the transient re-arm,
`failed_drives_continue_past_finished_stages`), so only the run's own record is
lost; (3) that record has readers: the activity digest reports a failed run
from the event alone (`workspace_activity`, RUN_FAILED: run_691cd4's failure
never showed), and the log without its terminal line still shows its live
tail; (4) the repair is safe and exact: the run's status is final and known, the
event is idempotent by its absence, and the log finalization writes its
terminal line once. So `final_runs_record_their_completion` (EXPECTED) writes
both back for a run that ended before this process booted, and the tail now
finalizes the log before it publishes, so the event alone marks both done.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from loregarden.core import process_boot
from loregarden.models.domain import (
    AgentRun,
    Artifact,
    DomainEvent,
    EventType,
    MonitorArtifactKind,
    MonitorCondition,
    OrchestrationDriver,
    OrchestrationRun,
    QueuedRun,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    utcnow,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES, TERMINAL_RUN_STATUSES
from loregarden.services import orchestration_recovery
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.reconciliation import reconcile_once
from loregarden.services.runs.run_concurrency import ACTIVE_ORCHESTRATION_STATUSES
from loregarden.services.runs.run_log_stream import RunLogStreamer, bootstrap_run_log
from loregarden.services.runs.run_service import settle_expired_agent_runs
from loregarden.services.stages.stage_liveness import stranded_running_tickets
from loregarden.services.stranded_drives import _PENDING_QUEUE_STATUSES
from sqlmodel import Session, col, select
from tests import crashpoints
from tests.crashpoints import Tracer
from tests.worktree_helpers import make_repo

#: The writes a reported completion makes, in order: the crash points. Pasted from
#: the flow's own output: `test_the_clean_flow_makes_the_pinned_writes` prints the
#: new list when a change adds, drops or reorders one.
WRITE_POINTS: tuple[str, ...] = (
    "commit@orchestration.complete_run#1",
    "commit@run_completion._advance_clean_exit#1",
    "commit@run_completion.advance_stage_after_run#1",
    "commit@run_completion.persist_run_artifacts#1",
    "commit@event_bus.publish#1",
    "commit@run_log_stream.write#1",
    "commit@run_log_stream.write#2",
    "commit@event_bus.publish#2",
)

#: The same for the lease sweep's completion.
SWEPT_WRITE_POINTS: tuple[str, ...] = (
    "commit@orchestration.complete_run#1",
    "commit@stage_transient_retry.record_transient_retry#1",
    "commit@run_completion.advance_stage_after_run#1",
    "commit@run_completion.persist_run_artifacts#1",
    "commit@event_bus.publish#1",
    "commit@run_log_stream.write#1",
    "commit@run_log_stream.write#2",
    "commit@run_log_stream.write#3",
    "commit@event_bus.publish#2",
)

#: Crash points that hit an open defect: name -> the xfail reason with its ticket.
#: Empty: the three this flow found are fixed here. lg-workflow-integrity-3272 (the
#: usage backstop committed the status claim alone), -3273 (a tail killed before
#: its event left the run unrecorded), -3274 (a restart after the sweep's re-arm
#: left the ticket with no drive).
KNOWN_DEFECTS: dict[str, str] = {}

PASS_REPORT = (
    "Narrative.\n<<<LOREGARDEN_STAGE_REPORT>>>\n"
    '{"status": "pass", "confidence": 0.95}\n'
    "<<<END_STAGE_REPORT>>>\n"
)
_TERMINAL_LOG_TAGS = {"OK", "FAIL"}


class CompletionWorld:
    """A drive with its agent run in flight: a `crashpoints.Scenario`."""

    def __init__(self, engine, root: Path, monkeypatch: pytest.MonkeyPatch, *, swept: bool):
        self.engine = engine
        self.swept = swept
        self.monkeypatch = monkeypatch
        self.repo = make_repo(root, "repo")
        #: Drives recovery resumed: each would start on a thread of its own.
        self.resumes: list[str] = []
        monkeypatch.setattr(
            orchestration_recovery,
            "_execute_resumes",
            lambda requests: self.resumes.extend(r.ticket_id for r in requests),
        )
        with Session(engine) as session:
            workspace = crashpoints.add_workspace(session, "complete", self.repo)
            ticket = Ticket(
                external_id="lg-complete-1",
                workspace_id=workspace.id,
                title="Finish my stage",
                state=TicketState.IN_PROGRESS,
            )
            session.add(ticket)
            session.commit()
            drive = OrchestrationCallbackService(session).start_orchestration_run(
                ticket, driver=OrchestrationDriver.BUILTIN_AUTOPILOT, profile_slug="default"
            )
            run = OrchestrationService(session).start_run(
                ticket, stage_key="implement", orchestration_run_id=drive.id
            )
            run.status = RunStatus.RUNNING
            run.started_at = utcnow()
            # Past the agent-run lease, for the sweep; the reported flow ignores it.
            run.last_seen_at = utcnow() - timedelta(hours=1)
            session.add(run)
            session.commit()
            bootstrap_run_log(run)
            self.ticket_id, self.run_id = ticket.id, run.id

    def complete(self, session: Session) -> None:
        if self.swept:
            settled = [run.id for run in settle_expired_agent_runs(session)]
            assert settled == [self.run_id], settled
            return
        OrchestrationService(session).complete_run(
            session.get(AgentRun, self.run_id), status=RunStatus.SUCCEEDED, stdout=PASS_REPORT
        )

    def completions(self, session: Session) -> list[DomainEvent]:
        return list(
            session.exec(
                select(DomainEvent)
                .where(DomainEvent.run_id == self.run_id)
                .where(DomainEvent.type == EventType.AGENT_RUN_COMPLETED)
            ).all()
        )

    def log_tags(self, run: AgentRun) -> list[str]:
        streamer = RunLogStreamer(
            run_id=run.id,
            ticket_id=run.ticket_id,
            run_code=run.run_code,
            agent_id=run.agent_id,
            skill_name=run.skill_name or "",
        )
        streamer.resume()
        return [str(line.get("tag")) for line in streamer.output_so_far()]

    def reentries_recorded(self, session: Session) -> list[str]:
        """DEFECT re-entries recovery's own pass recorded, though it then repaired them."""
        findings = session.exec(
            select(Artifact)
            .where(Artifact.ticket_id == self.ticket_id)
            .where(Artifact.kind == MonitorArtifactKind.FINDING.value)
        ).all()
        return [
            finding.title
            for finding in findings
            if json.loads(finding.content_json).get("condition")
            == MonitorCondition.INVARIANT_REENTERED.value
        ]

    def next_action(self, session: Session, ticket: Ticket) -> str | None:
        """What moves the ticket on from here, or None when nothing will."""
        if ticket.state in CLOSED_TICKET_STATES:
            return f"closed ({ticket.state.value})"
        drive = session.exec(
            select(OrchestrationRun.run_code)
            .where(OrchestrationRun.ticket_id == ticket.id)
            .where(col(OrchestrationRun.status).in_(list(ACTIVE_ORCHESTRATION_STATUSES)))
        ).first()
        if drive is not None:
            return f"drive {drive}"
        queued = session.exec(
            select(QueuedRun.id)
            .where(QueuedRun.ticket_id == ticket.id)
            .where(col(QueuedRun.status).in_(_PENDING_QUEUE_STATUSES))
        ).first()
        if queued is not None:
            return "queued to continue"
        if ticket.workflow_stage_status is StageStatus.BLOCKED and ticket.blocking_issues:
            return "blocked for a person"
        return None

    # -- crashpoints.Scenario ------------------------------------------------

    def run(self, crash_at: int | None) -> crashpoints.CrashRun:
        session = Session(self.engine)

        def flow(tracer: Tracer) -> None:
            self.complete(session)

        return crashpoints.run_crashing(flow, session, crash_at)

    def recover(self) -> None:
        # The lifespan marks the boot before recovery; what ended before it is a
        # dead process's (`process_boot`).
        self.monkeypatch.setattr(process_boot, "_booted_at", utcnow())
        crashpoints.boot_recovery(self.engine)
        with Session(self.engine) as session:
            reconcile_once(session)

    def check(self, where: object) -> None:
        with Session(self.engine) as session:
            run = session.get(AgentRun, self.run_id)
            ticket = session.get(Ticket, self.ticket_id)
            assert run.status in TERMINAL_RUN_STATUSES, f"{where}: the run is {run.status}"
            assert run.finished_at is not None, f"{where}: {run.status.value} with no finish time"
            assert stranded_running_tickets(session, ticket_ids=[ticket.id]) == [], (
                f"{where}: '{ticket.workflow_stage_key}' reads running with nothing behind it"
            )
            assert self.next_action(session, ticket) is not None, (
                f"{where}: nothing moves {ticket.external_id} on: {ticket.state.value}, "
                f"'{ticket.workflow_stage_key}' {ticket.workflow_stage_status.value}"
            )
            recorded = [json.loads(e.payload_json)["status"] for e in self.completions(session)]
            assert recorded == [run.status.value], (
                f"{where}: the {run.status.value} run's completion events read {recorded}"
            )
            tags = self.log_tags(run)
            assert tags and tags[-1] in _TERMINAL_LOG_TAGS, (
                f"{where}: the run log was never finalized: {tags}"
            )
            assert crashpoints.defect_violations(session) == [], where
            assert self.reentries_recorded(session) == [], where

    def snapshot(self) -> object:
        with Session(self.engine) as session:
            run = session.get(AgentRun, self.run_id)
            ticket = session.get(Ticket, self.ticket_id)
            drives = session.exec(
                select(OrchestrationRun.status).where(OrchestrationRun.ticket_id == ticket.id)
            ).all()
            queued = session.exec(
                select(QueuedRun.status).where(QueuedRun.ticket_id == ticket.id)
            ).all()
            return (
                (run.status, run.finished_at, run.stderr, run.failure_kind),
                (ticket.state, ticket.workflow_stage_key, ticket.workflow_stage_status),
                ticket.blocking_issues,
                sorted(map(str, drives)),
                sorted(map(str, queued)),
                len(self.completions(session)),
                self.log_tags(run),
                len(self.resumes),
            )


@pytest.fixture(name="world")
def world_fixture(tmp_path, isolated_db, monkeypatch) -> CompletionWorld:
    return CompletionWorld(isolated_db, tmp_path, monkeypatch, swept=False)


@pytest.fixture(name="swept")
def swept_fixture(tmp_path, isolated_db, monkeypatch) -> CompletionWorld:
    return CompletionWorld(isolated_db, tmp_path, monkeypatch, swept=True)


def test_the_clean_flow_makes_the_pinned_writes(world):
    crashpoints.assert_clean_run(world, WRITE_POINTS, "reported completion")


def test_the_clean_sweep_makes_the_pinned_writes(swept):
    crashpoints.assert_clean_run(swept, SWEPT_WRITE_POINTS, "swept completion")


@pytest.mark.parametrize("point", WRITE_POINTS)
def test_a_crash_before_any_completion_write_still_records_the_run_once(world, point, request):
    crashpoints.assert_crash_recovers(world, WRITE_POINTS, point, request, KNOWN_DEFECTS)


@pytest.mark.parametrize("point", SWEPT_WRITE_POINTS)
def test_a_crash_inside_the_lease_sweep_still_records_the_run_once(swept, point, request):
    crashpoints.assert_crash_recovers(swept, SWEPT_WRITE_POINTS, point, request, KNOWN_DEFECTS)


def test_a_crash_before_the_completion_commit_leaves_the_run_in_flight(world):
    """lg-workflow-integrity-3272: the status claim commits with the run's stderr and finish.

    The usage backstop used to commit inside `complete_run`, making the claim durable
    alone: a crash after it left a final run with no finish time or failure kind.
    Now nothing commits before `complete_run`'s own commit, so a crash there leaves
    the run in flight for boot recovery to settle.
    """
    run = world.run(1)

    assert run.point is not None and run.point.name == "commit@orchestration.complete_run#1", (
        f"something commits before complete_run's own commit: {run.point}"
    )
    with Session(world.engine) as session:
        assert session.get(AgentRun, world.run_id).status is RunStatus.RUNNING
