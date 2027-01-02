"""What GitHub reports about a workspace's open pull requests and their checks.

This is the CI loop's input. The webhook could not supply it: GitHub cannot
reach a control plane running on localhost, and `ci_run_results` held no rows
at all when this was written. So the poller asks `gh`, the same way the PR tab
does (`ticket_pull_request`), and it uses that module's reading of a single
check so the tab and the loop cannot disagree about what "failing" means.

Every read here either returns what GitHub said or raises `GitHubReadError`.
None of them return an empty list on failure: "no open pull requests" and "gh
could not be asked" must stay distinguishable to the caller.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from loregarden.models.domain import CIStatus, PullRequestCheckOutcome
from loregarden.services.ci_never_started import (
    actions_job,
    failure_annotations,
    refused_by_github,
)
from loregarden.services.github_pr_listing import (
    GhPage,
    GitHubReadError,
    PullRequestListing,
    PullRequestStates,
    list_pull_requests,
    read_gh,
)
from loregarden.services.publish_ref import branch_for_pr_head
from loregarden.services.tickets.ticket_pull_request import (
    ROLLUP_CHECK_FIELDS,
    CurrentChecks,
    GhCheck,
    check_outcome,
)
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

logger = logging.getLogger(__name__)

GH_TIMEOUT_SECONDS = 30
#: Enough of a failing job's log for an agent to find the error, and small
#: enough to sit in a prompt. The tail is kept, because that is where it fails.
LOG_TAIL_CHARS = 20_000
#: The head commit's checks, the `statusCheckRollup` `gh pr list` flattens.
HEAD_CHECKS_FIELDS = (
    """
commits(last: 1) { nodes { commit { statusCheckRollup { contexts(first: 100) { nodes {
"""
    + ROLLUP_CHECK_FIELDS
    + """
} } } } } }
"""
)
_OPEN_FIELDS = "number url headRefName headRefOid " + HEAD_CHECKS_FIELDS
#: A GitHub Actions check run's details URL names its run and its job.
_ACTIONS_JOB_URL = re.compile(r"/actions/runs/\d+/job/(\d+)")


class _GhCheckNodes(BaseModel):
    nodes: CurrentChecks


class _GhRollup(BaseModel):
    contexts: _GhCheckNodes


class _GhCommit(BaseModel):
    #: Null when nothing has reported on the commit yet. Required, so a query
    #: that stops asking for it fails to parse instead of reading as no checks.
    status_check_rollup: _GhRollup | None = Field(alias="statusCheckRollup")


class _GhCommitNode(BaseModel):
    commit: _GhCommit


class GhHeadCommit(BaseModel):
    """`commits(last: 1)` from `HEAD_CHECKS_FIELDS`: the head commit and its checks."""

    nodes: list[_GhCommitNode]

    def checks(self) -> list[GhCheck]:
        if not self.nodes or self.nodes[0].commit.status_check_rollup is None:
            return []
        return self.nodes[0].commit.status_check_rollup.contexts.nodes


class OpenPullRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    number: int
    url: str
    head: str = Field(alias="headRefName")
    head_sha: str = Field(alias="headRefOid")
    commits: GhHeadCommit

    @property
    def checks(self) -> list[GhCheck]:
        return self.commits.checks()

    @property
    def branch(self) -> str:
        """The local branch this PR publishes; ``head`` is its name on the remote."""
        return branch_for_pr_head(self.head)


_OPEN_PAGES = TypeAdapter(list[GhPage[OpenPullRequest]])


@dataclass(frozen=True)
class FailureLogs:
    """The failing jobs' log tails, and each check whose log could not be read."""

    text: str
    errors: list[str] = field(default_factory=list)
    #: `check_key` to the failure-level annotations GitHub published for that
    #: check RUN, read only where the log read failed or came back empty. A
    #: field of its own because it is GitHub's stated reason, not a trouble
    #: reading it: a job that produced no log still says why here, which is the
    #: whole defect (lg-carry-product-3563). Keyed on the run and not its
    #: display name, because two check runs on one commit can share a name and
    #: filing one run's reason under the other's name is how a genuine failure
    #: reads as a refusal (criterion 2). WARNING and NOTICE are in no field.
    annotations: dict[str, list[str]] = field(default_factory=dict)
    #: The `check_key` of every check whose annotations could not be read at
    #: all — the read failed, or GitHub answered with something that is not an
    #: annotations page. Both land in `errors` too, but an entry there is prose
    #: and this is the fact a caller has to branch on: "GitHub published none"
    #: and "GitHub did not answer" both arrive as no messages, and a caller that
    #: cannot tell them apart records a read that never happened as an answer
    #: (lg-carry-product-3563, criterion 2). Empty on every healthy read.
    unanswered: set[str] = field(default_factory=set)


def list_open_pull_requests(repo_root: Path) -> PullRequestListing[OpenPullRequest]:
    """Every open pull request in the repository at ``repo_root``, with its checks."""
    return list_pull_requests(
        repo_root,
        _OPEN_FIELDS,
        _OPEN_PAGES,
        states=PullRequestStates.OPEN,
        timeout_seconds=GH_TIMEOUT_SECONDS,
    )


def rollup(checks: list[GhCheck], *, refused: Sequence[str] = ()) -> CIStatus:
    """One verdict for a commit's checks. Settled only when nothing is still running.

    No checks at all is PENDING, not PASSING: GitHub reports a commit's checks
    a little after the push, and a commit nothing has judged yet has not passed.

    ``refused`` is the `check_key` of each check run GitHub refused to run
    (`refused_checks`) — the run, not its display name, because two runs on one
    commit can carry one name and only one of them be the refused one. The
    verdict is passed in rather than fetched here, because deciding it costs
    `gh` reads and this function is called on every poll of every open PR. When
    *every* failing check was refused, nothing judged the code and the verdict
    is NEVER_STARTED. One refused check beside one that genuinely failed stays
    FAILING: the code was judged, on the one that ran.
    """
    outcomes = [check_outcome(check) for check in checks]
    if not outcomes or PullRequestCheckOutcome.PENDING in outcomes:
        return CIStatus.PENDING
    if PullRequestCheckOutcome.FAILING in outcomes:
        failing = {check_key(check) for check in failing_checks(checks)}
        if failing and failing <= set(refused):
            return CIStatus.NEVER_STARTED
        return CIStatus.FAILING
    if all(outcome is PullRequestCheckOutcome.SKIPPED for outcome in outcomes):
        return CIStatus.SKIPPED
    return CIStatus.PASSING


def required_checks(checks: list[GhCheck]) -> list[GhCheck]:
    """The checks the base branch's protection requires, as far as the read knows.

    `isRequired` needs a pull request number, so a repository-wide listing
    cannot ask for it and every check comes back None. All-None therefore means
    "nobody said", and the conservative reading of that is "all of them": it
    over-reports a failing optional check rather than hiding a failing required
    one. All-False is different — that is GitHub saying none is required.
    """
    # lg-verdict-outcome-1637: on the listing path this is always empty, because
    # `isRequired` cannot be asked for there. The fallback below is why that is
    # safe rather than silent.
    flagged = [check for check in checks if check.is_required is True]
    if flagged:
        return flagged
    if checks and all(check.is_required is None for check in checks):
        return checks
    return []


def required_rollup(checks: list[GhCheck], *, refused: Sequence[str] = ()) -> CIStatus:
    """`rollup` over the required checks only.

    No checks at all is PENDING, as in `rollup`: a commit nothing has judged
    yet has not passed. Checks that exist but none of which is required is
    PASSING, not the empty PENDING: no required check is failing or pending.
    """
    if not checks:
        return rollup(checks, refused=refused)
    required = required_checks(checks)
    if not required:
        return CIStatus.PASSING
    return rollup(required, refused=refused)


def failing_checks(checks: list[GhCheck]) -> list[GhCheck]:
    return [check for check in checks if check_outcome(check) is PullRequestCheckOutcome.FAILING]


def check_name(check: GhCheck) -> str:
    return check.name or check.context or "unnamed check"


def check_key(check: GhCheck) -> str:
    """Which check RUN this is; `check_name` is only what it is called.

    Two check runs on one commit can carry one display name — a matrix leg, or
    two workflows with the same job name — so a name is not an identity. The
    Actions job id from the run's own details URL is: it is the check-run id the
    annotations endpoint answers for. A check that is no Actions job falls back
    to its URL, and one with neither to its name, which is all GitHub gave.
    """
    url = check.details_url or check.target_url
    return actions_job_id(url) or url or check_name(check)


def actions_job_id(url: str) -> str | None:
    """The GitHub Actions job a check's URL names; None when it is not an Actions job."""
    match = _ACTIONS_JOB_URL.search(url)
    return match.group(1) if match else None


def failure_logs(repo_root: Path, checks: list[GhCheck]) -> FailureLogs:
    """The failed steps' output of every failing GitHub Actions job in ``checks``.

    A check that is not an Actions job (a third-party status) has no log `gh`
    can read; that, and any read that fails, is named in `errors` rather than
    dropped, so the brief can say which checks it has no log for.

    Where the log read failed or came back empty, the check run's failure-level
    annotations are read as well and reported in `annotations`, keyed on
    `check_key` — the reason
    GitHub itself gives for a job it never started, which nothing here used to
    fetch. A failed annotation read is one more entry in `errors` and no
    messages: a GitHub hiccup must not read as GitHub refusing.
    """
    chunks: list[str] = []
    errors: list[str] = []
    annotations: dict[str, list[str]] = {}
    unanswered: set[str] = set()
    for check in failing_checks(checks):
        name = check_name(check)
        key = check_key(check)
        url = check.details_url or check.target_url
        job_id = actions_job_id(url)
        if job_id is None:
            errors.append(f"{name}: not a GitHub Actions job, no log to read ({url or 'no URL'})")
            continue
        try:
            log = read_gh(
                repo_root,
                ["run", "view", "--job", job_id, "--log-failed"],
                GH_TIMEOUT_SECONDS,
            )
        except GitHubReadError as exc:
            errors.append(f"{name}: could not read its log: {exc}")
            log = ""
        else:
            if log.strip():
                chunks.append(f"### {name}\n\n{log.strip()}")
            else:
                # `gh` exiting 0 with a blank line is no log, not a log.
                errors.append(f"{name}: its log came back empty")
        if log.strip():
            continue
        try:
            messages = failure_annotations(repo_root, job_id)
        except GitHubReadError as exc:
            # Both shapes arrive here: the read failed, and GitHub answered with
            # something `failure_annotations` could not parse as annotations.
            errors.append(f"{name}: could not read its annotations: {exc}")
            unanswered.add(key)
            continue
        if messages:
            annotations[key] = messages
    return FailureLogs(
        text="\n\n".join(chunks)[-LOG_TAIL_CHARS:],
        errors=errors,
        annotations=annotations,
        unanswered=unanswered,
    )


def _check_log(repo_root: Path, job_id: str, key: str, name: str, logs: FailureLogs | None) -> str:
    """The failing check's log, "" when there is none to read.

    ``logs`` is a `failure_logs` read of the same checks, when the caller has
    already made one. An entry in its `annotations` or its `unanswered` IS "this
    check's log read failed or came back empty" — that is the only condition
    under which `failure_logs` reads annotations at all — so the answer is
    already there and re-reading would download the same log twice.
    """
    if logs is not None:
        asked = key in logs.annotations or key in logs.unanswered
        return "" if asked else logs.text
    try:
        return read_gh(
            repo_root, ["run", "view", "--job", job_id, "--log-failed"], GH_TIMEOUT_SECONDS
        )
    except GitHubReadError as exc:
        # `log not found: <job id>` is the answer for a job that never started,
        # and "no log" is this function's answer either way — but which read
        # failed is still worth a trace, because a GitHub outage reads the same
        # from here and only the log says which it was.
        logger.warning("No log for %s (job %s): %s", name, job_id, exc)
        return ""


def refused_checks(
    repo_root: Path, checks: list[GhCheck], logs: FailureLogs | None = None
) -> dict[str, list[str]]:
    """Of ``checks``, those GitHub refused to run, with the reason it gave for each.

    Keyed on `check_key`, the check RUN, never on its display name: a commit can
    carry two failing runs of one name, one refused and one that genuinely
    failed, and keyed on the name the refused run's annotation is read as the
    other's too — so the commit reads NEVER_STARTED with a real failure on it
    (criterion 2).

    Empty for every ordinary red commit, which is the case this is paid for on:
    the job read settles it, and a job with steps is asked nothing further. A
    refusal costs two more reads, and only once per commit.

    The evidence is gathered cheapest-first — the job's steps, then the
    annotations, then the log — but the verdict is `refused_by_github`'s and all
    three conjuncts reach it, so this never decides a refusal on fewer facts
    than the classifier's own tests pin.

    ``logs`` is the `failure_logs` read of the same checks when the caller has
    one (the poller does), so the log is not downloaded twice.

    Raises `GitHubReadError` when a job or its annotations could not be read:
    the caller keeps today's FAILING verdict rather than inventing one nothing
    retries.
    """
    refused: dict[str, list[str]] = {}
    for check in failing_checks(checks):
        name = check_name(check)
        key = check_key(check)
        job_id = actions_job_id(check.details_url or check.target_url)
        if job_id is None:
            continue
        job = actions_job(repo_root, job_id)
        if job.steps:
            # A runner reached a step, so no annotation can make this a refusal.
            continue
        messages = (
            logs.annotations.get(key, [])
            if logs is not None
            else failure_annotations(repo_root, job_id)
        )
        if not messages:
            # GitHub published no reason: the dead-runner sub-case, which keeps
            # its single merge-queue re-run (#946).
            continue
        log = _check_log(repo_root, job_id, key, name, logs)
        if refused_by_github(job, log=log, messages=messages):
            refused[key] = messages
    return refused
