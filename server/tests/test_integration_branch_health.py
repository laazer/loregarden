"""An integration branch that cannot take its base is found, surfaced, and survivable.

lg-durable-remote-335's tree: #560 changed `RunLogModal.tsx` on `main` after
the tree had changed it too. Nothing noticed until a chat turn on a ticket in
the tree tried to cut a worktree, and it answered "Baxter unavailable" with no
card, no block, and nothing else on record.
"""

from __future__ import annotations

import logging
import subprocess
import threading
from unittest import mock

import pytest
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    EventType,
    RunStatus,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.services import (
    github_pr_service,
    integration_branch_health,
    integration_conflict_card,
    integration_merge_agent,
)
from loregarden.services.git.git_merge_noco import MergeOutcome
from loregarden.services.github_pr_service import _refuse_tree_member, create_ticket_pull_request
from loregarden.services.integration_branch_health import check_integration_branches
from loregarden.services.integration_conflict_card import (
    RESOLVED_BY_SWEEP,
    clear_integration_conflict,
    conflict_card_title,
    report_integration_conflict,
)
from loregarden.services.integration_merge_budget import INTEGRATION_MERGE_STAGE
from loregarden.services.orchestration import ApprovalService
from loregarden.services.publish_cards import publish_card_title
from loregarden.services.target_branch import (
    IntegrationConflictError,
    TargetBranchError,
    landing_target,
    resolve_target_branch,
    subtree_root,
)
from loregarden.services.tickets.ticket_worktree import resolve_execution_root
from sqlmodel import Session, select
from tests.worktree_helpers import commit_on, git, head_branch, make_repo

BRANCH = "integration/ms"


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return make_repo(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="health", name="health", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


@pytest.fixture(autouse=True)
def _fresh_preview_cache():
    integration_branch_health._PREVIEWS.clear()
    integration_branch_health._IN_FLIGHT.clear()
    yield
    integration_branch_health._PREVIEWS.clear()
    integration_branch_health._IN_FLIGHT.clear()


def _ticket(session, workspace, external_id, *, parent=None, kind=WorkItemType.TASK):
    ticket = Ticket(
        external_id=external_id,
        workspace_id=workspace.id,
        title=external_id,
        branch=f"loregarden/{external_id}",
        parent_ticket_id=parent.id if parent else None,
        state=TicketState.IN_PROGRESS,
        work_item_type=kind,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def _without_branch(message: str, branch: str) -> str:
    """``message`` with the landing branch removed.

    The branch embeds the root's slug, so a bare substring test for the root's
    external id is satisfied by the branch name alone — it would pass for a
    refusal that never names the root. Removing the branch first makes the
    assertion about the root and nothing else.
    """
    assert branch in message
    return message.replace(branch, "")


def _initiative(session, external_id):
    """An initiative, which is cross-workspace (no `workspace_id`) and roots no
    landing tree of its own."""
    initiative = Ticket(
        external_id=external_id,
        workspace_id=None,
        title=external_id,
        branch="",
        state=TicketState.IN_PROGRESS,
        work_item_type=WorkItemType.INITIATIVE,
    )
    session.add(initiative)
    session.commit()
    session.refresh(initiative)
    return initiative


@pytest.fixture(name="tree")
def tree_fixture(session, workspace, repo):
    """A milestone `ms` with child `b`, its integration branch cut from main."""
    ms = _ticket(session, workspace, "ms", kind=WorkItemType.MILESTONE)
    child = _ticket(session, workspace, "b", parent=ms)
    assert resolve_target_branch(session, child, workspace, repo_root=repo) == BRANCH
    return ms, child


def test_a_tree_root_is_found_by_external_id_or_by_the_id_prefix_of_one_without(session, workspace):
    named = _ticket(session, workspace, "ms", kind=WorkItemType.MILESTONE)
    unnamed = _ticket(session, workspace, "", kind=WorkItemType.MILESTONE)
    shadowed = _ticket(session, workspace, "", kind=WorkItemType.MILESTONE)
    squatter = _ticket(session, workspace, shadowed.id[:8], kind=WorkItemType.MILESTONE)
    # An id prefix names a root only when it has no external id to be named by,
    # and never one some root already has as its external id.
    slugs = ["ms", unnamed.id[:8], named.id[:8], shadowed.id[:8], "no-such-root"]

    found = integration_branch_health.tree_roots(session, workspace, slugs)

    assert {slug: ticket.id for slug, ticket in found.items()} == {
        "ms": named.id,
        unnamed.id[:8]: unnamed.id,
        shadowed.id[:8]: squatter.id,
    }


def _conflict(repo):
    commit_on(repo, BRANCH, "shared.txt", "integration side\n")
    commit_on(repo, "main", "shared.txt", "main side\n")


def _no_turns(session, root):
    """Switch the merge turn off for the tree, so a conflict is a person's at once."""
    root.git_automation_json = '{"auto_resolve_conflicts": false}'
    session.add(root)
    session.commit()


def _cards(session, root, status=ApprovalStatus.PENDING):
    return list(
        session.exec(
            select(Approval).where(
                Approval.ticket_id == root.id,
                Approval.kind == ApprovalKind.HUMAN_ACTION,
                Approval.status == status,
            )
        ).all()
    )


# --- 1. detection when the base moves ---------------------------------------------


def test_the_sweep_finds_a_conflict_the_moment_main_moves(session, repo, tree):
    ms, _ = tree
    _conflict(repo)
    before = git(repo, "rev-parse", BRANCH).stdout.strip()

    report = check_integration_branches(session)

    assert [(r.branch, r.conflicted_files) for r in report] == [(BRANCH, ("shared.txt",))]
    assert _cards(session, ms) == [], "a second merge turn is still owed"
    check_integration_branches(session)
    [card] = _cards(session, ms)
    assert card.title == conflict_card_title(BRANCH, "main")
    assert "shared.txt" in card.impact
    assert git(repo, "rev-parse", BRANCH).stdout.strip() == before, "the sweep writes nothing"


def test_the_card_is_filed_once_and_closes_when_the_branch_takes_main(session, repo, tree):
    ms, _ = tree
    _conflict(repo)
    check_integration_branches(session)
    check_integration_branches(session)
    assert len(_cards(session, ms)) == 1

    # Someone resolves it: the integration side gives way.
    tree_dir = repo.parent / "resolve"
    git(repo, "worktree", "add", "-q", str(tree_dir), BRANCH)
    git(tree_dir, "merge", "-q", "-X", "theirs", "main", "-m", "resolve")

    check_integration_branches(session)

    assert _cards(session, ms) == []
    [closed] = _cards(session, ms, ApprovalStatus.APPROVED)
    assert closed.resolved_by == "automation"


def test_a_clean_tree_and_a_finished_tree_raise_nothing(session, repo, tree):
    ms, _ = tree
    commit_on(repo, "main", "other.txt", "unrelated\n")
    assert check_integration_branches(session)[0].conflicted_files == ()

    _conflict(repo)
    ms.state = TicketState.DONE
    session.add(ms)
    session.commit()
    assert check_integration_branches(session) == []
    assert _cards(session, ms) == []


def test_a_workspace_with_no_repository_is_not_checked(session, tmp_path):
    plain = tmp_path / "not-a-repo"
    plain.mkdir()
    ws = Workspace(slug="plain", name="plain", repo_path=str(plain))
    session.add(ws)
    session.commit()

    with mock.patch.object(integration_branch_health, "integration_tips") as git_call:
        assert integration_branch_health.check_workspace(session, ws) == []
    git_call.assert_not_called()


def test_a_repository_with_no_trees_reports_nothing(session, workspace, repo):
    assert integration_branch_health.check_workspace(session, workspace) == []


def test_a_base_the_repository_lacks_previews_nothing(session, workspace, repo, tree, caplog):
    _conflict(repo)
    with (
        mock.patch.object(integration_branch_health, "base_branch", return_value="no-such-base"),
        mock.patch.object(integration_branch_health, "merge_preview") as preview,
        caplog.at_level(logging.WARNING, logger=integration_branch_health.logger.name),
    ):
        assert integration_branch_health.check_workspace(session, workspace) == []
    preview.assert_not_called()
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_a_conflict_a_merge_turn_may_take_gets_a_turn_and_no_card(session, workspace, repo, tree):
    ms, _ = tree
    _conflict(repo)
    with (
        mock.patch.object(integration_branch_health, "merge_turn_refusal", return_value=""),
        mock.patch.object(integration_branch_health, "schedule_merge_turn") as schedule,
    ):
        report = integration_branch_health.check_workspace(session, workspace)

    assert [(r.branch, r.conflicted_files) for r in report] == [(BRANCH, ("shared.txt",))]
    (turn,) = schedule.call_args.args
    assert (turn.root_id, turn.branch, turn.files) == (ms.id, BRANCH, ("shared.txt",))
    assert _cards(session, ms) == []


def test_a_conflict_no_merge_turn_may_take_goes_to_a_person(session, workspace, repo, tree):
    ms, _ = tree
    _conflict(repo)
    _no_turns(session, ms)
    with mock.patch.object(integration_branch_health, "schedule_merge_turn") as schedule:
        integration_branch_health.check_workspace(session, workspace)

    schedule.assert_not_called()
    assert len(_cards(session, ms)) == 1


def test_a_preview_git_could_not_run_is_logged_and_left_out(session, workspace, repo, tree, caplog):
    ms, _ = tree
    _no_turns(session, ms)
    _conflict(repo)
    check_integration_branches(session)
    assert len(_cards(session, ms)) == 1
    integration_branch_health._PREVIEWS.clear()

    failed = MergeOutcome(ok=False, detail="git could not merge")
    with (
        mock.patch.object(integration_branch_health, "merge_preview", return_value=failed),
        caplog.at_level(logging.WARNING, logger=integration_branch_health.logger.name),
    ):
        assert integration_branch_health.check_workspace(session, workspace) == []

    assert len(_cards(session, ms)) == 1, "a failed preview closes nothing"
    assert [
        r
        for r in caplog.records
        if r.name == integration_branch_health.logger.name and r.levelno >= logging.WARNING
    ]


def test_the_sweep_closes_the_card_once_main_holds_the_branch_squashed(session, repo, tree):
    """lg-durable-remote-335: the branch's commit reached main as a squash, then
    main edited the file it added. Nothing is missing from main, so the card the
    add/add conflict filed closes without anyone touching git."""
    ms, _ = tree
    commit_on(repo, BRANCH, "transport.py", "def detach():\n    pass\n")
    commit_on(repo, "main", "transport.py", "def detach():\n    pass\n")
    commit_on(repo, "main", "transport.py", "def detach():\n    return 1\n")
    report_integration_conflict(session, ms, branch=BRANCH, base="main", files=("transport.py",))
    before = git(repo, "rev-parse", BRANCH).stdout.strip()

    assert [r.conflicted_files for r in check_integration_branches(session)] == [()]

    assert _cards(session, ms) == []
    assert git(repo, "rev-parse", BRANCH).stdout.strip() == before, "the sweep writes nothing"


def test_clearing_with_no_card_pending_closes_nothing(session, tree):
    ms, _ = tree
    with mock.patch.object(integration_conflict_card.event_bus, "publish") as publish:
        assert clear_integration_conflict(session, ms, branch=BRANCH, base="main") == 0
    publish.assert_not_called()


def test_clearing_closes_the_card_for_everyone_and_says_so(session, isolated_db, tree):
    ms, _ = tree
    _no_turns(session, ms)
    card = report_integration_conflict(
        session, ms, branch=BRANCH, base="main", files=("shared.txt",)
    )

    with mock.patch.object(integration_conflict_card.event_bus, "publish") as publish:
        assert clear_integration_conflict(session, ms, branch=BRANCH, base="main") == 1

    with Session(isolated_db) as other:
        closed = other.get(Approval, card.id)
        assert (closed.status, closed.resolved_by) == (ApprovalStatus.APPROVED, RESOLVED_BY_SWEEP)
    [call] = publish.call_args_list
    assert call.args[1] is EventType.APPROVAL_RESOLVED
    assert call.kwargs["ticket_id"] == ms.id
    assert call.kwargs["payload"] == {"approval_id": card.id, "branch": BRANCH, "base": "main"}


# --- 2 & 3. a cut that hits it files the card; chat survives, stages refuse -----------


def _run(session, workspace, ticket):
    run = AgentRun(
        run_code=f"run-{ticket.external_id}",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        agent_id="triage",
        status=RunStatus.RUNNING,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def test_a_stage_run_still_refuses_and_the_conflict_reaches_the_inbox(
    session, workspace, repo, tree
):
    ms, child = tree
    _no_turns(session, ms)
    _conflict(repo)

    with pytest.raises(IntegrationConflictError, match="shared.txt"):
        resolve_execution_root(session, _run(session, workspace, child), child, workspace)

    assert len(_cards(session, ms)) == 1


def test_a_chat_turn_runs_on_the_stale_branch_instead_of_failing(session, workspace, repo, tree):
    ms, child = tree
    _conflict(repo)
    stale_tip = git(repo, "rev-parse", BRANCH).stdout.strip()

    root = resolve_execution_root(
        session, _run(session, workspace, child), child, workspace, stale_target_ok=True
    )

    assert root != repo
    assert head_branch(root) == child.branch
    assert git(root, "merge-base", "--is-ancestor", stale_tip, "HEAD").returncode == 0
    assert _cards(session, ms) == [], "the sweep owes it a merge turn"


# --- 4. a tree member gets no PR of its own ----------------------------------------


def test_open_pr_refuses_a_ticket_that_ships_in_its_trees_pr(session, workspace, tree):
    ms, child = tree
    with pytest.raises(ValueError, match="integration/ms") as refusal:
        create_ticket_pull_request(session, child)

    # A branch name alone cannot be resolved back to a ticket
    # (`integration_branch_for` slugs a root with no external id to eight hex
    # characters), so the refusal has to name the root itself. The branch is
    # removed first because it embeds the root's slug, and an occurrence inside
    # it is not the root being named.
    assert ms.external_id in _without_branch(str(refusal.value), BRANCH)


def test_open_pr_refuses_a_grandchild_naming_its_trees_root_not_its_parent(session, workspace):
    """The refusal is keyed on the tree root, which for a grandchild is neither
    its parent nor itself — the one shape where "the root" and "the parent"
    differ for a ticket that is not a direct member. The ids here are distinct
    multi-word slugs so that neither name can match the message by accident.
    """
    root = _ticket(session, workspace, "ms-deep", kind=WorkItemType.MILESTONE)
    member = _ticket(session, workspace, "member-deep", parent=root)
    grandchild = _ticket(session, workspace, "leaf-deep", parent=member)

    with pytest.raises(ValueError) as refusal:
        _refuse_tree_member(session, grandchild, workspace)

    message = str(refusal.value)
    assert "integration/ms-deep" in message
    assert root.external_id in _without_branch(message, "integration/ms-deep")
    assert member.external_id not in message


def test_open_pr_lets_an_unroutable_landing_target_propagate(session, workspace):
    """C4: `TargetBranchError` out of the landing walk is not caught and
    re-dressed as a refusal. An initiative roots no tree, so it has no landing
    branch to report at all, and that is a different answer from "your work
    ships elsewhere"."""
    initiative = _initiative(session, "init-unroutable")

    with pytest.raises(TargetBranchError):
        _refuse_tree_member(session, initiative, workspace)


def test_a_milestone_under_an_initiative_is_its_own_root_despite_having_a_parent(
    session, workspace
):
    """`subtree_root` stops below an initiative, so a milestone under one is its
    own landing root — the base-branch case — even though `parent_ticket_id` is
    set. Only `root.id == ticket.id` tells this apart from `parent_ticket_id is
    None`; a check that used the latter would wrongly refuse this milestone a
    PR of its own."""
    initiative = _initiative(session, "init-cross")
    milestone = _ticket(
        session, workspace, "ms-under-init", parent=initiative, kind=WorkItemType.MILESTONE
    )

    # Without these two the test passes under either predicate: it would prove
    # the shape is handled, not that the shape is the divergent one.
    assert milestone.parent_ticket_id == initiative.id
    assert subtree_root(session, milestone).id == milestone.id

    _refuse_tree_member(session, milestone, workspace)


def test_the_refusal_reads_the_landing_walk_once_for_a_member_and_for_a_root(
    session, workspace, tree
):
    """One walk, which no assertion about the outcome can see.

    A body that asked twice — once for the branch, once for the root — raises
    the same message with the same two names in it, and returns silently for
    the same tickets, so every other test in this section is green for it. The
    call count is the only observable difference, so it is asserted directly.
    Both arms are counted: the early return is the arm where a second walk is
    easiest to reintroduce, because the value it returns is discarded.
    """
    # Control: the name this test patches is the one the function body reads.
    # A body calling `target_branch.landing_target` through the module would
    # leave the patch unused and the count at zero, which the asserts below
    # would read as "fewer walks", not as a test that measured nothing.
    assert github_pr_service.landing_target is landing_target

    ms, child = tree

    with mock.patch.object(github_pr_service, "landing_target", wraps=landing_target) as walk:
        with pytest.raises(ValueError):
            _refuse_tree_member(session, child, workspace)
    assert walk.call_count == 1, "a tree member's refusal walks the tree once"

    with mock.patch.object(github_pr_service, "landing_target", wraps=landing_target) as walk:
        _refuse_tree_member(session, ms, workspace)
    assert walk.call_count == 1, "the silent return for a root walks the tree once"


def test_a_refused_member_reaches_neither_git_nor_gh(session, workspace, tree):
    """The refusal comes before any side effect, which is the whole point of
    refusing: a member's branch pushed to `origin` is published whether or not
    the PR is then opened, and nothing in the refusal path undoes it. Ordering
    is invisible to the refusal's message, so the subprocess helpers are made
    to fail on contact.
    """
    _ms, child = tree

    def _forbidden(*args, **kwargs):
        raise AssertionError(f"the refusal must come first, before {args!r}")

    with (
        mock.patch.object(github_pr_service, "push_branch", _forbidden),
        mock.patch.object(github_pr_service, "run_gh", _forbidden),
    ):
        with pytest.raises(ValueError, match="integration/ms"):
            create_ticket_pull_request(session, child)


# --- 5. the sweep gives a conflict the agent's merge turn ---------------------------
#
# lg-run-durability-314, 2026-10-12: two import lines on each side of one file,
# and the card waited for a person. Only a stage dispatch ran the merge turn, and
# the conflict had already stopped every dispatch in the tree.


def _keep_both_sides(*_args, tree, **_kwargs) -> str:
    (tree / "shared.txt").write_text("integration side\nmain side\n")
    git(tree, "add", "shared.txt")
    return "Kept both sides."


def _merge_runs(session, root):
    session.expire_all()
    return list(
        session.exec(
            select(AgentRun).where(
                AgentRun.ticket_id == root.id, AgentRun.stage_key == INTEGRATION_MERGE_STAGE
            )
        ).all()
    )


def _is_ancestor(repo, ancestor, descendant) -> bool:
    try:
        git(repo, "merge-base", "--is-ancestor", ancestor, descendant)
    except subprocess.CalledProcessError as exc:
        # Exit 1 is git's "no"; anything else is a broken fixture, not an answer.
        if exc.returncode != 1:
            raise
        return False
    return True


def test_an_open_conflict_card_gets_a_merge_turn_and_closes(session, repo, tree):
    ms, _ = tree
    _conflict(repo)
    report_integration_conflict(session, ms, branch=BRANCH, base="main", files=("shared.txt",))

    with mock.patch.object(integration_merge_agent, "_run_agent", side_effect=_keep_both_sides):
        check_integration_branches(session)

    assert [run.status for run in _merge_runs(session, ms)] == [RunStatus.SUCCEEDED]
    assert _is_ancestor(repo, "main", BRANCH)
    assert _cards(session, ms) == []


def _publish_card(session, root) -> Approval:
    """The card a publish files when its cut conflicts with the base."""
    card = Approval(
        ticket_id=root.id,
        workspace_id=root.workspace_id,
        kind=ApprovalKind.HUMAN_ACTION,
        title=publish_card_title(root),
        level="high",
        impact="conflicts with main in shared.txt",
        status=ApprovalStatus.PENDING,
    )
    session.add(card)
    session.commit()
    return card


@pytest.mark.parametrize("carded", [True, False])
def test_a_turn_that_resolves_a_carded_trees_conflict_publishes_it_again(
    session, workspace, repo, tree, carded
):
    """lg-code-knowledge-273, 2026-12-10: the turn resolved the conflict its publish
    card named, and nothing published 1342's and 1354's work until the next landing."""
    ms, _ = tree
    if carded:
        _publish_card(session, ms)
    _conflict(repo)

    with (
        mock.patch.object(integration_merge_agent, "_run_agent", side_effect=_keep_both_sides),
        mock.patch.object(integration_branch_health, "schedule_tree_publish") as publish,
    ):
        check_integration_branches(session)

    assert _is_ancestor(repo, "main", BRANCH)
    expected = [mock.call(ms.id, workspace.id)] if carded else []
    assert publish.call_args_list == expected


def test_a_turn_that_leaves_the_conflict_does_not_publish(session, repo, tree):
    ms, _ = tree
    _publish_card(session, ms)
    _conflict(repo)

    with mock.patch.object(integration_branch_health, "schedule_tree_publish") as publish:
        check_integration_branches(session)  # conftest's stub turn resolves nothing

    publish.assert_not_called()


def _keep_both_sides_but_drop_the_landing(*args, tree, **kwargs) -> str:
    _keep_both_sides(*args, tree=tree, **kwargs)
    git(tree, "rm", "-q", "landed.txt")
    return "Kept both sides of shared.txt; landed.txt went with main's design."


def test_a_turn_that_deletes_a_file_only_the_branch_added_is_refused(session, repo, tree):
    """8ee19bc68 dropped lg-milestone-that-1316's six files resolving a conflict."""
    ms, _ = tree
    commit_on(repo, BRANCH, "landed.txt", "a landed ticket's work\n")
    _conflict(repo)
    before = git(repo, "rev-parse", BRANCH).stdout.strip()

    with mock.patch.object(
        integration_merge_agent, "_run_agent", side_effect=_keep_both_sides_but_drop_the_landing
    ):
        check_integration_branches(session)

    assert git(repo, "rev-parse", BRANCH).stdout.strip() == before
    [run] = _merge_runs(session, ms)
    assert run.status == RunStatus.FAILED
    assert "landed.txt" in run.stderr


def test_turns_that_do_not_resolve_it_end_in_a_card_saying_why(session, repo, tree):
    ms, _ = tree
    _conflict(repo)

    check_integration_branches(session)  # conftest's stub turn resolves nothing
    assert _cards(session, ms) == [], "one turn is left"
    check_integration_branches(session)

    assert {run.status for run in _merge_runs(session, ms)} == {RunStatus.FAILED}
    [card] = _cards(session, ms)
    assert "left conflicts unresolved in: shared.txt" in card.impact


def test_with_the_switch_off_no_turn_runs_and_the_card_says_so(session, repo, tree):
    ms, _ = tree
    ms.git_automation_json = '{"auto_resolve_conflicts": false}'
    session.add(ms)
    session.commit()
    _conflict(repo)

    check_integration_branches(session)

    assert _merge_runs(session, ms) == []
    [card] = _cards(session, ms)
    assert "auto_resolve_conflicts is off" in card.impact


def test_the_sweep_stops_at_the_attempt_budget_for_the_tip(session, repo, tree):
    ms, _ = tree
    _conflict(repo)

    for _ in range(4):
        check_integration_branches(session)

    # The default `max_conflict_resolve_attempts` is 2, per integration tip.
    assert len(_merge_runs(session, ms)) == 2
    [card] = _cards(session, ms)
    assert "2 automatic merge attempt(s)" in card.impact


def test_the_turn_runs_off_the_sweep_and_only_once_per_branch(session, repo, tree, monkeypatch):
    ms, _ = tree
    _conflict(repo)
    monkeypatch.delenv("LOREGARDEN_SYNC_RUNS")
    started, release = threading.Event(), threading.Event()

    def held_turn(*args, tree, **kwargs) -> str:
        started.set()
        assert release.wait(30), "the test never released the turn"
        return _keep_both_sides(*args, tree=tree, **kwargs)

    with mock.patch.object(integration_merge_agent, "_run_agent", side_effect=held_turn) as turn:
        check_integration_branches(session)  # returns while the turn is held
        assert started.wait(30), "the turn never started"
        check_integration_branches(session)  # the branch's turn is still in flight
        [running] = _merge_runs(session, ms)
        assert running.status == RunStatus.RUNNING
        # Not a second thread queued behind the first on the merge lock, one per tick.
        merging = [
            thread
            for thread in threading.enumerate()
            if thread.name == f"loregarden-integration-merge-{BRANCH}"
        ]
        assert len(merging) == 1

        release.set()
        merging[0].join(30)

    assert turn.call_count == 1
    assert [run.status for run in _merge_runs(session, ms)] == [RunStatus.SUCCEEDED]
    assert _is_ancestor(repo, "main", BRANCH)
    assert integration_branch_health._IN_FLIGHT == set()


def test_a_turn_that_crashes_is_recorded_on_the_card(session, repo, tree):
    ms, _ = tree
    _conflict(repo)

    with mock.patch.object(
        integration_branch_health, "merge_base_by_agent", side_effect=RuntimeError("boom")
    ):
        check_integration_branches(session)

    [card] = _cards(session, ms)
    assert "the merge turn crashed: boom" in card.impact
    assert integration_branch_health._IN_FLIGHT == set()


# --- closing the card by hand -------------------------------------------------------


def _resolve_by_merge(repo):
    tree_dir = repo.parent / "resolve"
    git(repo, "worktree", "add", "-q", str(tree_dir), BRANCH)
    git(tree_dir, "merge", "-q", "-X", "theirs", "main", "-m", "resolve")


CLOSES = {
    "approve": lambda svc, card: svc.resolve(card.id, approved=True),
    "reject": lambda svc, card: svc.resolve(card.id, approved=False),
    "ignore": lambda svc, card: svc.ignore(card.id, reason="looked at it"),
}


@pytest.mark.parametrize("close", CLOSES.values(), ids=CLOSES.keys())
def test_a_card_whose_conflict_remains_cannot_be_closed_by_hand(session, repo, tree, close):
    """lor-shared-groundwork-52's card was closed six times with the conflict still there."""
    ms, _ = tree
    _no_turns(session, ms)
    _conflict(repo)
    check_integration_branches(session)
    [card] = _cards(session, ms)

    with pytest.raises(ValueError, match="still cannot take"):
        close(ApprovalService(session), card)

    session.refresh(card)
    assert card.status is ApprovalStatus.PENDING


def test_a_card_whose_conflict_is_resolved_closes_by_hand(session, repo, tree):
    ms, _ = tree
    _no_turns(session, ms)
    _conflict(repo)
    check_integration_branches(session)
    [card] = _cards(session, ms)
    _resolve_by_merge(repo)

    ApprovalService(session).resolve(card.id, approved=True)

    session.refresh(card)
    assert card.status is ApprovalStatus.APPROVED


def test_a_card_whose_branch_was_deleted_closes_by_hand(session, repo, tree):
    """Deleting the integration branch is how a tree is abandoned on purpose."""
    ms, _ = tree
    _no_turns(session, ms)
    _conflict(repo)
    check_integration_branches(session)
    [card] = _cards(session, ms)
    git(repo, "branch", "-D", BRANCH)

    ApprovalService(session).ignore(card.id, reason="abandoned the tree")

    session.refresh(card)
    assert card.status is not ApprovalStatus.PENDING
