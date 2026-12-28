from datetime import timedelta
from unittest import mock

from loregarden.models.domain import (
    AgentRun,
    BlockOrigin,
    OrchestrationDriver,
    OrchestrationRunStatus,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.block_settlement import AGENT_ASKED_FOR_A_PERSON
from loregarden.services.builtin_orchestrator import BuiltinOrchestrator
from loregarden.services.chat_turn_resume import RESUMING_TURN_MESSAGE
from loregarden.services.chat_turn_survival import PID_RECORD_WINDOW_SECONDS
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.orchestration_profile import OrchestrationProfile
from loregarden.services.runs.run_interruption import SUPERSEDED_RUN_MESSAGE
from loregarden.services.runs.run_service import (
    INTERRUPTED_RUN_MESSAGE,
    STRANDED_STAGE_MESSAGE,
    RunService,
    fail_interrupted_orchestration_runs,
    fail_interrupted_runs,
    settle_stranded_stages,
)
from loregarden.services.seed import seed_database
from loregarden.services.triage_run_service import (
    INTERRUPTED_TURN_MESSAGE,
    fail_interrupted_triage_turns,
    start_triage_run,
)
from loregarden.services.triage_service import list_triage_messages
from loregarden.services.workflow_state import parse_stage_map, set_stage_status
from sqlmodel import Session, select


def test_fail_interrupted_runs_marks_orphans_failed(isolated_db):
    with Session(isolated_db) as session:
        seed_database(session)
        ticket = session.exec(
            select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
        ).first()
        orch = OrchestrationService(session)
        stuck = orch.start_run(ticket, stage_key="testing")
        stuck.status = RunStatus.RUNNING
        session.add(stuck)
        session.commit()

        failed = fail_interrupted_runs(session, ticket_id=ticket.id, stage_key="testing")
        assert len(failed) == 1
        assert failed[0].id == stuck.id
        session.refresh(stuck)
        assert stuck.status == RunStatus.FAILED
        assert INTERRUPTED_RUN_MESSAGE in stuck.stderr
        session.refresh(ticket)
        assert ticket.workflow_stage_status == StageStatus.BLOCKED


def test_a_real_restart_casualty_is_still_told_a_restart_happened(isolated_db):
    """The supersession message must be a second message, not a rename of this one.

    The cheapest way to stop a superseded run reading as a reload is to reword
    INTERRUPTED_RUN_MESSAGE, which passes every supersession test and then tells
    genuine boot-sweep casualties — the unscoped reap below, which runs at
    startup with no re-checkout anywhere near it — that they were superseded by
    a re-checkout that never happened.
    """
    with Session(isolated_db) as session:
        seed_database(session)
        ticket = session.exec(
            select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
        ).first()
        stuck = OrchestrationService(session).start_run(ticket, stage_key="testing")
        stuck.status = RunStatus.RUNNING
        session.add(stuck)
        session.commit()

        assert [run.id for run in fail_interrupted_runs(session)] == [stuck.id]

        session.refresh(stuck)
        assert INTERRUPTED_RUN_MESSAGE in stuck.stderr
        assert SUPERSEDED_RUN_MESSAGE not in stuck.stderr, (
            "the boot sweep blamed a re-checkout; nothing checked this stage out again"
        )


def test_interrupted_triage_turn_replies_instead_of_blocking_the_ticket(isolated_db):
    """A triage chat turn killed by a reload must answer in the chat, not block the ticket.

    The turn shares the ``triage`` stage_key with the workflow stage, so sweeping it
    through complete_run marked the stage BLOCKED off a chat message and left the
    operator's message silently unanswered.
    """
    with Session(isolated_db) as session:
        seed_database(session)
        ticket = session.exec(
            select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
        ).first()
        stage_before = ticket.workflow_stage_status

        user_message, run = start_triage_run(session, ticket, "what is the state here?")
        run.status = RunStatus.RUNNING
        # A restart leaves the turn with no agent and older than the spawn
        # window; inside it an absent pid is not evidence of death, and the
        # reaper spares the turn (lg-carry-product-3523).
        run.started_at = utcnow() - timedelta(seconds=PID_RECORD_WINDOW_SECONDS + 1)
        session.add(run)
        session.commit()

        # The orchestration sweep must not touch it...
        assert fail_interrupted_runs(session) == []

        # ...the triage reconciliation settles it and replies.
        settled = fail_interrupted_triage_turns(session)
        assert len(settled) == 1
        assert settled[0].id == run.id

        session.refresh(run)
        assert run.status == RunStatus.FAILED

        replies = [
            m
            for m in list_triage_messages(session, ticket.id)
            if m.role == "assistant" and m.run_id == run.id
        ]
        assert len(replies) == 1
        assert RESUMING_TURN_MESSAGE in replies[0].content

        session.refresh(ticket)
        assert ticket.workflow_stage_status == stage_before
        assert ticket.blocking_issues == ""
        assert user_message.role == "user"


def test_interrupted_home_chat_triage_run_fails_without_triage_message(isolated_db):
    """Home-chat reuses agent_id=triage with a null ticket_id — do not write triage_messages."""
    from datetime import datetime, timezone

    from loregarden.agents.executors.approval_scope import HOME_CHAT_STAGE_KEY
    from loregarden.models.domain import TriageMessage, Workspace
    from loregarden.services.triage_service import TRIAGE_AGENT_ID

    with Session(isolated_db) as session:
        seed_database(session)
        workspace = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
        stuck = AgentRun(
            run_code="run_homechat",
            ticket_id=None,
            workspace_id=workspace.id,
            agent_id=TRIAGE_AGENT_ID,
            stage_key=HOME_CHAT_STAGE_KEY,
            status=RunStatus.RUNNING,
            started_at=(
                datetime.now(timezone.utc) - timedelta(seconds=PID_RECORD_WINDOW_SECONDS + 1)
            ),
        )
        session.add(stuck)
        session.commit()

        settled = fail_interrupted_triage_turns(session)
        assert len(settled) == 1
        session.refresh(stuck)
        assert stuck.status == RunStatus.FAILED
        assert INTERRUPTED_TURN_MESSAGE in stuck.stderr
        assert (
            session.exec(select(TriageMessage).where(TriageMessage.run_id == stuck.id)).all() == []
        )


def test_start_run_async_fails_prior_running_run(isolated_db):
    with Session(isolated_db) as session:
        seed_database(session)
        ticket = session.exec(
            select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
        ).first()
        run_svc = RunService(session)
        first = run_svc.start_run_async(ticket, stage_key="testing")
        assert first.status == RunStatus.RUNNING

        second = run_svc.start_run_async(ticket, stage_key="testing")
        session.refresh(first)
        assert first.status == RunStatus.FAILED
        assert second.status == RunStatus.RUNNING
        assert second.id != first.id

        runs = session.exec(
            select(AgentRun).where(
                AgentRun.ticket_id == ticket.id,
                AgentRun.stage_key == "testing",
            )
        ).all()
        running = [run for run in runs if run.status == RunStatus.RUNNING]
        assert len(running) == 1
        assert running[0].id == second.id


def test_fail_interrupted_orchestration_runs_marks_orphans_failed(isolated_db):
    with Session(isolated_db) as session:
        seed_database(session)
        ticket = session.exec(
            select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
        ).first()
        stuck = OrchestrationCallbackService(session).start_orchestration_run(
            ticket,
            driver=OrchestrationDriver.BUILTIN_AUTOPILOT,
            profile_slug="default",
        )
        assert stuck.status == OrchestrationRunStatus.RUNNING

        failed = fail_interrupted_orchestration_runs(session, ticket_id=ticket.id)
        assert len(failed) == 1
        assert failed[0].id == stuck.id
        session.refresh(stuck)
        assert stuck.status == OrchestrationRunStatus.FAILED
        assert stuck.finished_at is not None
        assert INTERRUPTED_RUN_MESSAGE in stuck.error_message


def test_orchestrate_ticket_recovers_after_orphaned_orchestration_run(isolated_db):
    with Session(isolated_db) as session:
        seed_database(session)
        ticket = session.exec(
            select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
        ).first()
        callbacks = OrchestrationCallbackService(session)
        stuck = callbacks.start_orchestration_run(
            ticket,
            driver=OrchestrationDriver.BUILTIN_AUTOPILOT,
            profile_slug="default",
        )
        assert callbacks.get_active_orchestration_run(ticket.id) is not None

        fail_interrupted_orchestration_runs(session, ticket_id=ticket.id)

        assert callbacks.get_active_orchestration_run(ticket.id) is None
        session.refresh(stuck)
        assert stuck.status == OrchestrationRunStatus.FAILED


def test_recover_interrupted_stage_clears_stale_block(isolated_db):
    with Session(isolated_db) as session:
        seed_database(session)
        ticket = session.exec(
            select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
        ).first()
        orch = OrchestrationService(session)
        stuck = orch.start_run(ticket, stage_key="testing")
        stuck.status = RunStatus.RUNNING
        session.add(stuck)
        session.commit()
        fail_interrupted_runs(session, ticket_id=ticket.id, stage_key="testing")
        session.refresh(ticket)
        assert ticket.workflow_stage_status == StageStatus.BLOCKED
        assert ticket.blocking_issues == INTERRUPTED_RUN_MESSAGE

        builtin = BuiltinOrchestrator(session)
        instance, stages = builtin.orch._resolve_stages(ticket)
        recovered = builtin._recover_interrupted_stage(ticket, instance, stages)
        assert recovered == "testing"

        session.refresh(ticket)
        assert ticket.workflow_stage_status == StageStatus.PENDING
        assert ticket.blocking_issues == ""


def test_recover_interrupted_stage_clears_stranded_block(isolated_db):
    with Session(isolated_db) as session:
        seed_database(session)
        ticket = session.exec(
            select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
        ).first()
        orch = OrchestrationService(session)
        run = orch.start_run(ticket, stage_key="testing")
        run.status = RunStatus.FAILED
        session.add(run)
        session.commit()
        settle_stranded_stages(session, ticket_id=ticket.id)
        session.refresh(ticket)
        assert ticket.blocking_issues == STRANDED_STAGE_MESSAGE

        builtin = BuiltinOrchestrator(session)
        instance, stages = builtin.orch._resolve_stages(ticket)
        assert builtin._recover_interrupted_stage(ticket, instance, stages) == "testing"

        session.refresh(ticket)
        assert ticket.workflow_stage_status == StageStatus.PENDING
        assert ticket.blocking_issues == ""


def test_execute_reaches_recovery_for_a_reload_blocked_ticket(isolated_db):
    with Session(isolated_db) as session:
        seed_database(session)
        ticket = session.exec(
            select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
        ).first()
        run = OrchestrationService(session).start_run(ticket, stage_key="testing")
        run.status = RunStatus.RUNNING
        session.add(run)
        session.commit()
        fail_interrupted_runs(session, ticket_id=ticket.id)
        session.refresh(ticket)
        assert ticket.state == TicketState.BLOCKED

        dispatched: list[str] = []

        def complete_without_a_cli(executor, agent_run, worker_ticket, **_kwargs):
            dispatched.append(agent_run.stage_key)
            return executor.orchestration.complete_run(
                agent_run,
                status=RunStatus.SUCCEEDED,
                stdout="recovered",
            )

        with mock.patch(
            "loregarden.agents.executors.cli.CliAgentExecutor.execute",
            complete_without_a_cli,
        ):
            BuiltinOrchestrator(session).execute(
                ticket,
                OrchestrationProfile(slug="recovery-test"),
                max_stages=1,
                stop_at_stage_key="testing",
            )

        assert dispatched == ["testing"]


def test_recovery_targets_the_interrupted_stage_not_an_earlier_block(isolated_db):
    with Session(isolated_db) as session:
        seed_database(session)
        ticket = session.exec(
            select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
        ).first()
        builtin = BuiltinOrchestrator(session)
        instance, stages = builtin.orch._resolve_stages(ticket)
        testing_order = next(stage.order for stage in stages if stage.key == "testing")
        interrupted_key = next(
            stage.key
            for stage in sorted(stages, key=lambda stage: stage.order)
            if stage.order > testing_order
        )
        set_stage_status(ticket, instance, stages, "testing", StageStatus.BLOCKED)
        session.add(ticket)
        session.add(instance)
        session.commit()

        interrupted = OrchestrationService(session).start_run(
            ticket,
            stage_key=interrupted_key,
        )
        interrupted.status = RunStatus.RUNNING
        session.add(interrupted)
        session.commit()
        fail_interrupted_runs(session, ticket_id=ticket.id, stage_key=interrupted_key)
        session.refresh(ticket)
        assert ticket.workflow_stage_key == "testing"

        instance, stages = builtin.orch._resolve_stages(ticket)
        assert builtin._recover_interrupted_stage(ticket, instance, stages) == interrupted_key

        stage_map = parse_stage_map(instance, stages)
        assert stage_map["testing"] == StageStatus.BLOCKED
        assert stage_map[interrupted_key] == StageStatus.PENDING


def test_recover_interrupted_stage_ignores_genuine_block(isolated_db):
    with Session(isolated_db) as session:
        seed_database(session)
        ticket = session.exec(
            select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
        ).first()
        callbacks = OrchestrationCallbackService(session)
        orch_run = callbacks.start_orchestration_run(
            ticket, driver=OrchestrationDriver.BUILTIN_AUTOPILOT, profile_slug="default"
        )
        callbacks.block_ticket(
            orch_run,
            ticket,
            origin=BlockOrigin.AGENT,
            repair=AGENT_ASKED_FOR_A_PERSON,
            stage_key="testing",
            message="Real test failure: assertion error",
        )
        session.refresh(ticket)
        assert ticket.workflow_stage_status == StageStatus.BLOCKED

        builtin = BuiltinOrchestrator(session)
        instance, stages = builtin.orch._resolve_stages(ticket)
        recovered = builtin._recover_interrupted_stage(ticket, instance, stages)
        assert recovered is None

        session.refresh(ticket)
        assert ticket.workflow_stage_status == StageStatus.BLOCKED
        assert "Real test failure" in ticket.blocking_issues


def test_settle_stranded_stages_recovers_a_stage_no_run_will_account_for(isolated_db):
    """The residue of a run that reached a terminal status without settling its stage.

    ``complete_run`` commits the run's status before it touches the ticket, so a
    failure in between leaves the stage RUNNING behind an already-FAILED run.
    ``fail_interrupted_runs`` reaps by run and will never select that run again, so
    without this the stage stays RUNNING forever — and reports itself as an active
    workflow stage, deadlocking the self-improve restart watcher.
    """
    with Session(isolated_db) as session:
        seed_database(session)
        ticket = session.exec(
            select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
        ).first()
        orch = OrchestrationService(session)
        run = orch.start_run(ticket, stage_key="testing")
        session.refresh(ticket)
        assert ticket.workflow_stage_status == StageStatus.RUNNING

        # The run dies terminal without its stage ever being settled.
        run.status = RunStatus.FAILED
        session.add(run)
        session.commit()

        # The run-shaped reaper cannot see this: the run is no longer in flight.
        assert fail_interrupted_runs(session, ticket_id=ticket.id) == []
        session.refresh(ticket)
        assert ticket.workflow_stage_status == StageStatus.RUNNING

        settled = settle_stranded_stages(session, ticket_id=ticket.id)

        assert [t.id for t in settled] == [ticket.id]
        session.refresh(ticket)
        assert ticket.workflow_stage_status == StageStatus.BLOCKED
        assert STRANDED_STAGE_MESSAGE in ticket.blocking_issues


def test_settle_stranded_stages_leaves_a_queued_run_alone(isolated_db):
    """A stage legitimately reads RUNNING while its run waits in the queue."""
    with Session(isolated_db) as session:
        seed_database(session)
        ticket = session.exec(
            select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
        ).first()
        orch = OrchestrationService(session)
        run = orch.start_run(ticket, stage_key="testing")
        run.status = RunStatus.QUEUED
        session.add(run)
        session.commit()

        assert settle_stranded_stages(session, ticket_id=ticket.id) == []
        session.refresh(ticket)
        assert ticket.workflow_stage_status == StageStatus.RUNNING


def test_complete_run_records_the_run_even_when_the_stage_cannot_settle(isolated_db):
    """A failure in the ticket-dependent half must not lose the run's outcome.

    This is the shape of the incident: the ticket row could not be loaded at all, so
    settling was impossible by definition. The run's terminal status still has to
    land, and the error has to surface rather than escaping into the executor.
    """
    with Session(isolated_db) as session:
        seed_database(session)
        ticket = session.exec(
            select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
        ).first()
        orch = OrchestrationService(session)
        run = orch.start_run(ticket, stage_key="testing")

        with mock.patch.object(
            OrchestrationService, "get_ticket", side_effect=LookupError("unreadable ticket row")
        ):
            returned = orch.complete_run(run, status=RunStatus.FAILED, stderr="boom")

        assert returned.id == run.id
        session.expire_all()
        stored = session.get(AgentRun, run.id)
        assert stored.status == RunStatus.FAILED
        assert stored.stderr == "boom"
        assert stored.finished_at is not None


def test_a_failure_in_the_tail_blocks_the_stage_when_the_ticket_is_readable(isolated_db):
    """Most tail failures are not the ticket's fault, so don't wait for a restart.

    Only an unreadable ticket forces the deferred path; anything else can be blocked
    immediately, where an operator actually sees it.
    """
    with Session(isolated_db) as session:
        seed_database(session)
        ticket = session.exec(
            select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
        ).first()
        orch = OrchestrationService(session)
        run = orch.start_run(ticket, stage_key="testing")

        with mock.patch(
            "loregarden.services.runs.run_completion.advance_stage_after_run",
            side_effect=ValueError("routing blew up"),
        ):
            orch.complete_run(run, status=RunStatus.SUCCEEDED, stdout="")

        session.expire_all()
        assert session.get(AgentRun, run.id).status == RunStatus.SUCCEEDED
        ticket = session.get(Ticket, ticket.id)
        assert ticket.workflow_stage_status == StageStatus.BLOCKED
        assert "routing blew up" in ticket.blocking_issues
