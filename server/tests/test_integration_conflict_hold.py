"""A tree whose integration branch cannot take its base, with its merge turns spent, starts nothing.

2026-12-02: both merge turns on `integration/lor-shared-groundwork-52`'s tip
1ecfe56e734b were refused. lor-shared-groundwork-189 and -190 were then started
22 times in 74 minutes, each failing at the same checkout in under a second:
the lane re-ran each block, the autopilot retried it, then started the sibling.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from loregarden.models.domain import (
    AgentRun,
    AutopilotEvent,
    AutopilotUpdate,
    BlockKind,
    RepairRoute,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    Workspace,
)
from loregarden.services import integration_branch_health
from loregarden.services.branch_names import resolve_ticket_branch
from loregarden.services.initiative_autopilot import run_autopilot, set_autopilot
from loregarden.services.integration_conflict_hold import tree_conflict_hold
from loregarden.services.integration_merge_budget import INTEGRATION_MERGE_STAGE
from loregarden.services.queue_repair import resolve_repair_route
from loregarden.services.target_branch import integration_branch_for
from sqlmodel import Session, select
from tests.test_initiative_graph import (  # noqa: F401 - fixtures are used by name
    NOW,
    _initiative,
    _item,
    _milestone,
    _queued,
    queue_fixture,
)
from tests.test_integration_branch_repair import _pending_cards
from tests.worktree_helpers import commit_on, git, make_repo

#: How a stage run fails when the tree's integration branch cannot take its base,
#: as `target_branch.IntegrationConflictError` words it under the executor's prefix.
TARGET_CONFLICT = (
    "Failed to checkout branch: '{branch}' cannot take 'main': merge conflicts in shared.txt "
    "(automatic merge: 2 automatic merge attempt(s) on {tip} were refused "
    "(max_conflict_resolve_attempts=2))"
)


@pytest.fixture(autouse=True)
def _fresh_preview_cache():
    integration_branch_health._PREVIEWS.clear()
    yield
    integration_branch_health._PREVIEWS.clear()


class Tree:
    def __init__(self, repo: Path, initiative: Ticket, root: Ticket, a: Ticket, b: Ticket):
        self.repo = repo
        self.initiative = initiative
        self.root = root
        self.a = a
        self.b = b
        self.branch = integration_branch_for(root)

    def tip(self) -> str:
        return git(self.repo, "rev-parse", self.branch).stdout.strip()


@pytest.fixture(name="tree")
def tree_fixture(db_session: Session, tmp_path) -> Tree:
    """A milestone with two children, its integration branch conflicting with main."""
    template = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    repo = make_repo(tmp_path)
    workspace = Workspace(
        slug="held",
        name="Held",
        repo_path=str(repo),
        workflow_template_id=template.workflow_template_id,
    )
    db_session.add(workspace)
    db_session.commit()
    initiative = _initiative(db_session)
    root = _milestone(db_session, workspace, "M", initiative)
    tree = Tree(
        repo,
        initiative,
        root,
        _item(db_session, workspace, root, "held-a"),
        _item(db_session, workspace, root, "held-b"),
    )
    git(repo, "branch", tree.branch, "main")
    commit_on(repo, tree.branch, "shared.txt", "integration side\n")
    commit_on(repo, "main", "shared.txt", "main side\n")
    return tree


def _spend_merge_turns(session: Session, tree: Tree, count: int = 2) -> None:
    """``count`` refused merge turns on the branch's current tip, as the agent leaves them."""
    for n in range(count):
        session.add(
            AgentRun(
                run_code=f"merge-{n}",
                ticket_id=tree.root.id,
                workspace_id=tree.root.workspace_id,
                agent_id="repair",
                stage_key=INTEGRATION_MERGE_STAGE,
                status=RunStatus.FAILED,
                failure_kind=BlockKind.WORK,
                start_head_sha=tree.tip(),
            )
        )
    session.commit()


def _held_events(session: Session, ticket: Ticket, branch: str) -> list[str]:
    return [
        e.detail
        for e in session.exec(
            select(AutopilotEvent).where(AutopilotEvent.ticket_id == ticket.id)
        ).all()
        if f"`{branch}` cannot take" in e.detail
    ]


def _on(session: Session, initiative: Ticket) -> None:
    set_autopilot(session, initiative.id, AutopilotUpdate(enabled=True, max_parallel=4), actor="t")


# ---- the hold itself ---------------------------------------------------------


def test_a_conflict_a_merge_turn_may_still_take_is_not_a_hold(db_session, tree):
    """The dispatch is how the turn runs, so holding it would strand the tree."""
    assert tree_conflict_hold(db_session, tree.a) is None


def test_a_conflict_whose_merge_turns_are_spent_holds_the_tree(db_session, tree):
    _spend_merge_turns(db_session, tree)

    hold = tree_conflict_hold(db_session, tree.a)

    assert hold is not None
    assert hold.branch == tree.branch
    assert hold.files == ("shared.txt",)
    sentence = hold.sentence()
    assert "shared.txt" in sentence
    assert "loregarden_repair_integration_branch" in sentence
    assert "max_conflict_resolve_attempts=2" in sentence


def test_a_new_branch_tip_lifts_the_hold(db_session, tree):
    """A person's commit or a landing starts a fresh attempt budget on the new tip."""
    _spend_merge_turns(db_session, tree)
    commit_on(tree.repo, tree.branch, "other.txt", "a landing\n")

    assert tree_conflict_hold(db_session, tree.a) is None


def test_a_base_that_no_longer_conflicts_lifts_the_hold(db_session, tree):
    _spend_merge_turns(db_session, tree)
    commit_on(tree.repo, "main", "shared.txt", "integration side\n")

    assert tree_conflict_hold(db_session, tree.a) is None


def test_a_tree_with_no_integration_branch_yet_is_not_held(db_session, tree):
    git(tree.repo, "branch", "-D", tree.branch)

    assert tree_conflict_hold(db_session, tree.a) is None


# ---- the autopilot starts nothing in a held tree, and says so once -----------


def test_the_autopilot_starts_nothing_in_a_held_tree_and_files_one_card(db_session, tree, queue):
    lanes, _ = queue
    _spend_merge_turns(db_session, tree)
    _on(db_session, tree.initiative)

    for _ in range(3):
        run_autopilot(db_session, tree.initiative.id, now=NOW)

    assert _queued(lanes) == [], "every run in the tree would fail at its checkout"
    cards = _pending_cards(db_session, tree.root)
    assert len(cards) == 1, [c.title for c in cards]
    assert tree.branch in cards[0].title
    assert "max_conflict_resolve_attempts=2" in cards[0].impact
    for child in (tree.a, tree.b):
        assert len(_held_events(db_session, child, tree.branch)) == 1, "recorded once"


def test_the_autopilot_starts_the_tree_again_once_the_branch_moves(db_session, tree, queue):
    lanes, _ = queue
    _spend_merge_turns(db_session, tree)
    _on(db_session, tree.initiative)
    run_autopilot(db_session, tree.initiative.id, now=NOW)
    assert _queued(lanes) == []

    commit_on(tree.repo, tree.branch, "other.txt", "a person's merge\n")
    run_autopilot(db_session, tree.initiative.id, now=NOW)

    assert set(_queued(lanes)) & {tree.a.id, tree.b.id}


# ---- a block on the tree's conflict is not re-run while the tree is held -----


@pytest.fixture(name="blocked")
def blocked_fixture(db_session, tree) -> Ticket:
    """``a`` blocked on the tree's conflict, its own branch cut and fresh.

    Its own branch is what the route used to ask, and a fresh one has no
    refused turns, so the route granted a merge turn the checkout could never run.
    """
    ticket = tree.a
    git(tree.repo, "branch", resolve_ticket_branch(ticket), "main")
    ticket.state = TicketState.BLOCKED
    ticket.block_kind = BlockKind.CONFLICT
    ticket.workflow_stage_key = "plan"
    ticket.workflow_stage_status = StageStatus.BLOCKED
    ticket.blocking_issues = "Failed to checkout branch: … (Stage 'plan' hit a blocking issue)"
    db_session.add(ticket)
    db_session.add(
        AgentRun(
            run_code="plan-1",
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            agent_id="planner",
            stage_key="plan",
            status=RunStatus.FAILED,
            failure_kind=BlockKind.CONFLICT,
            stderr=TARGET_CONFLICT.format(branch=tree.branch, tip=tree.tip()[:12]),
        )
    )
    db_session.commit()
    return ticket


def test_a_block_on_a_held_tree_has_no_route(db_session, tree, blocked):
    _spend_merge_turns(db_session, tree)

    assert resolve_repair_route(db_session, blocked) is None


def test_a_block_on_the_trees_conflict_is_re_run_once_the_branch_moves(db_session, tree, blocked):
    _spend_merge_turns(db_session, tree)
    commit_on(tree.repo, tree.branch, "other.txt", "a person's merge\n")

    assert resolve_repair_route(db_session, blocked) is RepairRoute.MERGE_TURN


def test_a_block_on_the_trees_conflict_is_re_run_with_its_own_branch_never_cut(
    db_session, tree, blocked
):
    """Asking the ticket's own branch would say "cannot read the tip" and strand it."""
    git(tree.repo, "branch", "-D", resolve_ticket_branch(blocked))
    commit_on(tree.repo, "main", "shared.txt", "integration side\n")

    assert resolve_repair_route(db_session, blocked) is RepairRoute.MERGE_TURN


def test_a_conflict_origins_base_no_longer_has_lifts_the_hold_though_local_main_does(
    db_session, tree, tmp_path
):
    """The hold judges the base the refresh merges: origin's, when local main is only behind.

    Judged against a stale local main, a tree stays held for a conflict the
    landed base already resolved, which is how blobert's trees read on
    2026-12-18 with a main ten commits behind origin.
    """
    _spend_merge_turns(db_session, tree)
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tree.repo, "remote", "add", "origin", str(origin))
    git(tree.repo, "push", "-q", "origin", "main")
    git(tree.repo, "branch", "landed", "main")
    commit_on(tree.repo, "landed", "shared.txt", "integration side\n")
    git(tree.repo, "push", "-q", "origin", "landed:main")
    git(tree.repo, "branch", "-q", "-D", "landed")

    assert tree_conflict_hold(db_session, tree.a) is None
