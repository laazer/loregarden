"""`agent_runs.status` moves through `run_state`, by one table.

The table and its evidence are in `services/runs/run_state.py`. These tests
hold three things: the table is exactly what the docstring argues (every legal
edge is written with its dependent fields, every other edge is refused and
writes nothing, the final statuses stay terminal), the production writers reach
the check (they write the legal edges and are refused the illegal ones, naming
themselves), and nothing in `server/loregarden` writes the status any other way.
"""

from __future__ import annotations

import ast
import logging
import re
from datetime import datetime
from pathlib import Path

import pytest
from loregarden.agents.executors.bridge_cards import _file_waiting_card
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    BlockKind,
    RunStatus,
    Ticket,
    WorkItemType,
)
from loregarden.models.domain.status_groups import (
    IN_PROGRESS_RUN_STATUSES,
    TERMINAL_RUN_STATUSES,
    UNFINISHED_RUN_STATUSES,
)
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.runs import run_state
from loregarden.services.runs.run_state import (
    INITIAL_RUN_STATUSES,
    RUN_TRANSITIONS,
    IllegalRunTransition,
    can_transition,
    sources_of,
)
from loregarden.services.tickets.ticket_service import TicketService
from sqlmodel import Session

PACKAGE = Path(__file__).resolve().parents[1] / "loregarden"
OWNER = PACKAGE / "services" / "runs" / "run_state.py"

_S = RunStatus
_FINAL = (_S.SUCCEEDED, _S.FAILED, _S.CANCELLED)
#: The table as the module docstring argues it, written out independently so a
#: silent edit to `RUN_TRANSITIONS` is a failing test, not a new rule.
LEGAL = {
    (_S.QUEUED, _S.RUNNING),
    (_S.QUEUED, _S.FAILED),
    (_S.QUEUED, _S.CANCELLED),
    (_S.RUNNING, _S.AWAITING_PERMISSION),
    *((_S.RUNNING, final) for final in _FINAL),
    (_S.AWAITING_PERMISSION, _S.RUNNING),
    *((_S.AWAITING_PERMISSION, final) for final in _FINAL),
}
ALL_EDGES = [(a, b) for a in RunStatus for b in RunStatus]
ILLEGAL = [edge for edge in ALL_EDGES if edge not in LEGAL]
#: When a placed final run ended, so a refusal provably leaves it.
ENDED_AT = datetime(2026, 1, 2, 3, 4, 5)
STARTED_AT = datetime(2026, 1, 2, 3, 0, 0)


# ---- the table -----------------------------------------------------------


def test_every_status_has_a_decided_row():
    """A new `RunStatus` member must be placed in the table, not defaulted."""
    assert set(RUN_TRANSITIONS) == set(RunStatus)


def test_the_table_is_exactly_the_documented_edges():
    assert {(a, b) for a, exits in RUN_TRANSITIONS.items() for b in exits} == LEGAL


def test_the_status_groups_agree_with_the_table():
    """Terminal means no exit; unfinished means some; in progress is unfinished but started."""
    assert {s for s, exits in RUN_TRANSITIONS.items() if not exits} == TERMINAL_RUN_STATUSES
    assert {s for s, exits in RUN_TRANSITIONS.items() if exits} == UNFINISHED_RUN_STATUSES
    assert IN_PROGRESS_RUN_STATUSES == UNFINISHED_RUN_STATUSES - {_S.QUEUED}


def test_a_run_is_inserted_queued_or_running_and_the_model_default_agrees():
    assert INITIAL_RUN_STATUSES == {_S.QUEUED, _S.RUNNING}
    assert AgentRun(run_code="r", workspace_id="w", agent_id="a").status is _S.QUEUED


@pytest.mark.parametrize("status", _FINAL)
def test_a_final_status_is_terminal(status):
    assert RUN_TRANSITIONS[status] == frozenset()


def test_sources_of_inverts_the_table():
    for target in RunStatus:
        assert sources_of(target) == {a for a, b in LEGAL if b is target}


# ---- through the one writer, against a real row --------------------------


@pytest.fixture(name="ticket")
def ticket_fixture(db_session) -> Ticket:
    return TicketService(db_session).create_ticket(
        workspace_slug="loregarden", title="run state", work_item_type=WorkItemType.MILESTONE
    )


def _run(session: Session, ticket: Ticket, status: RunStatus, **fields) -> AgentRun:
    """A committed run in ``status`` (test setup; tests are not scanned)."""
    final = status in TERMINAL_RUN_STATUSES
    run = AgentRun(
        run_code=f"run_state_{status.value}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="backend_implementer",
        status=status,
        started_at=None if status is _S.QUEUED else STARTED_AT,
        finished_at=ENDED_AT if final else None,
        failure_kind=BlockKind.WORK if status is _S.FAILED else None,
        **fields,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def _stored(session: Session, run_id: str) -> tuple:
    session.expire_all()
    stored = session.get(AgentRun, run_id)
    return stored.status, stored.failure_kind, stored.started_at, stored.finished_at


@pytest.mark.parametrize(("current", "target"), sorted(LEGAL))
def test_a_legal_edge_is_written_with_its_dependent_fields(db_session, ticket, current, target):
    run = _run(db_session, ticket, current)

    run_state.transition(run, target, caller="test", failure_text="Agent timed out")
    db_session.add(run)
    db_session.commit()

    status, failure_kind, started_at, finished_at = _stored(db_session, run.id)
    assert status is target
    assert (failure_kind is not None) is (target is _S.FAILED)
    assert (finished_at is not None) is (target in TERMINAL_RUN_STATUSES)
    if target is _S.RUNNING:
        assert started_at is not None


def test_a_writer_named_failure_kind_beats_the_text(db_session, ticket):
    run = _run(db_session, ticket, _S.RUNNING)
    run_state.transition(
        run, _S.FAILED, caller="test", failure_text="tests failed", failure_kind=BlockKind.CONFLICT
    )
    assert run.failure_kind is BlockKind.CONFLICT


def test_a_writer_stamped_time_is_kept(db_session, ticket):
    run = _run(db_session, ticket, _S.QUEUED)
    run.started_at = STARTED_AT
    run_state.transition(run, _S.RUNNING, caller="test")
    assert run.started_at == STARTED_AT


def test_ending_a_run_closes_its_waiting_cards(db_session, ticket):
    run = _run(db_session, ticket, _S.AWAITING_PERMISSION)
    card = Approval(
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_id=run.id,
        title="May I?",
        kind=ApprovalKind.CLI_PERMISSION,
    )
    db_session.add(card)
    db_session.commit()

    run_state.transition(run, _S.CANCELLED, caller="test")
    db_session.commit()

    db_session.refresh(card)
    assert card.status is ApprovalStatus.REJECTED


@pytest.mark.parametrize(("current", "target"), ILLEGAL)
def test_an_illegal_edge_is_refused_and_writes_nothing(db_session, ticket, current, target):
    run = _run(db_session, ticket, current)
    before = _stored(db_session, run.id)
    run = db_session.get(AgentRun, run.id)

    with pytest.raises(IllegalRunTransition) as refused:
        run_state.transition(run, target, caller="test_caller")

    message = str(refused.value)
    assert run.id in message
    assert run.run_code in message
    assert f"{current.value} -> {target.value}" in message
    assert "refused for test_caller" in message
    legal = sorted(s.value for s in RUN_TRANSITIONS[current])
    assert message.endswith(f"legal from {current.value}: {', '.join(legal) or 'nothing'}")
    assert (refused.value.current, refused.value.target) == (current, target)
    assert (run.status, run.failure_kind, run.started_at, run.finished_at) == before
    db_session.add(run)
    db_session.commit()
    assert _stored(db_session, run.id) == before, "and so is the row"
    assert not can_transition(current, target)


def test_a_refusal_is_a_value_error_like_the_other_tables():
    assert issubclass(IllegalRunTransition, ValueError)


# ---- the compare-and-swap ------------------------------------------------


@pytest.mark.parametrize(("current", "target"), ALL_EDGES)
def test_claim_moves_exactly_the_legal_edges(db_session, ticket, current, target):
    """Legal: moved. From a final status: a late completion, False. Otherwise refused."""
    run = _run(db_session, ticket, current)

    if (current, target) in LEGAL:
        assert run_state.claim(db_session, run, target, caller="test") is True
        db_session.commit()
        assert _stored(db_session, run.id)[0] is target
    elif current in TERMINAL_RUN_STATUSES:
        assert run_state.claim(db_session, run, target, caller="test") is False
        db_session.commit()
        assert _stored(db_session, run.id)[0] is current
    else:
        with pytest.raises(IllegalRunTransition, match="refused for test"):
            run_state.claim(db_session, run, target, caller="test")
        db_session.commit()
        assert _stored(db_session, run.id)[0] is current


def test_claim_on_a_missing_row_is_a_late_completion(db_session):
    ghost = AgentRun(run_code="ghost", workspace_id="w", agent_id="a", status=_S.RUNNING)
    assert run_state.claim(db_session, ghost, _S.FAILED, caller="test") is False


def test_claim_reads_the_stored_status_not_the_instances(db_session, ticket):
    """A stale instance cannot make the swap skip a check, or refuse a legal one."""
    run = _run(db_session, ticket, _S.RUNNING)
    run.status = _S.QUEUED  # a stale or unflushed read: what the swap must not trust

    assert run_state.claim(db_session, run, _S.SUCCEEDED, caller="test") is True
    assert run.status is _S.SUCCEEDED
    run_state.stamp_claimed(run, caller="test")
    db_session.commit()
    assert _stored(db_session, run.id)[:2] == (_S.SUCCEEDED, None)


def test_claim_loses_to_a_writer_that_ends_the_run_between_its_read_and_its_swap(
    db_session, ticket, monkeypatch
):
    """The swap is guarded on the status it read, so a reaper landing in between wins."""
    run = _run(db_session, ticket, _S.RUNNING)
    checked = run_state.can_transition

    def reaper_lands_after_the_read(current, target):
        with Session(db_session.get_bind()) as reaper:
            other = reaper.get(AgentRun, run.id)
            if other.status is _S.RUNNING:
                other.status = _S.FAILED  # the other process's own checked write, elided
                reaper.commit()
        return checked(current, target)

    monkeypatch.setattr(run_state, "can_transition", reaper_lands_after_the_read)

    assert run_state.claim(db_session, run, _S.SUCCEEDED, caller="test") is False
    db_session.commit()
    assert _stored(db_session, run.id)[0] is _S.FAILED


@pytest.mark.parametrize("status", sorted(UNFINISHED_RUN_STATUSES))
def test_stamping_an_unclaimed_run_is_refused(db_session, ticket, status):
    run = _run(db_session, ticket, status)
    with pytest.raises(IllegalRunTransition, match="refused for test"):
        run_state.stamp_claimed(run, caller="test")


# ---- the chat settles: the first verdict stands ---------------------------


@pytest.mark.parametrize(("current", "target"), [(c, t) for c in _FINAL for t in _FINAL])
def test_a_late_settle_keeps_the_first_verdict(db_session, ticket, current, target, caplog):
    caplog.set_level(logging.INFO, logger=run_state.__name__)
    run = _run(db_session, ticket, current)
    before = _stored(db_session, run.id)
    run = db_session.get(AgentRun, run.id)

    assert run_state.settle(run, target, caller="test_caller") is False

    db_session.commit()
    assert _stored(db_session, run.id) == before
    late = [r for r in caplog.records if "late settle refused for test_caller" in r.getMessage()]
    assert [r.levelname for r in late] == ["INFO" if target is current else "WARNING"]


@pytest.mark.parametrize(("current", "target"), sorted(LEGAL))
def test_settle_writes_every_legal_edge(db_session, ticket, current, target):
    run = _run(db_session, ticket, current)
    assert run_state.settle(run, target, caller="test") is True
    db_session.commit()
    assert _stored(db_session, run.id)[0] is target


@pytest.mark.parametrize(
    ("current", "target"),
    [edge for edge in ILLEGAL if edge[0] not in TERMINAL_RUN_STATUSES or edge[1] not in _FINAL],
)
def test_settle_refuses_every_other_illegal_edge(db_session, ticket, current, target):
    """Only final over final is a late settle; reopening a run still raises."""
    run = _run(db_session, ticket, current)
    with pytest.raises(IllegalRunTransition):
        run_state.settle(run, target, caller="test")


# ---- the production writers reach the check -------------------------------


def _complete(session: Session, run: AgentRun, status: RunStatus) -> AgentRun:
    return OrchestrationService(session).complete_run(run, status=status, advance_workflow=False)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (_S.RUNNING, _S.SUCCEEDED),
        (_S.RUNNING, _S.FAILED),
        (_S.AWAITING_PERMISSION, _S.CANCELLED),
        (_S.QUEUED, _S.CANCELLED),
        (_S.QUEUED, _S.FAILED),
    ],
)
def test_complete_run_writes_a_legal_final_edge(db_session, ticket, current, target):
    run = _run(db_session, ticket, current)

    _complete(db_session, run, target)

    status, failure_kind, _, finished_at = _stored(db_session, run.id)
    assert status is target
    assert (failure_kind is not None) is (target is _S.FAILED)
    assert finished_at is not None


def test_complete_run_refuses_to_succeed_a_run_that_never_started(db_session, ticket):
    run = _run(db_session, ticket, _S.QUEUED)

    with pytest.raises(IllegalRunTransition, match="refused for orchestration.complete_run"):
        _complete(db_session, run, _S.SUCCEEDED)

    db_session.rollback()
    assert _stored(db_session, run.id)[0] is _S.QUEUED


def test_filing_a_card_parks_a_running_run(db_session, ticket):
    run = _run(db_session, ticket, _S.RUNNING)
    card = Approval(workspace_id=ticket.workspace_id, ticket_id=ticket.id, title="May I?")

    _file_waiting_card(db_session, card, run.id)

    assert _stored(db_session, run.id)[0] is _S.AWAITING_PERMISSION


@pytest.mark.parametrize("current", [_S.QUEUED, *_FINAL, _S.AWAITING_PERMISSION])
def test_filing_a_card_cannot_park_a_run_that_is_not_running(db_session, ticket, current):
    """A card filed for a run a reaper already ended does not reopen it."""
    run = _run(db_session, ticket, current)
    card = Approval(workspace_id=ticket.workspace_id, ticket_id=ticket.id, title="May I?")

    with pytest.raises(IllegalRunTransition, match="refused for bridge_cards._file_waiting_card"):
        _file_waiting_card(db_session, card, run.id)

    db_session.rollback()
    assert _stored(db_session, run.id)[0] is current


def test_fail_in_place_fails_a_queued_turn(db_session, ticket):
    run = _run(db_session, ticket, _S.QUEUED)

    run_state.fail_run_in_place(
        db_session, run, "Agent run interrupted by a server restart", caller="test"
    )
    db_session.commit()

    status, failure_kind, _, finished_at = _stored(db_session, run.id)
    assert (status, failure_kind) == (_S.FAILED, BlockKind.HARNESS)
    assert finished_at is not None


# ---- nobody bypasses it --------------------------------------------------

#: An UPDATE whose SET clause (not its WHERE) names status.
_UPDATE_SQL = re.compile(
    r"\bupdate\s+\"?agent_runs\"?\s+set\s+(?:(?!\bwhere\b)[^;])*\bstatus\s*=", re.IGNORECASE
)
#: Owners that hold some other row's status: an orchestration run, a queue
#: position, a canary, a survey pass. Named, so a new run-ish name is scanned.
_OTHER_RUNS = ("orch", "queued_run", "canary", "survey", "pass")


def _mentions_run_status(node: ast.AST) -> bool:
    return any(
        isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "RunStatus"
        for n in ast.walk(node)
    )


def _names_agent_run(node: ast.AST) -> bool:
    text = ast.unparse(node).lower()
    return "run" in text and not any(other in text for other in _OTHER_RUNS)


def _assignment_offence(target: ast.AST, value: ast.AST | None, others: set[str]) -> str | None:
    """``others``: names annotated as something other than an `AgentRun` in this file."""
    if not isinstance(target, ast.Attribute) or target.attr != "status":
        return None
    if value is not None and _mentions_run_status(value):
        return "assigns a run's status"
    owner = target.value
    if _names_agent_run(owner) and not (isinstance(owner, ast.Name) and owner.id in others):
        return "assigns a run's status"
    return None


def _constructor_offence(node: ast.Call) -> str | None:
    for kw in node.keywords:
        if kw.arg is None:
            return "constructs an AgentRun from **kwargs, which may carry a status"
        if kw.arg == "status" and ast.unparse(kw.value) not in (
            "RunStatus.QUEUED",
            "RunStatus.RUNNING",
        ):
            return f"constructs an AgentRun with status={ast.unparse(kw.value)}"
    return None


def _values_set_status(node: ast.AST) -> bool:
    return any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "values"
        and any(kw.arg in ("status", None) for kw in n.keywords)
        for n in ast.walk(node)
    )


#: Text every offence needs: an assignment to ``.status``, an `AgentRun`
#: constructor or ``update(AgentRun)``, ``setattr(..., "status")``,
#: ``sqlmodel_update`` or raw SQL on ``agent_runs``. A file with none of them is
#: not parsed: two AST walks over every module was over CI's 5 s test ceiling.
_COULD_WRITE_STATUS = re.compile(
    r"\.status\s*[:+]?=|AgentRun|[\"']status[\"']|sqlmodel_update|agent_runs"
)

#: The only callee names `_call_offence` can flag. Checked before `ast.unparse`,
#: which was most of the scan's time when run on every call in the package.
_FLAGGED_CALLEES = frozenset({"AgentRun", "values", "setattr", "sqlmodel_update"})


def _callee_name(func: ast.expr) -> str:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _call_offence(node: ast.Call) -> str | None:
    if _callee_name(node.func) not in _FLAGGED_CALLEES:
        return None
    func = ast.unparse(node.func)
    if func == "AgentRun" or func.endswith(".AgentRun"):
        return _constructor_offence(node)
    if (
        func.endswith(".values")
        and "update(AgentRun)" in func.replace(" ", "")
        and _values_set_status(node)
    ):
        return "bulk-updates AgentRun.status outside run_state.claim"
    if func == "setattr" and len(node.args) >= 2 and _names_agent_run(node.args[0]):
        key = node.args[1]
        if isinstance(key, ast.Constant) and key.value == "status":
            return "setattr a run's status"
    if func.endswith(".sqlmodel_update") and _names_agent_run(node.func):
        return "sqlmodel_update on a run"
    return None


def _node_offence(node: ast.AST, others: set[str]) -> str | None:
    if isinstance(node, ast.Assign):
        return next(
            (o for t in node.targets if (o := _assignment_offence(t, node.value, others))), None
        )
    if isinstance(node, (ast.AnnAssign, ast.AugAssign)):
        return _assignment_offence(node.target, node.value, others)
    if isinstance(node, ast.Call):
        return _call_offence(node)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        if _UPDATE_SQL.search(node.value):
            return "raw SQL UPDATE of agent_runs.status"
    return None


def _not_agent_run_names(tree: ast.AST) -> set[str]:
    """Parameters and locals annotated as something other than an `AgentRun`."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.arg) and node.annotation is not None:
            name, annotation = node.arg, node.annotation
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name, annotation = node.target.id, node.annotation
        else:
            continue
        if "AgentRun" not in ast.unparse(annotation):
            names.add(name)
    return names


def run_status_offences(source: str) -> list[tuple[int, str]]:
    """Every line in ``source`` that writes a run's status other than via `run_state`."""
    if not _COULD_WRITE_STATUS.search(source):
        return []
    tree = ast.parse(source)
    others = _not_agent_run_names(tree)
    return [
        (node.lineno, offence)
        for node in ast.walk(tree)
        if (offence := _node_offence(node, others))
    ]


def _scanned_files() -> list[Path]:
    # Migrations rewrite stored values in bulk (0018's enum-name fix) and run
    # before the table means anything; they are history, not writers. `testing/`
    # seeds rows already in the state a test or the prod-shape scenario needs,
    # which is history too: no run moves there.
    return [
        path
        for path in PACKAGE.rglob("*.py")
        if path != OWNER
        and "testing" not in path.relative_to(PACKAGE).parts[:1]
        and not ("db" in path.parts and ("versions" in path.parts or "migration" in path.name))
    ]


def test_no_module_writes_run_status_directly():
    """The property that makes the table worth anything."""
    offenders = [
        f"{path.relative_to(PACKAGE)}:{line}: {offence}"
        for path in _scanned_files()
        for line, offence in run_status_offences(path.read_text(encoding="utf-8"))
    ]
    assert offenders == [], (
        "move agent_runs.status through run_state.transition (or run_state.claim when "
        "racing another process), so the edge is checked against RUN_TRANSITIONS and "
        "failure_kind, the run's cards and its timestamps move with it"
    )


#: Every module that set a run's status before it was routed here, less those that
#: stopped writing it: `bridge_scope_reroute` reports a scope denial to
#: `complete_run` now (lg-workflow-integrity-3266), and the Home and branch chat
#: reapers end a cut-off run through `chat_turn_resume.settle_cut_off_reply`.
ROUTED_WRITERS = {
    "agents/executors/bridge_cards.py",
    "agents/executors/permission_bridge.py",
    "services/agent_turn_runner.py",
    "services/chat_turn_resume.py",
    "services/integration_merge_agent.py",
    "services/orchestration.py",
    "services/runs/run_resupervise.py",
    "services/stages/stage_ask.py",
    "services/triage_run_service.py",
}


def test_the_scan_reaches_the_writers_it_guards():
    scanned = {path.relative_to(PACKAGE).as_posix() for path in _scanned_files()}
    assert ROUTED_WRITERS <= scanned


@pytest.mark.parametrize("rel", sorted(ROUTED_WRITERS))
def test_each_routed_writer_calls_the_transition(rel):
    """A writer that stopped writing is fine; one that stopped routing is the scan's job."""
    source = (PACKAGE / rel).read_text(encoding="utf-8")
    assert re.search(r"run_state\.(transition|settle|claim|fail_run_in_place)\(", source), rel


def test_the_owner_is_the_only_exemption():
    assert run_status_offences(OWNER.read_text(encoding="utf-8")), "its own write is seen"


@pytest.mark.parametrize(
    "source",
    [
        "run.status = RunStatus.RUNNING",
        "agent_run.status = RunStatus.FAILED",
        "stored.status = RunStatus.CANCELLED",
        "run.status = status",
        "def f(run: AgentRun):\n    run.status = s",
        "AgentRun(run_code=c, workspace_id=w, agent_id=a, status=RunStatus.SUCCEEDED)",
        "AgentRun(run_code=c, workspace_id=w, agent_id=a, status=status)",
        "AgentRun(**fields)",
        "models.AgentRun(run_code=c, status=RunStatus.FAILED)",
        "session.exec(update(AgentRun).where(x).values(status=RunStatus.FAILED))",
        "session.exec(update(AgentRun).values(**changes))",
        "setattr(run, 'status', s)",
        "run.sqlmodel_update({'status': s})",
        "conn.execute(text(\"UPDATE agent_runs SET status = 'failed' WHERE id = :id\"))",
    ],
)
def test_the_scan_flags_each_way_to_write_the_status(source):
    assert run_status_offences(source), source


@pytest.mark.parametrize(
    "source",
    [
        "AgentRun(run_code=c, workspace_id=w, agent_id=a, status=RunStatus.QUEUED)",
        "AgentRun(run_code=c, workspace_id=w, agent_id=a, status=RunStatus.RUNNING)",
        "AgentRun(run_code=c, workspace_id=w, agent_id=a)",
        "run_state.transition(run, RunStatus.FAILED, caller='x')",
        "select(AgentRun).where(AgentRun.status == RunStatus.RUNNING)",
        "session.exec(update(AgentRun).where(x).values(execution_claimed_at=now))",
        "orch_run.status = OrchestrationRunStatus.RUNNING",
        "queued_run.status = QueuePosition.PROMOTED",
        "canary_run.status = CanaryStatus.PASSED",
        "def f(run: OrchestrationRun):\n    run.status = status",
        "ticket.status = 'done'",
        "approval.status = ApprovalStatus.APPROVED",
        "conn.execute(text(\"UPDATE agent_runs SET stderr = '' WHERE status = 'failed'\"))",
    ],
)
def test_the_scan_leaves_other_writes_alone(source):
    assert run_status_offences(source) == [], source
