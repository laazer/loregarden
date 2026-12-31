"""A landing that fails is the machine's until it has no move left; only then a card.

Over the 14 days to 2026-12-26 a tree's red publish or queue entry filed 96
cards on its first failure. What a person did with one was start an agent or
press retry, which is what `landing_holds` and `landing_repairs` now do first.
"""

from __future__ import annotations

import ast
import json
from contextlib import nullcontext
from datetime import timedelta
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalStatus,
    BlockKind,
    LandingHold,
    LandingHoldAction,
    LandingHoldSource,
    MergeQueueEntry,
    MergeQueueState,
    MergeQueueStopReason,
    RunStatus,
    Ticket,
    comparable_utc,
    utcnow,
)
from loregarden.services import (
    integration_merge_agent,
    land_verification,
    landing_holds,
    landing_repairs,
    merge_queue_author_grace,
    tree_publish_scheduler,
)
from loregarden.services.base_delivery import delivery_of
from loregarden.services.capacity.host_pressure import HostReading
from loregarden.services.git import git_automation
from loregarden.services.integration_merge_budget import (
    INTEGRATION_MERGE_STAGE,
    TURNS_PER_DAY,
    turns_spent_refusal,
)
from loregarden.services.landing_repairs import settle_landing_holds
from loregarden.services.merge_queue_reports import report_stopped
from sqlmodel import Session, select
from tests.merge_queue_helpers import place
from tests.tree_publish_helpers import (
    FULL_CHAIN,
    clear_process_state,
    fake_gh,
    landed_tree,
    make_workspace,
    pending_publish_cards,
    repo_with_remote,
)
from tests.worktree_helpers import commit_on, git

SERVICES = Path(landing_holds.__file__).parent


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(autouse=True)
def _process_state():
    clear_process_state()
    yield
    clear_process_state()


@pytest.fixture(autouse=True)
def _github():
    with mock.patch.object(git_automation, "_gh", side_effect=fake_gh()):
        yield


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return repo_with_remote(tmp_path)


@pytest.fixture(name="outside")
def outside_fixture(tmp_path):
    """A file outside the repository that also turns the suite green: a ticket's record."""
    return tmp_path / "corrected"


@pytest.fixture(name="tree")
def tree_fixture(session, repo, outside):
    """A landed tree whose suite passes alone and fails on `main`'s newer commit."""
    workspace = make_workspace(session, repo, "repairs")
    suite = (
        f"sh -c 'if [ -f broken.txt ] && [ ! -f fix.txt ] && [ ! -f {outside} ]; then "
        'echo "FAILED tests/test_x.py::test_collision"; exit 1; fi\''
    )
    root, _, branch = landed_tree(
        session, workspace, repo, chain=FULL_CHAIN | {"land_verify_commands": [suite]}
    )
    return workspace, root, branch


def _collide(repo) -> None:
    commit_on(repo, "main", "broken.txt", "main's change the tree collides with\n")
    git(repo, "push", "-q", "origin", "main")


def _tip(repo, branch: str) -> str:
    return git(repo, "rev-parse", branch).stdout.strip()


def _publish(tree) -> None:
    workspace, root, _ = tree
    tree_publish_scheduler.schedule_tree_publish(root.id, workspace.id)


def _child(session, root) -> Ticket:
    return session.exec(select(Ticket).where(Ticket.parent_ticket_id == root.id)).one()


def _held(session, root) -> LandingHold | None:
    session.expire_all()
    return session.get(LandingHold, root.id)


def _make_due(session, root) -> None:
    held = _held(session, root)
    held.due_at = utcnow() - timedelta(seconds=1)
    session.add(held)
    session.commit()


def _turns(session, root) -> list[AgentRun]:
    session.expire_all()
    return list(
        session.exec(
            select(AgentRun).where(
                AgentRun.ticket_id == root.id, AgentRun.stage_key == INTEGRATION_MERGE_STAGE
            )
        ).all()
    )


def _agent(act):
    """The repair agent's turn, replaced by ``act(tree, failing)``."""

    def turn(*args, tree, failing, **kwargs) -> str:
        return act(tree, failing)

    return mock.patch.object(integration_merge_agent, "_run_agent", side_effect=turn)


def _write_the_fix(tree, failing) -> str:
    assert "test_collision" in failing, "the turn is shown what failed"
    (tree / "fix.txt").write_text("adapted\n")
    git(tree, "add", "fix.txt")
    return "Adapted the branch."


# --- repair: the code is at fault ---------------------------------------------------------


def test_a_red_publish_is_repaired_and_published_with_no_card(session, repo, tree):
    _, root, branch = tree
    _collide(repo)
    failed_at = _tip(repo, branch)

    _publish(tree)

    held = _held(session, root)
    assert (held.source, held.action, held.tip) == (
        LandingHoldSource.PUBLISH,
        LandingHoldAction.REPAIR,
        failed_at,
    )
    assert pending_publish_cards(session, root) == [], "the machine has not tried yet"
    assert (
        "an agent repairs the branch now"
        in delivery_of(session, _child(session, root)).landing_repair
    )

    with _agent(_write_the_fix):
        settle_landing_holds(session)

    assert _tip(repo, branch) != failed_at
    session.refresh(root)
    assert root.landed_sha == _tip(repo, branch), "the fixed branch was published"
    assert _held(session, root) is None
    assert pending_publish_cards(session, root) == []


def test_a_cause_corrected_outside_the_code_publishes_with_no_card(session, repo, tree, outside):
    """run_05fdca fixed a stale ticket record over MCP and still earned a card."""
    _, root, branch = tree
    _collide(repo)
    _publish(tree)

    def correct_the_record(tree, failing) -> str:
        outside.write_text("corrected\n")
        return "The record was stale; corrected it."

    with _agent(correct_the_record):
        settle_landing_holds(session)

    session.refresh(root)
    assert root.landed_sha == _tip(repo, branch)
    assert _held(session, root) is None
    assert pending_publish_cards(session, root) == []


def test_only_spent_turns_put_a_red_publish_in_front_of_a_person_with_the_agents_words(
    session, repo, tree
):
    _, root, _ = tree
    _collide(repo)
    _publish(tree)

    with _agent(lambda tree, failing: "Which side is right is a product decision."):
        settle_landing_holds(session)
        assert pending_publish_cards(session, root) == [], "one turn is left"
        settle_landing_holds(session)

    [card] = pending_publish_cards(session, root)
    assert "Which side is right is a product decision." in card.impact
    assert _held(session, root) is None
    settle_landing_holds(session)
    assert len(_turns(session, root)) == 2, "a carded tip gets no more turns"


def test_with_the_repair_turn_switched_off_the_first_red_is_carded(session, repo, tree):
    _, root, _ = tree
    chain = json.loads(root.git_automation_json)
    root.git_automation_json = json.dumps(chain | {"auto_resolve_conflicts": False})
    session.add(root)
    session.commit()
    _collide(repo)

    _publish(tree)

    [card] = pending_publish_cards(session, root)
    assert "auto_resolve_conflicts is off" in card.impact
    assert _held(session, root) is None


def test_a_conflicting_publish_is_held_with_its_paths(session, repo, tree):
    _, root, _ = tree
    commit_on(repo, "main", "c1.txt", "main's side\n")
    git(repo, "push", "-q", "origin", "main")

    _publish(tree)

    held = _held(session, root)
    assert (held.action, json.loads(held.files_json)) == (LandingHoldAction.REPAIR, ["c1.txt"])
    assert pending_publish_cards(session, root) == []


def test_a_fix_on_a_branch_that_already_holds_its_base_is_one_plain_commit(session, repo, tree):
    _, root, branch = tree
    _collide(repo)
    git(repo, "checkout", "-q", branch)
    git(repo, "merge", "-q", "-m", "take main", "main")
    git(repo, "checkout", "-q", "main")
    before = _tip(repo, branch)
    _publish(tree)
    assert _held(session, root).tip == before

    with _agent(_write_the_fix):
        settle_landing_holds(session)

    parents = git(repo, "rev-list", "--parents", "-n", "1", branch).stdout.split()[1:]
    assert parents == [before]
    assert _held(session, root) is None


def test_deleting_the_branchs_own_file_is_not_a_fix(session, repo, tree):
    _, root, branch = tree
    _collide(repo)
    git(repo, "checkout", "-q", branch)
    git(repo, "merge", "-q", "-m", "take main", "main")
    git(repo, "checkout", "-q", "main")
    before = _tip(repo, branch)
    _publish(tree)

    def delete_it(tree, failing) -> str:
        git(tree, "rm", "-q", "c1.txt")
        return "Removed it."

    with _agent(delete_it):
        settle_landing_holds(session)

    assert _tip(repo, branch) == before
    assert "c1.txt" in _turns(session, root)[0].stderr


# --- retry: nothing was judged ------------------------------------------------------------


def _breaks(session, root, command: str) -> None:
    chain = json.loads(root.git_automation_json)
    root.git_automation_json = json.dumps(chain | {"land_verify_commands": [command]})
    session.add(root)
    session.commit()


def test_a_suite_that_never_ran_is_retried_then_carded_and_still_heals(session, repo, tree):
    _, root, branch = tree
    good = json.loads(root.git_automation_json)["land_verify_commands"][0]
    _breaks(session, root, "loregarden-no-such-binary")

    _publish(tree)

    assert _held(session, root).action is LandingHoldAction.RETRY
    settle_landing_holds(session)
    assert _held(session, root).tries == 1, "not due yet"
    for _ in range(landing_holds.RETRIES_BEFORE_A_PERSON - 1):
        _make_due(session, root)
        settle_landing_holds(session)
    assert pending_publish_cards(session, root) == []
    _make_due(session, root)
    settle_landing_holds(session)
    assert len(pending_publish_cards(session, root)) == 1
    assert _turns(session, root) == [], "no agent turn is spent on a broken machine"

    _breaks(session, root, good)
    _make_due(session, root)
    settle_landing_holds(session)

    session.refresh(root)
    assert root.landed_sha == _tip(repo, branch)
    assert pending_publish_cards(session, root) == []
    assert _held(session, root) is None


def _saturated_host():
    full = HostReading(memory_available_pct=60.0, load_per_cpu=16.3, cpu_busy_fraction=1.0)
    return mock.patch.object(land_verification, "sample_host", return_value=full)


@pytest.mark.parametrize("cause", ["timeout", "busy host"])
def test_a_red_in_doubt_runs_again_and_a_second_one_is_repaired(session, repo, tree, cause):
    """blob-procedural-sdf-14's suite was cut off at 300s and got two agents, who found nothing."""
    _, root, _ = tree
    _breaks(session, root, f"sh -c 'echo half the suite; exit {124 if cause == 'timeout' else 1}'")
    host = _saturated_host() if cause == "busy host" else nullcontext()

    with host, _agent(lambda tree, failing: "Nothing to fix."):
        _publish(tree)
        assert _held(session, root).action is LandingHoldAction.RETRY
        assert "it runs again" in landing_holds.repair_note(session, root)
        assert "too busy" in landing_holds.repair_note(session, root)
        settle_landing_holds(session)
        assert _held(session, root).action is LandingHoldAction.RETRY, "not due yet"
        assert _turns(session, root) == []

        _make_due(session, root)
        settle_landing_holds(session)

    held = _held(session, root)
    assert held.action is LandingHoldAction.REPAIR
    assert "half the suite" in held.failing
    assert pending_publish_cards(session, root) == []


def test_a_red_in_doubt_that_passes_the_second_time_publishes_with_no_agent(session, repo, tree):
    _, root, branch = tree
    good = json.loads(root.git_automation_json)["land_verify_commands"][0]
    _breaks(session, root, "sh -c 'exit 124'")
    _publish(tree)

    _breaks(session, root, good)
    _make_due(session, root)
    settle_landing_holds(session)

    session.refresh(root)
    assert root.landed_sha == _tip(repo, branch)
    assert (_held(session, root), _turns(session, root)) == (None, [])


def test_a_retry_that_judged_nothing_does_not_spend_the_rerun_of_a_red_in_doubt(
    session, repo, tree
):
    _, root, _ = tree
    _breaks(session, root, "loregarden-no-such-binary")
    _publish(tree)
    _breaks(session, root, "sh -c 'exit 124'")
    _make_due(session, root)
    settle_landing_holds(session)
    assert _held(session, root).action is LandingHoldAction.RETRY


def test_a_crashed_publish_is_retried(session, repo, tree):
    _, root, branch = tree
    with mock.patch.object(
        tree_publish_scheduler, "publish_tree", side_effect=FileNotFoundError(2, "gone")
    ):
        _publish(tree)
    assert _held(session, root).action is LandingHoldAction.RETRY
    assert pending_publish_cards(session, root) == []

    _make_due(session, root)
    settle_landing_holds(session)

    session.refresh(root)
    assert root.landed_sha == _tip(repo, branch)


def test_a_repair_turn_that_keeps_crashing_reaches_a_person(session, repo, tree):
    _, root, _ = tree
    _collide(repo)
    _publish(tree)

    with mock.patch.object(landing_repairs, "merge_base_by_agent", side_effect=RuntimeError("bad")):
        for _ in range(landing_holds.RETRIES_BEFORE_A_PERSON):
            _make_due(session, root)
            settle_landing_holds(session)
        assert pending_publish_cards(session, root) == []
        _make_due(session, root)
        settle_landing_holds(session)

    [card] = pending_publish_cards(session, root)
    assert "the repair turn crashed: bad" in card.impact


def _turn_that_ended(session, workspace, root, tip: str, kind: BlockKind, number: int) -> None:
    session.add(
        AgentRun(
            run_code=f"run_ended{number}",
            ticket_id=root.id,
            workspace_id=workspace.id,
            agent_id="repair",
            stage_key=INTEGRATION_MERGE_STAGE,
            start_head_sha=tip,
            status=RunStatus.FAILED,
            failure_kind=kind,
            started_at=utcnow(),
            finished_at=utcnow(),
            stderr=f"ended {number}",
        )
    )
    session.commit()


def test_a_repair_turn_that_cannot_start_waits_out_its_backoff_with_no_card(session, repo, tree):
    workspace, root, branch = tree
    _collide(repo)
    _turn_that_ended(session, workspace, root, _tip(repo, branch), BlockKind.HARNESS, 1)

    _publish(tree)

    assert comparable_utc(_held(session, root).due_at) > utcnow()
    assert pending_publish_cards(session, root) == []


def test_spent_turns_release_the_hold_even_after_a_turn_that_could_not_start(session, repo, tree):
    """A row kept here would be acted on, refused and re-carded on every pass."""
    workspace, root, branch = tree
    _collide(repo)
    for number, kind in enumerate((BlockKind.WORK, BlockKind.WORK, BlockKind.HARNESS)):
        _turn_that_ended(session, workspace, root, _tip(repo, branch), kind, number)

    _publish(tree)

    assert len(pending_publish_cards(session, root)) == 1
    assert _held(session, root) is None


# --- what drops a hold ----------------------------------------------------------------------


def test_a_branch_that_moved_or_a_base_that_holds_the_work_drops_the_hold(session, repo, tree):
    _, root, branch = tree
    _collide(repo)
    _publish(tree)
    commit_on(repo, branch, "by-hand.txt", "a person's own fix\n")

    with _agent(lambda tree, failing: pytest.fail("no turn is owed")):
        settle_landing_holds(session)
        assert _held(session, root) is None

        _publish(tree)
        assert _held(session, root) is not None
        git(repo, "merge", "-q", "--squash", branch)
        git(repo, "commit", "-q", "-m", "merged by hand")
        settle_landing_holds(session)
    assert _held(session, root) is None


# --- the merge queue --------------------------------------------------------------------------


def _stopped(session, workspace, *, root=None, branch="", head="a" * 40, reason) -> MergeQueueEntry:
    entry = MergeQueueEntry(
        workspace_id=workspace.id,
        ticket_id=root.id if root else None,
        pr_number=900,
        head_sha=head,
        source_branch=branch,
        position=900,
    )
    return place(
        session,
        entry,
        MergeQueueState.FAILED,
        stop_reason=reason,
        detail="Server tests failed",
        log_tail="FAILED tests/test_x.py::test_collision",
    )


def _queue_cards(session) -> list[Approval]:
    session.expire_all()
    return list(
        session.exec(
            select(Approval).where(
                Approval.title == "Merge queue stopped: PR #900",
                Approval.status == ApprovalStatus.PENDING,
            )
        ).all()
    )


def test_a_trees_red_queue_entry_is_repaired_and_republished_with_no_card(session, repo, tree):
    workspace, root, branch = tree
    _collide(repo)
    head = _tip(repo, branch)
    entry = _stopped(
        session,
        workspace,
        root=root,
        branch=branch,
        head=head,
        reason=MergeQueueStopReason.CHECKS_FAILED,
    )

    assert report_stopped(session, entry, entry.stop_reason) is None
    with _agent(_write_the_fix):
        settle_landing_holds(session)

    session.refresh(root)
    assert root.landed_sha == _tip(repo, branch) != head
    assert _queue_cards(session) == []
    assert _held(session, root) is None


def test_a_queue_stop_that_judged_nothing_is_queued_again(session, repo, tree):
    workspace, root, branch = tree
    entry = _stopped(
        session,
        workspace,
        root=root,
        branch=branch,
        head=_tip(repo, branch),
        reason=MergeQueueStopReason.BASE_FETCH_FAILED,
    )

    assert report_stopped(session, entry, entry.stop_reason) is None
    _make_due(session, root)
    settle_landing_holds(session)

    session.refresh(entry)
    assert entry.state is MergeQueueState.QUEUED
    assert _queue_cards(session) == []
    _make_due(session, root)
    settle_landing_holds(session)
    assert _held(session, root).tries == 1, "a live entry keeps the count, and is left alone"


def test_a_stop_github_decided_is_still_a_persons_at_once(session, repo, tree):
    workspace, root, branch = tree
    entry = _stopped(
        session,
        workspace,
        root=root,
        branch=branch,
        head=_tip(repo, branch),
        reason=MergeQueueStopReason.MERGE_REFUSED,
    )
    assert report_stopped(session, entry, entry.stop_reason) is not None
    assert _held(session, root) is None


def test_an_authors_red_pr_is_carded_once_and_only_after_its_grace(session, repo):
    workspace = make_workspace(session, repo, "authors")
    entry = _stopped(session, workspace, reason=MergeQueueStopReason.CHECKS_FAILED)
    sweep = merge_queue_author_grace.report_unanswered_author_stops

    assert report_stopped(session, entry, entry.stop_reason) is None
    assert sweep(session) == 0

    entry.state_changed_at = utcnow() - merge_queue_author_grace.GRACE - timedelta(minutes=1)
    session.add(entry)
    session.commit()
    assert sweep(session) == 1
    assert len(_queue_cards(session)) == 1
    assert sweep(session) == 0


def test_an_author_who_queued_again_is_never_carded(session, repo):
    workspace = make_workspace(session, repo, "authors")
    entry = _stopped(session, workspace, reason=MergeQueueStopReason.CHECKS_FAILED)
    entry.state_changed_at = utcnow() - timedelta(hours=2)
    session.add(entry)
    session.add(
        MergeQueueEntry(workspace_id=workspace.id, pr_number=900, head_sha="b" * 40, position=901)
    )
    session.commit()

    assert merge_queue_author_grace.report_unanswered_author_stops(session) == 0


# --- the bound, and the rule ------------------------------------------------------------------


def test_a_tree_that_keeps_moving_and_failing_stops_at_the_daily_cap(session, repo, tree):
    workspace, root, branch = tree
    for number in range(TURNS_PER_DAY):
        session.add(
            AgentRun(
                run_code=f"run_cap{number}",
                ticket_id=root.id,
                workspace_id=workspace.id,
                agent_id="integration_merger",
                stage_key=INTEGRATION_MERGE_STAGE,
                start_head_sha=f"{number:040d}",
                started_at=utcnow(),
                failure_kind=BlockKind.HARNESS if number == 0 else None,
            )
        )
    session.commit()
    tip = _tip(repo, branch)
    assert turns_spent_refusal(session, workspace, root, branch_sha=tip) == ""

    session.exec(select(AgentRun).where(AgentRun.run_code == "run_cap0")).one().failure_kind = None
    session.commit()
    assert "in 24 hours" in turns_spent_refusal(session, workspace, root, branch_sha=tip)


#: Each writer of a landing's card, and the only functions that may call it. Every one
#: asks whether the machine is done first; a new caller has to be added here, and so read.
CARD_WRITERS = {
    "report_publish_failure": {"settle_publish_failure", "file_the_card"},
    "file_stopped_card": {"report_stopped", "file_the_card", "report_unanswered_author_stops"},
    "report_card": {"_repair"},
}


def test_no_landing_card_is_written_past_the_question_of_whether_a_person_is_needed():
    callers: dict[str, set[str]] = {name: set() for name in CARD_WRITERS}
    for path in SERVICES.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        if not any(name in source for name in CARD_WRITERS):
            continue
        for function in ast.walk(ast.parse(source)):
            if not isinstance(function, ast.FunctionDef):
                continue
            for node in ast.walk(function):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    if node.func.id in callers:
                        callers[node.func.id].add(function.name)
    assert callers == CARD_WRITERS
