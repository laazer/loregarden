"""A ticket's spec decides every finding filed against it before the ticket finishes.

On lg-milestone-that-1216 the reviewer who noticed a finding decided its fate
by default, by filing it, and the only outcome a filing had was a new ticket.
The scope round gives that decision to the spec, which says what the ticket's
work is: amend it into the criteria, make it the parent's follow-up, defer it,
or drop it.
"""

from __future__ import annotations

import json

import pytest
from loregarden.mcp.tools import execute_tool, normalize_tool_arguments
from loregarden.models.domain import (
    AgentRun,
    FindingDecision,
    OrchestrationRun,
    RunStatus,
    StageStatus,
    Ticket,
    TicketDiscovery,
    TicketState,
    WorkItemType,
    utcnow,
)
from loregarden.services import scope_round
from loregarden.services.acceptance_criteria import load_criteria, serialize_criteria
from loregarden.services.discovered_work import undecided
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.rework_feedback import latest_rework_context, record_rework_feedback
from loregarden.services.scope_round import (
    MAX_AMEND_ROUNDS,
    ScopeRoundStuck,
    decide_finding,
    open_round,
    open_round_if_due,
    open_round_or_defer,
    round_due,
    spec_stage,
)
from loregarden.services.seed import seed_database
from loregarden.services.spec_snapshot import run_spec_drift, stamp_run_spec
from loregarden.services.workflow_service import resolve_ticket_stages, workflow_instance_for
from loregarden.services.workflow_state import (
    next_executable_stage,
    parse_stage_map,
    set_stage_status,
)
from sqlmodel import Session, select
from tests.factories import make_workspace_ticket


def _run(session: Session, ticket: Ticket, agent_id: str, code: str) -> AgentRun:
    run = AgentRun(
        run_code=code,
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id=agent_id,
        stage_key="spec" if agent_id == "spec" else "review",
        status=RunStatus.RUNNING,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def _file(session: Session, run: AgentRun, title: str, *, parent: Ticket) -> Ticket:
    created = json.loads(
        execute_tool(
            session,
            "loregarden_create_ticket",
            normalize_tool_arguments(
                "loregarden_create_ticket",
                {
                    "workspace_slug": "loregarden",
                    "title": title,
                    "acceptance_criteria": ["It works."],
                    "work_item_type": "bug",
                    "parent": parent.id,
                    # Observed: these tests are about placement beside the source.
                    "observation": "seen live in the fixture's run",
                },
            ),
            orchestrated=True,
            run_id=run.id,
        )
    )
    return session.get(Ticket, created["id"])


def _recorded_finding(session: Session, run: AgentRun, title: str, *, parent: str | None) -> Ticket:
    """A finding with its discovery row written directly, as one filed before a budget was."""
    finding = make_workspace_ticket(session, title)
    finding.parent_ticket_id = parent
    session.add(finding)
    session.add(
        TicketDiscovery(
            filed_ticket_id=finding.id,
            source_ticket_id=run.ticket_id,
            agent_run_id=run.id,
            filed_at=utcnow(),
        )
    )
    session.commit()
    return finding


def _decide(session: Session, run: AgentRun | None, finding: Ticket, decision: str, **extra):
    """Decide through the tool, as ``run`` (orchestrated) or as an operator (None)."""
    return json.loads(
        execute_tool(
            session,
            "loregarden_decide_finding",
            normalize_tool_arguments(
                "loregarden_decide_finding",
                {"ticket_id": finding.id, "decision": decision, "reason": "because", **extra},
            ),
            orchestrated=run is not None,
            run_id=run.id if run else "",
        )
    )


#: What the milestone is held to: a follow-up names it, since the milestone waits on it.
MILESTONE_CRITERION = "The milestone's code map is built for every workspace"


@pytest.fixture(name="source")
def source_fixture(db_session: Session) -> Ticket:
    """A feature whose every stage but the terminal one is done: it is about to finish."""
    seed_database(db_session)
    milestone = make_workspace_ticket(db_session, "sr-milestone")
    milestone.work_item_type = WorkItemType.MILESTONE
    milestone.acceptance_criteria_json = serialize_criteria([MILESTONE_CRITERION])
    source = make_workspace_ticket(db_session, "sr-source")
    source.work_item_type = WorkItemType.FEATURE
    source.parent_ticket_id = milestone.id
    db_session.add_all([milestone, source])
    db_session.commit()
    OrchestrationService(db_session).ensure_workflow_instance(source, commit=True)
    instance = workflow_instance_for(db_session, source.id)
    _, stages = resolve_ticket_stages(db_session, source)
    for stage in stages[:-1]:
        set_stage_status(source, instance, stages, stage.key, StageStatus.DONE)
    db_session.add_all([source, instance])
    db_session.commit()
    return source


def _stages(session: Session, ticket: Ticket):
    instance = workflow_instance_for(session, ticket.id)
    _, stages = resolve_ticket_stages(session, ticket)
    return instance, stages


def test_a_round_is_due_only_before_finishing_with_findings_undecided(db_session, source):
    instance, stages = _stages(db_session, source)
    terminal, review = stages[-1], next(s for s in stages if s.key == "review")
    assert not round_due(db_session, source, stages, terminal)

    finding = _file(
        db_session, _run(db_session, source, "architecture_reviewer", "r1"), "F", parent=source
    )
    assert round_due(db_session, source, stages, terminal)
    assert not round_due(db_session, source, stages, review), "not a gate, not terminal"

    _decide(db_session, None, finding, "defer")
    assert not round_due(db_session, source, stages, terminal)


def test_a_round_is_due_before_a_stage_that_implements(db_session, source):
    """Decided only at the gate, an amended finding reopens implement after its rework."""
    _, stages = _stages(db_session, source)
    implement = next(s for s in stages if s.key == "implement")
    assert not round_due(db_session, source, stages, implement), "nothing to decide"

    run = _run(db_session, source, "architecture_reviewer", "r1")
    finding = _file(db_session, run, "F", parent=source)
    assert round_due(db_session, source, stages, implement)

    _decide(db_session, None, finding, "defer")
    assert not round_due(db_session, source, stages, implement)


def test_a_reject_with_a_finding_undecided_goes_to_spec_and_keeps_its_feedback(db_session, source):
    """The rework waits for the spec, then runs once with the reviewer's words intact."""
    instance, stages = _stages(db_session, source)
    for stage in stages:
        if stage.order >= next(s for s in stages if s.key == "implement").order:
            set_stage_status(source, instance, stages, stage.key, StageStatus.PENDING)
    record_rework_feedback(
        db_session, source, target_stage="implement", from_stage="review", context="fix the cap"
    )
    db_session.commit()
    _file(db_session, _run(db_session, source, "architecture_reviewer", "r1"), "F", parent=source)

    orch_run = OrchestrationRun(ticket_id=source.id, workspace_id=source.workspace_id)
    open_round_if_due(db_session, orch_run, source)

    instance, stages = _stages(db_session, source)
    stage_map = parse_stage_map(instance, stages)
    assert next_executable_stage(stages, stage_map) == spec_stage(stages).key
    assert stage_map["implement"] is StageStatus.PENDING
    assert latest_rework_context(db_session, source, "implement") == "fix the cap"


def test_a_round_reopens_the_spec_stage_and_nothing_else(db_session, source):
    _file(db_session, _run(db_session, source, "architecture_reviewer", "r1"), "F", parent=source)
    instance, stages = _stages(db_session, source)

    open_round(db_session, source, instance, stages, stages[-1])
    db_session.commit()

    stage_map = parse_stage_map(instance, stages)
    assert next_executable_stage(stages, stage_map) == "spec"
    assert [k for k, v in stage_map.items() if v is StageStatus.PENDING] == ["spec", stages[-1].key]


def test_a_round_that_amends_nothing_goes_straight_back_to_finishing(db_session, source):
    finding = _file(
        db_session, _run(db_session, source, "architecture_reviewer", "r1"), "F", parent=source
    )
    instance, stages = _stages(db_session, source)
    open_round(db_session, source, instance, stages, stages[-1])
    db_session.commit()

    _decide(
        db_session,
        _run(db_session, source, "spec", "s1"),
        finding,
        "follow_up",
        criterion=MILESTONE_CRITERION,
    )
    set_stage_status(source, instance, stages, "spec", StageStatus.DONE)
    db_session.commit()

    assert next_executable_stage(stages, parse_stage_map(instance, stages)) == stages[-1].key


def test_an_amend_holds_the_ticket_to_it_and_reruns_from_implement(db_session, source):
    finding = _file(
        db_session, _run(db_session, source, "architecture_reviewer", "r1"), "F", parent=source
    )

    _decide(
        db_session,
        _run(db_session, source, "spec", "s1"),
        finding,
        "amend",
        criterion="The no-layout arm reads width",
        breaks="regression",
    )

    db_session.refresh(source)
    db_session.refresh(finding)
    assert load_criteria(source.acceptance_criteria_json)[-1] == "The no-layout arm reads width"
    assert finding.state is TicketState.WONT_DO and source.external_id in finding.blocking_issues
    instance, stages = _stages(db_session, source)
    stage_map = parse_stage_map(instance, stages)
    implement = next(s for s in stages if s.key == "implement").order
    reopened = {key for key, status in stage_map.items() if status is StageStatus.PENDING}
    assert reopened == {s.key for s in stages if s.order >= implement}


def test_an_amend_with_no_stage_that_implements_reruns_everything_after_spec(
    db_session, source, monkeypatch
):
    monkeypatch.setattr(scope_round, "IMPLEMENTER_AGENTS", frozenset())
    finding = _file(
        db_session, _run(db_session, source, "architecture_reviewer", "r1"), "F", parent=source
    )

    _decide(db_session, None, finding, "amend", criterion="The no-layout arm reads width")

    db_session.refresh(source)
    instance, stages = _stages(db_session, source)
    stage_map = parse_stage_map(instance, stages)
    spec = spec_stage(stages).order
    assert {k for k, v in stage_map.items() if v is StageStatus.PENDING} == {
        s.key for s in stages if s.order > spec
    }


def test_a_specs_own_amend_does_not_hold_its_pass(db_session, source):
    """The criterion it added is its own edit: it is not sent round again to answer for it."""
    reviewer = _run(db_session, source, "architecture_reviewer", "r1")
    finding = _file(db_session, reviewer, "F", parent=source)
    run = _run(db_session, source, "spec", "s1")
    stamp_run_spec(db_session, run, source)

    _decide(
        db_session,
        run,
        finding,
        "amend",
        criterion="The no-layout arm reads width",
        breaks="regression",
    )

    db_session.refresh(source)
    assert load_criteria(source.acceptance_criteria_json)[-1] == "The no-layout arm reads width"
    assert run_spec_drift(db_session, source, run) is None


def test_only_the_source_tickets_spec_may_decide(db_session, source):
    reviewer = _run(db_session, source, "architecture_reviewer", "r1")
    finding = _file(db_session, reviewer, "F", parent=source)
    other = make_workspace_ticket(db_session, "sr-other")

    with pytest.raises(ValueError, match="Only the spec stage"):
        _decide(db_session, reviewer, finding, "defer")
    with pytest.raises(ValueError, match="Only the spec stage"):
        _decide(db_session, _run(db_session, other, "spec", "s-other"), finding, "defer")
    assert (
        _decide(db_session, _run(db_session, source, "spec", "s1"), finding, "defer")["decision"]
        == "defer"
    )


def test_a_repair_turn_re_running_spec_may_decide(db_session, source):
    """A blocked spec stage repairs under the repair agent for one turn, running

    *as* spec (`services.block_repair`): its decide_finding call must be
    accepted on the same terms as the spec agent's own.
    """
    reviewer = _run(db_session, source, "architecture_reviewer", "r1")
    finding = _file(db_session, reviewer, "F", parent=source)
    repair_as_spec = AgentRun(
        run_code="repair-s1",
        ticket_id=source.id,
        workspace_id=source.workspace_id,
        agent_id="repair",
        stage_key="spec",
        status=RunStatus.RUNNING,
    )
    db_session.add(repair_as_spec)
    db_session.commit()
    db_session.refresh(repair_as_spec)

    assert _decide(db_session, repair_as_spec, finding, "defer")["decision"] == "defer"


def test_a_repair_turn_re_running_another_stage_may_not_decide(db_session, source):
    reviewer = _run(db_session, source, "architecture_reviewer", "r1")
    finding = _file(db_session, reviewer, "F", parent=source)
    repair_as_review = AgentRun(
        run_code="repair-r1",
        ticket_id=source.id,
        workspace_id=source.workspace_id,
        agent_id="repair",
        stage_key="review",
        status=RunStatus.RUNNING,
    )
    db_session.add(repair_as_review)
    db_session.commit()
    db_session.refresh(repair_as_review)

    with pytest.raises(ValueError, match="Only the spec stage"):
        _decide(db_session, repair_as_review, finding, "defer")


def test_a_ticket_amends_its_scope_in_at_most_its_rounds(db_session, source):
    reviewer = _run(db_session, source, "architecture_reviewer", "r1")
    findings = [_file(db_session, reviewer, f"F{i}", parent=source) for i in range(3)]
    # A fourth, past the filing budget: recorded as one filed before that budget was.
    findings.append(_recorded_finding(db_session, reviewer, "F3", parent=source.parent_ticket_id))
    spec_runs = [_run(db_session, source, "spec", f"s{i}") for i in range(MAX_AMEND_ROUNDS + 1)]

    instance, stages = _stages(db_session, source)
    set_stage_status(source, instance, stages, "implement", StageStatus.PENDING)
    db_session.commit()

    for index, run in enumerate(spec_runs[:MAX_AMEND_ROUNDS]):
        _decide(db_session, run, findings[index], "amend", criterion=f"criterion {index}")
    # The same round may amend more than once.
    _decide(db_session, spec_runs[0], findings[2], "amend", criterion="criterion again")

    with pytest.raises(ValueError, match="amended its scope"):
        _decide(db_session, spec_runs[-1], findings[3], "amend", criterion="one round too many")
    decided = _decide(
        db_session, spec_runs[-1], findings[3], "follow_up", criterion=MILESTONE_CRITERION
    )
    assert decided["decision"] == "follow_up"


def test_a_round_that_decided_nothing_is_not_asked_again(db_session, source):
    _file(db_session, _run(db_session, source, "architecture_reviewer", "r1"), "F", parent=source)
    instance, stages = _stages(db_session, source)
    open_round(db_session, source, instance, stages, stages[-1])
    db_session.commit()

    with pytest.raises(ScopeRoundStuck, match="decided\\s+none"):
        open_round(db_session, source, instance, stages, stages[-1])


def test_every_decision_carries_a_reason(db_session, source):
    finding = _file(
        db_session, _run(db_session, source, "architecture_reviewer", "r1"), "F", parent=source
    )
    with pytest.raises(ValueError, match="reason is required"):
        decide_finding(db_session, finding, FindingDecision.DROP, reason=" ", decided_by="operator")


def test_a_finding_amended_from_under_its_source_does_not_finish_the_source(db_session, source):
    """The finding was filed as the source's child; closing it into a criterion is not work done."""
    finding = _file(
        db_session, _run(db_session, source, "architecture_reviewer", "r1"), "F", parent=source
    )
    _decide(
        db_session,
        _run(db_session, source, "spec", "s1"),
        finding,
        "amend",
        criterion="c",
        breaks="regression",
    )
    db_session.refresh(source)
    assert source.state is not TicketState.DONE


def test_the_spec_records_what_it_rules_out_and_every_reader_sees_it(db_session, source):
    ruled_out = ["The no-layout arm — this ticket covers laid-out regions only"]
    execute_tool(
        db_session,
        "loregarden_update_ticket",
        normalize_tool_arguments(
            "loregarden_update_ticket", {"ticket_id": source.id, "out_of_scope": ruled_out}
        ),
    )
    read = json.loads(
        execute_tool(
            db_session,
            "loregarden_get_ticket",
            normalize_tool_arguments("loregarden_get_ticket", {"ticket_id": source.id}),
        )
    )
    assert read["out_of_scope"] == ruled_out


def test_an_opened_round_is_committed_for_the_driver_that_reads_it_next(db_session, source):
    _file(db_session, _run(db_session, source, "architecture_reviewer", "r1"), "F", parent=source)
    _, stages = _stages(db_session, source)

    open_round_or_defer(db_session, source, stages[-1])

    with Session(db_session.get_bind()) as other:
        instance, stages = _stages(other, other.get(Ticket, source.id))
        assert next_executable_stage(stages, parse_stage_map(instance, stages)) == "spec"


def test_a_ticket_with_no_workflow_is_refused_by_name(db_session, source):
    bare = make_workspace_ticket(db_session, "sr-bare")
    _, stages = _stages(db_session, source)

    with pytest.raises(ValueError, match="sr-bare has no workflow instance"):
        open_round_or_defer(db_session, bare, stages[-1])


def test_findings_a_spec_will_not_decide_are_deferred_not_blocked(db_session, source):
    """The second identical round defers the findings and the ticket goes on; no person is asked."""
    finding = _file(
        db_session, _run(db_session, source, "architecture_reviewer", "r1"), "F", parent=source
    )
    instance, stages = _stages(db_session, source)
    open_round(db_session, source, instance, stages, stages[-1])
    set_stage_status(source, instance, stages, "spec", StageStatus.DONE)  # spec decided nothing
    db_session.commit()

    open_round_or_defer(db_session, source, stages[-1])

    db_session.refresh(source)
    assert source.state is not TicketState.BLOCKED
    assert undecided(db_session, finding.id) is None
    assert not round_due(db_session, source, stages, stages[-1])


# -- a built ticket (`services.late_findings`) ------------------------------------------


def _late(session: Session, source: Ticket) -> tuple[Ticket, AgentRun]:
    source.acceptance_criteria_json = serialize_criteria(["AC1 — Eviction runs", "AC2 — It logs"])
    session.add(source)
    session.commit()
    reviewer = _run(session, source, "architecture_reviewer", "r-late")
    return _file(session, reviewer, "Late", parent=source), _run(session, source, "spec", "s-late")


def test_a_built_ticket_is_not_reopened_by_a_finding_that_breaks_nothing_it_states(
    db_session, source
):
    finding, spec = _late(db_session, source)

    for breaks in ({}, {"breaks": "AC9"}, {"breaks": "tidiness"}):
        with pytest.raises(ValueError, match="AC1 — Eviction runs"):
            _decide(db_session, spec, finding, "amend", criterion="It is tidy", **breaks)

    assert _decide(db_session, spec, finding, "defer")["decision"] == "defer"
    instance, stages = _stages(db_session, source)
    assert StageStatus.PENDING not in {
        status for key, status in parse_stage_map(instance, stages).items() if key != stages[-1].key
    }


@pytest.mark.parametrize(
    ("breaks", "recorded"),
    [
        ("AC1", "Breaks criterion: AC1 — Eviction runs."),
        ("Security", "Breaks security."),
        ("regression", "Breaks regression."),
    ],
)
def test_a_built_ticket_reopens_for_what_it_answers_for_and_records_it(
    db_session, source, breaks, recorded
):
    finding, spec = _late(db_session, source)

    _decide(db_session, spec, finding, "amend", criterion="Eviction runs at rest", breaks=breaks)

    row = db_session.exec(
        select(TicketDiscovery).where(TicketDiscovery.filed_ticket_id == finding.id)
    ).one()
    assert recorded in row.decision_reason
    instance, stages = _stages(db_session, source)
    assert parse_stage_map(instance, stages)["implement"] is StageStatus.PENDING


def test_a_finding_amended_while_implement_is_due_again_needs_no_reason_to_reopen(
    db_session, source
):
    finding, spec = _late(db_session, source)
    instance, stages = _stages(db_session, source)
    set_stage_status(source, instance, stages, "implement", StageStatus.PENDING)
    db_session.commit()

    assert _decide(db_session, spec, finding, "amend", criterion="C")["decision"] == "amend"


def test_an_operator_may_amend_a_built_ticket_without_saying_what_it_breaks(db_session, source):
    finding, _ = _late(db_session, source)

    assert _decide(db_session, None, finding, "amend", criterion="C")["decision"] == "amend"


def test_the_rounds_brief_states_the_rule_only_once_the_ticket_is_built(db_session, source):
    _late(db_session, source)
    instance, stages = _stages(db_session, source)
    open_round(db_session, source, instance, stages, stages[-1])
    built = latest_rework_context(db_session, source, "spec")
    set_stage_status(source, instance, stages, "implement", StageStatus.PENDING)
    open_round(db_session, source, instance, stages, stages[-1])
    unbuilt = latest_rework_context(db_session, source, "spec")

    assert "This ticket is built" in built and "`breaks`" in built
    assert "This ticket is built" not in unbuilt
