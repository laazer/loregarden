"""The rework-feedback ledger: a stage reroute must deliver its *full* fix
direction to the re-run agent, accumulate across rounds, and cap a runaway loop.

Before this, the single-stage reroute path funnelled reroute_context through
``record_blocking_issue`` (200-char cap → an Errors-tab artifact the agent never
reads), so a verifier's precise fix direction reached the implementer as only
"see the Errors tab for details" and the implementer re-guessed every round.
"""

import json

import pytest
from loregarden.agents.stage_context import build_orchestration_context
from loregarden.core.workflow_loader import get_template_stages, sync_workflow_templates
from loregarden.models.domain import (
    AgentRun,
    ReworkStopReason,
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
from loregarden.models.domain.block_kinds import (
    BLOCKING_POINTER_PHRASE,
    LEGACY_BLOCKING_POINTER_PHRASE,
)
from loregarden.services import criterion_split_creator  # noqa: F401 — installs the creator
from loregarden.services.acceptance_criteria import load_criteria, serialize_criteria
from loregarden.services.builtin_orchestrator import BuiltinOrchestrator
from loregarden.services.criterion_ledger import settlements_of
from loregarden.services.rework_feedback import (
    MAX_REWORK_REROUTES,
    MAX_TICKET_REROUTES,
    record_reroute_exhausts_budget,
    record_rework_feedback,
    render_rework_feedback,
    reset_rework_budget,
    rework_reroute_count,
    scope_handoff_ledger,
    stop_reason_text,
    ticket_reroute_count,
)
from loregarden.services.workflow_state import (
    initial_stages_json,
    parse_stage_map,
    stages_up_to_done_json,
)
from loregarden.testing.factories import COMPLETE_BLOCKING_FINDING, findings_fragment
from sqlmodel import Session, select
from tests.test_block_text_guard import _store_raw

# A finding longer than record_blocking_issue's 200-char inline cap — the exact
# case that used to be discarded down to a pointer.
LONG_FINDING = (
    "The interim loregarden_create_ticket denial in permission_bridge.py is "
    "unconditional and fires for every PermissionBridgeRunner caller, including "
    "the interactive Ticket Studio chat which the AC requires to stay ALLOWED. "
    "Fix: gate the deny on self.track_workflow_stage so orchestrated stage runs "
    "are denied but interactive triage runs are exempt, and add a regression "
    "test exercising the triage path specifically."
)


def _ticket(session: Session) -> Ticket:
    ws = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
    if ws is None:
        ws = Workspace(slug="loregarden", name="Loregarden", repo_path="/tmp/x")
        session.add(ws)
        session.commit()
        session.refresh(ws)
    ticket = Ticket(
        external_id="rework-ledger-test",
        workspace_id=ws.id,
        title="Rework ledger test",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key="implement",
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


# --------------------------------------------------------------------------- #
# Ledger unit behaviour                                                        #
# --------------------------------------------------------------------------- #


def test_ledger_stores_full_context_without_truncation(db_session: Session):
    ticket = _ticket(db_session)
    assert len(LONG_FINDING) > 200  # would be lost by the inline blocking_issues cap

    record_rework_feedback(
        db_session, ticket, target_stage="implement", from_stage="verify", context=LONG_FINDING
    )

    assert rework_reroute_count(db_session, ticket, "implement") == 1
    rendered = render_rework_feedback(db_session, ticket, "implement")
    assert rendered == LONG_FINDING  # verbatim, in full


def test_ledger_accumulates_distinct_rounds_and_dedupes_identical(db_session: Session):
    ticket = _ticket(db_session)
    record_rework_feedback(
        db_session, ticket, target_stage="implement", from_stage="verify", context=LONG_FINDING
    )
    record_rework_feedback(
        db_session, ticket, target_stage="implement", from_stage="verify", context=LONG_FINDING
    )  # identical recurrence
    record_rework_feedback(
        db_session,
        ticket,
        target_stage="implement",
        from_stage="review",
        context="Also: cursor/print-mode runs bypass the bridge entirely.",
    )

    # Every reroute counts toward the cap, even identical ones.
    assert rework_reroute_count(db_session, ticket, "implement") == 3

    rendered = render_rework_feedback(db_session, ticket, "implement")
    # Distinct findings both survive; the identical one is collapsed to a single
    # rendering (union of what was asked, without N copies of the same text).
    assert "track_workflow_stage" in rendered
    assert "bypass the bridge" in rendered
    assert rendered.count("track_workflow_stage") == 1
    assert "### Round 1" in rendered and "### Round 2" in rendered


def test_ledger_is_scoped_per_target_stage(db_session: Session):
    ticket = _ticket(db_session)
    record_rework_feedback(
        db_session, ticket, target_stage="implement", from_stage="verify", context="impl note"
    )
    record_rework_feedback(
        db_session, ticket, target_stage="test-design", from_stage="verify", context="test note"
    )
    assert rework_reroute_count(db_session, ticket, "implement") == 1
    assert rework_reroute_count(db_session, ticket, "test-design") == 1
    assert render_rework_feedback(db_session, ticket, "implement") == "impl note"


# --------------------------------------------------------------------------- #
# Re-run agent context                                                         #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("phrase", [BLOCKING_POINTER_PHRASE, LEGACY_BLOCKING_POINTER_PHRASE])
def test_stage_context_uses_full_ledger_over_truncated_blocking_issues(
    db_session: Session, phrase: str
):
    ticket = _ticket(db_session)
    record_rework_feedback(
        db_session, ticket, target_stage="implement", from_stage="verify", context=LONG_FINDING
    )
    # Simulate the UI field having only the short pointer it kept for long input,
    # stored past the ORM as those rows were: the guard refuses it now.
    _store_raw(db_session, ticket, f"Stage 'verify' {phrase} for details.")

    run = AgentRun(
        run_code="r",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="backend_implementer",
        stage_key="implement",
    )
    stage = WorkflowStageDef(key="implement", name="Implement", order=8)

    text = build_orchestration_context(ticket=ticket, run=run, stage_def=stage, session=db_session)
    assert "track_workflow_stage" in text  # the full fix direction is present
    assert phrase not in text  # not the content-free pointer


def test_stage_context_falls_back_to_blocking_issues_without_ledger(db_session: Session):
    ticket = _ticket(db_session)
    ticket.blocking_issues = "Short legacy feedback."
    run = AgentRun(
        run_code="r",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="backend_implementer",
        stage_key="implement",
    )
    stage = WorkflowStageDef(key="implement", name="Implement", order=8)

    text = build_orchestration_context(ticket=ticket, run=run, stage_def=stage, session=db_session)
    assert "Short legacy feedback." in text


# --------------------------------------------------------------------------- #
# Integration: single-stage (verify-style) reroute — the truncation fix        #
# --------------------------------------------------------------------------- #


def _report(status: str, confidence: float, reroute_to_stage="", reroute_context="") -> str:
    extra = ""
    if reroute_to_stage:
        extra += f', "reroute_to_stage": "{reroute_to_stage}"'
    if reroute_context:
        safe = reroute_context.replace('"', '\\"')
        extra += f', "reroute_context": "{safe}"'
    return (
        "Narrative.\n<<<LOREGARDEN_STAGE_REPORT>>>\n"
        f'{{"status": "{status}", "confidence": {confidence}{extra}{findings_fragment(status)}}}\n'
        "<<<END_STAGE_REPORT>>>\n"
    )


def _setup_single_stage(db_session: Session, tmp_path, *, stage_key: str, next_agent: str):
    sync_workflow_templates(db_session)
    template = db_session.exec(
        select(WorkflowTemplate).where(WorkflowTemplate.slug == "blobert-tdd")
    ).first()
    assert template is not None
    ws = Workspace(slug="rework-int", name="Rework Int", repo_path=str(tmp_path))
    db_session.add(ws)
    db_session.commit()
    db_session.refresh(ws)

    stages = get_template_stages(template)
    ticket = Ticket(
        external_id="rework-int",
        workspace_id=ws.id,
        title="Rework integration",
        description="drive a needs_rework reroute",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key=stage_key,
        workflow_stage_status=StageStatus.PENDING,
        next_agent=next_agent,
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)
    instance = WorkflowInstance(
        ticket_id=ticket.id,
        template_id=template.id,
        current_stage_key=stage_key,
        stages_json=stages_up_to_done_json(stages, "test-design"),
    )
    db_session.add(instance)
    db_session.commit()
    return ticket, stages


def test_single_stage_reroute_delivers_full_context_not_a_pointer(
    db_session: Session, monkeypatch, tmp_path
):
    """End-to-end truncation fix: a >200-char reroute_context reaches the re-run
    agent in full via the ledger, while ticket.blocking_issues stays a short UI
    pointer."""
    from loregarden.agents.executors.cli import CliAgentExecutor
    from loregarden.services.orchestration_profile import OrchestrationProfile

    ticket, stages = _setup_single_stage(
        db_session, tmp_path, stage_key="test-break", next_agent="test_breaker"
    )

    def fake_execute(self, run: AgentRun, worker_ticket: Ticket, **kwargs):
        return self.orchestration.complete_run(
            run,
            status=RunStatus.SUCCEEDED,
            stdout=_report(
                "needs_rework", 0.93, reroute_to_stage="test-design", reroute_context=LONG_FINDING
            ),
            stderr="",
        )

    monkeypatch.setattr(CliAgentExecutor, "execute", fake_execute)

    builtin = BuiltinOrchestrator(db_session)
    builtin.execute(ticket, OrchestrationProfile(slug="rework-int"), max_stages=1)
    db_session.refresh(ticket)

    assert ticket.workflow_stage_key == "test-design"
    # UI field: short pointer, not the wall of text.
    assert len(ticket.blocking_issues) <= 200
    # Ledger: full context, delivered to the re-run agent.
    assert rework_reroute_count(db_session, ticket, "test-design") == 1
    rerun = AgentRun(
        run_code="r2",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="test_designer",
        stage_key="test-design",
    )
    stage_def = next(s for s in stages if s.key == "test-design")
    text = build_orchestration_context(
        ticket=ticket, run=rerun, stage_def=stage_def, stages=stages, session=db_session
    )
    assert "track_workflow_stage" in text
    assert "regression test exercising the triage path" in text


def test_single_stage_reroute_blocks_for_human_at_cap(db_session: Session, monkeypatch, tmp_path):
    from loregarden.agents.executors.cli import CliAgentExecutor
    from loregarden.services.orchestration_profile import OrchestrationProfile

    ticket, stages = _setup_single_stage(
        db_session, tmp_path, stage_key="test-break", next_agent="test_breaker"
    )
    # Pre-seed the ledger to the cap so the next reroute is the (MAX+1)th.
    for i in range(MAX_REWORK_REROUTES):
        record_rework_feedback(
            db_session,
            ticket,
            target_stage="test-design",
            from_stage="test-break",
            context=f"prior round {i}",
        )

    def fake_execute(self, run: AgentRun, worker_ticket: Ticket, **kwargs):
        return self.orchestration.complete_run(
            run,
            status=RunStatus.SUCCEEDED,
            stdout=_report(
                "needs_rework",
                0.9,
                reroute_to_stage="test-design",
                reroute_context="same finding again",
            ),
            stderr="",
        )

    monkeypatch.setattr(CliAgentExecutor, "execute", fake_execute)

    builtin = BuiltinOrchestrator(db_session)
    builtin.execute(ticket, OrchestrationProfile(slug="rework-int"), max_stages=1)
    db_session.refresh(ticket)

    assert ticket.state == TicketState.BLOCKED
    assert "rework loop" in ticket.blocking_issues.lower()


# --------------------------------------------------------------------------- #
# Integration: parallel (review) reroute path                                  #
# --------------------------------------------------------------------------- #


def _setup_parallel_review(db_session: Session):
    from loregarden.models.domain import OrchestrationRun

    sync_workflow_templates(db_session)
    template = db_session.exec(
        select(WorkflowTemplate).where(WorkflowTemplate.slug == "blobert-tdd")
    ).first()
    ws = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
    assert template and ws
    stages = get_template_stages(template)
    ticket = Ticket(
        external_id="rework-parallel",
        workspace_id=ws.id,
        title="Rework parallel",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key="script_review",
        workflow_stage_status=StageStatus.RUNNING,
        next_agent="gdscript_reviewer",
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)
    instance = WorkflowInstance(
        ticket_id=ticket.id,
        template_id=template.id,
        current_stage_key="script_review",
        stages_json=initial_stages_json(stages),
    )
    db_session.add(instance)
    orch_run = OrchestrationRun(
        run_code="orch_rework",
        ticket_id=ticket.id,
        workspace_id=ws.id,
        current_stage_key="script_review",
    )
    db_session.add(orch_run)
    db_session.commit()
    review_def = next(s for s in stages if s.key == "script_review")
    return ticket, orch_run, review_def


def test_parallel_reroute_records_full_ledger_below_cap(db_session: Session, monkeypatch):
    from loregarden.agents.executors.cli import CliAgentExecutor

    ticket, orch_run, review_def = _setup_parallel_review(db_session)

    def fake_execute(self, run: AgentRun, worker_ticket: Ticket, **kwargs):
        if run.agent_id == "static_qa":
            run.status = RunStatus.SUCCEEDED
            run.stdout = _report(
                "needs_rework", 0.9, reroute_to_stage="implement", reroute_context=LONG_FINDING
            )
        else:
            run.status = RunStatus.SUCCEEDED
            run.stdout = _report("pass", 0.95)
        run.stderr = ""
        self.session.add(run)
        self.session.commit()
        return run

    monkeypatch.setattr(CliAgentExecutor, "execute", fake_execute)

    builtin = BuiltinOrchestrator(db_session)
    ok, _ = builtin._execute_parallel_stage(ticket, orch_run, review_def, "script_review")

    assert ok is True
    db_session.refresh(ticket)
    assert ticket.workflow_stage_key == "implement"
    assert ticket.state != TicketState.BLOCKED
    assert rework_reroute_count(db_session, ticket, "implement") == 1
    assert render_rework_feedback(db_session, ticket, "implement") == LONG_FINDING


def test_parallel_reroute_blocks_for_human_at_cap(db_session: Session, monkeypatch):
    from loregarden.agents.executors.cli import CliAgentExecutor

    ticket, orch_run, review_def = _setup_parallel_review(db_session)
    for i in range(MAX_REWORK_REROUTES):
        record_rework_feedback(
            db_session,
            ticket,
            target_stage="implement",
            from_stage="script_review",
            context=f"prior {i}",
        )

    def fake_execute(self, run: AgentRun, worker_ticket: Ticket, **kwargs):
        if run.agent_id == "static_qa":
            run.status = RunStatus.SUCCEEDED
            run.stdout = _report(
                "needs_rework",
                0.9,
                reroute_to_stage="implement",
                reroute_context="same finding yet again",
            )
        else:
            run.status = RunStatus.SUCCEEDED
            run.stdout = _report("pass", 0.95)
        run.stderr = ""
        self.session.add(run)
        self.session.commit()
        return run

    monkeypatch.setattr(CliAgentExecutor, "execute", fake_execute)

    builtin = BuiltinOrchestrator(db_session)
    ok, _ = builtin._execute_parallel_stage(ticket, orch_run, review_def, "script_review")

    assert ok is False
    db_session.refresh(ticket)
    assert ticket.state == TicketState.BLOCKED
    assert "rework loop" in ticket.blocking_issues.lower()


# --------------------------------------------------------------------------- #
# At the cap, criteria named unmet split off instead of pausing for a person   #
# --------------------------------------------------------------------------- #

UNMET = "Errors name the arm"


def _report_unmet(status: str, reroute_to_stage: str, criteria: list[str]) -> str:
    payload = {
        "status": status,
        "confidence": 0.9,
        "reroute_to_stage": reroute_to_stage,
        "reroute_context": "same finding again",
        "unmet_criteria": criteria,
        "findings": [COMPLETE_BLOCKING_FINDING],
    }
    return f"Narrative.\n<<<LOREGARDEN_STAGE_REPORT>>>\n{json.dumps(payload)}\n<<<END_STAGE_REPORT>>>\n"


def _under_a_capability(db_session: Session, ticket: Ticket) -> Ticket:
    """Give the ticket a parent and two criteria, so a split has somewhere to go."""
    parent = Ticket(
        external_id=f"{ticket.external_id}-parent",
        workspace_id=ticket.workspace_id,
        title="Parent",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.CAPABILITY,
    )
    db_session.add(parent)
    db_session.flush()
    ticket.parent_ticket_id = parent.id
    workspace = db_session.get(Workspace, ticket.workspace_id)
    instance = db_session.exec(
        select(WorkflowInstance).where(WorkflowInstance.ticket_id == ticket.id)
    ).one()
    workspace.workflow_template_id = instance.template_id  # the split ticket gets a workflow
    db_session.add(workspace)
    ticket.acceptance_criteria_json = serialize_criteria(["Width is read on every arm", UNMET])
    db_session.add(ticket)
    db_session.commit()
    return parent


def _assert_split(db_session: Session, ticket: Ticket, parent: Ticket) -> None:
    db_session.refresh(ticket)
    assert ticket.state is not TicketState.BLOCKED, ticket.blocking_issues
    row = settlements_of(db_session, ticket)[UNMET]
    split = db_session.get(Ticket, row.delegated_to_ticket_id)
    assert row.by_split and split.parent_ticket_id == parent.id
    assert load_criteria(split.acceptance_criteria_json) == [UNMET]


def test_at_the_cap_unmet_criteria_split_off_and_the_stage_passes(
    db_session: Session, monkeypatch, tmp_path
):
    from loregarden.agents.executors.cli import CliAgentExecutor
    from loregarden.services.orchestration_profile import OrchestrationProfile

    ticket, stages = _setup_single_stage(
        db_session, tmp_path, stage_key="test-break", next_agent="test_breaker"
    )
    parent = _under_a_capability(db_session, ticket)
    for i in range(MAX_REWORK_REROUTES):
        record_rework_feedback(
            db_session,
            ticket,
            target_stage="test-design",
            from_stage="test-break",
            context=f"prior {i}",
        )

    def fake_execute(self, run: AgentRun, worker_ticket: Ticket, **kwargs):
        return self.orchestration.complete_run(
            run,
            status=RunStatus.SUCCEEDED,
            stdout=_report_unmet("needs_rework", "test-design", [UNMET]),
            stderr="",
        )

    monkeypatch.setattr(CliAgentExecutor, "execute", fake_execute)
    BuiltinOrchestrator(db_session).execute(
        ticket, OrchestrationProfile(slug="rework-int"), max_stages=1
    )

    _assert_split(db_session, ticket, parent)
    instance = db_session.exec(
        select(WorkflowInstance).where(WorkflowInstance.ticket_id == ticket.id)
    ).one()
    assert parse_stage_map(instance, stages)["test-break"] is StageStatus.DONE


def test_at_the_cap_a_criterion_named_with_its_reason_still_splits(
    db_session: Session, monkeypatch, tmp_path
):
    """lg-code-knowledge-1113: the reviewer named each criterion by its heading and the reason
    it failed; matched word for word, none moved and the ticket paused for a person."""
    from loregarden.agents.executors.cli import CliAgentExecutor
    from loregarden.services.orchestration_profile import OrchestrationProfile

    ticket, _ = _setup_single_stage(
        db_session, tmp_path, stage_key="test-break", next_agent="test_breaker"
    )
    parent = _under_a_capability(db_session, ticket)
    for i in range(MAX_REWORK_REROUTES):
        record_rework_feedback(
            db_session,
            ticket,
            target_stage="test-design",
            from_stage="test-break",
            context=f"prior {i}",
        )
    decorated = f"{UNMET} (the parse error still drops the arm's name)"

    def fake_execute(self, run: AgentRun, worker_ticket: Ticket, **kwargs):
        return self.orchestration.complete_run(
            run,
            status=RunStatus.SUCCEEDED,
            stdout=_report_unmet("needs_rework", "test-design", [decorated]),
            stderr="",
        )

    monkeypatch.setattr(CliAgentExecutor, "execute", fake_execute)
    BuiltinOrchestrator(db_session).execute(
        ticket, OrchestrationProfile(slug="rework-int"), max_stages=1
    )

    _assert_split(db_session, ticket, parent)


def test_at_the_cap_a_parallel_stage_splits_what_its_lenses_named(db_session: Session, monkeypatch):
    from loregarden.agents.executors.cli import CliAgentExecutor

    ticket, orch_run, review_def = _setup_parallel_review(db_session)
    parent = _under_a_capability(db_session, ticket)
    for i in range(MAX_REWORK_REROUTES):
        record_rework_feedback(
            db_session,
            ticket,
            target_stage="implement",
            from_stage="script_review",
            context=f"prior {i}",
        )

    def fake_execute(self, run: AgentRun, worker_ticket: Ticket, **kwargs):
        run.status = RunStatus.SUCCEEDED
        run.stdout = (
            _report_unmet("needs_rework", "implement", [UNMET])
            if run.agent_id == "static_qa"
            else _report("pass", 0.95)
        )
        run.stderr = ""
        self.session.add(run)
        self.session.commit()
        return run

    monkeypatch.setattr(CliAgentExecutor, "execute", fake_execute)
    ok, _ = BuiltinOrchestrator(db_session)._execute_parallel_stage(
        ticket, orch_run, review_def, "script_review"
    )

    assert ok is True
    _assert_split(db_session, ticket, parent)


def _bounce(session: Session, ticket: Ticket, target: str, number: int) -> ReworkStopReason:
    return record_reroute_exhausts_budget(
        session, ticket, target_stage=target, from_stage="verify", context=f"problem {number}"
    )


def test_a_ticket_bounced_between_stages_pauses(db_session: Session):
    """Each stage stays inside its own budget; the ticket does not (lg-verdict-outcome-3465)."""
    ticket = _ticket(db_session)
    targets = ["spec", "implement", "verify"] * (MAX_TICKET_REROUTES // 3)

    stops = [_bounce(db_session, ticket, target, n) for n, target in enumerate(targets)]
    assert set(stops) == {ReworkStopReason.NONE}

    stop = _bounce(db_session, ticket, "test-design", 99)

    assert stop is ReworkStopReason.TICKET_BUDGET
    message = stop_reason_text(
        db_session, ticket, stop, target_stage="test-design", from_stage="verify"
    )
    assert f"{MAX_TICKET_REROUTES + 1} times" in message
    assert message.startswith("Rework loop"), "workspace_hold_invariant reads the prefix"


def test_a_person_clearing_one_stage_clears_the_tickets_count(db_session: Session):
    ticket = _ticket(db_session)
    for number, target in enumerate(["spec", "implement", "verify"] * 2):
        _bounce(db_session, ticket, target, number)
    reset_rework_budget(db_session, ticket, target_stage="implement", reason="carry on")

    assert ticket_reroute_count(db_session, ticket) == 0
    assert _bounce(db_session, ticket, "spec", 99) is ReworkStopReason.NONE


def test_implementers_settling_whose_file_it_is_do_not_spend_the_ticket(db_session: Session):
    ticket = _ticket(db_session)
    for number in range(3):
        _bounce(db_session, ticket, scope_handoff_ledger("implement"), number)
    assert ticket_reroute_count(db_session, ticket) == 0
