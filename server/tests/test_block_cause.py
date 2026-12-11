"""A block reason names its cause; the pointer to the Timeline tab alone is refused.

lg-tickets-reach-2976: six tickets blocked on a provider usage limit said only
"Stage 'triage' hit a blocking issue — see the Timeline tab" for two months, and
blob-mesh-surface-92 still says "Transition gate failed at 'implement' — see the
Timeline tab for details." while its gate's words sit in an error artifact.
`db/block_text_guard.py` refuses such a reason at every ORM write, and
`block_reasons_name_a_cause` rebuilds the rows from before it.
"""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest
from loregarden.db.block_text_guard import CauselessBlockReason
from loregarden.models.domain import (
    Artifact,
    ArtifactKind,
    OrchestrationRun,
    OrchestrationRunStatus,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.block_kinds import names_a_cause
from loregarden.services.artifact_service import (
    BLOCKING_ISSUE_INLINE_LIMIT,
    block_ticket_for_unresolved_blocker,
    inline_block_reason,
)
from loregarden.services.block_cause import BLOCK_REASONS_NAME_A_CAUSE
from loregarden.services.gates.gate_recovery import GateRecovery
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.invariants import run_invariant
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from sqlmodel import Session, select
from tests.test_block_repair import IMPLEMENT, ticket_fixture  # noqa: F401
from tests.test_block_text_guard import _plain_ticket, _store_raw, _stored, _workspace

#: The six usage-limit tickets' reason, and blob-mesh-surface-92's.
STAGE_POINTER = "Stage 'triage' hit a blocking issue — see the Timeline tab"
GATE_POINTER = "Transition gate failed at 'implement' — see the Timeline tab for details."
#: lmkr-execution-leaves-91's: lefthook's frame, cut before its first word.
FRAME_POINTER = (
    "╭──────… (Stage 'test-design' hit a blocking issue — see the Timeline tab for the rest.)"
)
POINTERS = [STAGE_POINTER, GATE_POINTER, FRAME_POINTER]
GATE_WORDS = "--- todo_validation_check FAIL ---\nTodo snapshot artifact is invalid"


@pytest.mark.parametrize("reason", POINTERS)
def test_a_pointer_alone_names_no_cause(reason: str):
    assert not names_a_cause(reason)


@pytest.mark.parametrize(
    "reason",
    [
        "Cause: the handoff catalog has no planner→ui-design pair … "
        "(Stage 'plan' hit a blocking issue — see the Timeline tab for the rest.)",
        f"Blocked under it: blob-mesh-surface-92 (work: {GATE_POINTER})",
        "Weekly usage limit reached — paused, resumes on its own at 2026-12-06 09:00 UTC.",
    ],
)
def test_words_before_the_pointer_name_a_cause(reason: str):
    assert names_a_cause(reason)


# ---- every writer the guard sits under ---------------------------------------


def _via_attribute_assignment(session: Session, ticket: Ticket, reason: str) -> None:
    ticket.blocking_issues = reason
    session.add(ticket)
    session.commit()


def _via_assignment_after_commit(session: Session, ticket: Ticket, reason: str) -> None:
    """After a commit the attribute is expired: assigning it records no old value."""
    session.commit()
    session.expire(ticket)
    _via_attribute_assignment(session, ticket, reason)


def _via_constructor(session: Session, ticket: Ticket, reason: str) -> None:
    session.add(
        Ticket(
            external_id="cause-born-1",
            workspace_id=ticket.workspace_id,
            title="born blocked",
            work_item_type=WorkItemType.TASK,
            blocking_issues=reason,
        )
    )
    session.commit()


def _via_sqlmodel_update(session: Session, ticket: Ticket, reason: str) -> None:
    ticket.sqlmodel_update({"blocking_issues": reason})
    session.add(ticket)
    session.commit()


def _via_unresolved_blocker(session: Session, ticket: Ticket, reason: str) -> None:
    block_ticket_for_unresolved_blocker(session, ticket, entry=reason, stage_key=IMPLEMENT)


WRITERS: dict[str, Callable[[Session, Ticket, str], None]] = {
    "attribute assignment": _via_attribute_assignment,
    "assignment after commit": _via_assignment_after_commit,
    "Ticket(...) constructor": _via_constructor,
    "sqlmodel_update": _via_sqlmodel_update,
    "block_ticket_for_unresolved_blocker": _via_unresolved_blocker,
}


@pytest.mark.parametrize("reason", POINTERS)
@pytest.mark.parametrize("label", sorted(WRITERS))
def test_every_reachable_writer_refuses_a_reason_that_names_no_cause(
    db_session: Session, label: str, reason: str
):
    ticket = _plain_ticket(db_session, _workspace(db_session), "cause-1")

    with pytest.raises(CauselessBlockReason):
        WRITERS[label](db_session, ticket, reason)


@pytest.mark.parametrize("label", sorted(WRITERS))
def test_every_reachable_writer_stores_a_reason_that_names_its_cause(
    db_session: Session, label: str
):
    """The guard refuses the pointer, not every reason that carries one."""
    ticket = _plain_ticket(db_session, _workspace(db_session), "cause-2")
    reason = f"pytest failed: 3 tests … ({STAGE_POINTER} for the rest.)"

    WRITERS[label](db_session, ticket, reason)


def test_a_row_from_before_the_guard_still_loads_and_updates(db_session: Session):
    """Only a change to the words is checked: blob-mesh-surface-92 must still take
    an update to anything else, and have its escapes stripped."""
    ticket = _plain_ticket(db_session, _workspace(db_session), "cause-old-1")
    _store_raw(db_session, ticket, f"\x1b[1m{GATE_POINTER}\x1b[0m")

    ticket.title = "renamed"
    db_session.add(ticket)
    db_session.commit()

    assert _stored(db_session, ticket.id) == GATE_POINTER


def test_a_cleared_reason_is_not_refused(db_session: Session):
    ticket = _plain_ticket(db_session, _workspace(db_session), "cause-clear-1")
    _store_raw(db_session, ticket, GATE_POINTER)

    _via_attribute_assignment(db_session, ticket, "")

    assert _stored(db_session, ticket.id) == ""


# ---- the writers that used to store the pointer ------------------------------


def test_a_failure_with_no_words_still_says_so_when_cut():
    reason = inline_block_reason("╭" + "─" * 400 + "╮", IMPLEMENT)

    assert len(reason) <= BLOCKING_ISSUE_INLINE_LIMIT
    assert names_a_cause(reason), reason


def test_an_exhausted_gate_blocks_with_the_gates_own_words(db_session: Session, ticket: Ticket):
    orch_run = OrchestrationRun(
        run_code="orch_cause",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        status=OrchestrationRunStatus.RUNNING,
    )
    db_session.add(orch_run)
    db_session.commit()
    recovery = GateRecovery(
        db_session, OrchestrationCallbackService(db_session), OrchestrationService(db_session)
    )

    recovery._block_after_gate_failure(ticket, orch_run, IMPLEMENT, GATE_WORDS + "\n" * 3)

    db_session.refresh(ticket)
    assert ticket.state is TicketState.BLOCKED
    assert "todo_validation_check FAIL" in ticket.blocking_issues, ticket.blocking_issues
    assert ticket.blocking_issues.startswith(f"Transition gate failed at '{IMPLEMENT}'")


# ---- the invariant: rows from before the guard -------------------------------


def _error(session: Session, ticket: Ticket, *, stage: str, message: str) -> None:
    session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=ArtifactKind.ERROR,
            title=f"Transition gate failed — {stage}",
            content_json=json.dumps({"message": message, "stage_key": stage}),
        )
    )
    session.commit()


def _blocked_with(session: Session, code: str, reason: str, *, stage: str) -> Ticket:
    workspace = session.exec(select(Workspace)).first() or _workspace(session)
    ticket = _plain_ticket(
        session,
        workspace,
        code,
        state=TicketState.BLOCKED,
        workflow_stage_key=stage,
    )
    _store_raw(session, ticket, reason)
    return ticket


def test_the_invariant_rebuilds_a_pointer_from_its_stages_error(db_session: Session):
    gate = _blocked_with(db_session, "cause-gate-1", GATE_POINTER, stage=IMPLEMENT)
    _error(db_session, gate, stage=IMPLEMENT, message=GATE_WORDS)
    _error(db_session, gate, stage="review", message="a later failure on another stage")
    bare = _blocked_with(db_session, "cause-bare-2", STAGE_POINTER, stage="triage")
    worded = _blocked_with(db_session, "cause-ok-3", "pytest failed: 3 tests", stage=IMPLEMENT)

    found = {v.subject_id for v in BLOCK_REASONS_NAME_A_CAUSE.detect(db_session)}
    assert found == {gate.id, bare.id}

    check = run_invariant(db_session, BLOCK_REASONS_NAME_A_CAUSE)

    assert (check.found, check.repaired) == (2, 1)
    assert _stored(db_session, gate.id) == GATE_WORDS
    assert _stored(db_session, bare.id) == STAGE_POINTER, "no error artifact: left for a person"
    assert _stored(db_session, worded.id) == "pytest failed: 3 tests"


def test_the_invariant_uses_another_stages_error_only_when_its_own_has_none(
    db_session: Session,
):
    ticket = _blocked_with(db_session, "cause-other-1", FRAME_POINTER, stage="test-design")
    _error(db_session, ticket, stage=IMPLEMENT, message="lefthook: pre-commit failed in ruff")

    run_invariant(db_session, BLOCK_REASONS_NAME_A_CAUSE)

    assert _stored(db_session, ticket.id) == "lefthook: pre-commit failed in ruff"


def test_the_invariant_leaves_an_unblocked_ticket_alone(db_session: Session):
    ticket = _plain_ticket(db_session, _workspace(db_session), "cause-open-1")
    _store_raw(db_session, ticket, GATE_POINTER)

    assert list(BLOCK_REASONS_NAME_A_CAUSE.detect(db_session)) == []


def test_the_invariant_is_registered():
    assert BLOCK_REASONS_NAME_A_CAUSE in INVARIANTS
