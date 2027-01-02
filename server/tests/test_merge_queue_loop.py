"""The merge queue loop: stage, wait, land exactly the tested tree (lg-milestone-that-969).

git is real: a bare ``origin`` and a clone the workspace points at, so the
staging cut, the push and the fetch of the base all run for real. GitHub is
faked at the `QueueGitHub` seam, and its fake merges the way GitHub's squash
does — a new commit on origin's base whose tree is the head's merged onto the
base — so the tree-equality assertion is checked against git, not a stub.
"""

from __future__ import annotations

import contextlib
import json
import logging
import subprocess
from datetime import timedelta
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import (
    Approval,
    LandingHold,
    MergeQueueEntry,
    MergeQueueState,
    MergeQueueStopReason,
    MergeQueueWait,
    PullRequestState,
    Ticket,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
    utcnow,
)
from loregarden.services import merge_queue_github, merge_queue_loop
from loregarden.services.actions_jobs import ActionsJob, ActionsRun
from loregarden.services.git.git_automation import StepResult
from loregarden.services.git.git_merge_noco import MergeOutcome
from loregarden.services.github_pr_listing import GitHubReadError
from loregarden.services.merge_queue import Candidate, enqueue, retry, transition, withdraw
from loregarden.services.merge_queue_cards import queue_card_title
from loregarden.services.merge_queue_github import RequiredChecksUnavailable, StagedPullRequest
from loregarden.services.merge_queue_loop import MergeQueueLoop, MergeVerdict, merge_verdict
from loregarden.services.merge_queue_reports import (
    CHANGE_AT_FAULT,
    NOTHING_JUDGED,
    MergeQueueStopCard,
    file_stopped_card,
)
from loregarden.services.merge_queue_stop_reasons import STOP_POLICIES
from loregarden.services.pull_request_merge import MergeFailed, MergeUnanswered
from loregarden.services.tickets.ticket_pull_request import GhCheck
from sqlmodel import Session, select
from tests.repo_templates import from_template

#: The exemption for a test that is slow *by construction*: it takes the real git pair
#: (the `origin` fixture, or anything layered on it), so it launches ~57 git processes
#: driving merge-queue cycles, which is the thing under test and cannot be stubbed away.
#: The floor is ~1.2s — over the 2s stage budget for the handful that drive three or more
#: cycles, under CI's 5s ceiling for the rest. Keyed per test on that structural fact
#: rather than at module level on the file: a module-level `pytestmark` also exempted the
#: cheap tests here and every test added later, whatever it did (lg-carry-product-3587).
#: `tests/test_merge_queue_slow_marks.py` fails when this mark and the fixture closure
#: disagree in either direction, so the membership cannot drift.
GIT_CYCLE = pytest.mark.slow(
    reason="it drives merge-queue cycles over a real git repository; see GIT_CYCLE"
)

REQUIRED = ["Server (Python)", "Client (TypeScript)", "PR UX section", "PR fix coverage"]
#: The Actions run id the never-started stop case registers its refused job under.
RUN_NEVER_STARTED = 4045
#: An entry whose automatic retries are spent: a recoverable stop then ends it, as
#: it did before they existed (the retries are covered at the end of this module).
SPENT = merge_queue_loop.settings.merge_queue_auto_retries


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert result.returncode == 0, f"git {' '.join(args)} in {cwd}: {result.stderr.strip()}"
    return result.stdout.strip()


def commit_file(repo: Path, branch: str, name: str, content: str) -> str:
    git(repo, "checkout", "-q", branch)
    (repo / name).write_text(content)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", f"{name} on {branch}")
    sha = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    return sha


@pytest.fixture(name="origin")
def origin_fixture(tmp_path, request):
    """A bare origin holding the clone's seed commit; the clone is beside it as `repo`.

    Built once per process (`tests/repo_templates.py`): the pair took nine git
    launches per test. A test that takes `entry` gets the pair with that entry's
    branch already committed and published, which took nine more.
    """
    if "entry" in request.fixturenames:
        pair = from_template(
            tmp_path / "mq", "merge_queue_pair_entry", _build_pair_with_entry, repos=("repo",)
        )
    else:
        pair = from_template(tmp_path / "mq", "merge_queue_pair", _build_pair, repos=("repo",))
    return pair / "origin.git"


def _build_pair(root: Path) -> None:
    root.mkdir()
    origin = root / "origin.git"
    git(root, "init", "-q", "--bare", "-b", "main", str(origin))
    # The fake GitHub commits its squash here; a CI runner has no ambient identity.
    git(origin, "config", "user.email", "github@example.com")
    git(origin, "config", "user.name", "GitHub")
    repo = root / "repo"
    git(root, "init", "-q", "-b", "main", str(repo))
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "commit.gpgsign", "false")
    (repo / "seed.txt").write_text("one\ntwo\nthree\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "seed")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "origin", "main")


#: The PR and branch the `entry` fixture admits.
ENTRY_PR = 7
ENTRY_BRANCH = "integration/lg-1"
ENTRY_FILE = "feature.txt"


def _build_pair_with_entry(root: Path) -> None:
    _build_pair(root)
    _publish(root / "repo", ENTRY_BRANCH, ENTRY_FILE)


@pytest.fixture(name="repo")
def repo_fixture(origin):
    repo = origin.parent / "repo"
    # The template's clone names the template's origin; point it at this copy.
    git(repo, "remote", "set-url", "origin", str(origin))
    return repo


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    # A template, so a conflict can file its bug ticket the way production does.
    template = WorkflowTemplate(
        slug="mq",
        name="mq",
        version=1,
        stages_json=json.dumps(
            [
                {"key": "implement", "name": "Implement", "agent_id": "implementer", "order": 1},
                {"key": "done", "name": "Done", "agent_id": "", "order": 2, "terminal": True},
            ]
        ),
        transitions_json="[]",
    )
    session.add(template)
    session.commit()
    ws = Workspace(slug="mq", name="mq", repo_path=str(repo), workflow_template_id=template.id)
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _ticket(session, workspace, external_id: str) -> Ticket:
    """A tree root: a feature, which may hold the bug a conflict files."""
    ticket = Ticket(
        external_id=external_id,
        workspace_id=workspace.id,
        title=f"t {external_id}",
        work_item_type=WorkItemType.FEATURE,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def _check(name: str, conclusion: str) -> GhCheck:
    return GhCheck(name=name, status="COMPLETED", conclusion=conclusion)


class FakeGitHub:
    """GitHub over the bare origin: PR heads are origin's ``publish/*`` refs."""

    def __init__(self, origin: Path) -> None:
        self.origin = origin
        self.prs: dict[int, str] = {}
        self.state: dict[int, PullRequestState] = {}
        self.merged: dict[int, tuple[str, str]] = {}
        #: Checks per head commit; a commit with none has nothing reported.
        self.checks: dict[str, list[GhCheck]] = {}
        self.pass_everything = False
        self.unreachable = False
        #: GitHub refuses the rules read, as for a private repo on the free plan.
        self.no_rulesets = False
        self.required = list(REQUIRED)
        self.head_tree_override = ""
        self.merges: list[tuple[int, str]] = []
        self.on_read = None
        self.log = "E   AssertionError: the tail of the log"
        #: Actions jobs by check URL; a check with none is not an Actions job.
        self.jobs: dict[str, ActionsJob] = {}
        #: Failure-level check-run annotations by check URL; the only thing that
        #: separates a job GitHub refused from a runner that died.
        self.annotations: dict[str, list[str]] = {}
        self.jobs_unreachable = False
        self.attempts: dict[int, int] = {}
        #: Actions runs that have not ended.
        self.running: set[int] = set()
        self.reruns: list[int] = []
        self.rerun_refused = ""

    def open(self, number: int, head_branch: str) -> None:
        self.prs[number] = head_branch
        self.state[number] = PullRequestState.OPEN

    def required_contexts(self, base_branch: str) -> list[str]:
        if self.unreachable:
            raise GitHubReadError("GitHub did not answer within 30s")
        if self.no_rulesets:
            raise RequiredChecksUnavailable("GitHub will not show main's rules on this plan")
        return list(self.required)

    def commit_checks(self, sha: str) -> list[GhCheck]:
        # GitHub answers 422 "No commit found for SHA" for a commit it has never
        # had, which is every local-only sha (lg-carry-product-3277).
        if not _origin_has(self.origin, sha):
            raise GitHubReadError(f"GitHub has no commit {sha[:12]}")
        return list(self.checks.get(sha, []))

    def read_pull_request(self, number: int) -> StagedPullRequest:
        if self.on_read is not None:
            self.on_read()
        if self.unreachable:
            raise GitHubReadError("GitHub did not answer within 30s")
        head = git(self.origin, "rev-parse", f"refs/heads/{self.prs[number]}")
        checks = self.checks.get(head, [])
        if self.pass_everything:
            checks = [_check(name, "SUCCESS") for name in REQUIRED]
        merge_commit, merge_tree = self.merged.get(number, ("", ""))
        return StagedPullRequest(
            number=number,
            url=f"https://github.com/o/r/pull/{number}",
            state=self.state[number],
            head_branch=self.prs[number],
            head_sha=head,
            head_tree=self.head_tree_override or git(self.origin, "rev-parse", f"{head}^{{tree}}"),
            base_branch="main",
            base_sha=git(self.origin, "rev-parse", "refs/heads/main"),
            merge_commit=merge_commit,
            merge_tree=merge_tree,
            checks=checks,
        )

    def failure_log(self, checks: list[GhCheck]) -> str:
        return self.log

    def failed_job(self, url: str) -> ActionsJob | None:
        if self.jobs_unreachable:
            raise GitHubReadError("GitHub did not answer within 30s")
        return self.jobs.get(url)

    def actions_run(self, run_id: int) -> ActionsRun:
        status = "in_progress" if run_id in self.running else "completed"
        return ActionsRun(run_attempt=self.attempts[run_id], status=status)

    def failure_annotations(self, url: str) -> list[str]:
        if self.jobs_unreachable:
            raise GitHubReadError("GitHub did not answer within 30s")
        return list(self.annotations.get(url, []))

    def rerun_failed_jobs(self, run_id: int) -> str:
        self.reruns.append(run_id)
        if not self.rerun_refused:
            self.attempts[run_id] += 1
        return self.rerun_refused

    def merge(self, number: int, head_sha: str) -> str:
        """GitHub's squash: the head's tree merged onto the base, as one new commit."""
        self.merges.append((number, head_sha))
        head = git(self.origin, "rev-parse", f"refs/heads/{self.prs[number]}")
        if head != head_sha:
            raise MergeFailed("Head branch was modified")
        base = git(self.origin, "rev-parse", "refs/heads/main")
        tree = git(self.origin, "merge-tree", "--write-tree", base, head).splitlines()[0]
        commit = git(self.origin, "commit-tree", tree, "-p", base, "-m", f"squash #{number}")
        git(self.origin, "update-ref", "refs/heads/main", commit, base)
        self.state[number] = PullRequestState.MERGED
        self.merged[number] = (commit, tree)
        return commit


@pytest.fixture(name="github")
def github_fixture(origin):
    fake = FakeGitHub(origin)
    with mock.patch.object(merge_queue_loop, "delete_staging_ref", return_value=""):
        yield fake


def _publish(repo: Path, branch: str, name: str) -> str:
    """Commit ``name`` on a new ``branch`` off main and push it as the PR head."""
    git(repo, "branch", branch, "main")
    head = commit_file(repo, branch, name, f"{name} work\n")
    git(repo, "push", "-q", "origin", f"{head}:refs/heads/publish/{branch}")
    return head


def _admit(
    session, workspace, repo, github, ticket, *, pr: int, branch: str, name: str
) -> MergeQueueEntry:
    return _enqueue(
        session, workspace, github, ticket, pr=pr, branch=branch, head=_publish(repo, branch, name)
    )


def _origin_has(origin, sha: str) -> bool:
    """Whether the remote has ``sha`` at all, the way GitHub knows a commit."""
    import subprocess

    return (
        subprocess.run(
            ["git", "cat-file", "-e", f"{sha}^{{commit}}"],
            cwd=origin,
            check=False,
            capture_output=True,
        ).returncode
        == 0
    )


def _enqueue(
    session, workspace, github, ticket, *, pr: int, branch: str, head: str
) -> MergeQueueEntry:
    publish = f"publish/{branch}"
    github.open(pr, publish)
    admission = enqueue(
        session,
        ticket,
        workspace,
        Candidate(
            pr_number=pr,
            pr_url=f"https://github.com/o/r/pull/{pr}",
            pr_head_branch=publish,
            source_branch=branch,
            head_sha=head,
            pr_head_sha=head,
            base_branch="main",
        ),
    )
    assert admission.admitted
    return admission.entry


def _cycle(session, workspace, github) -> merge_queue_loop.CycleReport:
    return MergeQueueLoop(session, workspace, github).advance()


def _move_main(repo: Path, name: str) -> str:
    sha = commit_file(repo, "main", name, f"{name} on main\n")
    git(repo, "push", "-q", "origin", "main")
    return sha


@pytest.fixture(name="entry")
def entry_fixture(session, workspace, repo, github):
    # The origin fixture copied a pair whose clone already published the branch.
    ticket = _ticket(session, workspace, "lg-1")
    head = git(repo, "rev-parse", f"refs/heads/{ENTRY_BRANCH}")
    return _enqueue(session, workspace, github, ticket, pr=ENTRY_PR, branch=ENTRY_BRANCH, head=head)


@GIT_CYCLE
def test_a_staged_commit_whose_checks_pass_lands_its_own_tree(
    session, workspace, origin, github, entry
):
    _cycle(session, workspace, github)
    session.refresh(entry)
    assert entry.state is MergeQueueState.TESTING
    staged_tree = entry.staged_tree

    github.pass_everything = True
    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.MERGED
    landed = git(origin, "rev-parse", "refs/heads/main")
    assert entry.merge_commit == landed
    assert entry.landed_tree == staged_tree == git(origin, "rev-parse", f"{landed}^{{tree}}")
    assert github.merges == [(7, entry.staged_sha)]


@GIT_CYCLE
def test_staging_names_the_staged_pr_in_the_cycle_report(session, workspace, github, entry):
    report = _cycle(session, workspace, github)
    session.refresh(entry)
    assert entry.state is MergeQueueState.TESTING
    assert any(f"PR #{ENTRY_PR}" in action for action in report.actions)


@GIT_CYCLE
def test_a_failed_push_requeues_the_entry_and_counts_the_attempt(
    session, workspace, origin, github, entry, caplog
):
    before = git(origin, "rev-parse", f"refs/heads/publish/{ENTRY_BRANCH}")
    refused = StepResult(step="push", ok=False, detail="remote hung up")
    with (
        mock.patch.object(merge_queue_loop, "push_commit_as", return_value=refused),
        caplog.at_level(logging.WARNING, logger=merge_queue_loop.logger.name),
    ):
        report = _cycle(session, workspace, github)

    session.refresh(entry)
    assert entry.state is MergeQueueState.QUEUED
    assert entry.attempts == 1
    assert entry.staged_sha in ("", None), "nothing was staged for checks"
    assert any(f"PR #{ENTRY_PR}" in error for error in report.errors)
    assert [
        r
        for r in caplog.records
        if r.name == merge_queue_loop.logger.name and r.levelno >= logging.WARNING
    ]
    assert git(origin, "rev-parse", f"refs/heads/publish/{ENTRY_BRANCH}") == before


@GIT_CYCLE
def test_an_entry_out_of_attempts_fails_without_staging_again(
    session, workspace, origin, github, entry
):
    entry.attempts = 2
    session.add(entry)
    session.commit()
    before = git(origin, "rev-parse", f"refs/heads/publish/{ENTRY_BRANCH}")

    with (
        mock.patch.object(merge_queue_loop.settings, "merge_queue_max_attempts", 2),
        mock.patch.object(merge_queue_loop, "push_commit_as") as push,
    ):
        _cycle(session, workspace, github)

    session.refresh(entry)
    assert entry.state is MergeQueueState.FAILED
    push.assert_not_called()
    assert git(origin, "rev-parse", f"refs/heads/publish/{ENTRY_BRANCH}") == before


@GIT_CYCLE
def test_a_base_that_moves_after_staging_restages_instead_of_merging(
    session, workspace, repo, origin, github, entry
):
    _cycle(session, workspace, github)
    session.refresh(entry)
    first_staged = entry.staged_sha
    moved_to = _move_main(repo, "other.txt")

    github.pass_everything = True
    _cycle(session, workspace, github)
    session.refresh(entry)

    assert github.merges == []
    assert entry.state is MergeQueueState.QUEUED
    assert entry.wait is MergeQueueWait.BASE_MOVED
    assert entry.staged_sha == ""

    _cycle(session, workspace, github)
    session.refresh(entry)
    assert entry.state is MergeQueueState.TESTING
    assert entry.staged_sha != first_staged
    assert git(repo, "rev-list", "--parents", "-n", "1", entry.staged_sha).split()[1:] == [moved_to]
    assert entry.attempts == 2


@GIT_CYCLE
def test_a_tree_mismatch_refuses_the_merge_naming_both_oids(session, workspace, github, entry):
    _cycle(session, workspace, github)
    session.refresh(entry)
    github.pass_everything = True
    github.head_tree_override = "f" * 40

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert github.merges == []
    assert entry.state is MergeQueueState.FAILED
    assert entry.staged_tree in entry.detail and "f" * 40 in entry.detail
    assert entry.detail.startswith("refused to merge")


@GIT_CYCLE
def test_a_conflict_fails_with_its_paths_and_the_next_entry_still_runs(
    session, workspace, repo, github, entry, caplog
):
    conflicting = _ticket(session, workspace, "lg-2")
    # No repair turn may resolve it, so it is a person's from the first cycle.
    conflicting.git_automation_json = '{"auto_resolve_conflicts": false}'
    session.add(conflicting)
    session.commit()
    git(repo, "branch", "integration/lg-2", "main")
    head = commit_file(repo, "integration/lg-2", "seed.txt", "one\nTWO-branch\nthree\n")
    git(repo, "push", "-q", "origin", f"{head}:refs/heads/publish/integration/lg-2")
    github.open(8, "publish/integration/lg-2")
    # Queued first, so it is the head of the queue.
    transition(session, entry, MergeQueueState.QUEUED, position=50)
    blocked = enqueue(
        session,
        conflicting,
        workspace,
        Candidate(
            8,
            "https://github.com/o/r/pull/8",
            "publish/integration/lg-2",
            "integration/lg-2",
            head,
            "main",
        ),
    ).entry
    transition(session, blocked, MergeQueueState.QUEUED, position=1)
    commit_file(repo, "main", "seed.txt", "one\nTWO-main\nthree\n")
    git(repo, "push", "-q", "origin", "main")

    with caplog.at_level(logging.INFO, logger="loregarden.services"):
        report = _cycle(session, workspace, github)
    session.refresh(blocked)
    session.refresh(entry)

    assert blocked.state is MergeQueueState.FAILED
    assert blocked.conflicted_files() == ["seed.txt"]
    assert "CONFLICT" in blocked.detail
    assert blocked.artifact_ref, "a person needs an addressable artifact to resolve it through"
    assert entry.state is MergeQueueState.TESTING, report.actions
    first = [r for r in caplog.records if "PR #8" in r.getMessage()]
    assert any(r.levelno == logging.WARNING for r in first)

    caplog.clear()
    with caplog.at_level(logging.INFO, logger="loregarden.services"):
        _cycle(session, workspace, github)
    later = [r for r in caplog.records if "PR #8" in r.getMessage()]
    assert later and all(r.levelno == logging.INFO for r in later)
    assert any(blocked.artifact_ref in r.getMessage() for r in later)


@GIT_CYCLE
def test_a_wait_that_expires_times_out_with_the_elapsed_time(session, workspace, github, entry):
    _cycle(session, workspace, github)
    session.refresh(entry)
    transition(
        session,
        entry,
        MergeQueueState.TESTING,
        testing_started_at=utcnow() - timedelta(hours=2),
        auto_retries=SPENT,
    )

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.TIMED_OUT
    assert "did not finish within 90 minutes" in entry.detail
    assert "waited 120m" in entry.detail


@GIT_CYCLE
def test_a_timeout_names_the_hold_it_was_stuck_in(session, workspace, github, entry):
    _cycle(session, workspace, github)
    github.unreachable = True
    _cycle(session, workspace, github)
    session.refresh(entry)
    transition(
        session,
        entry,
        MergeQueueState.TESTING,
        testing_started_at=utcnow() - timedelta(hours=2),
        auto_retries=SPENT,
    )

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.TIMED_OUT
    assert "did not answer" in entry.detail


@GIT_CYCLE
def test_a_repo_that_cannot_require_checks_gates_on_its_pr_heads_checks(
    session, workspace, github, entry
):
    """GitHub Free refuses a private repo's rules; the queue lands on the PR head's checks."""
    github.no_rulesets = True
    github.checks[entry.head_sha] = [_check("claude-review", "SUCCESS")]
    _cycle(session, workspace, github)
    _cycle(session, workspace, github)
    session.refresh(entry)
    # Not yet reported on the staged commit: waited for, by name, with the stand-in shown.
    assert entry.state is MergeQueueState.TESTING
    assert entry.wait is MergeQueueWait.CHECKS_UNREPORTED
    assert "claude-review" in entry.detail
    assert "this plan" in entry.detail

    github.checks[entry.staged_sha] = [_check("claude-review", "SUCCESS")]
    _cycle(session, workspace, github)
    session.refresh(entry)
    assert entry.state is MergeQueueState.MERGED
    assert github.merges == [(7, entry.staged_sha)]


@GIT_CYCLE
def test_a_repo_that_cannot_require_checks_and_ran_none_never_lands_unverified(
    session, workspace, github, entry
):
    github.no_rulesets = True
    _cycle(session, workspace, github)
    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.FAILED
    assert "nothing to verify" in entry.detail
    assert "this plan" in entry.detail
    assert github.merges == []


@GIT_CYCLE
def test_a_base_that_requires_nothing_never_lands_unverified_and_says_why(
    session, workspace, github, entry
):
    """GitHub answered "none", so there is no stand-in reason to borrow; the refusal has its own."""
    github.required = []
    github.pass_everything = True
    _cycle(session, workspace, github)
    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.FAILED
    assert "requires no status checks on main" in entry.detail
    assert "this plan" not in entry.detail
    assert github.merges == []


@GIT_CYCLE
def test_a_stand_in_check_that_fails_on_the_staged_commit_fails_the_entry(
    session, workspace, github, entry
):
    github.no_rulesets = True
    github.checks[entry.head_sha] = [_check("claude-review", "SUCCESS")]
    _cycle(session, workspace, github)
    session.refresh(entry)
    github.checks[entry.staged_sha] = [_check("claude-review", "FAILURE")]

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.FAILED
    assert "claude-review" in entry.detail


@GIT_CYCLE
def test_unreported_checks_and_an_unreachable_github_are_distinct_waits(
    session, workspace, github, entry
):
    _cycle(session, workspace, github)
    _cycle(session, workspace, github)
    session.refresh(entry)
    assert entry.state is MergeQueueState.TESTING
    assert entry.wait is MergeQueueWait.CHECKS_UNREPORTED

    github.unreachable = True
    _cycle(session, workspace, github)
    session.refresh(entry)
    assert entry.state is MergeQueueState.TESTING
    assert entry.wait is MergeQueueWait.GITHUB_UNREACHABLE
    assert "did not answer" in entry.detail


@GIT_CYCLE
def test_a_failing_required_check_fails_the_entry_with_its_log(session, workspace, github, entry):
    _cycle(session, workspace, github)
    session.refresh(entry)
    github.checks[entry.staged_sha] = [
        _check("Server (Python)", "FAILURE"),
        *[_check(name, "SUCCESS") for name in REQUIRED[1:]],
    ]

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.FAILED
    assert "Server (Python)" in entry.detail
    assert "the tail of the log" in entry.log_tail


@GIT_CYCLE
def test_a_failing_check_the_base_does_not_require_fails_the_entry(
    session, workspace, github, entry
):
    """#952: Visual QA failed on the staged commit and the queue landed it."""
    _cycle(session, workspace, github)
    session.refresh(entry)
    github.checks[entry.staged_sha] = [
        _check("Visual QA (seeded sandbox)", "FAILURE"),
        *[_check(name, "SUCCESS") for name in REQUIRED],
    ]

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.FAILED
    assert "Visual QA (seeded sandbox)" in entry.detail
    assert github.merges == []


@GIT_CYCLE
def test_a_check_the_base_does_not_require_is_waited_for_then_lands_once_it_passes(
    session, workspace, github, entry
):
    _cycle(session, workspace, github)
    session.refresh(entry)
    required = [_check(name, "SUCCESS") for name in REQUIRED]
    github.checks[entry.staged_sha] = [*required, GhCheck(name="Visual QA", status="IN_PROGRESS")]
    _cycle(session, workspace, github)
    session.refresh(entry)
    assert entry.state is MergeQueueState.TESTING
    assert entry.wait is MergeQueueWait.CHECKS_RUNNING
    assert "Visual QA" in entry.detail

    github.checks[entry.staged_sha] = [*required, _check("Visual QA", "SKIPPED")]
    _cycle(session, workspace, github)
    session.refresh(entry)
    assert entry.state is MergeQueueState.MERGED


def test_a_merge_check_that_cannot_answer_is_undetermined_never_clean():
    assert (
        merge_verdict(MergeOutcome(ok=False, detail="fatal: bad object"))
        is MergeVerdict.UNDETERMINED
    )
    assert merge_verdict(MergeOutcome(ok=False, conflicted_files=("a",))) is MergeVerdict.CONFLICTED
    assert merge_verdict(MergeOutcome(ok=True, sha="x")) is MergeVerdict.CLEAN


@GIT_CYCLE
def test_a_preservation_check_that_raises_fails_the_entry_as_undetermined(
    session, workspace, github, entry
):
    with mock.patch.object(
        merge_queue_loop, "target_preserved", side_effect=RuntimeError("git diff failed")
    ):
        _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.FAILED
    assert "could not be determined" in entry.detail and "git diff failed" in entry.detail
    assert github.merges == []


@GIT_CYCLE
@pytest.mark.parametrize(
    ("step", "patch"),
    [
        ("fetch", {"fetch_base": mock.Mock(return_value=("", "fetch refused"))}),
        ("head", {"_is_commit": mock.Mock(return_value=False)}),
        ("restack", {"restack_onto": mock.Mock(side_effect=RuntimeError("merge-tree died"))}),
        (
            "preserved",
            {
                "target_preserved": mock.Mock(
                    return_value=mock.Mock(ok=False, detail="main lost a file")
                )
            },
        ),
    ],
)
def test_a_cut_that_cannot_be_checked_fails_undetermined_and_stops_there(
    session, workspace, github, entry, step, patch
):
    """Every step of the cut that cannot answer ends it as undetermined: nothing
    after the failed step runs, and nothing is staged or merged."""
    later = {
        "fetch": ("_is_commit", "restack_onto", "target_preserved"),
        "head": ("restack_onto", "target_preserved"),
        "restack": ("target_preserved",),
        "preserved": (),
    }[step]
    transition(session, entry, MergeQueueState.QUEUED, auto_retries=SPENT)
    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.multiple(merge_queue_loop, **patch))
        spies = {
            name: stack.enter_context(
                mock.patch.object(
                    merge_queue_loop, name, side_effect=getattr(merge_queue_loop, name)
                )
            )
            for name in later
        }
        _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.FAILED
    assert "could not be determined" in entry.detail
    assert not entry.staged_sha
    assert github.merges == []
    assert {name: spy.called for name, spy in spies.items()} == dict.fromkeys(later, False)


@GIT_CYCLE
def test_an_entry_withdrawn_under_the_loop_is_left_alone(session, workspace, github, entry):
    _cycle(session, workspace, github)
    github.on_read = lambda: withdraw(session, entry.id, reason="operator")

    report = _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.WITHDRAWN
    assert report.errors == []
    assert any("withdrawn" in action for action in report.actions)


@GIT_CYCLE
def test_a_fix_committed_on_the_branch_while_it_waits_is_staged_instead_of_the_admitted_tip(
    session, workspace, repo, github, entry
):
    """lg-carry-product-3349: a tree entry re-reads its branch, as a PR re-reads its author's."""
    admitted = entry.head_sha
    repair = commit_file(repo, ENTRY_BRANCH, "ci-repair.txt", "the fix CI asked for\n")
    assert repair != admitted

    _cycle(session, workspace, github)  # staging sees the branch moved: adopt
    session.refresh(entry)
    assert entry.state is MergeQueueState.QUEUED
    assert entry.head_sha == repair

    _cycle(session, workspace, github)  # stage the adopted tip
    session.refresh(entry)

    assert entry.state is MergeQueueState.TESTING, entry.detail
    assert "ci-repair.txt" in _staged_names(repo, entry.staged_sha)


@GIT_CYCLE
def test_a_branch_whose_tip_cannot_be_read_holds_the_entry_instead_of_staging_it(
    session, workspace, repo, github, entry
):
    git(repo, "branch", "-D", ENTRY_BRANCH)

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.QUEUED
    assert not entry.staged_sha
    assert ENTRY_BRANCH in entry.detail and "no tip" in entry.detail


def _staged_names(repo: Path, sha: str) -> set[str]:
    return set(git(repo, "ls-tree", "-r", "--name-only", sha).splitlines())


@GIT_CYCLE
def test_the_loop_only_merges_the_candidate_onto_the_base(
    session, workspace, repo, origin, github, entry
):
    source_before = git(repo, "rev-parse", "refs/heads/integration/lg-1")
    base_before = git(origin, "rev-parse", "refs/heads/main")

    _cycle(session, workspace, github)
    session.refresh(entry)

    assert git(repo, "rev-list", "--parents", "-n", "1", entry.staged_sha).split()[1:] == [
        base_before
    ]
    assert git(repo, "rev-parse", "refs/heads/integration/lg-1") == source_before
    assert git(origin, "rev-parse", "refs/heads/main") == base_before


@GIT_CYCLE
def test_two_candidates_land_in_turn_each_on_the_tip_the_first_produced(
    session, workspace, repo, origin, github, entry
):
    second_ticket = _ticket(session, workspace, "lg-3")
    second = _admit(
        session,
        workspace,
        repo,
        github,
        second_ticket,
        pr=9,
        branch="integration/lg-3",
        name="third.txt",
    )
    github.pass_everything = True

    for _ in range(6):
        _cycle(session, workspace, github)
    session.refresh(entry)
    session.refresh(second)

    assert entry.state is MergeQueueState.MERGED
    assert second.state is MergeQueueState.MERGED
    assert second.staged_base_sha == entry.merge_commit
    assert git(origin, "rev-parse", "refs/heads/main") == second.merge_commit
    assert second.landed_tree == git(origin, "rev-parse", "refs/heads/main^{tree}")


@pytest.mark.parametrize(
    ("gh_error", "permanent"),
    [
        (
            "gh: Upgrade to GitHub Pro or make this repository public to enable this "
            "feature. (HTTP 403)",
            True,
        ),
        ("GitHub did not answer within 30s", False),
        ("gh: Bad credentials (HTTP 401)", False),
    ],
)
def test_only_githubs_plan_refusal_reads_as_a_repo_without_required_checks(
    tmp_path, gh_error, permanent
):
    """The plan refusal is an answer; a timeout or bad credentials stay a failure to ask."""
    github = merge_queue_github.GhQueueGitHub(tmp_path)
    with mock.patch.object(merge_queue_github, "read_gh", side_effect=GitHubReadError(gh_error)):
        with pytest.raises(GitHubReadError) as raised:
            github.required_contexts("main")
    assert (type(raised.value) is RequiredChecksUnavailable) is permanent


@GIT_CYCLE
def test_a_pr_stacked_on_one_ahead_of_it_lands_without_a_rebase(
    session, workspace, repo, origin, github, entry
):
    # Cut from the parent's branch, it re-edits the line the parent added. Once
    # the parent lands as a squash, main shares none of its commits, so a plain
    # merge of the stacked tip is an add/add conflict on feature.txt.
    git(repo, "branch", "integration/lg-4", "integration/lg-1")
    commit_file(repo, "integration/lg-4", "feature.txt", "feature.txt reworked\n")
    head = commit_file(repo, "integration/lg-4", "child.txt", "child work\n")
    git(repo, "push", "-q", "origin", f"{head}:refs/heads/publish/integration/lg-4")
    github.open(10, "publish/integration/lg-4")
    stacked = enqueue(
        session,
        _ticket(session, workspace, "lg-4"),
        workspace,
        Candidate(
            10,
            "https://github.com/o/r/pull/10",
            "publish/integration/lg-4",
            "integration/lg-4",
            head,
            "main",
        ),
    ).entry
    _move_main(repo, "other.txt")
    github.pass_everything = True

    for _ in range(8):
        _cycle(session, workspace, github)
    session.refresh(entry)
    session.refresh(stacked)

    assert entry.state is MergeQueueState.MERGED
    assert stacked.state is MergeQueueState.MERGED, stacked.detail
    landed = git(origin, "rev-parse", "refs/heads/main")
    assert git(origin, "show", f"{landed}:feature.txt") == "feature.txt reworked"
    assert git(origin, "show", f"{landed}:child.txt") == "child work"
    assert git(origin, "show", f"{landed}:other.txt") == "other.txt on main"


# -- coded stop reasons and bounded retries (lg-tickets-reach-2978) ---------------


def _staged(session, workspace, github, entry) -> None:
    _cycle(session, workspace, github)
    session.refresh(entry)
    assert entry.state is MergeQueueState.TESTING, entry.detail


def _expire(session, entry, **fields) -> None:
    transition(
        session,
        entry,
        MergeQueueState.TESTING,
        testing_started_at=utcnow() - timedelta(hours=2),
        **fields,
    )


def _fail_checks(github, entry, *names: str) -> None:
    github.checks[entry.staged_sha] = [
        *[_check(name, "FAILURE") for name in names],
        *[_check(name, "SUCCESS") for name in REQUIRED if name not in names],
    ]


def _case_attempts(session, workspace, github, entry, stack):
    stack.enter_context(mock.patch.object(merge_queue_loop.settings, "merge_queue_max_attempts", 0))
    _cycle(session, workspace, github)


def _case_undetermined(session, workspace, github, entry, stack):
    stack.enter_context(mock.patch.object(merge_queue_loop, "_is_commit", return_value=False))
    _cycle(session, workspace, github)


def _case_fetch(session, workspace, github, entry, stack):
    transition(session, entry, MergeQueueState.QUEUED, auto_retries=SPENT)
    stack.enter_context(
        mock.patch.object(merge_queue_loop, "fetch_base", return_value=("", "fetch refused"))
    )
    _cycle(session, workspace, github)


def _case_conflict(session, workspace, github, entry, stack):
    conflicted = merge_queue_loop.Staged(
        MergeVerdict.CONFLICTED,
        base_sha="0" * 40,
        detail="CONFLICT (content): Merge conflict in seed.txt",
        conflicted_files=("seed.txt",),
    )
    stack.enter_context(mock.patch.object(MergeQueueLoop, "cut", return_value=conflicted))
    _cycle(session, workspace, github)


def _case_timed_out(session, workspace, github, entry, stack):
    _staged(session, workspace, github, entry)
    _expire(session, entry, auto_retries=SPENT)
    _cycle(session, workspace, github)


def _case_no_checks(session, workspace, github, entry, stack):
    github.required = []
    github.pass_everything = True
    _staged(session, workspace, github, entry)
    _cycle(session, workspace, github)


def _case_checks_failed(session, workspace, github, entry, stack):
    _staged(session, workspace, github, entry)
    _fail_checks(github, entry, "Server (Python)")
    _cycle(session, workspace, github)


def _case_checks_never_started(session, workspace, github, entry, stack):
    """GitHub refused to run the staged commit's jobs: no steps, and it said why.

    The URL `_check` builds for a failing check is what the reader is asked
    about, so the job and the annotation are registered under it.
    """
    _staged(session, workspace, github, entry)
    _fail_checks(github, entry, "Server (Python)")
    url = github.checks[entry.staged_sha][0].details_url
    github.jobs[url] = ActionsJob(run_id=RUN_NEVER_STARTED, run_attempt=1, steps=[])
    github.attempts[RUN_NEVER_STARTED] = 1
    github.annotations[url] = [
        "The job was not started because recent account payments have failed or your "
        "spending limit needs to be increased. Please check the 'Billing & plans' "
        "section in your settings"
    ]
    _cycle(session, workspace, github)


def _case_flaky(session, workspace, github, entry, stack):
    _staged(session, workspace, github, entry)
    transition(session, entry, MergeQueueState.TESTING, auto_retries=SPENT)
    session.refresh(entry)
    _fail_checks(github, entry, "Suite time (vs main)")
    _cycle(session, workspace, github)


def _case_tree_mismatch(session, workspace, github, entry, stack):
    _staged(session, workspace, github, entry)
    github.pass_everything = True
    github.head_tree_override = "f" * 40
    _cycle(session, workspace, github)


def _case_merge_refused(session, workspace, github, entry, stack):
    _staged(session, workspace, github, entry)
    github.pass_everything = True
    stack.enter_context(
        mock.patch.object(github, "merge", side_effect=MergeFailed("review required"))
    )
    _cycle(session, workspace, github)


def _case_merge_unanswered(session, workspace, github, entry, stack):
    _staged(session, workspace, github, entry)
    transition(session, entry, MergeQueueState.TESTING, auto_retries=SPENT)
    github.pass_everything = True
    stack.enter_context(
        mock.patch.object(github, "merge", side_effect=MergeUnanswered("HTTP 502: Bad Gateway"))
    )
    _cycle(session, workspace, github)


def _case_merge_unconfirmed(session, workspace, github, entry, stack):
    _staged(session, workspace, github, entry)
    github.pass_everything = True
    stack.enter_context(mock.patch.object(github, "merge", return_value="c" * 40))
    _cycle(session, workspace, github)


def _case_landed_different_tree(session, workspace, github, entry, stack):
    _staged(session, workspace, github, entry)
    github.pass_everything = True
    real_merge = github.merge

    def merge_another_tree(number: int, head_sha: str) -> str:
        commit = real_merge(number, head_sha)
        github.merged[number] = (commit, "e" * 40)
        return commit

    stack.enter_context(mock.patch.object(github, "merge", side_effect=merge_another_tree))
    _cycle(session, workspace, github)


def _case_closed_outside(session, workspace, github, entry, stack):
    _staged(session, workspace, github, entry)
    github.state[ENTRY_PR] = PullRequestState.CLOSED
    _cycle(session, workspace, github)


#: One way to reach each stop, driven through the loop end to end.
STOP_CASES = {
    MergeQueueStopReason.ATTEMPTS_EXHAUSTED: _case_attempts,
    MergeQueueStopReason.MERGE_UNDETERMINED: _case_undetermined,
    MergeQueueStopReason.BASE_FETCH_FAILED: _case_fetch,
    MergeQueueStopReason.CONFLICT: _case_conflict,
    MergeQueueStopReason.CHECKS_TIMED_OUT: _case_timed_out,
    MergeQueueStopReason.NO_CHECKS_TO_VERIFY: _case_no_checks,
    MergeQueueStopReason.CHECKS_FAILED: _case_checks_failed,
    MergeQueueStopReason.FLAKY_CHECK_FAILED: _case_flaky,
    MergeQueueStopReason.CHECKS_NEVER_STARTED: _case_checks_never_started,
    MergeQueueStopReason.TREE_MISMATCH: _case_tree_mismatch,
    MergeQueueStopReason.MERGE_REFUSED: _case_merge_refused,
    MergeQueueStopReason.MERGE_UNANSWERED: _case_merge_unanswered,
    MergeQueueStopReason.MERGE_UNCONFIRMED: _case_merge_unconfirmed,
    MergeQueueStopReason.LANDED_DIFFERENT_TREE: _case_landed_different_tree,
    MergeQueueStopReason.CLOSED_OUTSIDE_QUEUE: _case_closed_outside,
}


def _card(session, entry) -> Approval:
    return session.exec(
        select(Approval).where(
            Approval.workspace_id == entry.workspace_id, Approval.title == queue_card_title(entry)
        )
    ).one()


def _card_once_a_persons(session, entry, reason) -> Approval:
    """The stop's card: filed at once, or once the hold it became runs out of moves."""
    if reason in CHANGE_AT_FAULT | NOTHING_JUDGED:
        held = session.get(LandingHold, entry.ticket_id)
        assert held.entry_id == entry.id, "the machine owes it a move"
        assert not session.exec(select(Approval)).all(), "and no person is asked yet"
        file_stopped_card(session, entry, reason, automatic="out of moves")
    return _card(session, entry)


def test_every_stop_reason_has_a_case_that_reaches_it():
    assert set(STOP_CASES) == set(MergeQueueStopReason) - {MergeQueueStopReason.NONE}


@GIT_CYCLE
@pytest.mark.parametrize("reason", list(STOP_CASES), ids=lambda reason: reason.value)
def test_every_stop_records_its_coded_reason_and_the_action_on_its_card(
    session, workspace, github, entry, reason
):
    with contextlib.ExitStack() as stack:
        STOP_CASES[reason](session, workspace, github, entry, stack)
    session.refresh(entry)

    assert entry.state in (MergeQueueState.FAILED, MergeQueueState.TIMED_OUT), entry.detail
    assert entry.stop_reason is reason
    card = _card_once_a_persons(session, entry, reason)
    assert MergeQueueStopCard.model_validate_json(card.tool_input_json).stop_reason is reason
    checklist = json.loads(card.checklist_json)
    assert checklist and checklist[0] == STOP_POLICIES[reason].action
    assert f"`{reason.value}`" in card.impact


def _trigger_timeout(session, workspace, github, entry) -> None:
    _staged(session, workspace, github, entry)
    _expire(session, entry)
    _cycle(session, workspace, github)


def _trigger_flaky(session, workspace, github, entry) -> None:
    _staged(session, workspace, github, entry)
    _fail_checks(github, entry, "Suite time (vs main)")
    _cycle(session, workspace, github)


def _trigger_fetch(session, workspace, github, entry) -> None:
    with mock.patch.object(merge_queue_loop, "fetch_base", return_value=("", "fetch refused")):
        _cycle(session, workspace, github)


@GIT_CYCLE
@pytest.mark.parametrize(
    ("reason", "trigger"),
    [
        (MergeQueueStopReason.CHECKS_TIMED_OUT, _trigger_timeout),
        (MergeQueueStopReason.FLAKY_CHECK_FAILED, _trigger_flaky),
        (MergeQueueStopReason.BASE_FETCH_FAILED, _trigger_fetch),
    ],
    ids=["checks_timed_out", "flaky_check_failed", "base_fetch_failed"],
)
def test_a_recoverable_stop_retries_up_to_the_bound_then_asks_a_person(
    session, workspace, github, entry, reason, trigger
):
    bound = merge_queue_loop.settings.merge_queue_auto_retries
    assert bound > 0
    for spent in range(1, bound + 1):
        trigger(session, workspace, github, entry)
        session.refresh(entry)
        assert entry.state is MergeQueueState.QUEUED, entry.detail
        assert (entry.auto_retries, entry.stop_reason) == (spent, reason)
        assert entry.staged_sha == ""
        assert not session.exec(select(Approval)).all(), "no card while retries remain"

    trigger(session, workspace, github, entry)
    session.refresh(entry)
    assert entry.state in (MergeQueueState.FAILED, MergeQueueState.TIMED_OUT)
    assert (entry.auto_retries, entry.stop_reason) == (bound, reason)
    card = _card_once_a_persons(session, entry, reason)
    assert MergeQueueStopCard.model_validate_json(card.tool_input_json).stop_reason is reason


@GIT_CYCLE
def test_a_flaky_check_retry_lands_once_the_check_passes(session, workspace, github, entry):
    _trigger_flaky(session, workspace, github, entry)
    session.refresh(entry)
    assert entry.state is MergeQueueState.QUEUED

    _staged(session, workspace, github, entry)
    github.pass_everything = True
    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.MERGED
    assert not session.exec(select(Approval)).all()


@GIT_CYCLE
def test_a_real_check_failure_beside_a_flaky_one_stops_at_once(session, workspace, github, entry):
    _staged(session, workspace, github, entry)
    _fail_checks(github, entry, "Suite time (vs main)", "Server (Python)")
    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.FAILED
    assert (entry.auto_retries, entry.stop_reason) == (0, MergeQueueStopReason.CHECKS_FAILED)


@GIT_CYCLE
def test_a_persons_retry_gives_the_automatic_retries_back(session, workspace, github, entry):
    with contextlib.ExitStack() as stack:
        _case_timed_out(session, workspace, github, entry, stack)
    session.refresh(entry)
    assert entry.state is MergeQueueState.TIMED_OUT

    retried = retry(session, entry.id)

    assert retried.state is MergeQueueState.QUEUED
    assert retried.auto_retries == 0


@GIT_CYCLE
def test_a_tree_whose_work_the_remote_never_had_still_gates_on_its_prs_checks(
    session, workspace, repo, github, entry
):
    """The stand-in is read off the PR's head, not the local integration tip.

    `head_sha` for a tree is the local branch; the remote only has the cut on
    `publish/<branch>`. Asking GitHub for the local tip's checks answered "No
    commit found for SHA" and held loremaker#63 on `github_unreachable` until
    its checks timed out, with the staged commit green (lg-carry-product-3277).
    """
    published = entry.admitted_head_sha
    local_only = commit_file(repo, ENTRY_BRANCH, "local-only.txt", "never pushed")
    assert not _origin_has(github.origin, local_only)
    entry.head_sha = local_only
    session.add(entry)
    session.commit()
    github.no_rulesets = True
    github.checks[published] = [_check("claude-review", "SUCCESS")]

    _cycle(session, workspace, github)
    session.refresh(entry)
    assert entry.state is MergeQueueState.TESTING
    assert entry.wait is not MergeQueueWait.GITHUB_UNREACHABLE

    github.checks[entry.staged_sha] = [_check("claude-review", "SUCCESS")]
    _cycle(session, workspace, github)
    session.refresh(entry)

    assert entry.state is MergeQueueState.MERGED
