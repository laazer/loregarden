"""An escalation bug the sweep opened is closed by the sweep, says why, and reopens.

lg-monitor-escalations-2271: nothing closed an escalation bug, so the backlog
held every condition ever seen. These pin the three close rules
(`escalation_lifecycle`), the reopen, ownership, and that a pass which could
not look closes nothing.
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from unittest.mock import patch

import pytest
from loregarden.models.domain import (
    Artifact,
    DomainEvent,
    EventType,
    InvariantReentry,
    MonitorArtifactKind,
    MonitorCondition,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
    utcnow,
)
from loregarden.models.domain.workflow_monitor import MonitorFinding
from loregarden.services import reconciliation, workflow_monitor
from loregarden.services.done_ticket_ship import unprobed_workspaces
from loregarden.services.escalation_lifecycle import (
    ESCALATION_QUIET_DAYS,
    RULE_QUIET_WINDOW,
    RULE_RECURRING,
    RULE_REOPENED,
    RULE_REPORT_ONLY,
    SWEEP_ACTOR,
)
from loregarden.services.invariants import Invariant, run_invariant
from loregarden.services.monitor_escalation import escalate_recurring_findings
from sqlmodel import Session, col, select
from tests.factories import make_ticket, make_workspace_ticket
from tests.test_invariants import _invariant, _Rows, _violation
from tests.test_monitor_escalation import _plant_finding
from tests.test_workflow_monitor import _run


def _report_only(rows: _Rows, **overrides) -> Invariant:
    base = _invariant(InvariantReentry.DEFECT, rows=rows)
    return Invariant(
        **{
            **base.__dict__,
            "repair": None,
            "unrepaired_action": "a person resolves it",
            **overrides,
        }
    )


def _bugs(session: Session) -> list[Ticket]:
    return list(
        session.exec(
            select(Ticket).where(
                col(Ticket.work_item_type) == WorkItemType.BUG,
                col(Ticket.legacy_external_id).startswith("monitor-escalation:"),
            )
        ).all()
    )


def _only_bug(session: Session) -> Ticket:
    bugs = _bugs(session)
    assert len(bugs) == 1, [b.legacy_external_id for b in bugs]
    session.refresh(bugs[0])
    return bugs[0]


def _sweep_events(session: Session, bug: Ticket) -> list[dict]:
    rows = session.exec(
        select(DomainEvent)
        .where(
            col(DomainEvent.ticket_id) == bug.id,
            col(DomainEvent.type) == EventType.TICKET_STATE_CHANGED,
        )
        .order_by(col(DomainEvent.created_at))
    ).all()
    payloads = [json.loads(row.payload_json) for row in rows]
    return [p for p in payloads if p.get("actor") == SWEEP_ACTOR]


def _age_findings(session: Session, title: str, *, days: int) -> None:
    stamp = (utcnow() - timedelta(days=days)).isoformat()
    for row in session.exec(
        select(Artifact).where(
            col(Artifact.kind) == MonitorArtifactKind.FINDING.value, col(Artifact.title) == title
        )
    ).all():
        payload = json.loads(row.content_json)
        payload["last_seen"] = stamp
        row.content_json = json.dumps(payload)
        session.add(row)
    session.commit()


@pytest.fixture(name="probe_tickets")
def probe_tickets_fixture(db_session: Session) -> tuple[Ticket, Ticket]:
    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    return (
        make_ticket(db_session, workspace_id=workspace.id, external_id="lg-probe-old-1"),
        make_ticket(db_session, workspace_id=workspace.id, external_id="lg-probe-new-2"),
    )


REENTERED = f"{MonitorCondition.INVARIANT_REENTERED.value}:probe_invariant"


# ---- report-only invariant: close on the first clean pass, reopen on return ----


def test_a_report_only_bug_closes_when_clean_and_reopens_the_same_bug(
    db_session: Session, probe_tickets
):
    _, new = probe_tickets
    rows = _Rows([_violation(new, days_after_since=3)])
    invariant = _report_only(rows)

    run_invariant(db_session, invariant)
    assert _only_bug(db_session).state is TicketState.BACKLOG

    rows.violations = []
    run_invariant(db_session, invariant)
    closed = _only_bug(db_session)
    assert closed.state is TicketState.DONE
    assert "Closed by the monitor sweep" in closed.description

    rows.violations = [_violation(new, days_after_since=3)]
    run_invariant(db_session, invariant)
    reopened = _only_bug(db_session)
    assert reopened.id == closed.id
    assert reopened.state is TicketState.BACKLOG
    events = _sweep_events(db_session, reopened)
    assert [(e["state"], e["rule"]) for e in events] == [
        ("done", RULE_REPORT_ONLY),
        ("backlog", RULE_REOPENED),
    ]
    assert all(e["reason"] for e in events)


def test_a_report_only_bug_stays_open_while_its_workspace_still_violates(
    db_session: Session, probe_tickets
):
    _, new = probe_tickets
    rows = _Rows([_violation(new, days_after_since=3)])
    invariant = _report_only(rows)

    run_invariant(db_session, invariant)
    run_invariant(db_session, invariant)

    assert _only_bug(db_session).state is TicketState.BACKLOG


# ---- self-repairing invariant: clean is no evidence; the quiet window is ----


def test_a_self_repairing_bug_closes_only_after_the_quiet_window(
    db_session: Session, probe_tickets
):
    _, new = probe_tickets
    rows = _Rows([_violation(new, days_after_since=3)])
    invariant = _invariant(InvariantReentry.DEFECT, rows=rows)

    run_invariant(db_session, invariant)  # reported, then repaired
    run_invariant(db_session, invariant)  # clean, because the repair cleared it
    assert _only_bug(db_session).state is TicketState.BACKLOG

    _age_findings(db_session, REENTERED, days=ESCALATION_QUIET_DAYS - 1)
    run_invariant(db_session, invariant)
    assert _only_bug(db_session).state is TicketState.BACKLOG

    _age_findings(db_session, REENTERED, days=ESCALATION_QUIET_DAYS)
    run_invariant(db_session, invariant)
    bug = _only_bug(db_session)
    assert bug.state is TicketState.DONE
    assert [e["rule"] for e in _sweep_events(db_session, bug)] == [RULE_QUIET_WINDOW]


def test_a_violation_in_the_pass_keeps_an_old_self_repairing_bug_open(
    db_session: Session, probe_tickets
):
    _, new = probe_tickets
    rows = _Rows([_violation(new, days_after_since=3)])
    invariant = _invariant(InvariantReentry.DEFECT, rows=rows)
    run_invariant(db_session, invariant)
    _age_findings(db_session, REENTERED, days=ESCALATION_QUIET_DAYS + 5)

    rows.violations = [_violation(new, days_after_since=3)]
    run_invariant(db_session, invariant)

    assert _only_bug(db_session).state is TicketState.BACKLOG


def test_a_self_repairing_bug_closed_by_the_window_reopens_on_reentry(
    db_session: Session, probe_tickets
):
    _, new = probe_tickets
    rows = _Rows([_violation(new, days_after_since=3)])
    invariant = _invariant(InvariantReentry.DEFECT, rows=rows)
    run_invariant(db_session, invariant)
    _age_findings(db_session, REENTERED, days=ESCALATION_QUIET_DAYS)
    run_invariant(db_session, invariant)
    assert _only_bug(db_session).state is TicketState.DONE

    rows.violations = [_violation(new, days_after_since=3)]
    run_invariant(db_session, invariant)

    assert _only_bug(db_session).state is TicketState.BACKLOG
    assert len(_bugs(db_session)) == 1


# ---- recurring monitor findings: a full sweep holding none closes it ----

THRASH = MonitorCondition.STAGE_THRASH


def _recurring_bug(db_session: Session) -> tuple[Ticket, Ticket]:
    a = make_workspace_ticket(db_session, "esc-a")
    b = make_workspace_ticket(db_session, "esc-b")
    now = utcnow()
    for ticket in (a, b):
        _plant_finding(db_session, ticket, condition=THRASH, stage_key="implement", last_seen=now)
    escalate_recurring_findings(db_session, sweep_started_at=now - timedelta(seconds=5))
    return a, b


def _thrash_on(ticket: Ticket) -> MonitorFinding:
    return MonitorFinding(
        condition=THRASH,
        ticket_id=ticket.id,
        stage_key="implement",
        summary="thrash",
        evidence={"attempts": "9"},
    )


def test_a_recurring_bug_closes_on_a_sweep_where_no_ticket_holds_it(db_session: Session):
    _recurring_bug(db_session)

    with patch.object(workflow_monitor, "scan", return_value=[]):
        workflow_monitor.sweep(db_session)

    bug = _only_bug(db_session)
    assert bug.state is TicketState.DONE
    assert [e["rule"] for e in _sweep_events(db_session, bug)] == [RULE_RECURRING]


def test_a_recurring_bug_stays_open_while_one_ticket_still_holds_it(db_session: Session):
    a, _ = _recurring_bug(db_session)

    with patch.object(workflow_monitor, "scan", return_value=[_thrash_on(a)]):
        workflow_monitor.sweep(db_session)

    assert _only_bug(db_session).state is TicketState.BACKLOG


def test_a_recurring_bug_closed_by_the_sweep_reopens_when_it_recurs(db_session: Session):
    a, b = _recurring_bug(db_session)
    with patch.object(workflow_monitor, "scan", return_value=[]):
        workflow_monitor.sweep(db_session)
    assert _only_bug(db_session).state is TicketState.DONE

    with patch.object(workflow_monitor, "scan", return_value=[_thrash_on(a), _thrash_on(b)]):
        workflow_monitor.sweep(db_session)

    assert _only_bug(db_session).state is TicketState.BACKLOG
    assert len(_bugs(db_session)) == 1


def test_a_thrash_bug_closes_once_every_ticket_that_thrashed_is_finished(db_session: Session):
    """End to end, no patched scan: real runs thrash on two tickets, the sweep
    files the bug, both tickets finish, and the next sweep finds nobody holding it."""
    tickets = [make_workspace_ticket(db_session, f"esc-real-{i}") for i in range(2)]
    for ticket in tickets:
        for _ in range(9):
            _run(db_session, ticket, stage_key="implement", orch_id=f"orch-{ticket.id[:8]}")
    workflow_monitor.sweep(db_session)
    assert _only_bug(db_session).state is TicketState.BACKLOG

    tickets[0].state = TicketState.DONE
    db_session.add(tickets[0])
    db_session.commit()
    workflow_monitor.sweep(db_session)
    assert _only_bug(db_session).state is TicketState.BACKLOG

    tickets[1].state = TicketState.WONT_DO
    db_session.add(tickets[1])
    db_session.commit()
    workflow_monitor.sweep(db_session)
    bug = _only_bug(db_session)
    assert bug.state is TicketState.DONE
    assert [e["rule"] for e in _sweep_events(db_session, bug)] == [RULE_RECURRING]


# ---- ownership: the sweep only moves a bug it filed and nobody touched ----


def _closed_report_only_setup(db_session: Session, probe_tickets) -> tuple[_Rows, Invariant]:
    _, new = probe_tickets
    rows = _Rows([_violation(new, days_after_since=3)])
    invariant = _report_only(rows)
    run_invariant(db_session, invariant)
    rows.violations = []
    return rows, invariant


@pytest.mark.parametrize(
    "touch",
    [
        pytest.param(lambda bug: setattr(bug, "state_locked", True), id="state_locked"),
        pytest.param(lambda bug: setattr(bug, "state", TicketState.IN_PROGRESS), id="moved"),
        pytest.param(lambda bug: setattr(bug, "legacy_external_id", ""), id="no-legacy-id"),
    ],
)
def test_the_sweep_never_closes_a_bug_it_does_not_own(db_session: Session, probe_tickets, touch):
    _, invariant = _closed_report_only_setup(db_session, probe_tickets)
    bug = _only_bug(db_session)
    touch(bug)
    db_session.add(bug)
    db_session.commit()
    before = bug.state

    run_invariant(db_session, invariant)

    db_session.refresh(bug)
    assert bug.state is before
    assert _sweep_events(db_session, bug) == []


@pytest.mark.parametrize("closed_as", [TicketState.DONE, TicketState.WONT_DO])
def test_the_sweep_never_reopens_a_bug_a_person_closed(
    db_session: Session, probe_tickets, closed_as
):
    rows, invariant = _closed_report_only_setup(db_session, probe_tickets)
    bug = _only_bug(db_session)
    bug.state = closed_as
    bug.last_updated_by = "human"
    db_session.add(bug)
    db_session.commit()

    _, new = probe_tickets
    rows.violations = [_violation(new, days_after_since=3)]
    run_invariant(db_session, invariant)

    db_session.refresh(bug)
    assert bug.state is closed_as
    assert _sweep_events(db_session, bug) == []


# ---- a pass that could not look closes nothing ----


def test_a_detector_that_raises_closes_nothing_and_is_logged(
    db_session: Session, probe_tickets, caplog
):
    _, invariant = _closed_report_only_setup(db_session, probe_tickets)

    def broken(_session: Session):
        raise RuntimeError("could not read the world")

    failing = Invariant(**{**invariant.__dict__, "detect": broken})
    step = reconciliation.SweepStep("probe_invariant", lambda s: run_invariant(s, failing))
    with (
        patch.object(reconciliation, "PERIODIC_STEPS", (step,)),
        caplog.at_level(logging.WARNING, logger=reconciliation.logger.name),
    ):
        failed = reconciliation.reconcile_once(db_session)

    assert failed == ["probe_invariant"]
    assert any("probe_invariant failed" in r.getMessage() for r in caplog.records)
    assert _only_bug(db_session).state is TicketState.BACKLOG


def test_no_bug_closes_in_a_workspace_the_detector_could_not_evaluate(
    db_session: Session, probe_tickets
):
    _, invariant = _closed_report_only_setup(db_session, probe_tickets)
    bug = _only_bug(db_session)
    blind = Invariant(
        **{**invariant.__dict__, "undetermined_workspaces": lambda _s: {bug.workspace_id}}
    )

    run_invariant(db_session, blind)

    assert _only_bug(db_session).state is TicketState.BACKLOG


def test_a_workspace_with_no_complete_ship_probe_is_undetermined(
    db_session: Session, probe_tickets
):
    _, new = probe_tickets

    assert new.workspace_id in unprobed_workspaces(db_session)
