"""`merge_queue_entries.state` moves through `merge_queue.transition`, by one table.

The table and its evidence are in `services/merge_queue_state.py`. These tests
hold three things: the table is exactly what the docstring argues (every legal
edge is written, every other edge is refused and writes nothing, ``merged``
stays terminal), the refusal comes from the real writer against a real row and
names who asked, and nothing in `server/loregarden` writes the state any other
way.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from loregarden.models.domain import (
    MERGE_QUEUE_TERMINAL_STATES,
    MergeQueueEntry,
    MergeQueueState,
    Workspace,
)
from loregarden.services.merge_queue import transition
from loregarden.services.merge_queue_state import (
    INITIAL_MERGE_QUEUE_STATE,
    MERGE_QUEUE_TRANSITIONS,
    IllegalMergeQueueTransition,
    can_transition,
)
from sqlmodel import Session
from tests.merge_queue_helpers import place

PACKAGE = Path(__file__).resolve().parents[1] / "loregarden"
OWNER = PACKAGE / "services" / "merge_queue_state.py"
WRITER = PACKAGE / "services" / "merge_queue.py"
#: Builds a database in every state for the prod-shape invariant scenario: a
#: snapshot of rows, not moves, and never pointed at the live database.
PROD_SHAPE = PACKAGE / "testing" / "prod_shape_merge_queue.py"

_Q = MergeQueueState
#: The table as the module docstring argues it, written out independently so a
#: silent edit to `MERGE_QUEUE_TRANSITIONS` is a failing test, not a new rule.
LEGAL = {
    (_Q.QUEUED, _Q.QUEUED),
    (_Q.QUEUED, _Q.STAGING),
    (_Q.QUEUED, _Q.WITHDRAWN),
    (_Q.STAGING, _Q.QUEUED),
    (_Q.STAGING, _Q.TESTING),
    (_Q.STAGING, _Q.FAILED),
    (_Q.STAGING, _Q.WITHDRAWN),
    (_Q.TESTING, _Q.TESTING),
    (_Q.TESTING, _Q.QUEUED),
    (_Q.TESTING, _Q.MERGING),
    (_Q.TESTING, _Q.FAILED),
    (_Q.TESTING, _Q.TIMED_OUT),
    (_Q.TESTING, _Q.WITHDRAWN),
    (_Q.MERGING, _Q.MERGING),
    (_Q.MERGING, _Q.TESTING),
    (_Q.MERGING, _Q.MERGED),
    (_Q.MERGING, _Q.FAILED),
    (_Q.FAILED, _Q.FAILED),
    (_Q.FAILED, _Q.QUEUED),
    (_Q.FAILED, _Q.WITHDRAWN),
    (_Q.TIMED_OUT, _Q.QUEUED),
    (_Q.TIMED_OUT, _Q.WITHDRAWN),
    (_Q.WITHDRAWN, _Q.QUEUED),
}
ALL_EDGES = [(a, b) for a in MergeQueueState for b in MergeQueueState]
ILLEGAL = [edge for edge in ALL_EDGES if edge not in LEGAL]


# ---- the table -----------------------------------------------------------


def test_every_state_has_a_decided_row():
    """A new `MergeQueueState` member must be placed in the table, not defaulted."""
    assert set(MERGE_QUEUE_TRANSITIONS) == set(MergeQueueState)


def test_the_table_is_exactly_the_documented_edges():
    assert {(a, b) for a, exits in MERGE_QUEUE_TRANSITIONS.items() for b in exits} == LEGAL


def test_an_entry_is_inserted_queued_and_the_model_default_agrees():
    assert INITIAL_MERGE_QUEUE_STATE is MergeQueueState.QUEUED
    entry = MergeQueueEntry(workspace_id="ws", pr_number=1, head_sha="a", position=1)
    assert entry.state is INITIAL_MERGE_QUEUE_STATE


def test_merged_is_terminal():
    assert MERGE_QUEUE_TRANSITIONS[MergeQueueState.MERGED] == frozenset()


def test_a_stopped_entry_leaves_only_for_a_retry_or_a_withdrawal():
    """failed, timed_out and withdrawn are terminal for the loop; a person re-queues them."""
    for stopped in MERGE_QUEUE_TERMINAL_STATES - {MergeQueueState.MERGED}:
        assert MERGE_QUEUE_TRANSITIONS[stopped] - {stopped} <= {
            MergeQueueState.QUEUED,
            MergeQueueState.WITHDRAWN,
        }


def test_a_merging_entry_is_never_requeued_or_withdrawn():
    """GitHub was asked to move the base; nothing may describe that as not happening."""
    assert not MERGE_QUEUE_TRANSITIONS[MergeQueueState.MERGING] & {
        MergeQueueState.QUEUED,
        MergeQueueState.WITHDRAWN,
    }


# ---- through the real writer ---------------------------------------------


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="entry")
def entry_fixture(session) -> MergeQueueEntry:
    ws = Workspace(slug="mqs", name="mqs", repo_path=".")
    session.add(ws)
    session.commit()
    entry = MergeQueueEntry(workspace_id=ws.id, pr_number=41, head_sha="a" * 40, position=1)
    session.add(entry)
    session.commit()
    session.refresh(entry)
    return entry


@pytest.mark.parametrize(("current", "target"), sorted(LEGAL))
def test_a_legal_edge_is_written(session, entry, current, target):
    place(session, entry, current)
    before = entry.state_changed_at

    assert transition(session, entry, current, state=target, detail="moved") is True

    session.refresh(entry)
    assert entry.state is target
    assert entry.detail == "moved"
    assert (entry.state_changed_at == before) is (current is target)


@pytest.mark.parametrize(("current", "target"), ILLEGAL)
def test_an_illegal_edge_is_refused_and_writes_nothing(session, entry, current, target):
    place(session, entry, current, detail="untouched")
    before = entry.state_changed_at

    with pytest.raises(IllegalMergeQueueTransition) as refused:
        transition(session, entry, current, state=target, detail="moved")

    message = str(refused.value)
    assert entry.id in message
    assert "PR #41" in message
    assert f"{current.value} -> {target.value}" in message
    assert "test_an_illegal_edge_is_refused_and_writes_nothing" in message, "names the caller"
    assert (refused.value.current, refused.value.target) == (current, target)
    session.expire_all()
    stored = session.get(MergeQueueEntry, entry.id)
    assert (stored.state, stored.detail, stored.state_changed_at) == (current, "untouched", before)
    assert not can_transition(current, target)


def test_a_field_update_on_a_state_with_no_self_edge_is_refused(session, entry):
    """No ``state=`` is a self-edge; ``merged`` has none, so even a label is refused."""
    place(session, entry, MergeQueueState.MERGED)

    with pytest.raises(IllegalMergeQueueTransition, match="merged -> merged"):
        transition(session, entry, MergeQueueState.MERGED, detail="relabelled")


def test_a_lost_race_is_still_false_not_a_refusal(session, entry):
    """The table checks the caller's ``expected``; the CAS still answers a moved row."""
    place(session, entry, MergeQueueState.WITHDRAWN)

    assert (
        transition(session, entry, MergeQueueState.QUEUED, state=MergeQueueState.STAGING) is False
    )
    session.refresh(entry)
    assert entry.state is MergeQueueState.WITHDRAWN


# ---- nobody bypasses it --------------------------------------------------

_UPDATE_SQL = re.compile(r"\bupdate\s+\"?merge_queue_entries\b", re.IGNORECASE)


def _names_entry(node: ast.AST) -> bool:
    return "entry" in ast.unparse(node).lower()


def _mentions_state_enum(node: ast.AST) -> bool:
    return any(isinstance(n, ast.Name) and n.id == "MergeQueueState" for n in ast.walk(node))


def _assignment_offence(target: ast.AST, value: ast.AST | None) -> str | None:
    if not isinstance(target, ast.Attribute):
        return None
    if target.attr == "state_changed_at":
        return "assigns state_changed_at"
    if target.attr == "state" and (
        _names_entry(target.value) or (value is not None and _mentions_state_enum(value))
    ):
        return "assigns an entry's state"
    return None


def _call_offence(node: ast.Call, *, in_writer: bool) -> str | None:
    func = ast.unparse(node.func)
    if func == "MergeQueueEntry":
        for kw in node.keywords:
            if kw.arg in ("state", "state_changed_at"):
                return f"constructs a MergeQueueEntry with {kw.arg}"
    if (
        func.endswith("update")
        and node.args
        and ast.unparse(node.args[0]) == "MergeQueueEntry"
        and not in_writer
    ):
        return "bulk-updates MergeQueueEntry outside merge_queue.transition"
    if func == "setattr" and len(node.args) >= 2:
        key = node.args[1]
        if isinstance(key, ast.Constant) and key.value == "state_changed_at":
            return "setattr state_changed_at"
        if isinstance(key, ast.Constant) and key.value == "state" and _names_entry(node.args[0]):
            return "setattr an entry's state"
    if func.endswith(".sqlmodel_update") and _names_entry(node.func):
        return "sqlmodel_update on an entry"
    return None


def _inside_transition(tree: ast.AST) -> set[int]:
    """Ids of every node inside a function named `transition`: the writer's own UPDATE."""
    return {
        id(inner)
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "transition"
        for inner in ast.walk(node)
    }


def _node_offence(node: ast.AST, allowed: set[int]) -> str | None:
    if isinstance(node, ast.Assign):
        return next((o for t in node.targets if (o := _assignment_offence(t, node.value))), None)
    if isinstance(node, (ast.AnnAssign, ast.AugAssign)):
        return _assignment_offence(node.target, node.value)
    if isinstance(node, ast.Call):
        return _call_offence(node, in_writer=id(node) in allowed)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        if _UPDATE_SQL.search(node.value):
            return "raw SQL UPDATE of merge_queue_entries"
    return None


def merge_queue_state_offences(source: str, *, writer: bool = False) -> list[tuple[int, str]]:
    """Every line in ``source`` that writes entry state other than via `transition`.

    ``writer`` marks `merge_queue.py`, whose `transition` is the one function
    allowed its UPDATE; anywhere else in that module is held to the same rule.
    """
    tree = ast.parse(source)
    allowed = _inside_transition(tree) if writer else set()
    return [
        (node.lineno, offence)
        for node in ast.walk(tree)
        if (offence := _node_offence(node, allowed))
    ]


def _scanned_files() -> list[Path]:
    return [
        path
        for path in PACKAGE.rglob("*.py")
        if path not in (OWNER, PROD_SHAPE)
        and not ("db" in path.parts and ("versions" in path.parts or "migration" in path.name))
    ]


def test_no_module_writes_merge_queue_state_directly():
    """The property that makes the table worth anything."""
    offenders = [
        f"{path.relative_to(PACKAGE)}:{line}: {offence}"
        for path in _scanned_files()
        for line, offence in merge_queue_state_offences(
            path.read_text(encoding="utf-8"), writer=path == WRITER
        )
    ]
    assert offenders == [], (
        "move merge_queue_entries.state through merge_queue.transition, so the edge is "
        "checked against MERGE_QUEUE_TRANSITIONS and state_changed_at moves with it"
    )


def test_the_scan_reaches_the_writers_it_guards():
    scanned = {path.relative_to(PACKAGE).as_posix() for path in _scanned_files()}
    assert {
        "services/merge_queue.py",
        "services/merge_queue_loop.py",
        "services/merge_queue_behind.py",
        "services/merge_queue_closed_prs.py",
    } <= scanned


def test_the_writer_module_is_exempt_only_inside_transition():
    source = WRITER.read_text(encoding="utf-8")
    assert merge_queue_state_offences(source, writer=True) == []
    assert merge_queue_state_offences(source, writer=False), "transition's UPDATE is seen"


@pytest.mark.parametrize(
    "source",
    [
        "entry.state = MergeQueueState.MERGED",
        "row.state = MergeQueueState.FAILED",
        "head_entry.state = target",
        "entry.state_changed_at = utcnow()",
        "MergeQueueEntry(workspace_id=w, state=MergeQueueState.MERGED)",
        "MergeQueueEntry(workspace_id=w, state_changed_at=now)",
        "session.execute(update(MergeQueueEntry).values(state='merged'))",
        "session.execute(sa.update(MergeQueueEntry).values(state='merged'))",
        "setattr(entry, 'state', s)",
        "setattr(row, 'state_changed_at', now)",
        "entry.sqlmodel_update({'state': s})",
        "conn.execute(text(\"UPDATE merge_queue_entries SET state = 'merged'\"))",
    ],
)
def test_the_scan_flags_each_way_to_write_the_state(source):
    assert merge_queue_state_offences(source), source


@pytest.mark.parametrize(
    "source",
    [
        "ticket.state = TicketState.DONE",
        "row.state = body.state",
        "transition(session, entry, MergeQueueState.QUEUED, state=MergeQueueState.STAGING)",
        "select(MergeQueueEntry).where(MergeQueueEntry.state == MergeQueueState.FAILED)",
        "update(Ticket).values(state='done')",
        "state_changed_at: datetime",
    ],
)
def test_the_scan_leaves_other_state_alone(source):
    assert merge_queue_state_offences(source) == [], source
