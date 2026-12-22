"""A stage refused for a missing diff asks a question whose answers act.

lg-carry-product-887 created a repository elsewhere, and its spec forbade any
change on its own branch. `verify` was refused for a missing diff, and answering
the decision requeued `verify`, which the same check refused again. These pin the
two answers the control plane now carries out, and that a missing criterion keeps
the plain requeue, which is right once a person writes them.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from loregarden.mcp.tool_ids import McpTool
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    OrchestratorDecision,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowTemplate,
    Workspace,
)
from loregarden.services.acceptance_criteria import serialize_criteria
from loregarden.services.block_classification import PARK_OPTION
from loregarden.services.criterion_gate import before_next_stage
from loregarden.services.missing_input_decision import (
    CLOSE_DONE_OPTION,
    CONTINUE_OPTION,
    is_missing_input_answer,
    outcome_of,
)
from loregarden.services.orchestration import ApprovalService, OrchestrationService
from loregarden.services.seed import seed_database
from loregarden.services.tickets.ticket_worktree import TicketCheckout
from loregarden.services.triage_service import build_triage_prompt
from loregarden.services.workflow_service import resolve_ticket_stages, workflow_instance_for
from loregarden.services.workflow_state import parse_stage_map, set_stage_status
from sqlmodel import Session, select
from tests.factories import make_orchestration_run, make_workspace_ticket
from tests.history_helpers import decision_kinds

RERUN_IMPLEMENT = "Re-run 'implement': it should have changed this branch"

SHAPE = [
    {"key": "spec", "name": "Spec", "agent_id": "spec", "order": 1},
    {"key": "implement", "name": "Implement", "agent_id": "backend_implementer", "order": 2},
    {
        "key": "verify",
        "name": "Verify",
        "agent_id": "verifier",
        "order": 3,
        "stage_type": "verify",
        "required_inputs": ["diff", "acceptance_criteria"],
    },
    {"key": "done", "name": "Done", "order": 4, "terminal": True},
]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(repo)},
    )


@pytest.fixture(name="checkout")
def checkout_fixture(tmp_path: Path):
    """A ticket branch cut from `main` with no change of its own."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("x = 1\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    _git(repo, "checkout", "-q", "-b", "ticket")
    with patch(
        "loregarden.services.stages.stage_readiness.resolve_ticket_checkout",
        return_value=TicketCheckout(repo, "main"),
    ):
        yield repo


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session) -> Ticket:
    """Spec and implement done, verify next."""
    seed_database(db_session)
    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    template = WorkflowTemplate(slug="missing-input", name="M", stages_json=json.dumps(SHAPE))
    db_session.add(template)
    db_session.flush()
    workspace.workflow_template_id = template.id
    db_session.add(workspace)
    db_session.commit()
    ticket = make_workspace_ticket(db_session, "mi-ticket")
    ticket.acceptance_criteria_json = serialize_criteria(["The repository exists elsewhere"])
    db_session.add(ticket)
    db_session.commit()
    OrchestrationService(db_session).ensure_workflow_instance(ticket, commit=True)
    for key in ("spec", "implement"):
        _set(db_session, ticket, key, StageStatus.DONE)
    return ticket


def _set(session: Session, ticket: Ticket, key: str, status: StageStatus) -> None:
    instance = workflow_instance_for(session, ticket.id)
    _, stages = resolve_ticket_stages(session, ticket)
    set_stage_status(ticket, instance, stages, key, status)
    session.add_all([ticket, instance])
    session.commit()


def _statuses(session: Session, ticket: Ticket) -> dict[str, StageStatus]:
    instance = workflow_instance_for(session, ticket.id)
    _, stages = resolve_ticket_stages(session, ticket)
    return parse_stage_map(instance, stages)


def _block(session: Session, ticket: Ticket) -> Approval:
    run = make_orchestration_run(
        session, workspace_id=ticket.workspace_id, ticket_id=ticket.id, run_code="o-mi"
    )
    assert before_next_stage(session, run, ticket)
    approval = session.exec(
        select(Approval).where(
            Approval.ticket_id == ticket.id,
            Approval.kind == ApprovalKind.BLOCK_DECISION,
            Approval.status == ApprovalStatus.PENDING,
        )
    ).one()
    return approval


def _options(approval: Approval) -> list[str]:
    question = json.loads(approval.tool_input_json)["questions"][0]
    return [option["label"] for option in question["options"]]


def _answer(session: Session, approval: Approval, choice: str) -> bool:
    question = json.loads(approval.tool_input_json)["questions"][0]["question"]
    with patch("loregarden.services.runs.run_service.schedule_orchestration") as scheduled:
        ApprovalService(session).resolve(approval.id, approved=True, answers={question: choice})
    return scheduled.called


def test_a_missing_diff_offers_answers_that_act(db_session, ticket, checkout):
    approval = _block(db_session, ticket)

    assert approval.stage_key == "verify"
    assert _options(approval) == [RERUN_IMPLEMENT, CONTINUE_OPTION, CLOSE_DONE_OPTION]


def test_rerunning_requeues_the_stage_that_writes_not_the_one_that_found_nothing(
    db_session, ticket, checkout
):
    resumed = _answer(db_session, _block(db_session, ticket), RERUN_IMPLEMENT)

    db_session.refresh(ticket)
    assert resumed
    statuses = _statuses(db_session, ticket)
    assert statuses["implement"] is StageStatus.PENDING
    assert statuses["verify"] is StageStatus.PENDING
    assert ticket.state is TicketState.IN_PROGRESS
    assert "requeued_after_decision" in decision_kinds(db_session, ticket.id)


def test_closing_as_done_ends_the_ticket_without_another_round(db_session, ticket, checkout):
    resumed = _answer(db_session, _block(db_session, ticket), CLOSE_DONE_OPTION)

    db_session.refresh(ticket)
    assert not resumed
    assert ticket.state is TicketState.DONE
    assert _statuses(db_session, ticket)["verify"] is StageStatus.WONT_DO
    assert "closed_after_decision" in decision_kinds(db_session, ticket.id)


def _answer_with_words(session: Session, approval: Approval, choice: str, words: str) -> bool:
    question = json.loads(approval.tool_input_json)["questions"][0]["question"]
    with patch("loregarden.services.runs.run_service.schedule_orchestration") as scheduled:
        ApprovalService(session).resolve(
            approval.id, approved=True, answers={question: choice}, response_text=words
        )
    return scheduled.called


def test_continuing_without_a_diff_records_why_and_lets_the_stage_run(db_session, ticket, checkout):
    """The better answer for 887: verify still judges the criteria, nothing is skipped."""
    resumed = _answer_with_words(
        db_session, _block(db_session, ticket), CONTINUE_OPTION, "it is the tinkercg repo"
    )

    db_session.refresh(ticket)
    assert resumed
    assert "it is the tinkercg repo" in ticket.no_diff_reason
    assert _statuses(db_session, ticket)["verify"] is StageStatus.PENDING
    assert ticket.state is TicketState.IN_PROGRESS
    run = make_orchestration_run(
        db_session, workspace_id=ticket.workspace_id, ticket_id=ticket.id, run_code="o-mi-2"
    )
    assert not before_next_stage(db_session, run, ticket), "verify must now pass its readiness"


def test_continuing_with_only_the_pick_still_records_a_reason(db_session, ticket, checkout):
    """The pick alone is a reason: it says the deliverable is not the tree.

    lg-code-knowledge-2653 changed WHICH reason is recorded — see
    `test_the_recorded_reason_names_both_cases_and_asserts_neither` below — so
    this one only pins that something is recorded and that the pick's own text
    is not what gets stored on the ticket.
    """
    _answer(db_session, _block(db_session, ticket), CONTINUE_OPTION)

    db_session.refresh(ticket)
    assert ticket.no_diff_reason
    assert CONTINUE_OPTION not in ticket.no_diff_reason


# --- lg-code-knowledge-2653: both cases, everywhere -------------------------
#
# The picks and the sentence they write onto the ticket are the operator's half
# of the same class the readiness messages carry (see
# `test_stage_readiness.py`): an empty-by-design branch framed as "another
# repository" describes nothing about a ticket whose deliverable is
# control-plane state in THIS repository.

#: The spellings before this ticket. Pinned so a compatibility spelling cannot
#: be kept quietly: criterion 7 forbids one, because it would be the only thing
#: keeping the mis-framing alive, and measured 0 stored approvals carry them.
_OLD_CONTINUE = (
    "Continue without a diff: its work lands outside this branch by design "
    "(record that as the ticket's no_diff_reason, then run the refused stage)"
)
_OLD_CLOSE = (
    "Close it as done: the work needed no change on this branch "
    "(it lives in another repository, or nothing here needed changing) and its criteria are met"
)


def test_the_two_picks_read_verbatim():
    """Criterion 7. These are what an operator reads in the approvals inbox, and
    the Continue pick is where they learn the control-plane route exists."""
    assert CONTINUE_OPTION == (
        "Continue without a diff: this ticket's deliverable is not the tree — "
        "control-plane state, or another repository (record which as the ticket's "
        "no_diff_reason, then run the refused stage)"
    )
    assert CLOSE_DONE_OPTION == (
        "Close it as done: the work needed no change on this branch (its deliverable is "
        "control-plane state, it lives in another repository, or nothing here needed "
        "changing) and its criteria are met"
    )


def test_no_second_spelling_of_either_pick_is_accepted():
    """Criterion 7, the half a verbatim assertion cannot see: both literals are
    matched by string EQUALITY, so an implementation that keeps the old text as
    a second accepted answer satisfies the test above and leaves the
    mis-framing on screen for anyone whose card predates the change. Nothing
    stored carries them (measured: 0 rows), so nothing needs them."""
    assert not is_missing_input_answer(_OLD_CONTINUE)
    assert not is_missing_input_answer(_OLD_CLOSE)
    assert outcome_of(_OLD_CLOSE) is not OrchestratorDecision.CLOSED_AFTER_DECISION
    # The new ones are of course still recognised, and still act as themselves.
    assert is_missing_input_answer(CONTINUE_OPTION)
    assert is_missing_input_answer(CLOSE_DONE_OPTION)
    assert outcome_of(CLOSE_DONE_OPTION) is OrchestratorDecision.CLOSED_AFTER_DECISION


def test_the_recorded_reason_names_both_cases_and_asserts_neither(db_session, ticket, checkout):
    """Criterion 10 / R5. The sentence written ONTO the ticket is rendered again
    in `TicketDetailsModal` and in the `## No diff by design` prompt block, so
    it is read by a person and by every later agent. It used to assert "this
    ticket's work lands outside its branch by design", which is narrower than
    the pick the operator just made: the pick offers two cases and does not say
    which, so neither may the sentence."""
    _answer(db_session, _block(db_session, ticket), CONTINUE_OPTION)

    db_session.refresh(ticket)
    reason = ticket.no_diff_reason
    assert re.search(r"control[- ]plane", reason, re.IGNORECASE), reason
    assert "another repository" in reason, reason
    assert "lands outside its branch by design" not in reason, reason


def test_the_recorded_reason_still_carries_the_operator_s_own_words(db_session, ticket, checkout):
    """Criterion 10's other half. The pick says where; their words say what, and
    a bare relayed "yes" is not a reason on its own — so widening the sentence
    must not cost it the half that carries the detail."""
    _answer_with_words(
        db_session, _block(db_session, ticket), CONTINUE_OPTION, "it is the workflow template"
    )

    db_session.refresh(ticket)
    assert "it is the workflow template" in ticket.no_diff_reason
    assert re.search(r"control[- ]plane", ticket.no_diff_reason, re.IGNORECASE)


def test_a_missing_criterion_alone_keeps_the_plain_requeue(db_session, ticket, checkout):
    """Once a person writes the criteria, running the refused stage again is right."""
    (checkout / "b.py").write_text("y = 2\n")
    ticket.acceptance_criteria_json = "[]"
    db_session.add(ticket)
    db_session.commit()

    options = _options(_block(db_session, ticket))

    assert CLOSE_DONE_OPTION not in options
    assert RERUN_IMPLEMENT not in options
    assert set(options) <= {PARK_OPTION}


def test_the_triage_prompt_carries_the_decision_its_reason_and_how_to_answer(
    db_session, ticket, checkout
):
    """lg-carry-product-887: the assistant saw 200 characters and rebuilt the rest from source."""
    approval = _block(db_session, ticket)
    db_session.refresh(ticket)

    prompt = build_triage_prompt(ticket, [], "What is blocking this ticket?", session=db_session)

    assert approval.id in prompt
    assert "no change against main" in prompt
    assert RERUN_IMPLEMENT in prompt
    assert CLOSE_DONE_OPTION in prompt
    section = prompt.split("## Decision waiting on 'verify'")[1]
    assert f"with `{McpTool.RELAY_OPERATOR_ANSWER.value}`" in section


def test_the_triage_prompt_says_nothing_of_a_decision_when_none_waits(db_session, ticket):
    prompt = build_triage_prompt(ticket, [], "hello", session=db_session)

    assert "## Decision waiting on" not in prompt
