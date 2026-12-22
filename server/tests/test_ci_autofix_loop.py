"""The CI auto-fix loop: observe a PR's checks, reopen a done ticket, settle the attempt.

`_trigger_implementer_agent` used to log "Would trigger…" at INFO and leave
every attempt `running` forever, and no CI result had ever been recorded,
because the only input was a webhook GitHub cannot deliver to localhost. These
tests drive `CIService.observe` with what `gh pr list` reports, against a real
repository and a real workflow, and check what the operator would see: the
result row, the attempt history, the ticket's state, and the decision on its
history rail.
"""

from __future__ import annotations

import json
import logging
import subprocess
from unittest import mock

import pytest
from loregarden.agents.registry import REPAIR_AGENT_ID
from loregarden.config import settings
from loregarden.models.domain import (
    AutoFixStatus,
    CIRunResult,
    CIStatus,
    PrListingState,
    StageStatus,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.services import ci_autofix_dispatch, ci_checks, ci_poll_scheduler, github_pr_listing
from loregarden.services import ci_service as ci_service_module
from loregarden.services import publish_tree as publish_tree_module
from loregarden.services.ci_checks import OpenPullRequest, rollup
from loregarden.services.ci_poll_scheduler import poll_workspace
from loregarden.services.ci_service import AutoFixRefusal, CIService, _reachable_branches
from loregarden.services.git import git_automation
from loregarden.services.git.git_merge_noco import squash_onto
from loregarden.services.github_pr_listing import PR_PAGE_SIZE, GitHubReadError
from loregarden.services.publish_ref import publish_ref_for
from loregarden.services.tickets.ticket_pull_request import GhCheck
from loregarden.services.workflow_service import resolve_ticket_stages, workflow_instance_for
from loregarden.services.workflow_state import set_stage_status
from sqlalchemy import event
from sqlmodel import Session, select
from tests.history_helpers import decision_kinds
from tests.worktree_helpers import (
    at_terminal_stage,
    commit_on,
    git,
    make_repo,
    make_ticket,
    make_tree_ticket,
)

JOB_URL = "https://github.com/o/r/actions/runs/11/job/22"
FAILING = {
    "name": "server-tests",
    "status": "COMPLETED",
    "conclusion": "FAILURE",
    "detailsUrl": JOB_URL,
}
PASSING = {"name": "server-tests", "status": "COMPLETED", "conclusion": "SUCCESS"}
RUNNING = {"name": "server-tests", "status": "IN_PROGRESS", "conclusion": ""}
LOG = "FAILED tests/test_x.py::test_y - assert 1 == 2\n"


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return make_repo(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="ci", name="ci", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


@pytest.fixture(name="done_ticket")
def done_ticket_fixture(session, workspace, repo):
    """A finished top-level ticket whose published branch has one commit.

    Built here so a broken setup is an ERROR rather than a passing assertion.
    """
    ticket = make_ticket(session, workspace, external_id="lg-ci-1", title="Ship it")
    git(repo, "branch", ticket.branch, "main")
    commit_on(repo, ticket.branch, "feature.txt", "v1\n")
    at_terminal_stage(session, ticket)
    instance = workflow_instance_for(session, ticket.id)
    _, stages = resolve_ticket_stages(session, ticket)
    set_stage_status(ticket, instance, stages, "done", StageStatus.DONE)
    session.add(ticket)
    session.add(instance)
    session.commit()
    session.refresh(ticket)
    assert ticket.state is TicketState.DONE, "fixture: the ticket must start done"
    return ticket


@pytest.fixture(name="gh_logs", autouse=True)
def gh_logs_fixture():
    """`gh run view --log-failed` answers with a pytest failure."""
    done = subprocess.CompletedProcess(["gh"], 0, stdout=LOG, stderr="")
    with mock.patch.object(github_pr_listing, "run_gh", return_value=done) as run_gh:
        yield run_gh


@pytest.fixture(name="scheduled", autouse=True)
def scheduled_fixture():
    """Admission and scheduling stubbed: no agent runs, and no slot is held between steps."""
    with (
        mock.patch.object(
            ci_autofix_dispatch, "admit_resumes", side_effect=lambda _s, plans: ([plans[0][1]], [])
        ) as admit,
        mock.patch.object(ci_autofix_dispatch, "schedule_interrupted_resumes") as schedule,
    ):
        yield admit, schedule


def _tip(repo, branch: str) -> str:
    return git(repo, "rev-parse", branch).stdout.strip()


def _node(branch: str, sha: str, *checks: dict, number: int = 7) -> dict:
    """One open PR as GitHub's GraphQL listing returns it."""
    rollup_ = {"contexts": {"nodes": list(checks)}} if checks else None
    return {
        "number": number,
        "url": f"https://github.com/o/r/pull/{number}",
        "headRefName": branch,
        "headRefOid": sha,
        "commits": {"nodes": [{"commit": {"statusCheckRollup": rollup_}}]},
    }


def _pr(branch: str, sha: str, *checks: dict) -> OpenPullRequest:
    return OpenPullRequest.model_validate(_node(branch, sha, *checks))


def _listing(nodes: list[dict], *, has_next_page: bool) -> subprocess.CompletedProcess:
    """`gh api graphql --paginate --slurp` answering with one page."""
    page = {
        "data": {
            "repository": {
                "pullRequests": {
                    "totalCount": len(nodes),
                    "pageInfo": {"hasNextPage": has_next_page, "endCursor": "c"},
                    "nodes": nodes,
                }
            }
        }
    }
    return subprocess.CompletedProcess(["gh"], 0, stdout=json.dumps([page]), stderr="")


def _observe(session, ticket, workspace, pr):
    session.refresh(ticket)
    return CIService(session).observe(ticket, workspace, pr)


def _finish_fix_turn(session, ticket):
    """What the scheduled orchestration does when the repair turn passes: done again."""
    instance = workflow_instance_for(session, ticket.id)
    _, stages = resolve_ticket_stages(session, ticket)
    set_stage_status(ticket, instance, stages, "done", StageStatus.DONE)
    session.add(ticket)
    session.add(instance)
    session.commit()
    session.refresh(ticket)


# -- Reading GitHub ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("checks", "expected"),
    [
        ([], CIStatus.PENDING),
        ([FAILING, RUNNING], CIStatus.PENDING),
        ([FAILING, PASSING], CIStatus.FAILING),
        ([PASSING], CIStatus.PASSING),
        ([{"name": "x", "status": "COMPLETED", "conclusion": "SKIPPED"}], CIStatus.SKIPPED),
    ],
)
def test_rollup_settles_only_when_nothing_is_running(checks, expected):
    assert rollup([GhCheck.model_validate(c) for c in checks]) is expected


def test_a_failed_pr_listing_raises_rather_than_reading_as_no_prs(tmp_path, gh_logs):
    gh_logs.return_value = subprocess.CompletedProcess(["gh"], 1, stdout="", stderr="HTTP 401")
    with pytest.raises(GitHubReadError, match="HTTP 401"):
        ci_checks.list_open_pull_requests(tmp_path)


@pytest.mark.parametrize(
    ("has_next_page", "expected"),
    [(True, PrListingState.INCOMPLETE), (False, PrListingState.COMPLETE)],
)
def test_a_full_page_is_complete_only_when_github_says_no_page_follows(
    tmp_path, gh_logs, has_next_page, expected
):
    nodes = [_node(f"b{n}", f"sha{n}", PASSING, number=n) for n in range(PR_PAGE_SIZE)]
    gh_logs.return_value = _listing(nodes, has_next_page=has_next_page)
    listing = ci_checks.list_open_pull_requests(tmp_path)
    assert len(listing.pull_requests) == PR_PAGE_SIZE
    assert listing.state is expected


def test_the_poller_lists_only_open_prs(tmp_path, gh_logs):
    gh_logs.return_value = _listing([], has_next_page=False)
    ci_checks.list_open_pull_requests(tmp_path)
    (query,) = [arg for arg in gh_logs.call_args.args[0] if arg.startswith("query=")]
    assert "pullRequests(states: OPEN," in query


def test_a_commit_nothing_has_reported_on_has_no_checks(tmp_path, gh_logs):
    gh_logs.return_value = _listing([_node("b", "sha")], has_next_page=False)
    (pr,) = ci_checks.list_open_pull_requests(tmp_path).pull_requests
    assert pr.checks == []
    assert rollup(pr.checks) is CIStatus.PENDING


def test_a_check_with_no_actions_job_is_named_not_dropped(tmp_path):
    status_check = {
        "context": "ci/jenkins",
        "state": "FAILURE",
        "targetUrl": "https://ci.example/1",
    }
    logs = ci_checks.failure_logs(tmp_path, [GhCheck.model_validate(status_check)])
    assert logs.text == ""
    assert logs.errors and "ci/jenkins" in logs.errors[0]


# -- The loop ------------------------------------------------------------------


def test_a_failing_pr_reopens_the_done_ticket_for_a_repair_turn(
    session, workspace, repo, done_ticket, scheduled
):
    branch = done_ticket.branch
    result, outcome = _observe(
        session, done_ticket, workspace, _pr(branch, _tip(repo, branch), FAILING)
    )

    assert result.status is CIStatus.FAILING
    assert "server-tests" in (result.failure_summary or "")
    assert "test_x.py::test_y" in (result.full_logs or "")
    assert outcome is not None and outcome.dispatched, outcome
    assert outcome.attempt.status is AutoFixStatus.RUNNING

    session.refresh(done_ticket)
    assert done_ticket.state is TicketState.IN_PROGRESS, "reopened: the fix is in flight"
    assert done_ticket.workflow_stage_key == "done"
    assert done_ticket.workflow_stage_status is StageStatus.PENDING
    assert done_ticket.next_agent == REPAIR_AGENT_ID
    assert "test_x.py::test_y" in done_ticket.blocking_issues, "the brief carries the log"
    assert "dispatched_ci_fix" in decision_kinds(session, done_ticket.id)
    _admit, schedule = scheduled
    (plan,) = schedule.call_args.args[0]
    assert plan.stop_at_stage_key == "done"
    assert plan.timeout_seconds == settings.ci_auto_fix_timeout


def test_a_fix_that_cannot_be_dispatched_is_recorded_refused(
    session, workspace, repo, done_ticket, isolated_db, caplog
):
    branch = done_ticket.branch
    refused = ci_autofix_dispatch.CIFixDispatch(False, "nothing could run it")
    with (
        mock.patch.object(ci_service_module, "dispatch_ci_fix", return_value=refused),
        caplog.at_level(logging.WARNING, logger=ci_service_module.logger.name),
    ):
        _, outcome = _observe(
            session, done_ticket, workspace, _pr(branch, _tip(repo, branch), FAILING)
        )

    assert outcome is not None
    assert (outcome.refusal, outcome.detail) == (
        AutoFixRefusal.DISPATCH_FAILED,
        "nothing could run it",
    )
    assert any(r.levelno >= logging.WARNING for r in caplog.records), "a refused dispatch is logged"
    with Session(isolated_db) as fresh:
        (attempt,) = CIService(fresh).attempts(done_ticket.id)
        assert attempt.status is AutoFixStatus.REFUSED
        assert attempt.result_summary == "nothing could run it"
        assert attempt.completed_at is not None


def test_a_dispatched_attempt_is_committed_running(
    session, workspace, repo, done_ticket, isolated_db
):
    branch = done_ticket.branch
    _observe(session, done_ticket, workspace, _pr(branch, _tip(repo, branch), FAILING))

    with Session(isolated_db) as fresh:
        (attempt,) = CIService(fresh).attempts(done_ticket.id)
        assert attempt.status is AutoFixStatus.RUNNING


def test_a_pr_on_the_tickets_own_branch_syncs_nothing(session, workspace, repo, done_ticket):
    branch = done_ticket.branch
    with mock.patch.object(ci_service_module, "take_integration_branch") as take:
        _, outcome = _observe(
            session, done_ticket, workspace, _pr(branch, _tip(repo, branch), FAILING)
        )

    assert outcome is not None and outcome.dispatched, outcome
    take.assert_not_called()


def test_the_same_commit_is_one_result_and_one_attempt(session, workspace, repo, done_ticket):
    pr = _pr(done_ticket.branch, _tip(repo, done_ticket.branch), FAILING)
    _observe(session, done_ticket, workspace, pr)
    _, second = _observe(session, done_ticket, workspace, pr)

    assert second is not None and second.refusal is AutoFixRefusal.ALREADY_ATTEMPTED
    rows = session.exec(select(CIRunResult).where(CIRunResult.ticket_id == done_ticket.id)).all()
    assert len(rows) == 1
    assert len(CIService(session).attempts(done_ticket.id)) == 1


def _ci_result_writes(session) -> list[str]:
    """Every statement that writes `ci_run_results` on the session's engine, from now on."""
    writes: list[str] = []

    def record(_conn, _cursor, statement, *_rest) -> None:
        if statement.lstrip().upper().startswith(("UPDATE", "INSERT")) and (
            "ci_run_results" in statement
        ):
            writes.append(statement)

    event.listen(session.get_bind(), "before_cursor_execute", record)
    return writes


def test_re_observing_an_unchanged_commit_writes_nothing(session, workspace, repo, done_ticket):
    pr = _pr(done_ticket.branch, _tip(repo, done_ticket.branch), RUNNING)
    first, _ = _observe(session, done_ticket, workspace, pr)
    stamped = first.updated_at
    writes = _ci_result_writes(session)

    again, _ = _observe(session, done_ticket, workspace, pr)

    assert writes == [], "a poll that learns nothing must not take the write lock"
    assert again.id == first.id and again.updated_at == stamped


def test_a_status_change_on_the_same_commit_is_written(session, workspace, repo, done_ticket):
    sha = _tip(repo, done_ticket.branch)
    first, _ = _observe(session, done_ticket, workspace, _pr(done_ticket.branch, sha, RUNNING))
    stamped = first.updated_at
    writes = _ci_result_writes(session)

    passed, _ = _observe(session, done_ticket, workspace, _pr(done_ticket.branch, sha, PASSING))

    assert writes, "a status change is news and is recorded"
    assert passed.status is CIStatus.PASSING and passed.updated_at > stamped


def test_a_head_pushed_back_to_an_older_commit_is_the_latest_again(
    session, workspace, repo, done_ticket
):
    branch = done_ticket.branch
    old = _tip(repo, branch)
    _observe(session, done_ticket, workspace, _pr(branch, old, RUNNING))
    new = commit_on(repo, branch, "feature.txt", "v2\n")
    _observe(session, done_ticket, workspace, _pr(branch, new, RUNNING))
    assert CIService(session).latest_result(done_ticket.id).head_sha == new

    _observe(session, done_ticket, workspace, _pr(branch, old, RUNNING))

    assert CIService(session).latest_result(done_ticket.id).head_sha == old


def test_a_passing_fix_commit_settles_the_attempt_succeeded(session, workspace, repo, done_ticket):
    branch = done_ticket.branch
    _observe(session, done_ticket, workspace, _pr(branch, _tip(repo, branch), FAILING))
    fix = commit_on(repo, branch, "feature.txt", "v2\n")
    _finish_fix_turn(session, done_ticket)

    _observe(session, done_ticket, workspace, _pr(branch, fix, RUNNING))
    (attempt,) = CIService(session).attempts(done_ticket.id)
    assert attempt.status is AutoFixStatus.RUNNING, "pending checks on the fix decide nothing"

    _observe(session, done_ticket, workspace, _pr(branch, fix, PASSING))
    session.refresh(attempt)
    assert attempt.status is AutoFixStatus.SUCCEEDED
    assert attempt.completed_at is not None


def test_a_settled_attempt_is_not_judged_again(session, workspace, repo, done_ticket):
    branch = done_ticket.branch
    _observe(session, done_ticket, workspace, _pr(branch, _tip(repo, branch), FAILING))
    fix = commit_on(repo, branch, "feature.txt", "v2\n")
    _finish_fix_turn(session, done_ticket)
    passing, _ = _observe(session, done_ticket, workspace, _pr(branch, fix, PASSING))
    (attempt,) = CIService(session).attempts(done_ticket.id)
    assert attempt.status is AutoFixStatus.SUCCEEDED
    completed_at = attempt.completed_at

    # The result that settled it, read again, would settle an open attempt;
    # a closed one is left as it was.
    settled = CIService(session).settle_attempts(
        done_ticket, passing, repo_root=repo, branch=branch
    )

    assert settled == []
    session.refresh(attempt)
    assert (attempt.status, attempt.completed_at) == (AutoFixStatus.SUCCEEDED, completed_at)


def test_a_still_failing_fix_fails_the_attempt_and_spends_the_next(
    session, workspace, repo, done_ticket
):
    branch = done_ticket.branch
    _observe(session, done_ticket, workspace, _pr(branch, _tip(repo, branch), FAILING))
    fix = commit_on(repo, branch, "feature.txt", "v2\n")
    _finish_fix_turn(session, done_ticket)

    _, outcome = _observe(session, done_ticket, workspace, _pr(branch, fix, FAILING))

    first, second = CIService(session).attempts(done_ticket.id)
    assert first.status is AutoFixStatus.FAILED
    assert outcome is not None and outcome.dispatched
    assert (second.attempt_number, second.status) == (2, AutoFixStatus.RUNNING)


def test_a_spent_budget_blocks_the_ticket_for_a_person(session, workspace, repo, done_ticket):
    branch = done_ticket.branch
    with mock.patch.object(settings, "ci_retry_limit", 1):
        _observe(session, done_ticket, workspace, _pr(branch, _tip(repo, branch), FAILING))
        fix = commit_on(repo, branch, "feature.txt", "v2\n")
        _finish_fix_turn(session, done_ticket)
        _, outcome = _observe(session, done_ticket, workspace, _pr(branch, fix, FAILING))

    assert outcome is not None and outcome.refusal is AutoFixRefusal.BUDGET_SPENT
    assert outcome.attempt is not None and outcome.attempt.status is AutoFixStatus.REFUSED
    session.refresh(done_ticket)
    assert done_ticket.state is TicketState.BLOCKED
    assert "server-tests" in done_ticket.blocking_issues, "the block names the failing check"


def test_a_fix_turn_with_no_new_commit_fails_its_attempt(session, workspace, repo, done_ticket):
    pr = _pr(done_ticket.branch, _tip(repo, done_ticket.branch), FAILING)
    _observe(session, done_ticket, workspace, pr)
    _finish_fix_turn(session, done_ticket)

    _observe(session, done_ticket, workspace, pr)

    (attempt,) = CIService(session).attempts(done_ticket.id)
    assert attempt.status is AutoFixStatus.FAILED
    assert attempt.result_summary, "a failed attempt says why"


@pytest.mark.parametrize(
    ("state", "blocking"),
    [(TicketState.BLOCKED, "Gate failed: lint\nmore detail"), (TicketState.WONT_DO, "")],
    ids=["blocked", "abandoned"],
)
def test_a_fix_turn_that_ends_blocked_or_abandoned_fails_its_attempt(
    session, workspace, repo, done_ticket, state, blocking
):
    pr = _pr(done_ticket.branch, _tip(repo, done_ticket.branch), FAILING)
    _observe(session, done_ticket, workspace, pr)
    done_ticket.state = state
    done_ticket.blocking_issues = blocking
    session.add(done_ticket)
    session.commit()

    _observe(session, done_ticket, workspace, pr)

    (attempt,) = CIService(session).attempts(done_ticket.id)
    assert attempt.status is AutoFixStatus.FAILED
    assert attempt.completed_at is not None
    if blocking:
        # The first line of the block, not the whole of it.
        assert "Gate failed: lint" in attempt.result_summary
        assert "more detail" not in attempt.result_summary


def test_a_ticket_still_in_flight_is_left_to_its_own_workflow(
    session, workspace, repo, done_ticket
):
    done_ticket.state = TicketState.IN_PROGRESS
    session.add(done_ticket)
    session.commit()

    _, outcome = _observe(
        session,
        done_ticket,
        workspace,
        _pr(done_ticket.branch, _tip(repo, done_ticket.branch), FAILING),
    )

    assert outcome is not None and outcome.refusal is AutoFixRefusal.TICKET_NOT_DONE
    assert CIService(session).attempts(done_ticket.id) == [], "an expected refusal records nothing"


def test_a_moved_pr_head_is_refused_and_recorded(session, workspace, repo, done_ticket):
    _, outcome = _observe(
        session, done_ticket, workspace, _pr(done_ticket.branch, "f" * 40, FAILING)
    )

    assert outcome is not None and outcome.refusal is AutoFixRefusal.HEAD_MOVED
    (attempt,) = CIService(session).attempts(done_ticket.id)
    assert attempt.status is AutoFixStatus.REFUSED
    session.refresh(done_ticket)
    assert done_ticket.state is TicketState.DONE, "a refusal does not reopen the ticket"


# -- A tree root: the PR is on its integration branch ---------------------------


@pytest.fixture(name="tree_root")
def tree_root_fixture(session, repo, done_ticket):
    """``done_ticket`` as a tree root that published `integration/<id>`, with a
    child's work landed there that its own branch never saw."""
    integration = f"integration/{done_ticket.external_id}"
    git(repo, "branch", integration, "main")
    commit_on(repo, integration, "child.txt", "broken\n")
    done_ticket.landed_branch = integration
    done_ticket.landed_sha = _tip(repo, integration)
    session.add(done_ticket)
    session.commit()
    session.refresh(done_ticket)
    return done_ticket, integration


def _is_ancestor(repo, ancestor: str, descendant: str) -> bool:
    return (
        subprocess.run(
            ["git", "merge-base", "--is-ancestor", ancestor, descendant], cwd=repo, check=False
        ).returncode
        == 0
    )


def _publish(session, ticket, workspace):
    """`publish_tree` as the root's landing runs it, with the push stubbed."""
    pushed = git_automation.AutomationResult(steps=[git_automation.StepResult("push", True)])
    with mock.patch.object(publish_tree_module, "publish_branch", return_value=pushed) as push:
        session.refresh(ticket)
        outcome = publish_tree_module.publish_tree(session, ticket, workspace)
    return outcome, push


def test_a_tree_root_pr_reopens_the_root_on_the_integration_work(
    session, workspace, repo, tree_root
):
    root, integration = tree_root
    failing_sha = _tip(repo, integration)

    _, outcome = _observe(session, root, workspace, _pr(integration, failing_sha, FAILING))

    assert outcome is not None and outcome.dispatched, outcome
    assert _is_ancestor(repo, failing_sha, root.branch), "the turn starts from what CI ran"
    assert _tip(repo, integration) == failing_sha, "nothing moves the PR before the fix"
    session.refresh(root)
    assert root.next_agent == REPAIR_AGENT_ID
    assert integration in root.blocking_issues, "the brief names the branch CI ran on"


def test_a_tree_root_fix_reaches_the_integration_branch_and_settles(
    session, workspace, repo, tree_root
):
    root, integration = tree_root
    _observe(session, root, workspace, _pr(integration, _tip(repo, integration), FAILING))
    fix = commit_on(repo, root.branch, "child.txt", "fixed\n")
    _finish_fix_turn(session, root)

    published, push = _publish(session, root, workspace)

    assert published.ok, published.detail
    assert _tip(repo, integration) == fix, "the fix is fast-forwarded onto the PR branch"
    assert push.call_args.args[1].branch == integration
    _observe(session, root, workspace, _pr(integration, fix, PASSING))
    (attempt,) = CIService(session).attempts(root.id)
    assert attempt.status is AutoFixStatus.SUCCEEDED


def test_a_tree_root_turn_with_no_commit_fails_its_attempt(session, workspace, repo, tree_root):
    root, integration = tree_root
    pr = _pr(integration, _tip(repo, integration), FAILING)
    _observe(session, root, workspace, pr)
    _finish_fix_turn(session, root)
    _publish(session, root, workspace)

    _observe(session, root, workspace, pr)

    (attempt,) = CIService(session).attempts(root.id)
    assert attempt.status is AutoFixStatus.FAILED
    assert _tip(repo, integration) == pr.head_sha


def _published(repo, integration: str) -> str:
    """The PR head `publish_tree` pushes: a squash of the local tip cut on main, never the tip."""
    cut = squash_onto(repo, _tip(repo, "main"), _tip(repo, integration), message="publish")
    assert cut.ok, cut.detail
    return cut.sha


def test_a_tree_root_pr_published_as_a_squash_reopens_the_root(session, workspace, repo, tree_root):
    """Every tree PR's head is `publish/<branch>`'s squash, not the local tip (#1484's era:
    3 of 4 attempts ever were refused as HEAD_MOVED for this alone)."""
    root, integration = tree_root
    head = _published(repo, integration)

    _, outcome = _observe(
        session, root, workspace, _pr(publish_ref_for(integration), head, FAILING)
    )

    assert outcome is not None and outcome.dispatched, outcome


def test_a_squash_of_an_older_tip_is_refused_and_recorded(session, workspace, repo, tree_root):
    root, integration = tree_root
    head = _published(repo, integration)
    commit_on(repo, integration, "child.txt", "newer\n")

    _, outcome = _observe(
        session, root, workspace, _pr(publish_ref_for(integration), head, FAILING)
    )

    assert outcome is not None and outcome.refusal is AutoFixRefusal.HEAD_MOVED
    (attempt,) = CIService(session).attempts(root.id)
    assert attempt.status is AutoFixStatus.REFUSED


def test_a_squash_pr_turn_with_no_commit_fails_its_attempt(session, workspace, repo, tree_root):
    root, integration = tree_root
    pr = _pr(publish_ref_for(integration), _published(repo, integration), FAILING)
    _observe(session, root, workspace, pr)
    _finish_fix_turn(session, root)

    _observe(session, root, workspace, pr)

    (attempt,) = CIService(session).attempts(root.id)
    assert attempt.status is AutoFixStatus.FAILED


def test_a_tree_root_checked_out_takes_the_integration_branch_in_its_checkout(
    session, workspace, repo, tree_root, tmp_path
):
    root, integration = tree_root
    checkout = tmp_path / "root-tree"
    git(repo, "worktree", "add", "-q", str(checkout), root.branch)

    _, outcome = _observe(
        session, root, workspace, _pr(integration, _tip(repo, integration), FAILING)
    )

    assert outcome is not None and outcome.dispatched, outcome
    assert (checkout / "child.txt").read_text() == "broken\n", "the files moved with the ref"
    assert git(checkout, "status", "--porcelain").stdout == ""


def test_a_dirty_root_checkout_is_refused_and_recorded(
    session, workspace, repo, tree_root, tmp_path
):
    root, integration = tree_root
    checkout = tmp_path / "root-tree"
    git(repo, "worktree", "add", "-q", str(checkout), root.branch)
    (checkout / "feature.txt").write_text("half-done\n")
    before = _tip(repo, root.branch)

    _, outcome = _observe(
        session, root, workspace, _pr(integration, _tip(repo, integration), FAILING)
    )

    assert outcome is not None and outcome.refusal is AutoFixRefusal.BRANCH_SYNC_FAILED
    assert "uncommitted" in outcome.detail
    (attempt,) = CIService(session).attempts(root.id)
    assert attempt.status is AutoFixStatus.REFUSED
    assert _tip(repo, root.branch) == before
    assert (checkout / "feature.txt").read_text() == "half-done\n", "nothing was discarded"
    session.refresh(root)
    assert root.state is TicketState.DONE, "a refusal does not reopen the ticket"


def test_a_root_branch_cut_from_the_base_is_not_folded_into_the_tree(
    session, workspace, repo, tree_root
):
    """A root that never took the integration branch publishes it as it was."""
    root, integration = tree_root
    tree_tip = _tip(repo, integration)
    commit_on(repo, root.branch, "root-only.txt", "x\n")
    # A new child landing, so there is something to publish.
    landed = commit_on(repo, integration, "child2.txt", "y\n")

    published, _ = _publish(session, root, workspace)

    assert published.ok, published.detail
    assert _tip(repo, integration) == landed
    assert not _is_ancestor(repo, root.branch, integration)
    assert tree_tip != landed


def test_a_pr_on_a_branch_the_ticket_cannot_reach_is_refused(session, workspace, repo, done_ticket):
    git(repo, "branch", "someone/else", done_ticket.branch)
    result, _ = _observe(
        session, done_ticket, workspace, _pr(done_ticket.branch, "e" * 40, RUNNING)
    )
    result.status = CIStatus.FAILING
    session.add(result)
    session.commit()

    outcome = CIService(session).trigger_auto_fix(
        done_ticket, result, branch="someone/else", repo_root=repo, manual=False
    )

    assert outcome.refusal is AutoFixRefusal.UNREACHABLE_BRANCH
    assert outcome.attempt is not None and outcome.attempt.status is AutoFixStatus.REFUSED


def test_a_skipped_commit_stays_skipped(session, workspace, repo, done_ticket):
    pr = _pr(done_ticket.branch, _tip(repo, done_ticket.branch), RUNNING)
    _observe(session, done_ticket, workspace, pr)
    CIService(session).skip_ci_check(done_ticket.id)

    result, outcome = _observe(
        session, done_ticket, workspace, _pr(done_ticket.branch, pr.head_sha, FAILING)
    )

    assert result.status is CIStatus.SKIPPED
    assert outcome is None


def test_ci_disabled_dispatches_nothing(session, workspace, repo, done_ticket):
    with mock.patch.object(settings, "ci_enabled", False):
        _, outcome = _observe(
            session,
            done_ticket,
            workspace,
            _pr(done_ticket.branch, _tip(repo, done_ticket.branch), FAILING),
        )
    assert outcome is not None and outcome.refusal is AutoFixRefusal.DISABLED
    session.refresh(done_ticket)
    assert done_ticket.state is TicketState.DONE


def test_old_logs_are_pruned(session, workspace, repo, done_ticket):
    from datetime import datetime, timedelta, timezone

    _observe(
        session,
        done_ticket,
        workspace,
        _pr(done_ticket.branch, _tip(repo, done_ticket.branch), FAILING),
    )
    later = datetime.now(timezone.utc) + timedelta(days=settings.ci_log_retention_days + 1)

    assert CIService(session).prune_logs(now=later) == 1
    (row,) = session.exec(select(CIRunResult)).all()
    assert row.full_logs is None
    assert row.failure_summary, "the summary outlives the log"


# -- Mapping and polling ----------------------------------------------------------


def test_a_pr_maps_only_to_the_ticket_that_publishes_its_branch(session, workspace, done_ticket):
    service = CIService(session)
    assert service.ticket_for_branch(workspace, done_ticket.branch).id == done_ticket.id
    assert service.ticket_for_branch(workspace, f"someone/{done_ticket.external_id}") is None
    assert service.ticket_for_branch(workspace, "claude/unrelated-branch") is None


def test_a_workspace_whose_prs_cannot_be_listed_reports_it(session, workspace, gh_logs):
    gh_logs.return_value = subprocess.CompletedProcess(["gh"], 1, stdout="", stderr="no auth")
    poll = poll_workspace(session, workspace)
    assert poll.errors and "no auth" in poll.errors[0]


@pytest.mark.parametrize("has_next_page", [True, False])
def test_a_full_page_observes_what_it_read_and_reports_only_a_page_left_unread(
    session, workspace, repo, done_ticket, gh_logs, has_next_page
):
    branch = done_ticket.branch
    nodes = [_node(branch, _tip(repo, branch), PASSING)] + [
        _node(f"other/{n}", f"sha{n}", PASSING, number=100 + n) for n in range(PR_PAGE_SIZE - 1)
    ]
    gh_logs.return_value = _listing(nodes, has_next_page=has_next_page)
    poll = poll_workspace(session, workspace)

    assert poll.observed == [done_ticket.external_id]
    if has_next_page:
        assert poll.errors and "more open pull requests" in poll.errors[0]
    else:
        assert poll.errors == []


def test_a_repeating_listing_failure_warns_once_not_every_tick(session, workspace, gh_logs, caplog):
    gh_logs.return_value = subprocess.CompletedProcess(["gh"], 1, stdout="", stderr="gone")
    with mock.patch.dict(ci_poll_scheduler._standing_errors, clear=True):
        polls = [poll_workspace(session, workspace) for _ in range(3)]
        for poll in polls:
            ci_poll_scheduler.report_tick_errors([poll])

    assert all(poll.errors for poll in polls), "every tick still reports the failure"
    warnings = [r for r in caplog.records if "could not list pull requests" in r.getMessage()]
    assert len(warnings) == 1


# -- The API ----------------------------------------------------------------------


def test_a_non_github_delivery_is_refused_not_dropped(client):
    res = client.post("/api/ci/webhook/any", json={"status": "failed"})
    assert res.status_code == 400


def test_a_manual_trigger_with_nothing_failing_says_why(client, session, workspace, done_ticket):
    res = client.post(f"/api/ci/trigger-auto-fix/{done_ticket.id}")
    assert res.status_code == 409
    assert res.json()["detail"]


def test_the_override_endpoint_skips_the_result_and_status_shows_it(
    client, session, workspace, repo, done_ticket
):
    pr = _pr(done_ticket.branch, _tip(repo, done_ticket.branch), RUNNING)
    _observe(session, done_ticket, workspace, pr)

    assert client.post(f"/api/ci/manual-override/{done_ticket.id}").status_code == 200

    status = client.get(f"/api/ci/status/{done_ticket.id}").json()
    assert status["ci_status"]["status"] == CIStatus.SKIPPED.value


def test_a_failing_result_the_loop_passes_over_says_why_on_the_panel(
    client, session, workspace, repo, done_ticket
):
    """An expected refusal writes no attempt, so the panel is where it is said."""
    done_ticket.state = TicketState.IN_PROGRESS
    session.add(done_ticket)
    session.commit()
    pr = _pr(done_ticket.branch, _tip(repo, done_ticket.branch), FAILING)
    _observe(session, done_ticket, workspace, pr)

    status = client.get(f"/api/ci/status/{done_ticket.id}").json()

    assert status["auto_fix_history"] == []
    assert "the ticket is in_progress" in status["auto_fix_withheld"]


def test_a_failing_result_the_next_poll_would_fix_withholds_nothing(
    session, workspace, repo, done_ticket
):
    sha = _tip(repo, done_ticket.branch)
    with mock.patch.object(settings, "ci_enabled", False):
        _observe(session, done_ticket, workspace, _pr(done_ticket.branch, sha, FAILING))

    assert CIService(session).withheld(done_ticket) is None


def test_a_ticket_with_no_ci_result_has_a_null_status_and_nothing_to_skip(client, done_ticket):
    res = client.get(f"/api/ci/status/{done_ticket.id}")
    assert (res.status_code, res.json()) == (
        200,
        {"ci_status": None, "auto_fix_history": [], "auto_fix_withheld": None},
    )

    assert client.post(f"/api/ci/manual-override/{done_ticket.id}").status_code == 404


# -- Reachable branches -------------------------------------------------------------


def test_a_tree_member_reaches_its_tree_s_integration_branch_not_its_own_name(
    session, workspace, done_ticket
):
    root = done_ticket
    child = make_tree_ticket(session, workspace, "lg-ci-1-child", parent=root)

    reachable = _reachable_branches(session, child)

    assert reachable == (child.branch, f"integration/{root.external_id}")
    assert f"integration/{child.external_id}" not in reachable


def test_a_subtree_root_s_reachable_branches_are_unchanged(session, workspace, done_ticket):
    reachable = _reachable_branches(session, done_ticket)

    assert reachable == (done_ticket.branch, f"integration/{done_ticket.external_id}")


def test_a_ticket_with_no_landing_tree_reaches_only_its_own_branch(session):
    """AC5 — when ``subtree_root`` raises, the fallback is its own branch alone.

    An initiative roots no landing tree, so ``target_branch._refuse_initiative``
    raises ``TargetBranchError``. No integration branch may appear in the result:
    a repair turn has nowhere else it could commit.
    """
    # An initiative carries no workspace_id: ck_tickets_workspace_binding holds
    # workspace_id IS NULL iff work_item_type is initiative.
    initiative = make_tree_ticket(session, None, "lg-ci-1-initiative", kind=WorkItemType.INITIATIVE)

    reachable = _reachable_branches(session, initiative)

    assert reachable == (initiative.branch,)
    assert not [branch for branch in reachable if branch.startswith("integration/")]


def test_a_grandchild_reaches_the_tree_s_root_not_its_own_parent(session, workspace, done_ticket):
    """AC6 — the root walk goes past one level.

    ``subtree_root`` walks ``parent_ticket_id`` to arbitrary depth, so a
    grandchild's integration branch is still named after the tree's root, never
    after the intermediate child it hangs from.
    """
    root = done_ticket
    child = make_tree_ticket(session, workspace, "lg-ci-1-depth-child", parent=root)
    grandchild = make_tree_ticket(session, workspace, "lg-ci-1-depth-grandchild", parent=child)

    reachable = _reachable_branches(session, grandchild)

    assert reachable == (grandchild.branch, f"integration/{root.external_id}")
    assert f"integration/{child.external_id}" not in reachable


def test_the_own_branch_is_resolved_not_read_off_the_row(session, workspace, done_ticket):
    """A member whose ``branch`` column is blank still names a branch.

    ``_reachable_branches`` resolves the first element through
    ``resolve_ticket_branch``, so a row that never had its branch written falls
    back to the derived name. Reading ``ticket.branch`` directly would hand a
    repair turn the empty string, which matches no PR head and refuses the turn
    with ``UNREACHABLE_BRANCH`` for a second spelling reason.
    """
    root = done_ticket
    child = make_tree_ticket(session, workspace, "lg-ci-1-unbranched", parent=root)
    child.branch = ""
    child.milestone = "Ship Phase"
    session.add(child)
    session.commit()
    session.refresh(child)

    reachable = _reachable_branches(session, child)

    assert reachable == (f"ship-phase/{child.external_id}", f"integration/{root.external_id}")
    assert "" not in reachable


def test_a_task_directly_under_an_initiative_reaches_only_its_own_branch(
    session, workspace, done_ticket
):
    """AC5's second named trigger: the hierarchy disallows the parent link.

    ``subtree_root`` reaches the initiative, asks the hierarchy whether a task
    may sit there, and ``_require_initiative_child`` raises
    ``TargetBranchError`` because ``VALID_HIERARCHY`` allows only milestones,
    features and bugs under an initiative. The fallback must be the own branch
    alone — not the initiative's name, which roots no landing tree.
    """
    initiative = make_tree_ticket(
        session, None, "lg-ci-1-stray-initiative", kind=WorkItemType.INITIATIVE
    )
    task = make_tree_ticket(
        session, workspace, "lg-ci-1-stray-task", parent=initiative, kind=WorkItemType.TASK
    )

    reachable = _reachable_branches(session, task)

    assert reachable == (task.branch,)
    assert not [branch for branch in reachable if branch.startswith("integration/")]


def test_the_walk_stops_below_an_initiative_it_is_allowed_under(session, workspace, done_ticket):
    """The tree's root is the milestone, never the initiative above it.

    An initiative spans workspaces and orchestrates nothing, so the walk stops
    at the highest ticket below it. A member under a milestone that is itself
    filed under an initiative must still reach ``integration/<milestone>``:
    neither the initiative's name (which would collect every milestone's work)
    nor a refusal (the tree lands perfectly well).
    """
    initiative = make_tree_ticket(
        session, None, "lg-ci-1-parent-initiative", kind=WorkItemType.INITIATIVE
    )
    milestone = make_tree_ticket(
        session,
        workspace,
        "lg-ci-1-filed-milestone",
        parent=initiative,
        kind=WorkItemType.MILESTONE,
    )
    feature = make_tree_ticket(
        session, workspace, "lg-ci-1-filed-feature", parent=milestone, kind=WorkItemType.FEATURE
    )

    reachable = _reachable_branches(session, feature)

    assert reachable == (feature.branch, f"integration/{milestone.external_id}")
    assert f"integration/{initiative.external_id}" not in reachable


def test_a_parent_cycle_does_not_hang_or_name_the_child(session, workspace, done_ticket):
    """A cycle in ``parent_ticket_id`` terminates at the higher ticket.

    ``subtree_root`` carries a ``seen`` set precisely so a corrupted hierarchy
    cannot spin forever; a repair turn blocking on a database walk would be
    indistinguishable from a hung agent. The walk must stop on the second visit
    and name the ticket it had climbed to, not the one it started from.
    """
    root = done_ticket
    child = make_tree_ticket(session, workspace, "lg-ci-1-cycle-child", parent=root)
    root.parent_ticket_id = child.id
    session.add(root)
    session.commit()
    session.refresh(root)

    reachable = _reachable_branches(session, child)

    assert reachable == (child.branch, f"integration/{root.external_id}")
    assert f"integration/{child.external_id}" not in reachable
