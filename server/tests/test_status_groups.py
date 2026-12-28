"""The named status groups stay a partition, and stay the only copy of themselves."""

from __future__ import annotations

import ast
from pathlib import Path

import loregarden
from loregarden.models.domain.enums import RunStatus, TicketState
from loregarden.models.domain.status_groups import (
    CLOSED_TICKET_STATES,
    IN_PROGRESS_RUN_STATUSES,
    SETTLED_TICKET_STATES,
    TERMINAL_RUN_STATUSES,
    UNFINISHED_RUN_STATUSES,
)

PACKAGE = Path(loregarden.__file__).parent
HOME = PACKAGE / "models" / "domain" / "status_groups.py"
GROUPS = {
    "TERMINAL_RUN_STATUSES": TERMINAL_RUN_STATUSES,
    "IN_PROGRESS_RUN_STATUSES": IN_PROGRESS_RUN_STATUSES,
    "UNFINISHED_RUN_STATUSES": UNFINISHED_RUN_STATUSES,
    "CLOSED_TICKET_STATES": CLOSED_TICKET_STATES,
    "SETTLED_TICKET_STATES": SETTLED_TICKET_STATES,
}
ENUMS = {"RunStatus": RunStatus, "TicketState": TicketState}


def test_every_run_status_is_terminal_or_unfinished_and_never_both():
    assert TERMINAL_RUN_STATUSES | UNFINISHED_RUN_STATUSES == set(RunStatus)
    assert not TERMINAL_RUN_STATUSES & UNFINISHED_RUN_STATUSES


def test_in_progress_is_unfinished_without_queued():
    assert UNFINISHED_RUN_STATUSES - IN_PROGRESS_RUN_STATUSES == {RunStatus.QUEUED}


def test_settled_is_closed_plus_parked():
    assert SETTLED_TICKET_STATES - CLOSED_TICKET_STATES == {TicketState.PARKED}
    assert CLOSED_TICKET_STATES == {TicketState.DONE, TicketState.WONT_DO}


def _literal_members(node: ast.AST) -> frozenset | None:
    """The enum members of a literal tuple/set/list (or frozenset(...) of one)."""
    match node:
        case ast.Call(func=ast.Name(id="frozenset" | "set" | "tuple"), args=[inner], keywords=[]):
            node = inner
    match node:
        case ast.Tuple(elts=elts) | ast.Set(elts=elts) | ast.List(elts=elts) if elts:
            pass
        case _:
            return None
    members = set()
    for element in elts:
        match element:
            case ast.Attribute(value=ast.Name(id=enum), attr=attr) if enum in ENUMS:
                members.add(ENUMS[enum][attr])
            case _:
                return None
    return frozenset(members)


def test_no_module_spells_out_a_named_group_again():
    by_members = {members: name for name, members in GROUPS.items()}
    restated: set[str] = set()
    for path in sorted(PACKAGE.rglob("*.py")):
        if path == HOME:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            members = _literal_members(node)
            if members in by_members:
                where = f"{path.relative_to(PACKAGE)}:{node.lineno}"
                restated.add(f"{where} restates {by_members[members]}")
    assert sorted(restated) == [], "import the group from models.domain.status_groups instead"
