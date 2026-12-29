"""The stage runner treats a pinned agent as a handoff: it re-dispatches the stage
to that agent, rather than blocking the ticket as it does for a failed run.

What sets the pin after a cross-scope run is `test_run_scope_settlement`.
"""

from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.core.workflow_loader import get_template_stages, sync_workflow_templates
from loregarden.models.domain import (
    AgentRun,
    OrchestrationRun,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
)
from loregarden.services.builtin_orchestrator import BuiltinOrchestrator
from loregarden.services.workflow_state import initial_stages_json
from sqlmodel import Session
from tests.factories import select


def _setup_implementation(db_session: Session) -> tuple[Ticket, OrchestrationRun]:
    sync_workflow_templates(db_session)
    template = db_session.exec(
        select(WorkflowTemplate).where(WorkflowTemplate.slug == "blobert-tdd")
    ).first()
    ws = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
    assert template and ws
    stages = get_template_stages(template)
    ticket = Ticket(
        external_id="scope-reroute-impl",
        workspace_id=ws.id,
        title="Needs a server change",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key="implement",
        workflow_stage_status=StageStatus.RUNNING,
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)
    db_session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            current_stage_key="implement",
            stages_json=initial_stages_json(stages),
        )
    )
    orch_run = OrchestrationRun(
        run_code="orch_scope_reroute",
        ticket_id=ticket.id,
        workspace_id=ws.id,
        current_stage_key="implement",
    )
    db_session.add(orch_run)
    db_session.commit()
    return ticket, orch_run


def test_sequential_runner_continues_on_scope_reroute_pin(db_session: Session, monkeypatch):
    ticket, orch_run = _setup_implementation(db_session)

    def fake_execute(self, run: AgentRun, worker_ticket: Ticket, **kwargs):
        # The run fails, but a sibling has been pinned and the stage re-armed to PENDING.
        run.status = RunStatus.FAILED
        run.stdout = ""
        run.stderr = "out of scope"
        worker_ticket.scope_reroute_agent = "backend_implementer"
        worker_ticket.workflow_stage_status = StageStatus.PENDING
        self.session.add(run)
        self.session.add(worker_ticket)
        self.session.commit()
        return run

    monkeypatch.setattr(CliAgentExecutor, "execute", fake_execute)

    builtin = BuiltinOrchestrator(db_session)
    stop = builtin._run_sequential_stage(
        ticket,
        orch_run,
        "implement",
        auto_approve=True,
        stop_at_stage_key=None,
    )

    # False = keep processing this pass (re-dispatch), rather than stopping/blocking.
    assert stop is False
    db_session.refresh(ticket)
    assert ticket.state != TicketState.BLOCKED
    assert ticket.scope_reroute_agent == "backend_implementer"


def test_sequential_runner_still_blocks_a_plain_failure(db_session: Session, monkeypatch):
    """Guardrail: an ordinary FAILED run with no reroute pin must still block, so
    the pin check doesn't accidentally swallow genuine stage failures."""
    ticket, orch_run = _setup_implementation(db_session)

    def fake_execute(self, run: AgentRun, worker_ticket: Ticket, **kwargs):
        run.status = RunStatus.FAILED
        run.stdout = ""
        run.stderr = "genuine crash"
        self.session.add(run)
        self.session.commit()
        return run

    monkeypatch.setattr(CliAgentExecutor, "execute", fake_execute)

    builtin = BuiltinOrchestrator(db_session)
    stop = builtin._run_sequential_stage(
        ticket,
        orch_run,
        "implement",
        auto_approve=True,
        stop_at_stage_key=None,
    )

    assert stop is True
    db_session.refresh(ticket)
    assert ticket.state == TicketState.BLOCKED


# --------------------------------------------------------------------------- #
# Full execute() loop: scope reroute must re-dispatch, not advance-and-block   #
# (regression for the interaction with #81 retry budget / #84 gate path)       #
# --------------------------------------------------------------------------- #


def _classify_impl_template(db_session: Session) -> Ticket:
    """A ticket whose `implement` stage is a classify stage offering both
    implementers, defaulting to frontend, with a downstream review + done. Built
    in-test so the transition table (and thus the exit gate the old code ran) is
    fully controlled."""
    import json
    from uuid import uuid4

    from loregarden.models.domain import ClassifyRoute, WorkflowTemplate

    ws = Workspace(
        slug=f"scope-reroute-int-{uuid4()}",
        name="Scope Reroute Integration",
        repo_path="/nonexistent/scope-reroute-test-repo",
    )
    db_session.add(ws)
    db_session.commit()
    db_session.refresh(ws)

    stages = [
        WorkflowStageDef(
            key="implement",
            name="Implement",
            stage_type="classify",
            order=1,
            classify_routes=[
                ClassifyRoute(
                    specialties=["frontend"],
                    agent_id="frontend_implementer",
                    skill_name="apply_patch",
                    default=True,
                ),
                ClassifyRoute(
                    specialties=["backend"],
                    agent_id="backend_implementer",
                    skill_name="apply_patch",
                ),
            ],
        ),
        WorkflowStageDef(key="done", name="Done", order=2, terminal=True, stage_type="agent"),
    ]
    transitions = [
        {"from": "implement", "to": "done", "when": "pass"},
    ]
    template = WorkflowTemplate(
        slug=f"scope-reroute-tpl-{uuid4()}",
        name="Scope Reroute Test Template",
        stages_json=json.dumps([s.model_dump(mode="json") for s in stages]),
        transitions_json=json.dumps(transitions),
    )
    db_session.add(template)
    db_session.commit()
    db_session.refresh(template)

    ticket = Ticket(
        external_id=f"scope-reroute-ticket-{uuid4()}",
        workspace_id=ws.id,
        title="Add a thing",
        description="No strong keywords, defaults to the frontend implementer.",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key="implement",
        workflow_stage_status=StageStatus.RUNNING,
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)
    db_session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            current_stage_key="implement",
            stages_json=initial_stages_json(stages),
        )
    )
    db_session.commit()
    return ticket


def _pass_report() -> str:
    return (
        "done\n<<<LOREGARDEN_STAGE_REPORT>>>\n"
        '{"status": "pass", "confidence": 0.95}\n<<<END_STAGE_REPORT>>>\n'
    )


def test_execute_reroutes_scope_denied_frontend_to_backend_without_blocking(
    db_session: Session, monkeypatch
):
    """The real end-to-end bug: a frontend implementer scope-denied on server code
    must hand off to the backend implementer and let the ticket proceed — not
    block. Reproduces the interaction where the post-stage advance ran the exit
    gate on the re-armed stage and blocked before the sibling ever ran."""
    from loregarden.agents.executors.cli import CliAgentExecutor
    from loregarden.services.orchestration import OrchestrationService
    from loregarden.services.orchestration_profile import OrchestrationProfile
    from loregarden.services.workflow_routing import apply_stage_route
    from loregarden.services.workflow_state import set_stage_status

    ticket = _classify_impl_template(db_session)
    dispatched: list[str] = []

    def fake_execute(self, run: AgentRun, worker_ticket: Ticket, **kwargs):
        dispatched.append(run.agent_id)
        orch = OrchestrationService(self.session)
        inst, stages = orch._resolve_stages(worker_ticket)
        if run.agent_id == "frontend_implementer":
            set_stage_status(worker_ticket, inst, stages, run.stage_key, StageStatus.PENDING)
            worker_ticket.scope_reroute_agent = "backend_implementer"
            run.status = RunStatus.FAILED
            run.stderr = "scoped to client/** and cannot Edit server/..."
        else:
            # A real agent's completion advances the workflow off its stage report;
            # the mock replaces the executor, so advance the pass route here.
            run.status = RunStatus.SUCCEEDED
            run.stdout = _pass_report()
            run.stderr = ""
            apply_stage_route(
                worker_ticket,
                inst,
                stages,
                orch._resolve_transitions(worker_ticket),
                from_key=run.stage_key,
                outcome="pass",
            )
        self.session.add(worker_ticket)
        self.session.add(inst)
        self.session.add(run)
        self.session.commit()
        return run

    monkeypatch.setattr(CliAgentExecutor, "execute", fake_execute)

    builtin = BuiltinOrchestrator(db_session)
    builtin.execute(ticket, OrchestrationProfile(slug="scope-reroute-test"), max_stages=12)

    db_session.refresh(ticket)
    # The sibling actually ran (the handoff completed) ...
    assert "backend_implementer" in dispatched
    # ... the frontend ran exactly once (the pin steered the re-dispatch to backend,
    # not back to frontend) ...
    assert dispatched.count("frontend_implementer") == 1
    # ... the pin was consumed, and the ticket was not blocked by the handoff.
    assert ticket.scope_reroute_agent == ""
    assert ticket.state != TicketState.BLOCKED


def test_scope_reroute_pin_exempts_stage_retry_budget(db_session: Session):
    """The sibling handoff must not be counted or blocked by #81's per-stage retry
    breaker: even with the stage already at its dispatch budget, a pending pin
    proceeds (the scope-reroute ledger is its separate, own bound)."""
    from loregarden.models.domain import OrchestrationRun
    from loregarden.services.orchestration_profile import RetryBudgetConfig
    from loregarden.services.stages.stage_retry_budget import (
        count_stage_dispatches,
        enforce_stage_retry_budget,
        record_stage_dispatch,
    )

    ticket = _setup_implementation(db_session)[0]
    orch_run = OrchestrationRun(
        run_code="orch_exempt",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        current_stage_key="implement",
    )
    db_session.add(orch_run)
    db_session.commit()

    # Drive the stage to its budget so a normal dispatch here would block.
    for _ in range(5):
        record_stage_dispatch(db_session, ticket.id, "implement")
    before = count_stage_dispatches(db_session, ticket.id, "implement")

    ticket.scope_reroute_agent = "backend_implementer"
    builtin = BuiltinOrchestrator(db_session)
    result = enforce_stage_retry_budget(
        db_session,
        builtin.callbacks,
        orch_run,
        ticket,
        "implement",
        RetryBudgetConfig(enabled=True, max_attempts_per_stage=5),
    )

    assert result is None  # exempt: proceed to dispatch the sibling
    db_session.refresh(ticket)
    assert ticket.state != TicketState.BLOCKED
    # The handoff didn't consume the stage's dispatch budget either.
    assert count_stage_dispatches(db_session, ticket.id, "implement") == before
