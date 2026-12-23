"""Two siblings planning the same files are ordered when the second plans, and neither parks."""

from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents.executors.pre_dispatch_checks import park_unless_fit_to_run
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    ArtifactKind,
    DomainEvent,
    EventType,
    OrchestratorDecision,
    RunStatus,
    Ticket,
    TicketDependency,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.path_claim_enums import (
    ClaimOutcome,
    PathClaimSource,
    StageParkReason,
)
from loregarden.services.dependency_hold import DependencyHold, refuse_held_dispatch
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.overlap_order_invariant import (
    remove_unfounded_overlap_orders,
    unfounded_overlap_orders,
)
from loregarden.services.path_claims import declare_paths
from loregarden.services.preflight_ledger import PreflightLedger
from loregarden.services.sibling_overlap_order import (
    ORDER_CREATED_BY,
    order_after_overlapping_siblings,
    order_on_claim,
    unordered_overlaps,
)
from loregarden.services.sibling_overlap_resolution import SiblingOverlapPark
from loregarden.services.tickets.ticket_dependencies import TicketDependencyService
from loregarden.services.worktree_snapshot import read_tree
from loregarden.testing.factories import make_artifact, make_ticket
from sqlmodel import Session, select
from tests.worktree_helpers import make_repo

LAND = "server/loregarden/services/land_ticket.py"


@pytest.fixture(name="siblings")
def siblings_fixture(db_session: Session):
    """Two in-progress siblings under one milestone, neither planned yet."""
    seeded = db_session.exec(select(Ticket)).first()
    milestone = make_ticket(
        db_session,
        workspace_id=seeded.workspace_id,
        external_id="ms-order",
        work_item_type=WorkItemType.MILESTONE,
    )
    first, second = (
        make_ticket(
            db_session,
            workspace_id=seeded.workspace_id,
            external_id=f"sib-order-{n}",
            parent_ticket_id=milestone.id,
            state=TicketState.IN_PROGRESS,
        )
        for n in (1, 2)
    )
    return first, second


def _plan(session: Session, ticket: Ticket, files: list[str]) -> None:
    OrchestrationCallbackService(session).attach_artifact(
        ticket,
        kind=ArtifactKind.PLAN,
        title="Plan",
        content={
            "approach": "x",
            "modules_touched": files,
            "premises_checked": [{"claim": "x", "checked": "x.py:1", "holds": True}],
        },
    )


def _edges(session: Session) -> set[tuple[str, str, str]]:
    return {
        (row.ticket_id, row.depends_on_ticket_id, row.created_by)
        for row in session.exec(select(TicketDependency)).all()
    }


def _parks(session: Session) -> list[Approval]:
    return list(session.exec(select(Approval).where(Approval.kind == ApprovalKind.STAGE_PARK)))


def _ordering_reasons(session: Session, ticket: Ticket) -> list[str]:
    rows = session.exec(
        select(DomainEvent).where(
            DomainEvent.ticket_id == ticket.id,
            DomainEvent.type == EventType.ORCHESTRATOR_DECISION,
        )
    ).all()
    payloads = [json.loads(row.payload_json) for row in rows]
    return [
        p["reason"]
        for p in payloads
        if p["decision"] == OrchestratorDecision.ORDERED_AFTER_OVERLAPPING_SIBLING.value
    ]


def _dispatch(session: Session, ticket: Ticket, repo: Path) -> AgentRun | None:
    orch = OrchestrationService(session)
    orch.ensure_workflow_instance(ticket)
    _instance, stages = orch._resolve_stages(ticket)
    ticket.workflow_stage_key = stages[0].key
    session.add(ticket)
    session.commit()
    run = AgentRun(
        run_code=f"r-{ticket.external_id}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="backend_implementer",
        stage_key=stages[0].key,
        status=RunStatus.RUNNING,
    )
    session.add(run)
    session.commit()
    workspace = session.get(Workspace, ticket.workspace_id)
    workspace.repo_path = str(repo)
    session.add(workspace)
    session.commit()
    return park_unless_fit_to_run(
        session,
        orch,
        run,
        ticket,
        workspace,
        repo_root=repo,
        before=read_tree(repo),
        ledger=PreflightLedger(),
    )


def test_planning_two_overlapping_siblings_orders_them_and_parks_neither(
    db_session, siblings, tmp_path
):
    """AC: the second to plan waits for the first, at plan time; no stage parks."""
    first, second = siblings

    _plan(db_session, first, [LAND, "server/a.py"])
    assert _edges(db_session) == set()  # nothing else claims these files yet

    _plan(db_session, second, [f"{LAND} — the landing path"])

    assert _edges(db_session) == {(second.id, first.id, ORDER_CREATED_BY)}
    [reason] = _ordering_reasons(db_session, second)
    assert first.external_id in reason and LAND in reason

    # The one ahead passes the pre-dispatch checks; the one behind is held by
    # the dependency hold every dispatch path asks first, not parked.
    assert _dispatch(db_session, first, make_repo(tmp_path)) is None
    with pytest.raises(DependencyHold):
        refuse_held_dispatch(db_session, second, stage_key="plan")
    assert _parks(db_session) == []
    assert _edges(db_session) == {(second.id, first.id, ORDER_CREATED_BY)}


def test_a_ticket_whose_branch_changes_nothing_here_is_never_ordered_on_its_plan(
    db_session, siblings
):
    """A `no_diff_reason` ticket's plan names files elsewhere or what it leaves
    alone; read as claims, "server/loregarden/ — UNTOUCHED" held
    lg-carry-product-887 behind every sibling touching server code."""
    first, second = siblings
    _plan(db_session, first, [LAND])
    second.no_diff_reason = "The deliverable is another repository; this branch changes nothing."
    db_session.add(second)
    db_session.commit()

    _plan(db_session, second, ["tinkercg/AGENTS.md — NEW", "server/loregarden/ — UNTOUCHED"])

    assert unordered_overlaps(db_session, second).overlaps == ()
    assert unordered_overlaps(db_session, first).overlaps == ()
    assert _edges(db_session) == set()
    refuse_held_dispatch(db_session, second, stage_key="plan")


def test_a_sibling_in_the_backlog_is_not_ordered_ahead(db_session, siblings):
    """It claims nothing in flight; it is ordered when it plans, behind this one."""
    first, second = siblings
    first.state = TicketState.BACKLOG
    db_session.add(first)
    db_session.commit()
    _plan(db_session, first, [LAND])

    _plan(db_session, second, [LAND])

    assert _edges(db_session) == set()


def test_a_ticket_that_has_written_is_not_ordered(db_session, siblings):
    """Ordering helps only before the first write."""
    first, second = siblings
    _plan(db_session, first, [LAND])
    db_session.add(
        AgentRun(
            run_code="wrote",
            ticket_id=second.id,
            workspace_id=second.workspace_id,
            agent_id="backend_implementer",
            stage_key="implement",
            changed_paths_json=json.dumps(["server/elsewhere.py"]),
            changed_paths_recorded_at=utcnow(),
        )
    )
    db_session.commit()

    _plan(db_session, second, [LAND])

    assert _edges(db_session) == set()


def test_a_pair_already_ordered_the_other_way_gets_no_edge(db_session, siblings):
    """The reverse edge would close a loop; the pair is ordered already, so none is tried."""
    first, second = siblings
    TicketDependencyService(db_session).add_dependency(first.id, second.id)
    _plan(db_session, first, [LAND])

    _plan(db_session, second, [LAND])

    read = unordered_overlaps(db_session, second)
    assert read.overlaps == ()
    assert read.outcome is ClaimOutcome.EMPTY, "already ordered is nothing to do, not unknown"
    assert _edges(db_session) == {(first.id, second.id, "")}


def test_a_loop_raced_in_after_the_check_is_left_ordered_the_other_way(db_session, siblings):
    """A concurrent claim linked the reverse edge first: no edge, no refusal, so no park."""
    first, second = siblings
    for ticket in (first, second):
        # The factory, not attach_artifact, so planning orders nothing yet.
        make_artifact(
            db_session,
            ticket_id=ticket.id,
            kind=ArtifactKind.PLAN,
            title="Plan",
            content={"approach": "x", "modules_touched": [LAND]},
        )
    seen = unordered_overlaps(db_session, second)
    assert [o.sibling.id for o in seen.overlaps] == [first.id]
    TicketDependencyService(db_session).add_dependency(first.id, second.id)

    with mock.patch(
        "loregarden.services.sibling_overlap_order.unordered_overlaps", return_value=seen
    ):
        ordering = order_after_overlapping_siblings(db_session, second, stage_key="plan")

    assert ordering.ordered == () and ordering.refused == ()
    assert _edges(db_session) == {(first.id, second.id, "")}


def test_a_failing_order_at_plan_time_keeps_the_plan_and_logs(db_session, siblings, caplog):
    """The plan is the write; the dispatch check orders again, so a failure must not undo it."""
    first, second = siblings
    _plan(db_session, first, [LAND])

    with mock.patch(
        "loregarden.services.sibling_overlap_order.order_after_overlapping_siblings",
        side_effect=RuntimeError("boom"),
    ):
        _plan(db_session, second, [LAND])

    assert [o.sibling.id for o in unordered_overlaps(db_session, second).overlaps] == [first.id]
    assert any(r.levelname == "ERROR" and r.exc_info for r in caplog.records)


def test_an_ordering_edge_a_no_diff_ticket_got_from_its_plan_is_found_and_removed(
    db_session, siblings
):
    """The 887 shape: an edge linked before the guard, on prose its plan wrote."""
    first, second = siblings
    _plan(db_session, first, [LAND])
    TicketDependencyService(db_session).add_dependency(
        second.id, first.id, created_by=ORDER_CREATED_BY
    )
    second.no_diff_reason = "The deliverable is another repository."
    db_session.add(second)
    db_session.commit()

    [violation] = unfounded_overlap_orders(db_session)
    assert violation.ticket_id == second.id
    assert remove_unfounded_overlap_orders(db_session, [violation]) == 1
    assert _edges(db_session) == set()


def test_an_ordering_edge_a_no_diff_ticket_earned_by_writing_is_kept(db_session, siblings):
    first, second = siblings
    _plan(db_session, first, [LAND])
    TicketDependencyService(db_session).add_dependency(
        second.id, first.id, created_by=ORDER_CREATED_BY
    )
    second.no_diff_reason = "The deliverable is another repository."
    db_session.add(second)
    db_session.add(
        AgentRun(
            run_code="run-wrote",
            ticket_id=second.id,
            workspace_id=second.workspace_id,
            agent_id="backend_implementer",
            stage_key="implement",
            status=RunStatus.SUCCEEDED,
            changed_paths_json=json.dumps([LAND]),
            changed_paths_recorded_at=utcnow(),
        )
    )
    db_session.commit()

    assert unfounded_overlap_orders(db_session) == []


# ===========================================================================
# R4.2 — nothing to order is not the same as could not tell
#
# The one regression that would stall the queue. `unordered_overlaps` returns
# nothing when the ticket has already written, when every overlap is already
# ordered, and when one was answered "run anyway". Mapping any of those to
# UNAVAILABLE parks every dispatch after a ticket's first run.
# ===========================================================================


def test_a_ticket_that_has_already_written_is_nothing_to_order_not_an_unknown(db_session, siblings):
    """R4.2. `PathClaimSource.OBSERVED` in our own claims ends the ordering
    question by policy: ordering helps only before the first write. EMPTY, so
    the dispatch proceeds. UNAVAILABLE here parks every post-write stage in the
    control plane, and the symptom does not name its cause."""
    first, second = siblings
    _plan(db_session, first, [LAND])
    db_session.add(
        AgentRun(
            run_code="wrote-r42",
            ticket_id=second.id,
            workspace_id=second.workspace_id,
            agent_id="backend_implementer",
            stage_key="implement",
            changed_paths_json=json.dumps([LAND]),
            changed_paths_recorded_at=utcnow(),
        )
    )
    db_session.commit()

    read = unordered_overlaps(db_session, second)
    ordering = order_after_overlapping_siblings(db_session, second, stage_key="implement")

    assert PathClaimSource.OBSERVED in read.ours.claims.values()
    assert read.overlaps == ()
    assert read.outcome is ClaimOutcome.EMPTY
    assert ordering.outcome is ClaimOutcome.EMPTY
    assert ordering.ordered == () and ordering.refused == ()


def test_every_overlap_already_ordered_is_nothing_to_order_not_an_unknown(db_session, siblings):
    """R4.2. The second time a stage dispatches, the edge is already there."""
    first, second = siblings
    _plan(db_session, first, [LAND])
    _plan(db_session, second, [LAND])
    assert _edges(db_session) == {(second.id, first.id, ORDER_CREATED_BY)}

    ordering = order_after_overlapping_siblings(db_session, second, stage_key="implement")

    assert ordering.outcome is ClaimOutcome.EMPTY
    assert ordering.ordered == () and ordering.refused == ()


def test_an_overlap_answered_run_anyway_is_nothing_to_order_not_an_unknown(db_session, siblings):
    """R4.2. A person already answered this pair; re-parking it would make the
    waiver mean nothing and the stage unreachable."""
    first, second = siblings
    _plan(db_session, first, [LAND])
    for ticket in (first, second):
        make_artifact(
            db_session,
            ticket_id=ticket.id,
            kind=ArtifactKind.PLAN,
            title="Plan",
            content={"approach": "x", "modules_touched": [LAND]},
        )
    approval = Approval(
        ticket_id=second.id,
        workspace_id=second.workspace_id,
        kind=ApprovalKind.STAGE_PARK,
        tool_name=StageParkReason.SIBLING_OVERLAP.value,
        status=ApprovalStatus.APPROVED,
        title="overlap",
        tool_input_json=SiblingOverlapPark(
            sibling_ids=[first.id], sibling_external_ids=[first.external_id]
        ).model_dump_json(),
    )
    db_session.add(approval)
    db_session.commit()

    read = unordered_overlaps(db_session, second)

    assert read.overlaps == ()
    assert read.outcome is ClaimOutcome.EMPTY


def test_a_read_that_could_not_run_is_carried_through_to_the_ordering(db_session, siblings):
    """R4, and the reason `OverlapOrdering` needs the outcome at all:
    `pre_dispatch_checks` never calls `sibling_overlaps`, it reads
    `OverlapOrdering`, so without this field R5 cannot be implemented."""
    first, second = siblings
    _plan(db_session, first, [LAND])
    make_artifact(
        db_session,
        ticket_id=second.id,
        kind=ArtifactKind.PLAN,
        title="Plan",
        content={"approach": "x"},  # names no file: 99 of the 123 live cases
    )

    ordering = order_after_overlapping_siblings(db_session, second, stage_key="implement")

    assert ordering.outcome is ClaimOutcome.UNAVAILABLE
    assert dict(ordering.drops)
    assert ordering.ordered == ()


def test_order_on_claim_reports_unavailable_rather_than_an_empty_ordering(db_session, siblings):
    """R12. The one `except Exception` this change KEEPS: it runs after a
    committed claim and must not undo it. What changes is that it stops
    reporting success — its `silent-ok:` reason now cites R5's park, which is
    the first time that reason is true. Criterion 12 is what makes the swallow
    observable instead of silent."""
    first, second = siblings
    _plan(db_session, first, [LAND])
    declare_paths(db_session, second, [LAND], reason="about to edit the landing path", run_id=None)

    with mock.patch(
        "loregarden.services.sibling_overlap_order.order_after_overlapping_siblings",
        side_effect=RuntimeError("boom"),
    ):
        ordering = order_on_claim(db_session, second)

    assert ordering.outcome is ClaimOutcome.UNAVAILABLE
    assert dict(ordering.drops)
    assert ordering.ordered == () and ordering.refused == ()


def test_order_on_claim_reports_empty_when_there_was_simply_nothing_to_order(db_session, siblings):
    """R4.2 at the claim site. The same regression, one caller along: a claim
    that orders nothing because nothing overlaps must not read as a failure."""
    _first, second = siblings
    declare_paths(
        db_session,
        second,
        ["server/loregarden/services/nobody_else.py"],
        reason="about to add a module nobody else names",
        run_id=None,
    )

    ordering = order_on_claim(db_session, second)

    assert ordering.outcome is ClaimOutcome.EMPTY
    assert dict(ordering.drops) == {}
    assert ordering.ordered == ()


# ===========================================================================
# A fifth consumer the plan and the spec both omit: the invariant that PRUNES
#
# `overlap_order_invariant._unfounded` reads `sibling_overlaps` and
# `remove_unfounded_overlap_orders` then DELETES the dependency edge. That is
# serena's `safe_delete_symbol` shape on this exact seam: a destructive action
# taken from an empty result that cannot say whether it is a zero or a failure.
# The ticket's AC4 — "a delete, a prune or a lane-independence claim requires
# Found-and-empty, never Unavailable" — reaches it even though no module list
# names it.
# ===========================================================================


def test_an_unavailable_read_prunes_no_ordering_edge(db_session, siblings):
    """An edge is removed only on a trustworthy zero. With the read UNAVAILABLE
    the edge stands: deleting it un-orders two siblings that are about to write
    the same file, and nothing afterwards says the check never ran."""
    first, second = siblings
    _plan(db_session, first, [LAND])
    TicketDependencyService(db_session).add_dependency(
        second.id, first.id, created_by=ORDER_CREATED_BY
    )
    second.no_diff_reason = "The deliverable is another repository."
    db_session.add(second)
    db_session.commit()

    with mock.patch(
        "loregarden.services.path_claims.subtree_root", side_effect=RuntimeError("no root")
    ):
        violations = unfounded_overlap_orders(db_session)

    assert violations == []
    assert _edges(db_session) == {(second.id, first.id, ORDER_CREATED_BY)}


def test_a_trustworthy_zero_still_prunes_the_unfounded_edge(db_session, siblings):
    """The other half, so the guard above cannot be satisfied by refusing to
    prune at all: an EMPTY read keeps today's behaviour."""
    first, second = siblings
    _plan(db_session, first, [LAND])
    TicketDependencyService(db_session).add_dependency(
        second.id, first.id, created_by=ORDER_CREATED_BY
    )
    second.no_diff_reason = "The deliverable is another repository."
    db_session.add(second)
    db_session.commit()

    [violation] = unfounded_overlap_orders(db_session)

    assert violation.ticket_id == second.id
    assert remove_unfounded_overlap_orders(db_session, [violation]) == 1
    assert _edges(db_session) == set()
