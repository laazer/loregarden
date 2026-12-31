"""Every block is classified *and* answered for — not classified and abandoned.

749 gave a block a kind; 750 gave it a repair turn. Both worked, and neither was
reached: three call sites out of twenty-five offered the repair, and the
reconciler's sweep backfilled a kind onto everything else, so a block nothing had
done anything about looked exactly like a repaired one. These are the tests for
the seam that closes that (802) — including the enumeration that makes a new
block writer which skips it fail the suite.
"""

from __future__ import annotations

import ast
import functools
import json
import pathlib

import pytest
from loregarden.core.workflow_loader import get_template_stages, sync_workflow_templates
from loregarden.models.domain import (
    AgentRun,
    BlockKind,
    OrchestrationRun,
    OrchestrationRunStatus,
    OrchestratorDecision,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.block_repair import repair_pinned
from loregarden.services.block_settlement import settle_block, sweep_unclassified_blocks
from loregarden.services.builtin_orchestrator import BuiltinOrchestrator
from loregarden.services.repair_brief import repair_brief_for
from loregarden.services.workflow_state import initial_stages_json
from sqlmodel import Session, select
from tests.history_helpers import decision_kinds
from tests.source_ast import parse_source

PARALLEL_STAGE = "script_review"


def _clean_exit_with_no_report() -> str:
    """A CLI that exited 0 and printed prose but never the sentinel block.

    The single most common non-work block measured over 30 days (16 of 66), and
    until 802 the only block branch that called neither half of the pair.
    """
    return "I have finished reviewing the changes and everything looks correct."


@pytest.fixture
def review_ticket(db_session: Session):
    """A ticket parked on a real parallel stage, with a live orchestration run.

    Built in a fixture rather than in the tests: a repro whose *setup* breaks
    must fail as an ERROR, not as the behaviour under test.
    """
    sync_workflow_templates(db_session)
    template = db_session.exec(
        select(WorkflowTemplate).where(WorkflowTemplate.slug == "blobert-tdd")
    ).first()
    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
    assert template and workspace
    stages = get_template_stages(template)
    stage_def = next(s for s in stages if s.key == PARALLEL_STAGE)
    assert stage_def.stage_type == "parallel", "the fixture's premise: this stage fans out"

    ticket = Ticket(
        external_id="settlement-review",
        workspace_id=workspace.id,
        title="Settlement review",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key=PARALLEL_STAGE,
        workflow_stage_status=StageStatus.RUNNING,
        next_agent="gdscript_reviewer",
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)
    db_session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            current_stage_key=PARALLEL_STAGE,
            stages_json=initial_stages_json(stages),
        )
    )
    orch_run = OrchestrationRun(
        run_code="orch_settlement",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        status=OrchestrationRunStatus.RUNNING,
        current_stage_key=PARALLEL_STAGE,
    )
    db_session.add(orch_run)
    db_session.commit()
    db_session.refresh(ticket)
    db_session.refresh(orch_run)
    assert orch_run.auto_repair, "the fixture's premise: this run may spend a repair turn"
    return ticket, orch_run, stage_def


def test_a_parallel_member_that_succeeded_with_no_report_takes_a_repair_turn(
    db_session: Session, monkeypatch, review_ticket
):
    """AC5. A fan-out is where a stage report is likeliest to be lost — N lenses,
    N chances to drop the envelope — and it was the one shape a repair could
    never reach, because `repair_pin_applies` excluded parallel stages.
    `lg-initiatives-cross-755` is the live instance: three planners SUCCEEDED,
    one never printed the envelope, and the operator requeued by hand.
    """
    from loregarden.agents.executors.cli import CliAgentExecutor

    ticket, orch_run, stage_def = review_ticket

    def fake_execute(self, run: AgentRun, worker_ticket: Ticket, **kwargs):
        run.status = RunStatus.SUCCEEDED  # exit 0 either way
        run.stderr = ""
        if run.agent_id == "static_qa":
            run.stdout = _clean_exit_with_no_report()
        else:
            run.stdout = (
                "Narrative.\n<<<LOREGARDEN_STAGE_REPORT>>>\n"
                '{"status": "pass", "confidence": 0.95}\n<<<END_STAGE_REPORT>>>\n'
            )
        self.session.add(run)
        self.session.commit()
        return run

    monkeypatch.setattr(CliAgentExecutor, "execute", fake_execute)

    BuiltinOrchestrator(db_session)._execute_parallel_stage(
        ticket, orch_run, stage_def, PARALLEL_STAGE
    )
    db_session.refresh(ticket)

    decisions = decision_kinds(db_session, ticket.id)
    assert OrchestratorDecision.DISPATCHED_REPAIR.value in decisions
    assert repair_pinned(ticket, PARALLEL_STAGE)
    # Not a human-waiting block: the ticket is going round again, not parked.
    assert ticket.state is not TicketState.BLOCKED


def test_a_clean_exit_with_no_stage_report_is_settled_without_advancing_the_stage(
    db_session: Session, review_ticket
):
    """AC2. The repair turn does not weaken the fail-closed rule: the stage is
    re-armed to run *again* and must emit its own report. What must never happen
    is the stage reaching DONE on a report nobody produced.
    """
    from loregarden.services.orchestration import OrchestrationService
    from loregarden.services.runs.run_completion import advance_stage_after_run

    ticket, orch_run, _ = review_ticket
    orch = OrchestrationService(db_session)
    run = AgentRun(
        run_code="run_noreport",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="static_qa",
        stage_key=PARALLEL_STAGE,
        status=RunStatus.SUCCEEDED,
        orchestration_run_id=orch_run.id,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)

    advance_stage_after_run(
        orch, ticket, run, None, RunStatus.SUCCEEDED, "", stdout=_clean_exit_with_no_report()
    )
    db_session.commit()
    db_session.refresh(ticket)

    decisions = decision_kinds(db_session, ticket.id)
    assert OrchestratorDecision.CLASSIFIED_BLOCK.value in decisions
    assert OrchestratorDecision.DISPATCHED_REPAIR.value in decisions
    assert ticket.block_kind is BlockKind.HARNESS
    assert repair_pinned(ticket, PARALLEL_STAGE)
    # Fail-closed, still: whatever happens next, this stage did not pass. The
    # repair turn re-runs it and must emit its own report like anyone else.
    assert ticket.workflow_stage_status is not StageStatus.DONE
    assert ticket.workflow_stage_key == PARALLEL_STAGE


def test_the_repair_turn_is_told_what_the_failed_run_said_last(db_session: Session, review_ticket):
    """951 and 954's repair turns were told only "no parseable report", redid the
    stage the way the failed run had, and ended the same way: waiting on a
    backgrounded full suite. The run's last words name the cause, so the brief
    carries them, with the run that said them.
    """
    from loregarden.services.orchestration import OrchestrationService
    from loregarden.services.runs.run_completion import advance_stage_after_run

    ticket, orch_run, _ = review_ticket
    last_words = "Full server suite is running under a capacity lease; I'll report once it lands."
    stdout = (
        '{"type": "assistant", "message": {"content": []}}\n'
        + json.dumps({"type": "result", "subtype": "success", "result": last_words})
        + "\n"
    )
    run = AgentRun(
        run_code="run_waiting",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="static_qa",
        stage_key=PARALLEL_STAGE,
        status=RunStatus.SUCCEEDED,
        orchestration_run_id=orch_run.id,
        stdout=stdout,
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)

    advance_stage_after_run(
        OrchestrationService(db_session), ticket, run, None, RunStatus.SUCCEEDED, "", stdout=stdout
    )
    db_session.commit()
    db_session.refresh(ticket)

    brief = repair_brief_for(db_session, ticket, stage_key=PARALLEL_STAGE, before=utcnow())
    assert last_words in brief
    assert "run_waiting" in brief
    assert ticket.block_kind is BlockKind.HARNESS


def test_the_sweep_says_why_a_block_it_classified_got_no_repair(db_session: Session, review_ticket):
    """AC4. The sweep runs on the reconciler, over tickets whose runs are long
    over, so it can never spend a repair turn. Before 802 it stamped a kind and
    stopped, which is what made "every block has a kind" true while nothing had
    been done about any of them.
    """
    ticket, _, _ = review_ticket
    ticket.blocking_issues = "Orchestration lease expired for run orch_dead"
    ticket.block_kind = None
    ticket.workflow_stage_status = StageStatus.BLOCKED
    db_session.add(ticket)
    db_session.commit()

    assert sweep_unclassified_blocks(db_session) == 1
    db_session.refresh(ticket)

    decisions = decision_kinds(db_session, ticket.id)
    assert ticket.block_kind is BlockKind.HARNESS
    assert OrchestratorDecision.REPAIR_ESCALATED.value in decisions
    assert OrchestratorDecision.DISPATCHED_REPAIR.value not in decisions
    assert sweep_unclassified_blocks(db_session) == 0  # idempotent


def test_a_settled_block_that_gets_no_repair_records_a_reason_worth_reading(
    db_session: Session, review_ticket
):
    """The gate on an escalation is only that a reason exists; this asserts it
    names the stage, so the history line is readable on its own."""
    ticket, _, _ = review_ticket
    settlement = settle_block(
        db_session,
        ticket,
        stage_key="implement",
        message="something went wrong",
        declared=BlockKind.WORK,
    )

    assert settlement.repair_armed is False
    assert settlement.kind is BlockKind.WORK
    assert "implement" in settlement.reason


# --------------------------------------------------------------------------- #
# AC6 — the enumeration                                                        #
# --------------------------------------------------------------------------- #

#: Every function in the tree that leaves a ticket or its stage BLOCKED, and how
#: it answers for the block. `settles` calls `settle_block` itself; `delegates`
#: reaches a settler through the named function; `exempt` says, in words, why
#: this block needs neither.
#:
#: The list is the point. A new block writer is not in it, so the scan below
#: fails and its author has to state which of the three this is — which is the
#: only reason 749/750 ever covered three sites out of twenty-five.
BLOCK_WRITERS: dict[str, str] = {
    "services/runs/run_stage_block.py:block_run_stage": (
        "exempt: the first half of a run-completion block, never a block on its own; the "
        "scan counts a call to it as a block, so every caller is listed here and settles "
        "with settle_run_block"
    ),
    "agents/executors/bridge_cards.py:_mark_stage_blocked": (
        "delegates: run_completion.advance_stage_after_run — the bridge blocks the stage mid-"
        "dispatch (a denied permission) and the run it is inside then finishes "
        "through complete_run, which settles the block with the run's own message"
    ),
    "services/operations/run_callbacks.py:_block_ticket": (
        "delegates: orchestration_callbacks.block_ticket"
    ),
    "services/approval_resolution.py:apply_park_resolution": (
        "exempt: a person rejected the park, so the block is their own decision, taken in the "
        "inbox item that is still in front of them — there is nothing to classify for them and "
        "no agent turn that could overrule it"
    ),
    "services/approval_resolution.py:_send_back": (
        "exempt: same — a person rejected the gate and no rework route existed, so the block is "
        "the decision they just made rather than a fault anything can repair"
    ),
    "services/artifact_service.py:block_ticket_for_unresolved_blocker": "settles",
    "services/ci_autofix_dispatch.py:block_for_ci": (
        "delegates: artifact_service.block_ticket_for_unresolved_blocker"
    ),
    "services/runs/run_boundary.py:block_at_run_boundary": (
        "delegates: orchestration_callbacks.block_ticket"
    ),
    "services/builtin_orchestrator.py:_run_parallel_stage_or_stop": (
        "delegates: orchestration_callbacks.block_ticket"
    ),
    "services/builtin_orchestrator.py:_run_sequential_stage": (
        "delegates: orchestration_callbacks.block_ticket"
    ),
    "services/landing.py:_block": "delegates: artifact_service.block_ticket_for_unresolved_blocker",
    "services/orchestration_callbacks.py:block_ticket": "settles",
    # A derived BLOCKED verdict: the stage map says blocked, settled as a decision.
    "services/orchestration_callbacks.py:complete_stage": "settles",
    "services/gates/gate_recovery.py:_block_after_gate_failure": (
        "delegates: orchestration_callbacks.block_ticket"
    ),
    "services/gates/gate_recovery.py:_park_on_unrun_gate": (
        "delegates: orchestration_callbacks.block_ticket"
    ),
    "services/gates/gate_parked_sweep.py:block_parked": "settles",
    "services/parent_gate_budget.py:block_spent": "settles",
    "services/unasked_awaits.py:block_unasked_awaits": "settles",
    "services/orchestration_callbacks.py:pause_for_rework_decision": (
        "delegates: orchestration_callbacks.block_ticket"
    ),
    "services/parallel_stage.py:_block_on_checkout_failure": "settles",
    "services/parallel_stage.py:_block_on_environment_fault": (
        "delegates: orchestration_callbacks.block_ticket"
    ),
    "services/parallel_stage.py:_park_on_usage_limit": (
        "delegates: orchestration_callbacks.block_ticket"
    ),
    "services/parallel_sole_lane.py:block_on_blocked_lane": (
        "delegates: orchestration_callbacks.block_ticket"
    ),
    "services/parallel_provider_refusal.py:block_on_refused_model": (
        "delegates: orchestration_callbacks.block_ticket"
    ),
    "services/parallel_stage.py:_route_parallel_stage_failures": "settles",
    "services/parallel_stage.py:_rule_checks_hold_stage": (
        "delegates: orchestration_callbacks.block_ticket"
    ),
    "services/parallel_stage.py:reconcile_parallel_stage": "settles",
    "services/runs/run_report_settlement.py:_reroute_or_block_for_rework": "settles",
    "services/runs/run_completion.py:settle_stage_after_failed_completion": "settles",
    "services/runs/run_provider_recovery.py:_block_for_usage_limit": "settles",
    "services/runs/run_provider_recovery.py:_parked_for_network": "settles",
    "services/runs/run_provider_recovery.py:_block_for_refused_model": "settles",
    "services/runs/provider_dispatch_hold.py:held_for_unavailable_provider": "settles",
    "services/runs/run_provider_recovery.py:settled_by_provider_fallback": "settles",
    "services/runs/run_completion.py:_advance_clean_exit": "settles",
    "services/runs/run_report_settlement.py:_held_for_operation_criteria": "settles",
    "services/runs/run_provider_recovery.py:rearmed_for_transient_retry": "settles",
    "services/runs/run_completion.py:advance_stage_after_run": "settles",
    "services/runs/run_report_settlement.py:_block_on_report": "settles",
    "services/runs/run_scope_settlement.py:pause_for_person": "settles",
    "services/runs/run_service.py:settle_stranded_stages": "settles",
    "services/runs/run_service.py:_hold_idle_ticket": "delegates: orchestration_callbacks.block_ticket",
    "services/queue_repair_settle.py:reblock_settled": (
        "exempt: it restores a block that was already settled when it first blocked, with the "
        "kind recorded then; the lane hold that re-armed it was that settlement's repair, and "
        "it only ends once the hold's caps refuse another attempt, so a fresh settlement would "
        "arm the very repair turn that was just refused"
    ),
    "services/criterion_gate.py:_block": "delegates: orchestration_callbacks.block_ticket",
    "services/readiness_gate.py:block_if_unready": "delegates: orchestration_callbacks.block_ticket",
    "services/readiness_gate.py:_hold_for_workspace": (
        "delegates: orchestration_callbacks.block_ticket"
    ),
    "services/readiness_gate.py:_hold_for_answers": (
        "delegates: orchestration_callbacks.block_ticket"
    ),
    "services/stages/stage_retry_budget.py:enforce_stage_retry_budget": (
        "delegates: orchestration_callbacks.block_ticket"
    ),
}

_SOURCE_ROOT = pathlib.Path(__file__).resolve().parents[1] / "loregarden"

#: Calls that leave a ticket or its stage blocked. `block_ticket` is the funnel;
#: the other three are the raw writes that reach BLOCKED without it.
_STAGE_WRITERS = frozenset({"set_stage_status", "finalize_stage", "_set_stage_status"})
#: Funnels: a call to one blocks, whatever its arguments. `block_run_stage` is
#: the run-completion branches' first half (issue, stage, ticket), so each
#: branch that calls it is still found here and still has to settle.
_BLOCKING_FUNNELS = frozenset({"block_ticket", "block_run_stage"})


def _writes_a_block(node: ast.AST) -> bool:
    for sub in ast.walk(node):
        if not isinstance(sub, ast.Call):
            continue
        called = (
            sub.func.attr if isinstance(sub.func, ast.Attribute) else getattr(sub.func, "id", "")
        )
        if called in _BLOCKING_FUNNELS:
            return True
        arguments = list(sub.args) + [kw.value for kw in sub.keywords]
        blocked = any(isinstance(a, ast.Attribute) and a.attr == "BLOCKED" for a in arguments)
        if blocked and called in _STAGE_WRITERS | {"choose"}:
            return True
    return False


def _called_names(node: ast.AST) -> set[str]:
    return {
        sub.func.attr if isinstance(sub.func, ast.Attribute) else getattr(sub.func, "id", "")
        for sub in ast.walk(node)
        if isinstance(sub, ast.Call)
    }


def _settling_names(tree: ast.Module) -> set[str]:
    """`settle_block`, `settle_run_block`, plus this module's own wrappers around them.

    The run-completion modules reach the helper through `run_stage_block.settle_run_block`,
    which supplies the run's parent orchestration and transitions, which is the right
    shape — the scan follows it rather than demanding every branch repeat that
    plumbing. Resolved to a fixed point so a wrapper around a wrapper counts.
    """
    settling = {"settle_block", "settle_run_block"}
    functions = {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    changed = True
    while changed:
        changed = False
        for name, node in functions.items():
            if name not in settling and _called_names(node) & settling:
                settling.add(name)
                changed = True
    return settling


@functools.cache
def _sources() -> dict[str, str]:
    """Every module under `loregarden/`, by path relative to it."""
    return {
        path.relative_to(_SOURCE_ROOT).as_posix(): path.read_text()
        for path in sorted(_SOURCE_ROOT.rglob("*.py"))
    }


@functools.cache
def _tree(relative: str) -> ast.Module:
    return parse_source(_sources()[relative], relative)


def _trees_mentioning(*needles: str) -> list[tuple[str, ast.Module]]:
    """The parsed modules whose source contains any of ``needles``.

    Each scan below matches a name — a call, an attribute, an import — that has
    to appear in the source text for the AST to hold it, so a module without
    any of them cannot match and is never parsed. Most modules are not.
    """
    return [
        (relative, _tree(relative))
        for relative, text in _sources().items()
        if any(needle in text for needle in needles)
    ]


@functools.cache
def _discovered_block_writers() -> dict[str, bool]:
    """Every function that blocks, mapped to whether it settles the block itself."""
    found: dict[str, bool] = {}
    for relative, tree in _trees_mentioning(*_BLOCKING_FUNNELS, "BLOCKED"):
        settling = _settling_names(tree)
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if _writes_a_block(node):
                key = f"{relative}:{node.name}"
                found[key] = bool(_called_names(node) & settling)
    return found


@pytest.mark.usefixtures("package_trees")
def test_every_block_writer_is_enumerated_and_answers_for_its_block():
    """AC6. A new path that leaves a ticket blocked must say which it is."""
    discovered = _discovered_block_writers()

    unenumerated = sorted(set(discovered) - set(BLOCK_WRITERS))
    assert not unenumerated, (
        "These leave a ticket blocked and are not in BLOCK_WRITERS. Route the block through "
        "`block_settlement.settle_block` (or through a function that does) and record which "
        "here — a block with no recorded disposition reads as handled when nothing handled "
        f"it: {unenumerated}"
    )

    gone = sorted(set(BLOCK_WRITERS) - set(discovered))
    assert not gone, f"BLOCK_WRITERS names functions that no longer block: {gone}"


def test_every_writer_claiming_to_settle_actually_calls_the_helper():
    """The inventory is a claim; this is the part of it a scan can check."""
    discovered = _discovered_block_writers()
    liars = sorted(
        key
        for key, answer in BLOCK_WRITERS.items()
        if answer == "settles" and not discovered.get(key, False)
    )
    assert not liars, f"Enumerated as 'settles' but never calls settle_block: {liars}"


def test_every_exemption_gives_a_reason():
    """The gate can only check that a reason exists; a reviewer checks it is true."""
    thin = sorted(
        key
        for key, answer in BLOCK_WRITERS.items()
        if answer.startswith("exempt") and len(answer) < len("exempt: ") + 40
    )
    assert not thin, f"These exemptions say nothing a reader can check: {thin}"


#: The two halves of settling a block. `settle_block` is their only caller, and
#: this is what enforces that: Python has no way to say "one importer", and the
#: organization gate rejects a cross-module private import, so the rule is a
#: test rather than an underscore.
_HALVES = frozenset({"record_block", "offer_repair"})


def test_the_classify_and_repair_halves_are_not_separately_callable():
    """AC1's enforcement. A new block writer cannot reach `record_block` without
    `offer_repair` coming with it, which is exactly how 749/750 came to cover
    three sites out of twenty-five: the pair was opt-in per call site."""
    offenders: list[str] = []
    for relative, tree in _trees_mentioning(*_HALVES):
        if relative == "services/block_settlement.py":
            continue
        owns = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                offenders += [
                    f"{relative} imports {alias.name}"
                    for alias in node.names
                    if alias.name in _HALVES
                ]
            # A call to a name this module defines itself is its own function,
            # not the half — `block_repair.offer_repair` is not `block_repair`
            # calling the settlement's half.
            if isinstance(node, ast.Call):
                called = getattr(node.func, "id", "")
                if called in _HALVES and called not in owns:
                    offenders.append(f"{relative} calls {called}")
    assert not offenders, (
        "Only `block_settlement` may reach the halves; everything else calls `settle_block`, "
        f"so that classifying and offering the repair cannot come apart: {sorted(set(offenders))}"
    )
