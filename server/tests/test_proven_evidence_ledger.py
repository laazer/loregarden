"""`proven_evidence_is_not_held_open` judges a name only once its own stage has ended.

The stage that raised `evidence:<kind> missing` attaches the evidence part-way
through its next run and clears the name when that run ends. A pass in between
used to report the stage's own work in progress as a re-entry.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from loregarden.models.domain import AgentRun, RunStatus
from loregarden.services.proven_evidence_ledger import (
    PROVEN_EVIDENCE_IS_NOT_HELD_OPEN,
    proven_evidence_held_open,
)
from sqlmodel import Session
from tests.test_unresolved_ledger import (
    EVIDENCE,
    _attach_real_surface,
    _evidence_ticket,
    _open_names,
)


def _run(session: Session, ticket, *, stage_key: str, status: RunStatus) -> AgentRun:
    run = AgentRun(
        run_code=f"r_{uuid4().hex[:8]}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="spec",
        stage_key=stage_key,
        status=status,
        stdout="",
        stderr="",
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


@pytest.mark.parametrize("status", [RunStatus.RUNNING, RunStatus.AWAITING_PERMISSION])
def test_a_name_whose_stage_is_running_is_neither_reported_nor_cleared(
    db_session, tmp_path, git_repo, status
):
    ticket, _ = _evidence_ticket(db_session, tmp_path, git_repo)
    _run(db_session, ticket, stage_key="spec", status=status)
    _attach_real_surface(db_session, ticket)

    found = proven_evidence_held_open(db_session)

    assert found == []
    assert PROVEN_EVIDENCE_IS_NOT_HELD_OPEN.repair(db_session, found) == 0
    assert EVIDENCE in _open_names(db_session, ticket)


def test_the_name_is_judged_once_its_stage_run_ends(db_session, tmp_path, git_repo):
    ticket, _ = _evidence_ticket(db_session, tmp_path, git_repo)
    run = _run(db_session, ticket, stage_key="spec", status=RunStatus.RUNNING)
    _attach_real_surface(db_session, ticket)
    assert proven_evidence_held_open(db_session) == []

    run.status = RunStatus.FAILED
    db_session.add(run)
    db_session.commit()

    assert [v.ticket_id for v in proven_evidence_held_open(db_session)] == [ticket.id]


@pytest.mark.parametrize(
    ("stage_key", "status"),
    [
        ("test-design", RunStatus.RUNNING),  # another stage's run cannot clear it
        ("spec", RunStatus.QUEUED),  # a queued run has attached nothing yet
        ("spec", RunStatus.SUCCEEDED),
    ],
)
def test_a_run_that_is_not_its_stage_in_progress_does_not_hide_it(
    db_session, tmp_path, git_repo, stage_key, status
):
    ticket, _ = _evidence_ticket(db_session, tmp_path, git_repo)
    _run(db_session, ticket, stage_key=stage_key, status=status)
    _attach_real_surface(db_session, ticket)

    assert [v.ticket_id for v in proven_evidence_held_open(db_session)] == [ticket.id]
