"""A ticket's landing moves through one module, by one table.

The table and its writers are in `services/landing_state.py`. These tests hold
four things: the table is exactly what the docstring argues, every legal edge
writes what it says (the landing and its receipt in one commit) and every other
is refused writing nothing, the routed writers reach it, and nothing in
`server/loregarden` writes the three columns any other way.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest
from loregarden.models.domain import (
    Artifact,
    ArtifactKind,
    GateOutcome,
    Ticket,
    Workspace,
)
from loregarden.services.land_verification import VerifyOutcome
from loregarden.services.landing_state import (
    LANDING_TRANSITIONS,
    IllegalLandingTransition,
    LandingState,
    deliver,
    land,
    landing_state,
)
from sqlmodel import Session, select

PACKAGE = Path(__file__).resolve().parents[1] / "loregarden"
OWNER = PACKAGE / "services" / "landing_state.py"
_S = LandingState

#: The table as the module docstring argues it, written out independently.
LEGAL = {
    (_S.UNLANDED, _S.LANDED),
    (_S.UNLANDED, _S.DELIVERED_ONLY),
    (_S.LANDED, _S.LANDED),
    (_S.LANDED, _S.DELIVERED),
    (_S.DELIVERED, _S.LANDED),
    (_S.DELIVERED_ONLY, _S.LANDED),
}
#: The columns each state is built from: (landed_sha, on_base_sha).
_COLUMNS = {
    _S.UNLANDED: ("", ""),
    _S.LANDED: ("a" * 40, ""),
    _S.DELIVERED: ("a" * 40, "b" * 40),
    _S.DELIVERED_ONLY: ("", "b" * 40),
}


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


def _ticket(session: Session, state: LandingState) -> Ticket:
    workspace = Workspace(slug="ws", name="ws", repo_path="/nowhere")
    session.add(workspace)
    session.commit()
    landed, on_base = _COLUMNS[state]
    ticket = Ticket(
        external_id="lg-landing-1",
        workspace_id=workspace.id,
        title="t",
        landed_sha=landed,
        landed_branch="integration/lg-root-1" if landed else "",
        on_base_sha=on_base,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def _receipts(session: Session, ticket: Ticket) -> list[dict]:
    rows = session.exec(
        select(Artifact.content_json).where(
            Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.LAND_VERIFICATION
        )
    ).all()
    return [json.loads(body) for body in rows]


def _move(session: Session, ticket: Ticket, target: LandingState) -> None:
    if target is _S.LANDED:
        land(session, ticket, sha="c" * 40, branch="integration/lg-root-1", source="lg/t")
    else:
        deliver(session, ticket, "d" * 40)


# ---- the table -----------------------------------------------------------


def test_every_state_has_a_decided_row():
    assert set(LANDING_TRANSITIONS) == set(LandingState)


def test_the_table_is_exactly_the_documented_edges():
    assert {(a, b) for a, exits in LANDING_TRANSITIONS.items() for b in exits} == LEGAL


@pytest.mark.parametrize("state", list(LandingState))
def test_the_state_is_read_off_the_columns(session, state):
    assert landing_state(_ticket(session, state)) is state


@pytest.mark.parametrize(("current", "target"), sorted(LEGAL))
def test_a_legal_edge_moves_the_ticket(session, current, target):
    ticket = _ticket(session, current)

    _move(session, ticket, target)

    session.refresh(ticket)
    assert landing_state(ticket) is target


_REACHABLE_BY_A_WRITER = {_S.LANDED, _S.DELIVERED, _S.DELIVERED_ONLY}
_ILLEGAL = [
    (a, b)
    for a in LandingState
    for b in _REACHABLE_BY_A_WRITER
    # `deliver` picks delivered or delivered_only from the landing it finds, so
    # only the edge it would take from `a` is asked of it.
    if (a, b) not in LEGAL and (b is _S.LANDED or (b is _S.DELIVERED) == bool(_COLUMNS[a][0]))
]


@pytest.mark.parametrize(("current", "target"), _ILLEGAL)
def test_an_illegal_edge_is_refused_naming_ticket_edge_and_caller(session, current, target):
    ticket = _ticket(session, current)
    before = (ticket.landed_sha, ticket.landed_branch, ticket.on_base_sha)

    with pytest.raises(IllegalLandingTransition) as refused:
        _move(session, ticket, target)

    message = str(refused.value)
    assert "lg-landing-1" in message
    assert f"{current.value} -> {target.value}" in message
    assert "_move" in message, message
    session.rollback()
    session.refresh(ticket)
    assert (ticket.landed_sha, ticket.landed_branch, ticket.on_base_sha) == before
    assert _receipts(session, ticket) == []


def test_nothing_returns_to_unlanded():
    assert all(_S.UNLANDED not in exits for exits in LANDING_TRANSITIONS.values())


# ---- what each edge writes ------------------------------------------------


def test_a_landing_with_no_verdict_on_file_gets_a_disabled_receipt(session):
    ticket = _ticket(session, _S.UNLANDED)

    assert land(session, ticket, sha="c" * 40, branch="integration/x", source="lg/t")

    [receipt] = _receipts(session, ticket)
    assert (receipt["status"], receipt["outcome"]) == ("disabled", "already_contained")
    assert (receipt["candidate_sha"], receipt["branch"], receipt["target"]) == (
        "c" * 40,
        "lg/t",
        "integration/x",
    )


def test_a_verdict_handed_to_the_landing_is_its_receipt(session):
    """`publish_tree`: the verdict is about the cut, not the tip it records."""
    ticket = _ticket(session, _S.UNLANDED)
    passed = VerifyOutcome(ok=True, outcome=GateOutcome.PASSED)

    land(
        session,
        ticket,
        sha="c" * 40,
        branch="integration/x",
        source="integration/x",
        target="main",
        verdict=("e" * 40, passed),
    )

    [receipt] = _receipts(session, ticket)
    assert (receipt["status"], receipt["candidate_sha"], receipt["target"]) == (
        "passed",
        "e" * 40,
        "main",
    )


def test_a_landing_whose_verdict_is_on_file_files_no_second_receipt(session):
    """`land_ticket` files the verdict before the ref moves; `land` keeps it."""
    ticket = _ticket(session, _S.UNLANDED)
    land(session, ticket, sha="c" * 40, branch="integration/x", source="lg/t")

    land(session, ticket, sha="c" * 40, branch="integration/y", source="lg/t")

    assert len(_receipts(session, ticket)) == 1


def test_the_landing_on_record_writes_nothing(session):
    ticket = _ticket(session, _S.UNLANDED)
    land(session, ticket, sha="c" * 40, branch="integration/x", source="lg/t")

    assert not land(session, ticket, sha="c" * 40, branch="integration/x", source="lg/t")
    assert len(_receipts(session, ticket)) == 1


def test_a_new_landing_clears_the_delivery_of_the_old_one(session):
    """New work is not on the base because the previous landing was."""
    ticket = _ticket(session, _S.DELIVERED)

    land(session, ticket, sha="c" * 40, branch="integration/lg-root-1", source="lg/t")

    session.refresh(ticket)
    assert (ticket.landed_sha, ticket.on_base_sha) == ("c" * 40, "")


def test_the_same_delivery_again_writes_nothing_and_another_is_refused(session):
    ticket = _ticket(session, _S.LANDED)
    assert deliver(session, ticket, "d" * 40)
    assert not deliver(session, ticket, "d" * 40)

    with pytest.raises(IllegalLandingTransition, match="delivered -> delivered"):
        deliver(session, ticket, "f" * 40)


# ---- nobody bypasses it --------------------------------------------------

_COLUMN_NAMES = {"landed_sha", "landed_branch", "on_base_sha"}
_UPDATE_SQL = re.compile(r"\bupdate\s+\"?tickets\b[^;]*\b(landed_sha|landed_branch|on_base_sha)\b")

#: Not landing paths: synthetic rows for a production-shaped test database.
_EXEMPT = {PACKAGE / "testing" / "prod_shape.py"}


_CALL_OFFENCES = {
    "Ticket": "constructs a Ticket with a landing",
    "setattr": "setattr a landing column",
    "values": "bulk-updates a landing column",
}


def _assign_offence(node: ast.AST) -> str | None:
    targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
    names = [t.attr for t in targets if isinstance(t, ast.Attribute) and t.attr in _COLUMN_NAMES]
    return f"assigns {names[0]}" if names else None


def _call_offence(node: ast.Call) -> str | None:
    func = ast.unparse(node.func).rsplit(".", 1)[-1]
    keys = {kw.arg for kw in node.keywords} | {
        arg.value for arg in node.args if isinstance(arg, ast.Constant)
    }
    return _CALL_OFFENCES.get(func) if keys & _COLUMN_NAMES else None


def _offence(node: ast.AST) -> str | None:
    if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
        return _assign_offence(node)
    if isinstance(node, ast.Call):
        return _call_offence(node)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return (
            "raw SQL UPDATE of a landing column" if _UPDATE_SQL.search(node.value.lower()) else None
        )
    return None


def landing_offences(source: str) -> list[tuple[int, str]]:
    """Every line in ``source`` that writes a landing column other than via the owner."""
    return [
        (node.lineno, offence)
        for node in ast.walk(ast.parse(source))
        if (offence := _offence(node)) is not None
    ]


def _scanned_files() -> list[Path]:
    return [
        path
        for path in PACKAGE.rglob("*.py")
        if path != OWNER and path not in _EXEMPT and "versions" not in path.parts
    ]


def test_no_module_writes_a_landing_directly():
    """The property that makes the table worth anything, and the
    `land_verification_ran` guard: a landing written here always has its receipt."""
    offenders = [
        f"{path.relative_to(PACKAGE)}:{line}: {offence}"
        for path in _scanned_files()
        for line, offence in landing_offences(path.read_text(encoding="utf-8"))
    ]
    assert offenders == [], "move the landing columns through services.landing_state"


def test_the_scan_reaches_the_writers_it_guards():
    scanned = {path.relative_to(PACKAGE).as_posix() for path in _scanned_files()}
    assert {
        "services/land_ticket.py",
        "services/publish_tree.py",
        "services/base_delivery.py",
        "services/delivery_record.py",
        "services/delivered_by_trailer.py",
    } <= scanned


@pytest.mark.parametrize(
    "source",
    [
        "ticket.landed_sha = sha",
        "ticket.landed_branch = target",
        "row.on_base_sha = held[row.id]",
        "t.on_base_sha: str = ''",
        "setattr(ticket, 'on_base_sha', sha)",
        "Ticket(external_id='x', landed_sha=sha)",
        "session.exec(update(Ticket).values(landed_sha=sha))",
        'conn.execute(text("UPDATE tickets SET on_base_sha = :c WHERE id = :i"))',
    ],
)
def test_the_scan_flags_each_way_to_write_a_landing(source):
    assert landing_offences(source), source


@pytest.mark.parametrize(
    "source",
    [
        "land(session, ticket, sha=sha, branch=target, source=branch)",
        "deliver(session, ticket, sha)",
        "if ticket.landed_sha == sha: pass",
        "select(Ticket).where(Ticket.on_base_sha == '')",
        "result = {'landed_sha': outcome.sha}",
    ],
)
def test_the_scan_leaves_reads_alone(source):
    assert landing_offences(source) == [], source
