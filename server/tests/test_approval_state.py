"""`approvals.status` moves through `approval_state.transition`, by one table.

The table and its evidence are in `services/approval_state.py`. These tests
hold three things: the table is exactly what the docstring argues (every legal
edge is written with `resolved_at`, every other edge is refused and writes
nothing, the resolved statuses stay terminal), the production writers reach the
check (they write the legal edges and are refused the illegal ones, naming
themselves), and nothing in `server/loregarden` writes the status any other way.
"""

from __future__ import annotations

import ast
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
from loregarden.models.domain import Approval, ApprovalKind, ApprovalStatus, Ticket
from loregarden.services import approval_state
from loregarden.services.approval_ignore import ignore_approval
from loregarden.services.approval_state import (
    APPROVAL_TRANSITIONS,
    INITIAL_APPROVAL_STATUS,
    IllegalApprovalTransition,
    can_transition,
)
from loregarden.services.orchestration import ApprovalService
from loregarden.services.stale_stage_cards import close_card
from loregarden.services.tree_publish_scheduler import _resolve as resolve_publish_cards
from loregarden.testing.factories import make_ticket, make_workspace
from sqlmodel import Session

PACKAGE = Path(__file__).resolve().parents[1] / "loregarden"
OWNER = PACKAGE / "services" / "approval_state.py"

_S = ApprovalStatus
#: The table as the module docstring argues it, written out independently so a
#: silent edit to `APPROVAL_TRANSITIONS` is a failing test, not a new rule.
LEGAL = {
    (_S.PENDING, _S.APPROVED),
    (_S.PENDING, _S.REJECTED),
    (_S.PENDING, _S.IGNORED),
}
ALL_EDGES = [(a, b) for a in ApprovalStatus for b in ApprovalStatus]
ILLEGAL = [edge for edge in ALL_EDGES if edge not in LEGAL]
RESOLVED = [status for status in ApprovalStatus if status is not _S.PENDING]
#: When a placed resolved card was answered, so a refusal provably leaves it.
DECIDED_AT = datetime(2026, 1, 2, 3, 4, 5)


# ---- the table -----------------------------------------------------------


def test_every_status_has_a_decided_row():
    """A new `ApprovalStatus` member must be placed in the table, not defaulted."""
    assert set(APPROVAL_TRANSITIONS) == set(ApprovalStatus)


def test_the_table_is_exactly_the_documented_edges():
    assert {(a, b) for a, exits in APPROVAL_TRANSITIONS.items() for b in exits} == LEGAL


def test_a_card_is_inserted_pending_and_the_model_default_agrees():
    assert INITIAL_APPROVAL_STATUS is ApprovalStatus.PENDING
    card = Approval(workspace_id="ws", title="t")
    assert card.status is INITIAL_APPROVAL_STATUS
    assert card.resolved_at is None


@pytest.mark.parametrize("status", RESOLVED)
def test_a_resolved_card_is_terminal(status):
    assert APPROVAL_TRANSITIONS[status] == frozenset()


# ---- through the one writer, against a real row --------------------------


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="ticket")
def ticket_fixture(session) -> Ticket:
    workspace = make_workspace(session, slug="approval-state")
    return make_ticket(session, workspace_id=workspace.id, external_id="lg-approval-state-1")


def _card(session: Session, ticket: Ticket, status: ApprovalStatus, **fields) -> Approval:
    """A committed card in ``status`` (test setup; tests are not scanned)."""
    card = Approval(
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        title="Is this right?",
        status=status,
        resolved_at=None if status is _S.PENDING else DECIDED_AT,
        **fields,
    )
    session.add(card)
    session.commit()
    session.refresh(card)
    return card


def _stored(session: Session, card_id: str) -> tuple[ApprovalStatus, datetime | None]:
    session.expire_all()
    stored = session.get(Approval, card_id)
    return stored.status, stored.resolved_at


@pytest.mark.parametrize(("current", "target"), sorted(LEGAL))
def test_a_legal_edge_is_written_with_resolved_at(session, ticket, current, target):
    card = _card(session, ticket, current)

    approval_state.transition(card, target, caller="test")
    session.add(card)
    session.commit()

    status, resolved_at = _stored(session, card.id)
    assert status is target
    assert resolved_at is not None


def test_cards_closed_together_can_share_one_stamp(session, ticket):
    at = datetime(2026, 12, 11, 9, 0, tzinfo=timezone.utc)
    cards = [_card(session, ticket, _S.PENDING) for _ in range(2)]
    for card in cards:
        approval_state.transition(card, _S.REJECTED, caller="test", at=at)
        session.add(card)
    session.commit()

    assert {_stored(session, card.id)[1] for card in cards} == {at.replace(tzinfo=None)}


@pytest.mark.parametrize(("current", "target"), ILLEGAL)
def test_an_illegal_edge_is_refused_and_writes_nothing(session, ticket, current, target):
    card = _card(session, ticket, current)
    before = _stored(session, card.id)
    card = session.get(Approval, card.id)

    with pytest.raises(IllegalApprovalTransition) as refused:
        approval_state.transition(card, target, caller="test_caller")

    message = str(refused.value)
    assert card.id in message
    assert ticket.id in message
    assert f"{current.value} -> {target.value}" in message
    assert "refused for test_caller" in message
    legal = sorted(s.value for s in APPROVAL_TRANSITIONS[current])
    assert message.endswith(f"legal from {current.value}: {', '.join(legal) or 'nothing'}")
    assert (refused.value.current, refused.value.target) == (current, target)
    assert (card.status, card.resolved_at) == before, "the instance is untouched"
    session.add(card)
    session.commit()
    assert _stored(session, card.id) == before, "and so is the row"
    assert not can_transition(current, target)


def test_a_refusal_is_a_value_error_so_routes_answer_it_as_a_400():
    assert issubclass(IllegalApprovalTransition, ValueError)


# ---- the production writers reach the check -------------------------------


def test_resolve_approves_a_pending_card(session, ticket):
    card = _card(session, ticket, _S.PENDING, kind=ApprovalKind.CLI_PERMISSION)

    ApprovalService(session).resolve(card.id, approved=True)

    status, resolved_at = _stored(session, card.id)
    assert status is _S.APPROVED
    assert resolved_at is not None


def test_resolve_rejects_a_pending_card(session, ticket):
    card = _card(session, ticket, _S.PENDING, kind=ApprovalKind.CLI_PERMISSION)

    ApprovalService(session).resolve(card.id, approved=False)

    status, resolved_at = _stored(session, card.id)
    assert status is _S.REJECTED
    assert resolved_at is not None


def test_ignore_ignores_a_pending_card(session, ticket):
    card = _card(session, ticket, _S.PENDING, kind=ApprovalKind.CLI_PERMISSION)

    ignore_approval(session, card.id, reason="a duplicate", decline_stage=lambda *_: None)

    status, resolved_at = _stored(session, card.id)
    assert status is _S.IGNORED
    assert resolved_at is not None


@pytest.mark.parametrize("current", RESOLVED)
def test_the_stale_card_sweep_cannot_reopen_an_answer(session, ticket, current):
    """`stale_stage_cards.close_card` takes a card as given, with no guard of its own."""
    card = _card(session, ticket, current)

    with pytest.raises(IllegalApprovalTransition, match="refused for stale_stage_cards.close_card"):
        close_card(session, card, "its stage moved on")

    session.commit()
    assert _stored(session, card.id) == (current, DECIDED_AT)


@pytest.mark.parametrize("current", RESOLVED)
def test_the_publish_sweep_cannot_re_answer_a_card(session, ticket, current):
    """`tree_publish_scheduler._resolve` approves the cards it is handed, unguarded."""
    card = _card(session, ticket, current, kind=ApprovalKind.HUMAN_ACTION)

    with pytest.raises(
        IllegalApprovalTransition, match="refused for tree_publish_scheduler._resolve"
    ):
        resolve_publish_cards(session, ticket, [card], reason="published")

    session.commit()
    assert _stored(session, card.id) == (current, DECIDED_AT)


# ---- nobody bypasses it --------------------------------------------------

#: An UPDATE whose SET clause (not its WHERE) names status or resolved_at.
_UPDATE_SQL = re.compile(
    r"\bupdate\s+\"?approvals\"?\s+set\s+(?:(?!\bwhere\b)[^;])*\b(status|resolved_at)\s*=",
    re.IGNORECASE,
)
_DEPENDENT = ("resolved_at",)
#: Every offence below needs one of these words in the source, so a file with neither is
#: not parsed. Parsing all ~1,360 modules took 7 s in CI, over the per-test ceiling.
_NAMES_ONE = re.compile(r"approval|card", re.IGNORECASE)


def _names_approval(node: ast.AST) -> bool:
    text = ast.unparse(node).lower()
    return "approval" in text or "card" in text


def _mentions_status_enum(node: ast.AST) -> bool:
    return any(isinstance(n, ast.Name) and n.id == "ApprovalStatus" for n in ast.walk(node))


def _assignment_offence(target: ast.AST, value: ast.AST | None) -> str | None:
    if not isinstance(target, ast.Attribute) or not (
        _names_approval(target.value) or (value is not None and _mentions_status_enum(value))
    ):
        return None
    if target.attr == "status":
        return "assigns an approval's status"
    if target.attr in _DEPENDENT:
        return f"assigns an approval's {target.attr}"
    return None


def _constructor_offence(node: ast.Call) -> str | None:
    for kw in node.keywords:
        if kw.arg is None:
            return "constructs an Approval from **kwargs, which may carry a status"
        if kw.arg == "status" and ast.unparse(kw.value) != "ApprovalStatus.PENDING":
            return f"constructs an Approval with status={ast.unparse(kw.value)}"
        if kw.arg in _DEPENDENT:
            return f"constructs an Approval with {kw.arg}"
    return None


def _call_offence(node: ast.Call) -> str | None:
    func = ast.unparse(node.func)
    if func == "Approval" or func.endswith(".Approval"):
        return _constructor_offence(node)
    if func.endswith("update") and node.args and ast.unparse(node.args[0]) == "Approval":
        return "bulk-updates Approval outside approval_state.transition"
    if func == "setattr" and len(node.args) >= 2 and _names_approval(node.args[0]):
        key = node.args[1]
        if isinstance(key, ast.Constant) and key.value in ("status", *_DEPENDENT):
            return f"setattr an approval's {key.value}"
    if func.endswith(".sqlmodel_update") and _names_approval(node.func):
        return "sqlmodel_update on an approval"
    return None


def _node_offence(node: ast.AST) -> str | None:
    if isinstance(node, ast.Assign):
        return next((o for t in node.targets if (o := _assignment_offence(t, node.value))), None)
    if isinstance(node, (ast.AnnAssign, ast.AugAssign)):
        return _assignment_offence(node.target, node.value)
    if isinstance(node, ast.Call):
        return _call_offence(node)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        if _UPDATE_SQL.search(node.value):
            return "raw SQL UPDATE of approvals.status"
    return None


def approval_status_offences(source: str) -> list[tuple[int, str]]:
    """Every line in ``source`` that writes an approval's status other than via `transition`."""
    if not _NAMES_ONE.search(source):
        return []
    return [
        (node.lineno, offence)
        for node in ast.walk(ast.parse(source))
        if (offence := _node_offence(node))
    ]


def _scanned_files() -> list[Path]:
    # Migrations rewrite stored values in bulk (0018's enum-name fix) and run
    # before the table means anything; they are history, not writers.
    return [
        path
        for path in PACKAGE.rglob("*.py")
        if path != OWNER
        and not ("db" in path.parts and ("versions" in path.parts or "migration" in path.name))
    ]


def test_no_module_writes_approval_status_directly():
    """The property that makes the table worth anything."""
    offenders = [
        f"{path.relative_to(PACKAGE)}:{line}: {offence}"
        for path in _scanned_files()
        for line, offence in approval_status_offences(path.read_text(encoding="utf-8"))
    ]
    assert offenders == [], (
        "move approvals.status through approval_state.transition, so the edge is checked "
        "against APPROVAL_TRANSITIONS and resolved_at moves with it"
    )


#: Every module that resolved a card before it was routed here.
ROUTED_WRITERS = {
    "api/inbox.py",
    "db/closed_workflow_guard.py",
    "services/approval_ignore.py",
    "services/canary_findings.py",
    "services/exit_action_approvals.py",
    "services/merge_queue_cards.py",
    "services/orchestration.py",
    "services/reference_survey/inbox.py",
    "services/runs/run_approvals.py",
    "services/runs/run_cancellation.py",
    "services/stale_stage_cards.py",
    "services/tree_publish_scheduler.py",
    # The conflict, waiting-tree and missing-UX cards close through `root_cards.close_cards`.
    "services/root_cards.py",
}


def test_the_scan_reaches_the_writers_it_guards():
    scanned = {path.relative_to(PACKAGE).as_posix() for path in _scanned_files()}
    assert ROUTED_WRITERS <= scanned


@pytest.mark.parametrize("rel", sorted(ROUTED_WRITERS))
def test_each_routed_writer_calls_the_transition(rel):
    """A writer that stopped writing is fine; one that stopped routing is the scan's job."""
    source = (PACKAGE / rel).read_text(encoding="utf-8")
    assert "approval_state.transition(" in source, rel


def test_the_owner_is_the_only_exemption():
    assert approval_status_offences(OWNER.read_text(encoding="utf-8")), "its own write is seen"


@pytest.mark.parametrize(
    "source",
    [
        "approval.status = ApprovalStatus.APPROVED",
        "card.status = ApprovalStatus.IGNORED",
        "row.status = ApprovalStatus.REJECTED",
        "approval.status = answer",
        "approval.resolved_at = utcnow()",
        "card.resolved_at = now",
        "Approval(workspace_id=w, title=t, status=ApprovalStatus.APPROVED)",
        "Approval(workspace_id=w, title=t, status=status)",
        "Approval(workspace_id=w, title=t, resolved_at=now)",
        "Approval(**fields)",
        "models.Approval(workspace_id=w, status=ApprovalStatus.IGNORED)",
        "session.execute(update(Approval).values(status='approved'))",
        "session.execute(sa.update(Approval).values(status='approved'))",
        "setattr(approval, 'status', s)",
        "setattr(card, 'resolved_at', now)",
        "approval.sqlmodel_update({'status': s})",
        "conn.execute(text(\"UPDATE approvals SET status = 'approved' WHERE id = :id\"))",
    ],
)
def test_the_scan_flags_each_way_to_write_the_status(source):
    assert approval_status_offences(source), source


@pytest.mark.parametrize(
    "source",
    [
        "Approval(workspace_id=w, title=t, status=ApprovalStatus.PENDING)",
        "Approval(workspace_id=w, title=t)",
        "approval_state.transition(approval, ApprovalStatus.APPROVED, caller='x')",
        "select(Approval).where(Approval.status == ApprovalStatus.PENDING)",
        "approval.resolved_by = RESOLVED_BY_QUEUE",
        "run.status = RunStatus.RUNNING",
        "proposal.resolved_at = utcnow()",
        "ticket.resolved_at = None",
        "card['status'] = QueuePosition.REPAIRING.value",
        "conn.execute(text(\"UPDATE approvals SET kind = 'stage_park' WHERE status = 'pending'\"))",
        "update(Ticket).values(state='done')",
    ],
)
def test_the_scan_leaves_other_writes_alone(source):
    assert approval_status_offences(source) == [], source
