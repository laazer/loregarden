"""Crash the merge queue at every boundary from enqueue to merged, then recover.

The flow: a ticket's PR is enqueued, and the loop runs its cycles — stage the
merged commit and push it as the PR head, read the checks, land, confirm, close
the card — against a real bare origin and the real database file. GitHub is a
fake over that origin (`CrashGitHub`) whose squash merge writes a real commit to
origin's main, and each of its calls is a boundary of its own.

Recovery is what loregarden runs after a crash: the boot sequence
(`main._recover_previous_boot`), then the loop's own cycles, the way the CI
poll tick drives them. A caller whose enqueue call died retries it once, as
the MCP client would on a dropped call.

Properties after crash + recovery:

- **lands once:** the entry reaches MERGED and GitHub merged exactly one time;
- **nothing lost, nothing partial:** origin's main gained exactly one commit,
  and its tree is the seed with the work merged onto it;
- **not stuck:** no entry for the PR is left in a non-terminal state;
- **no DEFECT invariant** reports a re-entry;
- **idempotent:** a second recovery changes no ref and no entry.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from loregarden.models.domain import (
    MergeQueueEntry,
    MergeQueueState,
    PullRequestState,
    Ticket,
    WorkItemType,
    Workspace,
)
from loregarden.services.github_pr_listing import GitHubReadError
from loregarden.services.merge_queue import Candidate, enqueue
from loregarden.services.merge_queue_github import StagedPullRequest
from loregarden.services.merge_queue_loop import MergeQueueLoop
from loregarden.services.pull_request_merge import MergeFailed
from loregarden.services.tickets.ticket_pull_request import GhCheck
from sqlmodel import Session, select
from tests import crashpoints
from tests.crashpoints import Tracer
from tests.repo_templates import from_template

PR = 11
BRANCH = "integration/lg-crash-1"
HEAD_REF = f"publish/{BRANCH}"
REQUIRED = ["Server (Python)"]
#: Cycles a recovery may take: two for a clean landing, and a restage or a resume.
RECOVERY_CYCLES = 6
#: The writes a clean run makes, in order: the crash points. Pasted from the flow's
#: own output: `test_the_clean_flow_makes_the_pinned_writes` prints the new list
#: when a change adds, drops or reorders one.
WRITE_POINTS: tuple[str, ...] = (
    "commit@merge_queue._insert#1",
    "commit@merge_queue.transition#1",
    "git fetch#1",
    "git fetch#2",
    "fs rmtree#1",
    "git worktree prune#1",
    "git worktree add#1",
    "git push#1",
    "commit@merge_queue.transition#2",
    "git fetch#3",
    "commit@merge_queue.transition#3",
    "github.merge#1",
    "gh api DELETE#1",
    "commit@merge_queue.transition#4",
)

#: Crash points that hit an open defect: name -> the xfail reason with its ticket.
KNOWN_DEFECTS: dict[str, str] = {}

_TERMINAL = {
    MergeQueueState.MERGED,
    MergeQueueState.FAILED,
    MergeQueueState.TIMED_OUT,
    MergeQueueState.WITHDRAWN,
}


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert done.returncode == 0, f"git {' '.join(args)} in {cwd}: {done.stderr.strip()}"
    return done.stdout.strip()


def _build(root: Path) -> None:
    root.mkdir()
    origin = root / "origin.git"
    git(root, "init", "-q", "--bare", "-b", "main", str(origin))
    git(origin, "config", "user.email", "github@example.com")
    git(origin, "config", "user.name", "GitHub")
    repo = root / "repo"
    git(root, "init", "-q", "-b", "main", str(repo))
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "commit.gpgsign", "false")
    (repo / "seed.txt").write_text("seed\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "seed")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "origin", "main")
    git(repo, "checkout", "-q", "-b", BRANCH)
    (repo / "work.txt").write_text("the ticket's work\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "work")
    git(repo, "push", "-q", "origin", f"HEAD:refs/heads/{HEAD_REF}")
    git(repo, "checkout", "-q", "main")


class CrashGitHub:
    """GitHub over the bare origin. Every call is a remote boundary of the current run."""

    def __init__(self, origin: Path) -> None:
        self.origin = origin
        self.tracer: Tracer | None = None
        self.state = PullRequestState.OPEN
        self.merged: tuple[str, str] = ("", "")
        self.merges: list[str] = []

    def _remote(self, name: str, *, writes: bool = False) -> None:
        if self.tracer is not None:
            self.tracer.remote(f"github.{name}", writes=writes)

    def required_contexts(self, base_branch: str) -> list[str]:
        self._remote("required_contexts")
        return list(REQUIRED)

    def commit_checks(self, sha: str) -> list[GhCheck]:
        self._remote("commit_checks")
        return self._passed()

    def _passed(self) -> list[GhCheck]:
        return [GhCheck(name=name, status="COMPLETED", conclusion="SUCCESS") for name in REQUIRED]

    def read_pull_request(self, number: int) -> StagedPullRequest:
        self._remote("read_pull_request")
        head = git(self.origin, "rev-parse", f"refs/heads/{HEAD_REF}")
        return StagedPullRequest(
            number=number,
            url=f"https://github.com/o/r/pull/{number}",
            state=self.state,
            head_branch=HEAD_REF,
            head_sha=head,
            head_tree=git(self.origin, "rev-parse", f"{head}^{{tree}}"),
            base_branch="main",
            base_sha=git(self.origin, "rev-parse", "refs/heads/main"),
            merge_commit=self.merged[0],
            merge_tree=self.merged[1],
            checks=self._passed(),
        )

    def failure_log(self, checks: list[GhCheck]) -> str:
        self._remote("failure_log")
        return ""

    def failed_job(self, url: str):
        self._remote("failed_job")
        return None

    def actions_run(self, run_id: int):
        raise GitHubReadError("no Actions runs in the crash harness")

    def rerun_failed_jobs(self, run_id: int) -> str:
        return "no Actions runs in the crash harness"

    def merge(self, number: int, head_sha: str) -> str:
        """GitHub's squash, pinned to the head; the merge happens before the reply."""
        self._remote("merge", writes=True)
        if self.state is PullRequestState.MERGED:
            raise MergeFailed("Pull request is already merged")
        head = git(self.origin, "rev-parse", f"refs/heads/{HEAD_REF}")
        if head != head_sha:
            raise MergeFailed("Head branch was modified")
        base = git(self.origin, "rev-parse", "refs/heads/main")
        tree = git(self.origin, "merge-tree", "--write-tree", base, head).splitlines()[0]
        commit = git(self.origin, "commit-tree", tree, "-p", base, "-m", f"squash #{number}")
        git(self.origin, "update-ref", "refs/heads/main", commit, base)
        self.state = PullRequestState.MERGED
        self.merged = (commit, tree)
        self.merges.append(commit)
        return commit

    def open_pull_request(self, head_branch: str):
        self._remote("open_pull_request")
        return (PR, f"https://github.com/o/r/pull/{PR}")

    def comment(self, number: int, body: str) -> str:
        self._remote("comment", writes=True)
        return ""


class MergeQueueWorld:
    """One clone, its origin, a workspace and a ticket: a `crashpoints.Scenario`."""

    def __init__(self, engine, root: Path, name: str) -> None:
        self.engine = engine
        tree = from_template(root / name, "crashpoints_merge_queue", _build, repos=("repo",))
        self.origin, self.repo = tree / "origin.git", tree / "repo"
        git(self.repo, "remote", "set-url", "origin", str(self.origin))
        self.github = CrashGitHub(self.origin)
        with Session(engine) as session:
            workspace = crashpoints.add_workspace(session, f"crash-{name}", self.repo)
            ticket = Ticket(
                external_id=f"lg-crash-{name}",
                workspace_id=workspace.id,
                title="crash me",
                work_item_type=WorkItemType.FEATURE,
            )
            session.add(ticket)
            session.commit()
            self.workspace_id, self.ticket_id = workspace.id, ticket.id
        self.seed_main = git(self.origin, "rev-parse", "refs/heads/main")
        self.head = git(self.origin, "rev-parse", f"refs/heads/{HEAD_REF}")
        self.expected_tree = git(
            self.origin, "merge-tree", "--write-tree", self.seed_main, self.head
        ).splitlines()[0]

    def enqueue(self, session: Session) -> None:
        candidate = Candidate(
            pr_number=PR,
            pr_url=f"https://github.com/o/r/pull/{PR}",
            pr_head_branch=HEAD_REF,
            source_branch=BRANCH,
            head_sha=self.head,
            base_branch="main",
        )
        ticket = session.get(Ticket, self.ticket_id)
        workspace = session.get(Workspace, self.workspace_id)
        admission = enqueue(session, ticket, workspace, candidate)
        assert admission.admitted or admission.entry is not None, admission

    def cycle(self, session: Session) -> None:
        workspace = session.get(Workspace, self.workspace_id)
        MergeQueueLoop(session, workspace, self.github).advance()

    def entries(self, session: Session) -> list[MergeQueueEntry]:
        return list(
            session.exec(
                select(MergeQueueEntry).where(MergeQueueEntry.workspace_id == self.workspace_id)
            ).all()
        )

    # -- crashpoints.Scenario ------------------------------------------------

    def run(self, crash_at: int | None) -> crashpoints.CrashRun:
        """Enqueue, then the two cycles a clean landing takes."""
        session = Session(self.engine)

        def flow(tracer: Tracer) -> None:
            self.github.tracer = tracer
            try:
                self.enqueue(session)
                self.cycle(session)
                self.cycle(session)
            finally:
                self.github.tracer = None

        return crashpoints.run_crashing(flow, session, crash_at)

    def recover(self) -> None:
        """Boot, then retry a dropped enqueue, then the loop's own cycles until terminal."""
        crashpoints.boot_recovery(self.engine)
        with Session(self.engine) as session:
            if not self.entries(session):
                self.enqueue(session)
            for _ in range(RECOVERY_CYCLES):
                if not [e for e in self.entries(session) if e.state not in _TERMINAL]:
                    break
                self.cycle(session)
                session.expire_all()

    def check(self, where: object) -> None:
        with Session(self.engine) as session:
            entries = self.entries(session)
            assert MergeQueueState.MERGED in [e.state for e in entries], (
                f"{where}: never landed: {_describe(entries)}"
            )
            assert not [e for e in entries if e.state not in _TERMINAL], (
                f"{where}: left an entry working: {_describe(entries)}"
            )
            assert crashpoints.defect_violations(session) == [], where
        assert len(self.github.merges) == 1, f"{where}: merged {len(self.github.merges)} times"
        main_tip = git(self.origin, "rev-parse", "refs/heads/main")
        assert git(self.origin, "rev-parse", f"{main_tip}^") == self.seed_main, (
            f"{where}: main gained more than the one squash"
        )
        assert git(self.origin, "rev-parse", f"{main_tip}^{{tree}}") == self.expected_tree, (
            f"{where}: main's tree is not the seed with the work merged"
        )

    def snapshot(self) -> object:
        with Session(self.engine) as session:
            rows = sorted(
                (e.id, e.state.value, e.wait.value, e.staged_sha, e.merge_commit, e.attempts)
                for e in self.entries(session)
            )
        return (rows, crashpoints.refs(self.origin), crashpoints.refs(self.repo))


def _describe(entries: list[MergeQueueEntry]) -> str:
    return (
        "; ".join(
            f"{e.state.value} ({e.stop_reason.value if e.stop_reason else '-'}): {e.detail}"
            for e in entries
        )
        or "no entry"
    )


@pytest.fixture(name="world")
def world_fixture(tmp_path, isolated_db) -> MergeQueueWorld:
    return MergeQueueWorld(isolated_db, tmp_path, "one")


def test_the_clean_flow_makes_the_pinned_writes(world):
    crashpoints.assert_clean_run(world, WRITE_POINTS, "merge-queue")


@pytest.mark.parametrize("point", WRITE_POINTS)
def test_a_crash_before_any_write_still_lands_the_pr_exactly_once(world, point, request):
    crashpoints.assert_crash_recovers(world, WRITE_POINTS, point, request, KNOWN_DEFECTS)
