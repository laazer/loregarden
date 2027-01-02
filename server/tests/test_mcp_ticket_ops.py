"""The operator moves the triage rail can now make itself.

Baxter could always describe these; it could not do them, so every one of them
ended as a list of clicks for the operator. Each test pins the behaviour that
made the operation worth a tool rather than a note in the reply.
"""

from __future__ import annotations

import json

import pytest
from loregarden.mcp.tools import execute_tool, normalize_tool_arguments, tool_names
from loregarden.models.domain import (
    StageStatus,
    Ticket,
    TicketDependency,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.schemas import UpdateTicketRequest
from loregarden.services.acceptance_criteria import load_criteria
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.stages.stage_retry_budget import (
    count_stage_dispatches,
    record_stage_dispatch,
)
from loregarden.services.tickets.ticket_dependencies import REPARENT_ONTO_PREREQUISITE_REFUSED
from loregarden.services.tickets.ticket_relations import TicketRelationService
from loregarden.services.tickets.ticket_service import TicketService
from loregarden.testing.factories import DEFAULT_CRITERIA
from sqlmodel import select
from tests.history_helpers import decision_payloads
from tests.worktree_helpers import make_tree_ticket


def _call(session, name: str, args: dict) -> dict:
    return json.loads(execute_tool(session, name, normalize_tool_arguments(name, args)))


def _workspace(session, slug: str) -> Workspace:
    return session.exec(select(Workspace).where(Workspace.slug == slug)).first()


def _task(session) -> Ticket:
    ws = _workspace(session, "loregarden")
    return session.exec(
        select(Ticket).where(
            Ticket.workspace_id == ws.id,
            Ticket.work_item_type == WorkItemType.TASK,
        )
    ).first()


def _new_subtree(session, title: str) -> tuple[Ticket, Ticket]:
    """A (capability, task) pair under a fresh milestone → feature chain.

    The hierarchy rules are strict — only a milestone may be parentless, and a
    feature holds capabilities rather than tasks — so a test that needs a real
    subtree builds the whole chain rather than two loose rows.
    """
    svc = TicketService(session)
    milestone = svc.create_ticket(
        workspace_slug="loregarden",
        title=f"{title} — milestone",
        work_item_type=WorkItemType.MILESTONE,
    )
    feature = svc.create_ticket(
        workspace_slug="loregarden",
        title=f"{title} — feature",
        work_item_type=WorkItemType.FEATURE,
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=milestone.id,
    )
    capability = svc.create_ticket(
        workspace_slug="loregarden",
        title=title,
        work_item_type=WorkItemType.CAPABILITY,
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=feature.id,
    )
    task = svc.create_ticket(
        workspace_slug="loregarden",
        title=f"{title} — task",
        work_item_type=WorkItemType.TASK,
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=capability.id,
    )
    return capability, task


@pytest.fixture
def other_workspace(db_session) -> Workspace:
    existing = _workspace(db_session, "elsewhere")
    if existing:
        return existing
    workspace = Workspace(slug="elsewhere", name="Elsewhere", repo_path="/tmp/elsewhere")
    db_session.add(workspace)
    db_session.commit()
    db_session.refresh(workspace)
    return workspace


# --- registration ------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "loregarden_move_ticket_workspace",
        "loregarden_set_ticket_workflow",
        "loregarden_requeue_ticket",
        "loregarden_supersede_ticket",
    ],
)
def test_tools_are_registered(name: str):
    assert name in tool_names()


def test_ops_tools_are_denied_to_orchestrated_agents(db_session):
    """A pipeline stage must not rehome or unblock the ticket it is running.

    A stage that could clear its own retry budget would defeat the circuit
    breaker that stopped it.
    """
    ticket = _task(db_session)
    with pytest.raises(ValueError, match="not available"):
        execute_tool(
            db_session,
            "loregarden_requeue_ticket",
            {"ticket_id": ticket.id, "reason": "because"},
            orchestrated=True,
        )


# --- move between workspaces -------------------------------------------------


def test_move_takes_the_subtree_with_it(db_session, other_workspace):
    parent, child = _new_subtree(db_session, "Parent that moves")

    result = _call(
        db_session,
        "loregarden_move_ticket_workspace",
        {"ticket_id": parent.id, "workspace_slug": "elsewhere", "detach_parent": True},
    )

    assert result["workspace_slug"] == "elsewhere"
    assert {item["id"] for item in result["moved"]} == {parent.id, child.id}
    db_session.refresh(parent)
    db_session.refresh(child)
    assert parent.workspace_id == other_workspace.id
    assert child.workspace_id == other_workspace.id


def test_move_refuses_to_strand_a_cross_workspace_parent(db_session, other_workspace):
    """The corruption this tool exists to fix is not one it may create."""
    parent, child = _new_subtree(db_session, "Parent that stays")

    with pytest.raises(ValueError, match="has a parent in the workspace it is leaving"):
        _call(
            db_session,
            "loregarden_move_ticket_workspace",
            {"ticket_id": child.id, "workspace_slug": "elsewhere"},
        )

    db_session.refresh(child)
    assert child.workspace_id == parent.workspace_id


def test_move_detaches_when_told_to(db_session, other_workspace):
    parent, child = _new_subtree(db_session, "Parent left behind")

    _call(
        db_session,
        "loregarden_move_ticket_workspace",
        {"ticket_id": child.id, "workspace_slug": "elsewhere", "detach_parent": True},
    )

    db_session.refresh(child)
    assert child.workspace_id == other_workspace.id
    # None, not "": the column references tickets.id, so a detached ticket has
    # no parent rather than a parent whose id is the empty string.
    assert child.parent_ticket_id is None


def _feature_in(session, workspace: Workspace, external_id: str) -> Ticket:
    milestone = make_tree_ticket(
        session, workspace, f"{external_id}-m", kind=WorkItemType.MILESTONE
    )
    return make_tree_ticket(
        session, workspace, external_id, parent=milestone, kind=WorkItemType.FEATURE
    )


def test_move_reparents_under_a_ticket_in_the_destination(db_session, other_workspace):
    capability, task = _new_subtree(db_session, "Capability that moves")
    new_parent = _feature_in(db_session, other_workspace, "els-feature-1")
    old_ids = {capability.id: capability.external_id, task.id: task.external_id}
    old_revisions = {capability.id: capability.revision, task.id: task.revision}

    _call(
        db_session,
        "loregarden_move_ticket_workspace",
        {
            "ticket_id": capability.id,
            "workspace_slug": "elsewhere",
            "new_parent_ticket_id": new_parent.external_id,
        },
    )
    # The move is committed: nothing is left for a rollback to undo.
    db_session.rollback()

    for item in (capability, task):
        db_session.refresh(item)
        assert item.workspace_id == other_workspace.id
        assert item.revision == old_revisions[item.id] + 1
        assert item.last_updated_by == "triage"
        assert item.legacy_external_id == old_ids[item.id]
        assert item.external_id != old_ids[item.id]
    assert capability.parent_ticket_id == new_parent.id
    assert task.parent_ticket_id == capability.id


def test_move_refuses_a_new_parent_outside_the_destination(db_session, other_workspace):
    capability, _task_row = _new_subtree(db_session, "Capability with a wrong parent")
    stays_home = _feature_in(db_session, _workspace(db_session, "loregarden"), "lg-feature-home-1")
    parent_before = capability.parent_ticket_id

    with pytest.raises(ValueError, match="is not in workspace 'elsewhere'"):
        _call(
            db_session,
            "loregarden_move_ticket_workspace",
            {
                "ticket_id": capability.id,
                "workspace_slug": "elsewhere",
                "new_parent_ticket_id": stays_home.id,
            },
        )

    db_session.refresh(capability)
    assert capability.workspace_id == stays_home.workspace_id
    assert capability.parent_ticket_id == parent_before


def test_move_refuses_a_new_parent_the_subtree_waits_for(db_session, other_workspace):
    capability, task = _new_subtree(db_session, "Capability that waits on its new parent")
    new_parent = _feature_in(db_session, other_workspace, "els-feature-2")
    db_session.add(TicketDependency(ticket_id=task.id, depends_on_ticket_id=new_parent.id))
    db_session.commit()

    with pytest.raises(ValueError, match=REPARENT_ONTO_PREREQUISITE_REFUSED):
        _call(
            db_session,
            "loregarden_move_ticket_workspace",
            {
                "ticket_id": capability.id,
                "workspace_slug": "elsewhere",
                "new_parent_ticket_id": new_parent.id,
            },
        )

    db_session.refresh(capability)
    assert capability.workspace_id != other_workspace.id


def test_move_of_a_top_level_ticket_needs_no_detach(db_session, other_workspace):
    capability, _task_row = _new_subtree(db_session, "Subtree under a milestone")
    feature = db_session.get(Ticket, capability.parent_ticket_id)
    milestone = db_session.get(Ticket, feature.parent_ticket_id)

    _call(
        db_session,
        "loregarden_move_ticket_workspace",
        {"ticket_id": milestone.id, "workspace_slug": "elsewhere"},
    )

    db_session.refresh(milestone)
    assert milestone.workspace_id == other_workspace.id
    assert milestone.parent_ticket_id is None


def test_move_refuses_the_workspace_the_ticket_is_in(db_session):
    task = _task(db_session)
    revision = task.revision

    with pytest.raises(ValueError, match="already in workspace 'loregarden'"):
        _call(
            db_session,
            "loregarden_move_ticket_workspace",
            {"ticket_id": task.id, "workspace_slug": "loregarden", "detach_parent": True},
        )

    db_session.refresh(task)
    assert task.revision == revision


def test_move_rejects_an_unknown_workspace(db_session):
    with pytest.raises(ValueError, match="Unknown workspace"):
        _call(
            db_session,
            "loregarden_move_ticket_workspace",
            {"ticket_id": _task(db_session).id, "workspace_slug": "no-such-repo"},
        )


# --- workflow and stage assignment -------------------------------------------


def test_set_workflow_moves_the_current_stage(db_session):
    ticket = _task(db_session)
    stages = json.loads(
        execute_tool(
            db_session,
            "loregarden_get_ticket",
            {"ticket_id": ticket.id},
        )
    )["stages"]
    target = stages[1]["key"]

    result = _call(
        db_session,
        "loregarden_set_ticket_workflow",
        {"ticket_id": ticket.id, "stage_key": target},
    )

    assert result["workflow_stage_key"] == target


def test_set_workflow_rejects_a_status_without_a_stage(db_session):
    with pytest.raises(ValueError, match="stage_status was given without stage_key"):
        _call(
            db_session,
            "loregarden_set_ticket_workflow",
            {"ticket_id": _task(db_session).id, "stage_status": "pending"},
        )


def test_set_workflow_refuses_a_call_that_changes_nothing(db_session):
    with pytest.raises(ValueError, match="Nothing to change"):
        _call(
            db_session,
            "loregarden_set_ticket_workflow",
            {"ticket_id": _task(db_session).id},
        )


# --- requeue -----------------------------------------------------------------


def test_requeue_clears_the_block_and_restores_the_dispatch_budget(db_session):
    """The exact shape ticket 8028 was left in: blocked, budget spent."""
    ticket = _task(db_session)
    stage_key = ticket.workflow_stage_key
    for _ in range(5):
        record_stage_dispatch(db_session, ticket.id, stage_key)
    ticket.state = TicketState.BLOCKED
    ticket.blocking_issues = (
        f"Stage {stage_key!r} reached its retry budget of 5 dispatches "
        "without the workflow advancing past it."
    )
    db_session.add(ticket)
    db_session.commit()

    result = _call(
        db_session,
        "loregarden_requeue_ticket",
        {
            "ticket_id": ticket.id,
            "reason": "The gate flagged a file this ticket never touched.",
        },
    )

    assert result["blocking_issues"] == ""
    assert result["state"] != TicketState.BLOCKED.value
    assert count_stage_dispatches(db_session, ticket.id, stage_key) == 0


def test_requeue_records_why_the_budget_was_reset(db_session):
    """A counter that persists across runs must not be cleared anonymously."""
    from loregarden.models.domain import Artifact

    ticket = _task(db_session)
    _call(
        db_session,
        "loregarden_requeue_ticket",
        {"ticket_id": ticket.id, "reason": "Dependency landed on main."},
    )

    notes = db_session.exec(
        select(Artifact).where(
            Artifact.ticket_id == ticket.id,
            Artifact.kind == "context",
        )
    ).all()
    assert any("Dependency landed on main." in (note.content_json or "") for note in notes)


def test_requeue_puts_its_reason_and_actor_on_the_history_rail(db_session):
    """The reason was an artifact the history rail never read, so a block that a
    requeue cleared looked like it had cleared itself (lg-milestone-that-916)."""
    ticket = _task(db_session)
    _call(
        db_session,
        "loregarden_requeue_ticket",
        {"ticket_id": ticket.id, "reason": "Dependency landed on main."},
    )

    requeues = [p for p in decision_payloads(db_session, ticket.id) if p["decision"] == "requeued"]
    assert len(requeues) == 1
    assert requeues[0]["reason"] == "Dependency landed on main."
    assert requeues[0]["actor"] == "mcp"


def test_requeue_does_not_pin_the_ticket_state(db_session):
    """A requeue clears a block; it does not decide where the ticket ends up.

    `state` is required by `update_ticket_manual`'s state edit, and naming one
    there sets `state_locked` — an operator saying "I decided this". A requeue
    is not that decision: the states it offers are `backlog` and `in_progress`,
    neither of which is anywhere a ticket ends.
    """
    ticket = _task(db_session)

    _call(
        db_session,
        "loregarden_requeue_ticket",
        {
            "ticket_id": ticket.id,
            "reason": "The dependency landed.",
            "state": "in_progress",
        },
    )

    db_session.refresh(ticket)
    assert ticket.state == TicketState.IN_PROGRESS
    assert ticket.state_locked is False


def test_a_requeued_ticket_can_still_finish(db_session):
    """The trap: every required stage resolved, and the state stuck anyway.

    `derive` refuses a `state_locked` ticket, so a requeue that pinned the
    state left the workflow unable to settle it. The ticket reached the `done`
    stage and stayed `in_progress` — the first requeued ticket to get that far
    was the one that found it.
    """
    ticket = _task(db_session)
    _call(
        db_session,
        "loregarden_requeue_ticket",
        {"ticket_id": ticket.id, "reason": "The dependency landed."},
    )

    orch = OrchestrationService(db_session)
    instance, stages = orch._resolve_stages(ticket)
    assert instance and stages, "the seeded task carries a workflow"

    orch.update_ticket_manual(
        ticket,
        UpdateTicketRequest(stage_updates={stage.key: StageStatus.DONE for stage in stages}),
    )

    db_session.refresh(ticket)
    assert ticket.state == TicketState.DONE


def test_requeue_demands_a_reason(db_session):
    with pytest.raises(ValueError, match="reason is required"):
        _call(
            db_session,
            "loregarden_requeue_ticket",
            {"ticket_id": _task(db_session).id, "reason": "   "},
        )


# --- supersede ---------------------------------------------------------------


def test_supersede_creates_the_replacement_and_closes_the_original(db_session):
    original = _new_subtree(db_session, "Ticket built on a wrong premise")[1]

    result = _call(
        db_session,
        "loregarden_supersede_ticket",
        {
            "ticket_id": original.id,
            "title": "Ticket that says what we meant",
            "description": "The corrected framing.",
            "acceptance_criteria": ["The replacement carries its own criteria."],
            "reason": "The premise was wrong, not incomplete.",
        },
    )

    replacement = db_session.get(Ticket, result["replacement"]["id"])
    assert replacement is not None
    assert replacement.title == "Ticket that says what we meant"
    assert replacement.workspace_id == original.workspace_id
    assert replacement.work_item_type == original.work_item_type
    assert load_criteria(replacement.acceptance_criteria_json) == [
        "The replacement carries its own criteria."
    ]

    db_session.refresh(original)
    assert original.state == TicketState.WONT_DO
    assert replacement.external_id in original.blocking_issues
    assert "The premise was wrong" in original.blocking_issues


def test_supersede_relates_the_two_so_the_trail_survives(db_session):
    original = _new_subtree(db_session, "Original with runs attached")[1]

    result = _call(
        db_session,
        "loregarden_supersede_ticket",
        {
            "ticket_id": original.id,
            "title": "Successor",
            "acceptance_criteria": ["It works."],
            "reason": "Rewritten.",
        },
    )

    related = TicketRelationService(db_session).related(original.id)
    assert result["replacement"]["id"] in related


def test_supersede_keeps_the_replacement_under_the_same_parent(db_session):
    parent, _child = _new_subtree(db_session, "Owning capability")
    original = TicketService(db_session).create_ticket(
        workspace_slug="loregarden",
        title="Child to replace",
        work_item_type=WorkItemType.TASK,
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=parent.id,
    )

    result = _call(
        db_session,
        "loregarden_supersede_ticket",
        {
            "ticket_id": original.id,
            "title": "Better child",
            "acceptance_criteria": ["It works."],
            "reason": "Rescoped.",
        },
    )

    replacement = db_session.get(Ticket, result["replacement"]["id"])
    assert replacement.parent_ticket_id == parent.id


def test_supersede_demands_a_reason(db_session):
    with pytest.raises(ValueError, match="reason is required"):
        _call(
            db_session,
            "loregarden_supersede_ticket",
            {"ticket_id": _task(db_session).id, "title": "Successor", "reason": ""},
        )


def test_stage_status_enum_is_offered_whole(db_session):
    """The tool advertises the real vocabulary, not a hand-copied subset."""
    from loregarden.mcp.tools import TOOL_DEFINITIONS

    schema = next(
        tool["inputSchema"]
        for tool in TOOL_DEFINITIONS
        if tool["name"] == "loregarden_set_ticket_workflow"
    )
    assert set(schema["properties"]["stage_status"]["enum"]) == {
        status.value for status in StageStatus
    }


# --- requeue says what it did (lg-workflow-integrity-694) ---------------------


def test_requeue_says_that_nothing_is_scheduled(db_session):
    """A requeue makes a stage eligible to run; it does not run it.

    It mints no orchestration and enqueues no dispatch. That is defensible -
    clearing a breaker is usually the prelude to a human decision, and
    dispatching would spend an agent run on that decision's behalf - but it was
    invisible, and "requeued" reads as "it will run again". A recovery was lost
    to the difference: the reporting agent requeued a ticket and waited for it
    to move.
    """
    ticket = _task(db_session)
    result = _call(
        db_session,
        "loregarden_requeue_ticket",
        {"ticket_id": ticket.id, "reason": "Cleared to try a different approach."},
    )

    assert result["requeued"]["scheduled"] is False
    assert "does not dispatch" in result["requeued"]["note"]
    assert result["requeued"]["start_with"] == "loregarden_start_orchestration"


def test_the_claim_matches_reality(db_session):
    """The assertion that keeps the note honest.

    `scheduled` is read back from the same tables a dispatcher consults, so it
    cannot drift out of agreement with the code that makes it true. Hardcoding
    "nothing is scheduled" would pass this test's sibling above forever, even
    after somebody taught requeue to dispatch.
    """
    ticket = _task(db_session)
    result = _call(
        db_session,
        "loregarden_requeue_ticket",
        {"ticket_id": ticket.id, "reason": "Checking the claim."},
    )

    assert result["active_orchestration"] is None, "nothing was dispatched"
    assert result["requeued"]["scheduled"] is False, "and the response says so"


def test_requeue_reports_a_live_run_rather_than_denying_it(db_session):
    """The other branch, which proves `scheduled` is derived and not a constant.

    A ticket that already has something running against it gets a different
    answer from the same code path.
    """
    from loregarden.models.domain import AgentRun, RunStatus

    ticket = _task(db_session)
    db_session.add(
        AgentRun(
            run_code="run_live_694",
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            agent_id="backend_implementer",
            stage_key=ticket.workflow_stage_key,
            status=RunStatus.RUNNING,
        )
    )
    db_session.commit()

    result = _call(
        db_session,
        "loregarden_requeue_ticket",
        {"ticket_id": ticket.id, "reason": "Something is already working."},
    )

    assert result["requeued"]["scheduled"] is True
    assert "start_with" not in result["requeued"]


def test_an_operator_talking_about_the_ticket_is_not_something_that_will_run_it(db_session):
    """The triage turn that made a requeue lie about being picked up.

    A ticket triage run is in-flight against the ticket, so the broad
    ``find_active_run`` saw it and `scheduled` came back true — "something is
    already running against this ticket; it will be picked up". Nothing was.
    Baxter runs no stage and completes none, so the stage stayed pending with no
    dispatcher behind it, and the response withheld the one useful next step by
    dropping `start_with`.

    The trigger is the common case, not an edge: an operator requeues a ticket
    while looking at it in triage, which means a triage run is in-flight almost
    every time a human does this by hand.
    """
    from loregarden.models.domain import AgentRun, RunStatus
    from loregarden.services.runs.run_concurrency import TRIAGE_STAGE_KEY

    ticket = _task(db_session)
    db_session.add(
        AgentRun(
            run_code="run_triage_talk",
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            agent_id="triage",
            stage_key=TRIAGE_STAGE_KEY,
            status=RunStatus.RUNNING,
        )
    )
    db_session.commit()

    result = _call(
        db_session,
        "loregarden_requeue_ticket",
        {"ticket_id": ticket.id, "reason": "Requeued from the triage channel."},
    )

    assert result["requeued"]["scheduled"] is False, "a conversation is not a dispatcher"
    assert "does not dispatch" in result["requeued"]["note"]
    assert result["requeued"]["start_with"] == "loregarden_start_orchestration"


def test_a_triage_run_still_blocks_a_concurrent_start(db_session):
    """The half of the old behaviour that was right, kept.

    Narrowing the requeue's question must not narrow the concurrency guard.
    A triage turn holds a live CLI against the workspace checkout, which is not
    worktree-isolated on the default path, so ``find_active_run`` must keep
    counting it — otherwise an orchestration starts on top of an operator's
    session and they fight over the same working tree.
    """
    from loregarden.models.domain import AgentRun, RunStatus
    from loregarden.services.runs.run_concurrency import (
        TRIAGE_STAGE_KEY,
        find_active_run,
        find_active_stage_run,
    )

    ticket = _task(db_session)
    db_session.add(
        AgentRun(
            run_code="run_triage_guard",
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            agent_id="triage",
            stage_key=TRIAGE_STAGE_KEY,
            status=RunStatus.RUNNING,
        )
    )
    db_session.commit()

    assert find_active_run(db_session, ticket.id) is not None, "still guards the checkout"
    assert find_active_stage_run(db_session, ticket.id) is None, "but will not advance a stage"


def test_requeue_to_another_stage_still_reconciles_a_pinned_ticket(db_session):
    """The second route through the same invariant #351 established.

    Requeuing a stage other than the current one moves the cursor with a
    *second* `update_ticket_manual` call, and that call names no `auto_state` of
    its own — so on the face of it a pinned ticket would take the
    `not ticket.state_locked` branch and skip reconciliation, leaving the state
    derived from where the cursor used to be.

    It does not, because the first call's `auto_state=True` clears
    `state_locked` for the whole function (`_apply_state_edit`). That is worth
    pinning rather than re-deriving: the two calls disagree in their arguments
    and agree only through a side effect one of them has on the other, so
    anything that reorders them, splits them, or drops the flag from the first
    breaks this silently.
    """
    ticket = _task(db_session)
    ticket.state_locked = True
    db_session.add(ticket)
    db_session.commit()

    stages = _call(db_session, "loregarden_get_ticket", {"ticket_id": ticket.id})["stages"]
    elsewhere = next(s["key"] for s in stages if s["key"] != ticket.workflow_stage_key)

    _call(
        db_session,
        "loregarden_requeue_ticket",
        {"ticket_id": ticket.id, "stage_key": elsewhere, "reason": "Operator moved it on."},
    )

    db_session.refresh(ticket)
    assert ticket.workflow_stage_key == elsewhere, "the cursor must move"
    assert ticket.state_locked is False, (
        "the pin must be released, or the workflow can never settle this ticket"
    )
