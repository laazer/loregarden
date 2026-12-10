"""A parent is not closed as its children's summary while its own work has landed nowhere.

lg-milestone-that-1429 ran its own stages to its gate; a review run then filed
tickets under it. Once they were closed, the rollup derived it `done` with its
31 files on no branch but its own (lg-milestone-that-2604).
"""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest
from loregarden.models.domain import (
    AgentRun,
    BlockKind,
    OrchestrationDriver,
    OrchestrationRun,
    OrchestrationRunStatus,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.stage_types import StageType
from loregarden.services.acceptance_criteria import serialize_criteria
from loregarden.services.closed_sources import parents_closed_without_their_work
from loregarden.services.criterion_ledger import settle_met
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.subtree_auto_run import finalize_aggregator_ticket
from loregarden.services.target_branch import resolve_target_branch
from loregarden.services.tickets.ticket_rollup import (
    OWN_WORK_NOTE,
    reconcile_all_parents,
    reconcile_ancestors,
    reconcile_parent,
)
from loregarden.services.workflow_service import resolve_ticket_stages
from loregarden.services.workflow_state import parse_stage_map, set_stage_status
from sqlmodel import Session
from tests.worktree_helpers import commit_on, git, make_repo, make_tree_ticket


@pytest.fixture(name="session")
def session_fixture(client, isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return make_repo(tmp_path)


@pytest.fixture(name="family")
def family_fixture(session, repo) -> tuple[Ticket, Ticket, str]:
    """A capability with a commit of its own on its branch and one closed child under it."""
    workspace = Workspace(slug="own-work", name="own-work", repo_path=str(repo))
    session.add(workspace)
    session.commit()
    milestone = make_tree_ticket(session, workspace, "lg-own-1", kind=WorkItemType.MILESTONE)
    source = make_tree_ticket(
        session, workspace, "lg-own-2", parent=milestone, kind=WorkItemType.CAPABILITY
    )
    child = make_tree_ticket(session, workspace, "lg-own-3", parent=source)
    child.state = TicketState.WONT_DO
    session.add(child)
    session.commit()
    target = resolve_target_branch(session, source, workspace, repo_root=repo)
    git(repo, "branch", source.branch, target)
    commit_on(repo, source.branch, "server/loregarden/own.py", "its own work\n")
    return source, child, target


def _assert_held_open(source: Ticket) -> None:
    assert source.state is TicketState.BLOCKED
    assert source.block_kind is BlockKind.HUMAN_ACTION
    assert source.blocking_issues.startswith(OWN_WORK_NOTE)
    assert source.branch in source.blocking_issues


def _rollup(session: Session, source: Ticket, child: Ticket) -> None:
    reconcile_parent(session, source)
    session.commit()


def _boot_sweep(session: Session, source: Ticket, child: Ticket) -> None:
    reconcile_all_parents(session)


def _child_moved(session: Session, source: Ticket, child: Ticket) -> None:
    reconcile_ancestors(session, child)


def _aggregator_finalise(session: Session, source: Ticket, child: Ticket) -> None:
    finalize_aggregator_ticket(session, OrchestrationService(session), source)


CLOSING_PATHS: dict[str, Callable[[Session, Ticket, Ticket], None]] = {
    "rollup": _rollup,
    "boot sweep": _boot_sweep,
    "a child moved": _child_moved,
    "aggregator finalise": _aggregator_finalise,
}


@pytest.mark.parametrize("close", CLOSING_PATHS.values(), ids=CLOSING_PATHS.keys())
def test_no_closing_path_closes_a_parent_over_its_own_unlanded_work(session, family, close):
    source, child, _ = family
    close(session, source, child)
    session.refresh(source)
    _assert_held_open(source)


def test_once_its_branch_lands_the_rollup_closes_it_and_clears_its_note(session, repo, family):
    source, _, target = family
    reconcile_parent(session, source)
    _assert_held_open(source)

    tree = repo.parent / "tmp-land"
    git(repo, "worktree", "add", "-q", str(tree), target)
    git(tree, "merge", "-q", "--no-ff", "-m", "land", source.branch)
    git(repo, "worktree", "remove", "--force", str(tree))

    assert reconcile_parent(session, source) is True
    assert source.state is TicketState.DONE
    assert (source.block_kind, source.blocking_issues) == (None, "")


def test_a_parent_with_nothing_of_its_own_closes_as_before(session, repo, family):
    source, _, target = family
    git(repo, "branch", "-f", source.branch, target)
    assert reconcile_parent(session, source) is True
    assert source.state is TicketState.DONE


def test_a_block_its_own_run_recorded_keeps_its_kind_and_words(session, family):
    source, _, _ = family
    source.state = TicketState.BLOCKED
    source.block_kind = BlockKind.HARNESS
    source.blocking_issues = "The gate could not get capacity."
    session.add(source)
    session.commit()

    reconcile_parent(session, source)
    assert source.state is TicketState.BLOCKED
    assert (source.block_kind, source.blocking_issues) == (
        BlockKind.HARNESS,
        "The gate could not get capacity.",
    )


def test_a_parent_already_closed_is_reported_not_reopened(session, family):
    source, _, _ = family
    source.state = TicketState.DONE
    session.add(source)
    session.add(
        AgentRun(
            run_code="run_own",
            ticket_id=source.id,
            workspace_id=source.workspace_id,
            agent_id="backend_implementer",
            status=RunStatus.SUCCEEDED,
            changed_paths_json=json.dumps(["server/loregarden/own.py"]),
        )
    )
    session.commit()

    reconcile_parent(session, source)
    assert source.state is TicketState.DONE
    [violation] = parents_closed_without_their_work(session)
    assert violation.subject_id == source.id
    assert source.branch in violation.detail


def test_a_closed_parent_whose_landing_is_on_record_is_not_reported(session, family):
    source, _, _ = family
    source.state = TicketState.DONE
    source.landed_sha = "0" * 40
    session.add(source)
    session.add(
        AgentRun(
            run_code="run_own",
            ticket_id=source.id,
            workspace_id=source.workspace_id,
            agent_id="backend_implementer",
            status=RunStatus.SUCCEEDED,
            changed_paths_json=json.dumps(["server/loregarden/own.py"]),
        )
    )
    session.commit()
    assert parents_closed_without_their_work(session) == []


#: Loregarden TDD V3's shape: its plan fans out too, before the spec.
_V3_SHAPE = json.dumps(
    [
        {"key": key, "name": key, "order": i, "agent_id": agent, "stage_type": kind}
        for i, (key, agent, kind) in enumerate(
            [
                ("triage", "ticket_scoper", "classify"),
                ("plan", "planner", "parallel"),
                ("spec", "spec", "agent"),
                ("implement", "backend_implementer", "agent"),
                ("verify", "verifier", "verify"),
                ("review", "architecture_reviewer", "parallel"),
                ("gate", "gatekeeper", "gate"),
                ("done", "", "agent"),
            ]
        )
    ]
)


def _reviewed_with_gate_pending(session: Session, source: Ticket) -> list[str]:
    """Its review lanes and verify done, its gate not run. Returns the gate keys."""
    v3 = WorkflowTemplate(slug="own-work-v3", name="own-work-v3", stages_json=_V3_SHAPE)
    session.add(v3)
    session.commit()
    workspace = session.get(Workspace, source.workspace_id)
    workspace.workflow_template_id = v3.id
    session.add(workspace)
    session.commit()
    orch = OrchestrationService(session)
    instance, _ = orch.ensure_workflow_instance(source)
    _, stages = resolve_ticket_stages(session, source)
    gates = [s.key for s in stages if s.stage_type == StageType.GATE]
    assert (
        instance is not None
        and gates
        and any(s.stage_type in (StageType.PARALLEL, StageType.VERIFY) for s in stages)
    )
    for stage in stages:
        if stage.key in ("verify", "review"):
            set_stage_status(source, instance, stages, stage.key, StageStatus.DONE)
    session.add(instance)
    session.commit()
    return gates


@pytest.mark.parametrize("close", CLOSING_PATHS.values(), ids=CLOSING_PATHS.keys())
def test_no_closing_path_retires_a_reviewed_parents_gate(session, repo, family, close):
    source, child, target = family
    git(repo, "branch", "-f", source.branch, target)  # git sees nothing of its own
    gates = _reviewed_with_gate_pending(session, source)

    close(session, source, child)

    # Not retired, and not left to a person either: its gate runs next
    # (`parent_gate_dispatch`, lg-tickets-reach-2980).
    session.refresh(source)
    assert source.state is TicketState.IN_PROGRESS
    assert (source.block_kind, source.blocking_issues) == (None, "")
    instance = OrchestrationService(session).get_workflow_instance(source.id)
    _, stages = resolve_ticket_stages(session, source)
    assert parse_stage_map(instance, stages)[gates[0]] is StageStatus.PENDING


def test_a_parent_that_only_planned_before_it_split_still_closes(session, repo, family):
    source, child, target = family
    git(repo, "branch", "-f", source.branch, target)
    _reviewed_with_gate_pending(session, source)
    orch = OrchestrationService(session)
    instance = orch.get_workflow_instance(source.id)
    _, stages = resolve_ticket_stages(session, source)
    for stage in stages:
        status = StageStatus.DONE if stage.key in ("triage", "plan") else StageStatus.PENDING
        set_stage_status(source, instance, stages, stage.key, status)
    session.add(instance)
    session.commit()

    assert reconcile_parent(session, source) is True
    assert source.state is TicketState.DONE


# --- a parent's own criteria ---------------------------------------------------
#
# lg-milestone-that-1429 was closed by the rollup on 2026-11-12 with 12 of its
# own criteria unanswered: its children resolving answered none of them, and the
# rollup never ran the check every other path to `done` runs.

_OWN_CRITERIA = ["Every block says why", "The payload names what to open next"]


def _planned_and_driven_with_criteria(session: Session, repo, source: Ticket, target: str) -> None:
    """A parent that would close (planned only, nothing of its own on its branch),
    driven since the check landed, with two criteria of its own unanswered."""
    git(repo, "branch", "-f", source.branch, target)
    _reviewed_with_gate_pending(session, source)
    instance = OrchestrationService(session).get_workflow_instance(source.id)
    _, stages = resolve_ticket_stages(session, source)
    for stage in stages:
        status = StageStatus.DONE if stage.key in ("triage", "plan") else StageStatus.PENDING
        set_stage_status(source, instance, stages, stage.key, status)
    source.acceptance_criteria_json = serialize_criteria(_OWN_CRITERIA)
    session.add_all([instance, source])
    session.add(
        OrchestrationRun(
            run_code=f"o-{source.external_id}",
            ticket_id=source.id,
            workspace_id=source.workspace_id,
            profile_slug="loregarden",
            driver=OrchestrationDriver.BUILTIN_AUTOPILOT,
            status=OrchestrationRunStatus.SUCCEEDED,
            started_at=utcnow(),
        )
    )
    session.commit()


@pytest.mark.parametrize("close", CLOSING_PATHS.values(), ids=CLOSING_PATHS.keys())
def test_no_closing_path_closes_a_parent_over_its_own_unanswered_criteria(
    session, repo, family, close
):
    source, child, target = family
    _planned_and_driven_with_criteria(session, repo, source, target)

    close(session, source, child)

    session.refresh(source)
    assert source.state is TicketState.BLOCKED
    assert source.block_kind is BlockKind.HUMAN_ACTION
    assert source.blocking_issues.startswith(f"{OWN_WORK_NOTE}2 of its own criteria")


def test_once_its_criteria_are_answered_the_rollup_closes_it(session, repo, family):
    source, _, target = family
    _planned_and_driven_with_criteria(session, repo, source, target)
    reconcile_parent(session, source)
    session.commit()
    assert source.state is TicketState.BLOCKED

    for criterion in _OWN_CRITERIA:
        settle_met(
            session,
            source,
            criterion,
            tests=["server/tests/test_x.py::test_y"],
            evidence_artifact_id=None,
            commit_sha="",
            settled_by="run:v",
            reason="r",
        )
    reconcile_parent(session, source)
    session.commit()

    assert source.state is TicketState.DONE
    assert source.blocking_issues == ""


@pytest.fixture(name="tree")
def tree_fixture(session, repo) -> tuple[Ticket, Ticket, str]:
    """A milestone rooting a tree whose integration branch holds a child's landed work."""
    workspace = Workspace(slug="own-tree", name="own-tree", repo_path=str(repo))
    session.add(workspace)
    session.commit()
    root = make_tree_ticket(session, workspace, "lg-tree-1", kind=WorkItemType.MILESTONE)
    child = make_tree_ticket(session, workspace, "lg-tree-2", parent=root)
    child.state = TicketState.DONE
    session.add(child)
    session.commit()
    branch = resolve_target_branch(session, child, workspace, repo_root=repo)
    assert branch == "integration/lg-tree-1"
    tip = commit_on(repo, branch, "server/loregarden/landed.py", "the child's work\n")
    return root, child, tip


@pytest.mark.parametrize("close", CLOSING_PATHS.values(), ids=CLOSING_PATHS.keys())
def test_no_closing_path_closes_a_root_over_its_unpublished_tree(session, tree, close):
    root, child, tip = tree
    close(session, root, child)
    session.refresh(root)
    assert root.state is TicketState.BLOCKED
    assert root.block_kind is BlockKind.HUMAN_ACTION
    assert "integration/lg-tree-1" in root.blocking_issues
    assert tip[:12] in root.blocking_issues


def test_once_its_tree_reaches_the_base_the_root_closes(session, repo, tree):
    root, _, _ = tree
    reconcile_parent(session, root)
    assert root.state is TicketState.BLOCKED

    git(repo, "merge", "-q", "--no-ff", "-m", "publish", "integration/lg-tree-1")

    assert reconcile_parent(session, root) is True
    assert root.state is TicketState.DONE


def test_a_root_whose_tip_is_published_closes(session, tree):
    root, _, tip = tree
    root.landed_branch = "integration/lg-tree-1"
    root.landed_sha = tip
    session.add(root)
    session.commit()
    assert reconcile_parent(session, root) is True
    assert root.state is TicketState.DONE


def test_a_publish_of_an_older_tip_does_not_cover_the_newer_one(session, repo, tree):
    root, _, tip = tree
    root.landed_branch = "integration/lg-tree-1"
    root.landed_sha = tip
    session.add(root)
    session.commit()
    commit_on(repo, "integration/lg-tree-1", "server/loregarden/later.py", "landed after\n")
    reconcile_parent(session, root)
    assert root.state is TicketState.BLOCKED


def test_a_root_already_closed_over_its_tree_is_reported(session, tree):
    """No run of the root recorded a path, and it is still reported: the work is its tree's."""
    root, _, _ = tree
    root.state = TicketState.DONE
    session.add(root)
    session.commit()
    [violation] = parents_closed_without_their_work(session)
    assert violation.subject_id == root.id
    assert "integration/lg-tree-1" in violation.detail
