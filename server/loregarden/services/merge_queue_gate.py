"""What judges a staged commit: the repository's own checks run here, or GitHub's.

A staged commit that declares ``.loregarden/merge-checks.yaml`` is judged by
those checks alone, run on this machine (`merge_checks_run`). GitHub's are not
read for it: a repository declares local checks because GitHub's do not run, and
a job GitHub refuses to start reports as failed. Any other commit is judged by
GitHub, as before.

Local checks are handed over in GitHub's own shape, so the queue has one path
for both: what is pending, what failed, what its log says.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import MergeQueueEntry, PullRequestState
from loregarden.services.actions_jobs import ActionsJob, ActionsRun
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.merge_checks_config import (
    CONFIG_FILE,
    MergeChecks,
    MergeChecksInvalid,
    checks_at,
)
from loregarden.services.merge_checks_run import (
    CheckRecord,
    CheckRun,
    CheckState,
    RunPhase,
    RunReport,
    RunRequest,
)
from loregarden.services.merge_queue_github import (
    GatingChecks,
    QueueGitHub,
    StagedPullRequest,
    gating_checks,
    gating_head,
)
from loregarden.services.tickets.ticket_pull_request import GhCheck

#: GitHub's words for each state, which `check_outcome` reads.
_IN_GITHUBS_WORDS = {
    CheckState.WAITING: ("QUEUED", ""),
    CheckState.QUEUED: ("QUEUED", ""),
    CheckState.RUNNING: ("IN_PROGRESS", ""),
    CheckState.PASSED: ("COMPLETED", "SUCCESS"),
    CheckState.FAILED: ("COMPLETED", "FAILURE"),
    CheckState.SKIPPED: ("COMPLETED", "SKIPPED"),
}


class LocalFailures:
    """A local run's failures, asked for the way the queue asks GitHub about a job's."""

    def __init__(self, run: CheckRun, report: RunReport) -> None:
        self._run = run
        self._report = report

    def failed_job(self, url: str) -> ActionsJob | None:
        """None: no check here is an Actions job, so each failure is a verdict."""
        return None

    def actions_run(self, run_id: int) -> ActionsRun:
        raise LookupError(f"local checks have no Actions run {run_id}")

    def failure_annotations(self, url: str) -> list[str]:
        """[]: a local check has no check run, so GitHub published nothing about it."""
        return []

    def rerun_failed_jobs(self, run_id: int) -> str:
        raise LookupError(f"local checks have no Actions run {run_id}")

    def failure_log(self, checks: list[GhCheck]) -> str:
        return "\n\n".join(
            f"### {record.name} ({record.detail})\n\n{self._run.tail(record.log).strip()}"
            for record in self._report.checks
            if record.state is CheckState.FAILED
        )


@dataclass(frozen=True)
class Gate:
    """The checks a staged commit answers to, and what they have said so far."""

    gating: GatingChecks
    checks: list[GhCheck]
    #: Where a failure's cause is read.
    failures: QueueGitHub | LocalFailures
    #: Why a local run ended with no verdict; "" otherwise.
    lost: str = ""


def read_gate(
    repo_root: Path,
    workspace_slug: str,
    github: QueueGitHub,
    entry: MergeQueueEntry,
    pr: StagedPullRequest,
    *,
    start: bool,
) -> Gate:
    """What judges ``entry``'s staged commit now; with ``start``, begin a local run it lacks.

    A run is only ever started for the commit this queue pushed, once GitHub
    reports it as the pull request's head: that is what is being landed, and a
    head the queue did not put there is not code to run here.

    Raises `GitHubReadError` when GitHub is the judge and cannot be asked.
    """
    try:
        declared = checks_at(repo_root, entry.staged_sha)
    except MergeChecksInvalid as exc:
        refusal = f"{CONFIG_FILE} cannot be used: {exc}"
        return Gate(GatingChecks(contexts=[], fallback=refusal), [], github)
    if declared is None:
        return Gate(
            gating_checks(github, entry.base_branch, gating_head(entry, pr)), pr.checks, github
        )
    run = CheckRun.of(workspace_slug, entry.staged_sha)
    ours = pr.state is PullRequestState.OPEN and pr.head_sha == entry.staged_sha
    if start and ours and not run.exists:
        run.start(
            RunRequest(
                workspace_slug=workspace_slug,
                repo_root=repo_root,
                sha=entry.staged_sha,
                base_sha=entry.staged_base_sha,
                checks=declared.checks,
            )
        )
    return _local_gate(run, declared)


def staged_by_another_queue(
    repo_root: Path, workspace_slug: str, entry: MergeQueueEntry, cut: str, held: str | None
) -> bool:
    """Whether the PR's head ``held`` is another person's queue staging what ``cut`` would.

    Each person's loregarden has a queue of its own, and two may hold one pull
    request. Pushing ``cut`` over ``held`` would restart the other's checks, and
    its next push would restart these, until both ran out of attempts. Testing
    ``held`` instead lets whichever finishes first land it; the other then finds
    it merged. The same parent, tree and message make it the same landing.

    Only for a commit judged here: GitHub's checks report to both queues. Never
    for one this queue pushed or already ran, so a retry gets a new verdict.
    """
    if not held or held == entry.pushed_sha or CheckRun.of(workspace_slug, held).exists:
        return False
    try:
        if checks_at(repo_root, held) is None:
            return False
    except MergeChecksInvalid:
        return False  # silent-ok: `read_gate` refuses the same file, naming what is wrong
    return _landing_of(repo_root, held) == _landing_of(repo_root, cut)


def _landing_of(repo_root: Path, commit: str) -> str:
    """What landing ``commit`` would write: its parents, tree and message."""
    shown = run_git(
        ["show", "-s", "--format=%P%n%T%n%B", commit],
        cwd=str(repo_root),
        check=True,
        capture_output=True,
        text=True,
    )
    return shown.stdout.strip()


def _local_gate(run: CheckRun, declared: MergeChecks) -> Gate:
    if run.exists:
        report = run.report()
    else:
        report = RunReport(checks=[CheckRecord(name=check.name) for check in declared.checks])
    return Gate(
        gating=GatingChecks(
            contexts=[check.name for check in declared.checks],
            fallback=f"run on this machine from {CONFIG_FILE}, not by GitHub{_progress(report)}",
        ),
        checks=[_as_github_says(record) for record in report.checks],
        failures=LocalFailures(run, report),
        lost=report.error if report.phase is RunPhase.LOST else "",
    )


def _progress(report: RunReport) -> str:
    if report.phase is RunPhase.PREPARING:
        return "; preparing the checkout"
    waiting = [record.name for record in report.checks if record.state is CheckState.QUEUED]
    return f"; {waiting[0]} is in line for machine capacity" if waiting else ""


def _as_github_says(record: CheckRecord) -> GhCheck:
    status, conclusion = _IN_GITHUBS_WORDS[record.state]
    return GhCheck.model_validate({"name": record.name, "status": status, "conclusion": conclusion})


def judged_locally(workspace_slug: str, entry: MergeQueueEntry) -> bool:
    """Whether a local run holds ``entry``'s verdict.

    Such a run bounds itself: each check has its own limit, and the capacity
    ledger gives up on a line that stalls. Hours in a moving line are ordinary,
    so the queue's own limit on GitHub's checks does not apply to it.
    """
    return bool(entry.staged_sha) and CheckRun.of(workspace_slug, entry.staged_sha).exists
