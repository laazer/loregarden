"""Low confidence does not block on its own; where a default writes is checked first.

lg-tickets-reach-2973. blob-sprite-studio-226's decision b333abb0 was filed
blocking because its confidence was low, and its default ("land
.loregarden/instances.yaml on blobert's main checkout") wrote outside the
ticket's branch, to a main that lacked the scripts the file calls. Nothing had
checked where the default writes. These tests pin the replacement: an agent
says what its default changes, a default on the ticket's own branch is taken as
a recorded assumption at any confidence, and one that writes anywhere else
blocks at every confidence and says so to the operator.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from uuid import uuid4

_FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)

import pytest
from loregarden.mcp.tool_ids import McpTool
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    DefaultScope,
    QuestionBlockReason,
    QuestionConfidence,
    QuestionReversibility,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
)
from loregarden.services.block_classification import raise_decision
from loregarden.services.branch_names import resolve_ticket_branch
from loregarden.services.operator_questions import (
    AskRequest,
    ask_operator,
    holds_gate,
    question_meta,
)
from loregarden.services.question_default_scope import DefaultChanges
from sqlmodel import Session, select

SPEC, IMPLEMENT, GATE, DONE = "spec", "implement", "gate", "done"
STAGES = [
    WorkflowStageDef(key=SPEC, name="Spec", order=1, agent_id="spec"),
    WorkflowStageDef(key=IMPLEMENT, name="Implement", order=2, agent_id="backend_implementer"),
    WorkflowStageDef(key=GATE, name="Gate", order=3, agent_id="ac_gatekeeper"),
    WorkflowStageDef(key=DONE, name="Done", order=4, terminal=True),
]
QUESTION = "Which instance config should visual review use?"
OPTIONS = ["Use the branch's instances.yaml", "Wait for the operator"]
SERVER_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session, tmp_path) -> Ticket:
    workspace = Workspace(slug=f"scope-{uuid4()}", name="Scope", repo_path=str(tmp_path))
    db_session.add(workspace)
    db_session.commit()
    template = WorkflowTemplate(
        slug=f"scope-tpl-{uuid4()}",
        name="Scope",
        stages_json=json.dumps([s.model_dump(mode="json") for s in STAGES]),
        transitions_json=json.dumps(
            [
                {"from": SPEC, "to": IMPLEMENT, "when": "pass"},
                {"from": IMPLEMENT, "to": GATE, "when": "pass"},
                {"from": GATE, "to": DONE, "when": "pass"},
            ]
        ),
    )
    db_session.add(template)
    db_session.commit()
    ticket = Ticket(
        external_id=f"scope-{uuid4()}",
        workspace_id=workspace.id,
        title="Visual review instance",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key=IMPLEMENT,
        workflow_stage_status=StageStatus.RUNNING,
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=template.id,
            current_stage_key=IMPLEMENT,
            stages_json=json.dumps(
                [
                    {"key": SPEC, "status": StageStatus.DONE.value},
                    {"key": IMPLEMENT, "status": StageStatus.RUNNING.value},
                    {"key": GATE, "status": StageStatus.PENDING.value},
                    {"key": DONE, "status": StageStatus.PENDING.value},
                ]
            ),
        )
    )
    db_session.commit()
    db_session.refresh(ticket)
    return ticket


def _request(changes: DefaultChanges | None, **overrides) -> AskRequest:
    fields = {
        "question": QUESTION,
        "options": OPTIONS,
        "default": OPTIONS[0],
        "confidence": QuestionConfidence.LOW,
        "reversibility": QuestionReversibility.EASY,
        "affects": IMPLEMENT,
        "stage_key": IMPLEMENT,
        "default_changes": changes,
    }
    fields.update(overrides)
    return AskRequest(**fields)


def _rows(session: Session, ticket: Ticket, kind: ApprovalKind) -> list[Approval]:
    return list(
        session.exec(
            select(Approval).where(Approval.ticket_id == ticket.id, Approval.kind == kind)
        ).all()
    )


def _workspace_slug(session: Session, ticket: Ticket) -> str:
    workspace = session.get(Workspace, ticket.workspace_id)
    assert workspace is not None
    return workspace.slug


def _shown_beside_default(approval: Approval) -> str:
    """Everything the inbox shows for the row: its question, option notes and impact."""
    asked = json.loads(approval.tool_input_json)["questions"][0]
    notes = " ".join(str(option.get("description", "")) for option in asked["options"])
    return f"{asked['question']} {notes} {approval.impact}"


# --- AC1: a low-confidence default on the ticket's branch carries on ---------------


@pytest.mark.parametrize("named", ["implicit", "explicit"])
def test_a_low_confidence_default_on_the_ticket_branch_proceeds_as_a_recorded_assumption(
    db_session, ticket, named
):
    changes = DefaultChanges(files=[".loregarden/instances.yaml"])
    if named == "explicit":
        changes = DefaultChanges(
            files=[".loregarden/instances.yaml"],
            branch=resolve_ticket_branch(ticket),
            repo=_workspace_slug(db_session, ticket),
        )

    result = ask_operator(db_session, ticket, _request(changes))

    assert not result.blocking and result.reasons == ()
    row = result.approval
    assert row.kind is ApprovalKind.OPERATOR_QUESTION
    assert row.status is ApprovalStatus.PENDING
    assert not _rows(db_session, ticket, ApprovalKind.BLOCK_DECISION)
    meta = question_meta(row)
    assert meta.default_scope is DefaultScope.TICKET_BRANCH
    assert meta.default_changes == changes
    # Recorded, not waved through: the gate waits for the operator's answer.
    assert holds_gate(row)
    db_session.refresh(ticket)
    assert ticket.workflow_stage_status is StageStatus.RUNNING


# --- AC2: a default outside the branch is never auto-applied -----------------------


OUTSIDE = {
    "another_branch": DefaultChanges(files=[".loregarden/instances.yaml"], branch="main"),
    "another_repo": DefaultChanges(files=["review.yaml"], repo="blobert"),
    "absolute_path": DefaultChanges(files=["/Users/someone/blobert/.loregarden/instances.yaml"]),
    "parent_path": DefaultChanges(files=["../blobert/.loregarden/instances.yaml"]),
    "home_path": DefaultChanges(files=["~/blobert/review.yaml"]),
}


@pytest.mark.parametrize("confidence", list(QuestionConfidence))
@pytest.mark.parametrize("where", sorted(OUTSIDE))
def test_a_default_writing_outside_the_branch_blocks_at_every_confidence(
    db_session, ticket, confidence, where
):
    result = ask_operator(db_session, ticket, _request(OUTSIDE[where], confidence=confidence))

    assert result.blocking
    assert QuestionBlockReason.WRITES_OUTSIDE_BRANCH in result.reasons
    assert result.approval.kind is ApprovalKind.BLOCK_DECISION
    assert not _rows(db_session, ticket, ApprovalKind.OPERATOR_QUESTION)
    assert question_meta(result.approval).default_scope is DefaultScope.OUTSIDE_BRANCH


def test_the_live_case_blocks_and_is_labelled_outside_to_the_operator(db_session, ticket):
    """b333abb0's shape: low confidence, default writing blobert's main."""
    changes = DefaultChanges(files=[".loregarden/instances.yaml"], branch="main")
    result = ask_operator(db_session, ticket, _request(changes))

    assert set(result.reasons) == {
        QuestionBlockReason.LOW_CONFIDENCE,
        QuestionBlockReason.WRITES_OUTSIDE_BRANCH,
    }
    listed = json.loads(
        execute_tool(
            db_session, McpTool.LIST_OPERATOR_QUESTIONS.value, {"ticket_id": ticket.external_id}
        )
    )
    row = listed["questions"][0]
    assert row["id"] == result.approval.id
    assert row["default_scope"] == DefaultScope.OUTSIDE_BRANCH.value
    assert row["default_changes"] == changes.model_dump(mode="json")
    assert "OUTSIDE" in _shown_beside_default(result.approval)


def test_an_undeclared_default_at_low_confidence_still_blocks(db_session, ticket):
    result = ask_operator(db_session, ticket, _request(None))

    assert result.reasons == (QuestionBlockReason.LOW_CONFIDENCE,)
    assert question_meta(result.approval).default_scope is DefaultScope.UNDECLARED


# --- AC3: the prompt shows what the default changes --------------------------------


@pytest.mark.parametrize(
    ("changes", "confidence"),
    [
        # Carries on: the assumption row.
        (DefaultChanges(files=["server/a.py", "server/b.py"]), QuestionConfidence.LOW),
        # Blocks: the decision row.
        (
            DefaultChanges(files=["server/a.py", "server/b.py"], branch="main", repo="blobert"),
            QuestionConfidence.MEDIUM,
        ),
    ],
)
def test_the_prompt_shows_the_files_branch_and_repo_the_default_changes(
    db_session, ticket, changes, confidence
):
    approval = ask_operator(db_session, ticket, _request(changes, confidence=confidence)).approval

    shown = _shown_beside_default(approval)
    branch = changes.branch or resolve_ticket_branch(ticket)
    repo = changes.repo or _workspace_slug(db_session, ticket)
    for expected in [*changes.files, branch, repo]:
        assert expected in shown


def test_a_question_folded_onto_a_stage_decision_shows_what_its_default_changes(db_session, ticket):
    decision = raise_decision(
        db_session, ticket, stage_key=IMPLEMENT, message="Blocked on the config", options=OPTIONS
    )
    changes = DefaultChanges(files=["review.yaml"])
    folded = ask_operator(
        db_session, ticket, _request(changes, confidence=QuestionConfidence.MEDIUM)
    )

    assert folded.folded and folded.approval.id == decision.id
    assert "review.yaml" in _shown_beside_default(folded.approval)


def test_asking_over_mcp_requires_saying_what_the_default_changes(db_session, ticket):
    call = {
        "ticket_id": ticket.external_id,
        "question": QUESTION,
        "options": OPTIONS,
        "default": OPTIONS[0],
        "confidence": "low",
        "reversibility": "easy",
        "affects": IMPLEMENT,
        "stage_key": IMPLEMENT,
    }
    with pytest.raises(ValueError, match="default_changes"):
        execute_tool(db_session, McpTool.ASK_OPERATOR.value, call)

    reply = json.loads(
        execute_tool(
            db_session,
            McpTool.ASK_OPERATOR.value,
            {**call, "default_changes": {"files": ["review.yaml"]}},
        )
    )
    assert reply["blocking"] is False


# --- Every writer of a block decision ----------------------------------------------


def _enclosing_functions(tree: ast.AST) -> dict[ast.AST, str]:
    owner: dict[ast.AST, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, _FUNCTION_NODES):
            for child in ast.walk(node):
                owner.setdefault(child, node.name)
    return owner


def _block_decision_writers() -> set[tuple[str, str, str]]:
    """(module, function, how) for every site that files or promotes a block decision."""
    found: set[tuple[str, str, str]] = set()
    for path in sorted((SERVER_ROOT / "loregarden").rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if "raise_decision" not in source and "BLOCK_DECISION" not in source:
            continue
        tree = ast.parse(source)
        owner = _enclosing_functions(tree)
        module = path.relative_to(SERVER_ROOT).with_suffix("").as_posix().replace("/", ".")
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "id", getattr(node.func, "attr", ""))
                if name == "raise_decision":
                    found.add((module, owner.get(node, ""), "raise_decision"))
                if name == "Approval" and any(
                    kw.arg == "kind" and ast.unparse(kw.value) == "ApprovalKind.BLOCK_DECISION"
                    for kw in node.keywords
                ):
                    found.add((module, owner.get(node, ""), "Approval(kind=BLOCK_DECISION)"))
            if isinstance(node, ast.Assign) and ast.unparse(node.value) == (
                "ApprovalKind.BLOCK_DECISION"
            ):
                found.add((module, owner.get(node, ""), "kind = BLOCK_DECISION"))
    return found


def test_every_block_decision_writer_is_known_and_the_one_carrying_a_default_checks_it():
    """A new writer fails here until it says whether it offers a default, and checks it.

    Only `ask_operator` files a decision carrying an agent's default (through
    `_file_question`, which `ask_operator` wraps to post the question to its
    chats); a stage report's decision has options and no default, and the fold
    promotes a question `ask_operator` already checked.
    """
    assert _block_decision_writers() == {
        (
            "loregarden.services.block_classification",
            "raise_decision",
            "Approval(kind=BLOCK_DECISION)",
        ),
        ("loregarden.services.block_classification", "record_block", "raise_decision"),
        ("loregarden.services.operator_questions", "_file_question", "raise_decision"),
        (
            "loregarden.services.decision_fold",
            "fold_question_into_decision",
            "kind = BLOCK_DECISION",
        ),
    }
    tree = ast.parse(
        (SERVER_ROOT / "loregarden/services/operator_questions.py").read_text(encoding="utf-8")
    )
    ask = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "_file_question"
    )
    calls = [
        node.func.id
        for node in ast.walk(ask)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    ]
    assert "check_default" in calls
    checked_at = min(
        node.lineno
        for node in ast.walk(ask)
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "check_default"
    )
    filed_at = min(
        node.lineno
        for node in ast.walk(ask)
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "raise_decision"
    )
    assert checked_at < filed_at
