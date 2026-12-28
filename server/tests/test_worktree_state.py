"""`worktrees.state` moves through one function, by one table.

The table and its evidence are in `services/worktree_state.py`. These tests
hold three things: the table is exactly what the docstring argues (every legal
edge works, every other edge is refused and writes nothing, terminal states stay
terminal), each routed writer refuses an illegal edge rather than writing it,
and nothing in `server/loregarden` writes the state any other way.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from loregarden.models.domain import (
    AgentRun,
    RunStatus,
    Ticket,
    TicketState,
    Workspace,
    Worktree,
    WorktreeState,
)
from loregarden.services import worktree_service
from loregarden.services.disk_usage import cleanup as disk_cleanup
from loregarden.services.worktree_state import (
    INITIAL_WORKTREE_STATE,
    WORKTREE_TRANSITIONS,
    IllegalWorktreeTransition,
    can_transition,
    transition,
)
from sqlmodel import Session

PACKAGE = Path(__file__).resolve().parents[1] / "loregarden"
OWNER = PACKAGE / "services" / "worktree_state.py"

#: The table as the module docstring argues it, written out independently so a
#: silent edit to `WORKTREE_TRANSITIONS` is a failing test, not a new rule.
LEGAL = {
    (WorktreeState.ACTIVE, WorktreeState.CLEANUP),
    (WorktreeState.CLEANUP, WorktreeState.CLEANUP),
    (WorktreeState.MERGED, WorktreeState.CLEANUP),
    (WorktreeState.FAILED, WorktreeState.CLEANUP),
}
#: Legacy states nothing may enter (their writers were removed in #969).
UNENTERABLE = {WorktreeState.MERGED, WorktreeState.FAILED}
ALL_EDGES = [(a, b) for a in WorktreeState for b in WorktreeState]
ILLEGAL = [edge for edge in ALL_EDGES if edge not in LEGAL]


def _bare(state: WorktreeState) -> Worktree:
    return Worktree(
        id="wt-1",
        workspace_id="ws",
        agent_run_id="run",
        ticket_id="ticket-1",
        worktree_path="/nowhere/wt-1",
        state=state,
        cleaned_at=None,
    )


# ---- the table -----------------------------------------------------------


def test_every_state_has_a_decided_row():
    """A new `WorktreeState` member must be placed in the table, not defaulted."""
    assert set(WORKTREE_TRANSITIONS) == set(WorktreeState)


def test_the_table_is_exactly_the_documented_edges():
    assert {(a, b) for a, exits in WORKTREE_TRANSITIONS.items() for b in exits} == LEGAL


def test_a_row_is_inserted_active_and_the_model_default_agrees():
    assert INITIAL_WORKTREE_STATE is WorktreeState.ACTIVE
    assert Worktree(workspace_id="ws", agent_run_id="run").state is INITIAL_WORKTREE_STATE


@pytest.mark.parametrize(("current", "target"), sorted(LEGAL))
def test_a_legal_edge_moves_the_row_and_stamps_cleaned_at(current, target):
    row = _bare(current)

    transition(row, target, caller="test")

    assert row.state is target
    assert row.cleaned_at is not None


@pytest.mark.parametrize(("current", "target"), ILLEGAL)
def test_an_illegal_edge_is_refused_naming_row_edge_and_caller(current, target):
    row = _bare(current)

    with pytest.raises(IllegalWorktreeTransition) as refused:
        transition(row, target, caller="SomeWriter.method")

    message = str(refused.value)
    assert "wt-1" in message
    assert "ticket-1" in message
    assert f"{current.value} -> {target.value}" in message
    assert "SomeWriter.method" in message
    assert refused.value.current is current
    assert refused.value.target is target
    assert row.state is current
    assert row.cleaned_at is None
    assert not can_transition(current, target)


def test_a_state_that_is_not_a_worktree_state_is_refused():
    """A row read with garbage in the column has no legal exit."""
    row = SimpleNamespace(id="wt-x", ticket_id=None, state=None, cleaned_at=None)

    with pytest.raises(IllegalWorktreeTransition, match="None -> cleanup"):
        transition(row, WorktreeState.CLEANUP, caller="test")
    assert row.state is None


def test_cleanup_is_terminal():
    """Nothing leaves cleanup for a different state; reuse cuts a new row."""
    assert WORKTREE_TRANSITIONS[WorktreeState.CLEANUP] == {WorktreeState.CLEANUP}


def test_nothing_enters_a_legacy_state():
    """merged and failed lost their writers in #969; a row may only leave them."""
    for exits in WORKTREE_TRANSITIONS.values():
        assert not exits & UNENTERABLE
    for legacy in UNENTERABLE:
        assert WORKTREE_TRANSITIONS[legacy] == {WorktreeState.CLEANUP}


def test_resettling_restamps_cleaned_at_and_stays_cleanup():
    row = _bare(WorktreeState.ACTIVE)
    transition(row, WorktreeState.CLEANUP, caller="first")
    first = row.cleaned_at

    transition(row, WorktreeState.CLEANUP, caller="second")

    assert row.state is WorktreeState.CLEANUP
    assert row.cleaned_at >= first


# ---- persisted rows ------------------------------------------------------


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="active_row")
def active_row_fixture(session) -> Worktree:
    ws = Workspace(slug="proj", name="proj", repo_path=".")
    session.add(ws)
    session.commit()
    ticket = Ticket(
        external_id="T-1", workspace_id=ws.id, title="T-1", state=TicketState.IN_PROGRESS
    )
    session.add(ticket)
    session.commit()
    run = AgentRun(
        run_code="run-T-1",
        ticket_id=ticket.id,
        workspace_id=ws.id,
        agent_id="backend_implementer",
        status=RunStatus.RUNNING,
    )
    session.add(run)
    session.commit()
    row = Worktree(workspace_id=ws.id, agent_run_id=run.id, ticket_id=ticket.id)
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def test_a_cleanup_persists_with_its_cleaned_at(session, active_row):
    transition(active_row, WorktreeState.CLEANUP, caller="test")
    session.add(active_row)
    session.commit()
    session.expire_all()

    stored = session.get(Worktree, active_row.id)
    assert stored.state is WorktreeState.CLEANUP
    assert stored.cleaned_at is not None


# ---- every routed writer refuses -----------------------------------------


def _service(session) -> worktree_service.WorktreeService:
    service = worktree_service.WorktreeService.__new__(worktree_service.WorktreeService)
    service.session = session
    service.repo_path = Path("/nowhere")
    return service


@pytest.mark.parametrize("writer", ["_mark_cleaned", "_retire_missing"])
def test_a_service_writer_refuses_a_row_no_writer_produced(writer):
    """Every state reaches cleanup, so the refusal a writer can meet is a column
    holding something that is not a `WorktreeState`; it must raise, not commit."""
    session = mock.MagicMock()
    row = _bare(WorktreeState.ACTIVE)
    row.state = None

    with pytest.raises(IllegalWorktreeTransition, match=f"WorktreeService.{writer}"):
        getattr(_service(session), writer)(row)

    assert row.state is None
    session.commit.assert_not_called()


def test_disk_cleanup_refuses_a_row_no_writer_produced(tmp_path):
    row = _bare(WorktreeState.ACTIVE)
    row.state = "archived"
    row.worktree_path = str(tmp_path)
    session = mock.MagicMock()
    session.exec.return_value.all.return_value = [row]
    pruned = SimpleNamespace(returncode=0, stderr="")

    with (
        mock.patch.object(disk_cleanup, "run_git", return_value=pruned),
        pytest.raises(IllegalWorktreeTransition, match="_forget_worktree"),
    ):
        disk_cleanup._forget_worktree(session, tmp_path.resolve(), str(tmp_path))

    assert row.state == "archived"
    session.add.assert_not_called()


def test_disk_cleanup_settles_an_active_row_through_the_table(tmp_path):
    row = _bare(WorktreeState.ACTIVE)
    row.worktree_path = str(tmp_path)
    session = mock.MagicMock()
    session.exec.return_value.all.return_value = [row]
    pruned = SimpleNamespace(returncode=0, stderr="")

    with mock.patch.object(disk_cleanup, "run_git", return_value=pruned):
        disk_cleanup._forget_worktree(session, tmp_path.resolve(), str(tmp_path))

    assert row.state is WorktreeState.CLEANUP
    assert row.cleaned_at is not None
    session.add.assert_called_once_with(row)


# ---- nobody bypasses it --------------------------------------------------

_UPDATE_SQL = re.compile(r"\bupdate\s+\"?worktrees\b", re.IGNORECASE)


def _names_worktree(node: ast.AST) -> bool:
    text = ast.unparse(node).lower()
    return "worktree" in text or text == "wt"


def _mentions_state_enum(node: ast.AST) -> bool:
    return any(isinstance(n, ast.Name) and n.id == "WorktreeState" for n in ast.walk(node))


def _assignment_offence(target: ast.AST, value: ast.AST | None) -> str | None:
    if not isinstance(target, ast.Attribute):
        return None
    if target.attr == "cleaned_at":
        return "assigns cleaned_at"
    if target.attr == "state" and (
        _names_worktree(target.value) or (value is not None and _mentions_state_enum(value))
    ):
        return "assigns a worktree's state"
    return None


def _call_offence(node: ast.Call) -> str | None:
    func = ast.unparse(node.func)
    if func == "Worktree":
        for kw in node.keywords:
            if kw.arg == "cleaned_at":
                return "constructs a Worktree with cleaned_at"
            if kw.arg == "state" and ast.unparse(kw.value) != "INITIAL_WORKTREE_STATE":
                return "constructs a Worktree in a state other than INITIAL_WORKTREE_STATE"
    if func.endswith("update") and node.args and ast.unparse(node.args[0]) == "Worktree":
        return "bulk-updates Worktree"
    if func == "setattr" and len(node.args) >= 2:
        key = node.args[1]
        if isinstance(key, ast.Constant) and key.value == "cleaned_at":
            return "setattr cleaned_at"
        if isinstance(key, ast.Constant) and key.value == "state" and _names_worktree(node.args[0]):
            return "setattr a worktree's state"
    if func.endswith(".sqlmodel_update") and _names_worktree(node.func):
        return "sqlmodel_update on a worktree"
    return None


def worktree_state_offences(source: str) -> list[tuple[int, str]]:
    """Every line in ``source`` that writes worktree state other than via the owner."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        offence: str | None = None
        if isinstance(node, ast.Assign):
            for target in node.targets:
                offence = offence or _assignment_offence(target, node.value)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            offence = _assignment_offence(node.target, node.value)
        elif isinstance(node, ast.Call):
            offence = _call_offence(node)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            offence = "raw SQL UPDATE of worktrees" if _UPDATE_SQL.search(node.value) else None
        if offence:
            found.append((node.lineno, offence))
    return found


def _scanned_files() -> list[Path]:
    return [
        path
        for path in PACKAGE.rglob("*.py")
        if path != OWNER and not ("db" in path.parts and "migration" in path.name)
    ]


def test_no_module_writes_worktree_state_directly():
    """The property that makes the table worth anything."""
    offenders = [
        f"{path.relative_to(PACKAGE)}:{line}: {offence}"
        for path in _scanned_files()
        for line, offence in worktree_state_offences(path.read_text(encoding="utf-8"))
    ]
    assert offenders == [], (
        "move worktrees.state through services.worktree_state.transition, so the edge is "
        "checked against the table and cleaned_at moves with it"
    )


def test_the_scan_reaches_the_writers_it_guards():
    """A scan that read nothing would pass; it must have read the routed writers."""
    scanned = {path.relative_to(PACKAGE).as_posix() for path in _scanned_files()}
    assert {"services/worktree_service.py", "services/disk_usage/cleanup.py"} <= scanned


@pytest.mark.parametrize(
    "source",
    [
        "worktree.state = WorktreeState.CLEANUP",
        "row.state = WorktreeState.ACTIVE",
        "existing_worktree.state = target",
        "wt.state = s",
        "row.cleaned_at = utcnow()",
        "row.cleaned_at: object = None",
        "Worktree(workspace_id=w, state=WorktreeState.CLEANUP)",
        "Worktree(workspace_id=w, cleaned_at=now)",
        "session.exec(update(Worktree).values(state='cleanup'))",
        "session.exec(sa.update(Worktree).values(state='cleanup'))",
        "setattr(row, 'cleaned_at', now)",
        "setattr(worktree, 'state', s)",
        "worktree.sqlmodel_update({'state': s})",
        "conn.execute(text(\"UPDATE worktrees SET state = 'cleanup'\"))",
    ],
)
def test_the_scan_flags_each_way_to_write_the_state(source):
    assert worktree_state_offences(source), source


@pytest.mark.parametrize(
    "source",
    [
        "ticket.state = TicketState.DONE",
        "row.state = body.state",
        "transition(worktree, WorktreeState.CLEANUP, caller='x')",
        "Worktree(workspace_id=w, state=INITIAL_WORKTREE_STATE)",
        "select(Worktree).where(Worktree.state == WorktreeState.ACTIVE)",
        "update(Ticket).values(state='done')",
    ],
)
def test_the_scan_leaves_other_state_alone(source):
    assert worktree_state_offences(source) == [], source
