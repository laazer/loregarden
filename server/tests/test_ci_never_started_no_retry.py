"""Nothing retries a job GitHub refused, and #946's one re-run survives.

Criteria 2 and 3 of lg-carry-product-3563, and criterion 4's half about the ship
probe. The cost this ticket records is retry: the publish and the CI autofix loop
read FAILING, found no log, and cut again. So every path that acts on a red
commit is asked here what it does with a refusal, and the dead-runner sub-case is
asked what it still does — because `ActionsJob.died` already reads zero steps as
a dead runner, so a classifier keyed on zero steps deletes a guard no criterion
asks to remove.

The seam these tests pin, which does not exist yet:

* ``ci_never_started.refused_checks(repo_root, checks) -> dict[str, list[str]]``
  — the one per-commit read: for each failing Actions check with no readable log,
  the failure-level annotation messages, for the checks GitHub refused. Empty for
  every other commit. Called by `ci_service._record`, `done_ticket_ship` and
  `workspace_pull_requests`.
* ``AutoFixRefusal.NEVER_STARTED``, not in ``_QUIET``
* ``LostVerdict.REFUSED`` and ``JobReader.failure_annotations(url) -> list[str]``
* ``ShipReason.NEVER_STARTED``
"""

from __future__ import annotations

import json
import subprocess

import pytest
from loregarden.models.domain import (
    AutoFixStatus,
    CIStatus,
    PullRequestReview,
    PullRequestReviewTier,
    PullRequestState,
    ShipReason,
)
from loregarden.services import ci_service as ci_service_module
from loregarden.services import done_ticket_ship, workspace_pull_requests
from loregarden.services.actions_jobs import ActionsJob, ActionsRun
from loregarden.services.ci_refused_cards import pending_cards
from loregarden.services.ci_service import _ASKED_MARK, AutoFixRefusal, CIService
from loregarden.services.github_pr_listing import GitHubReadError
from loregarden.services.merge_queue_failures import LostVerdict, rerun_lost_checks
from loregarden.services.tickets.ticket_pull_request import PullRequestStatus
from tests.test_ci_autofix_loop import (  # noqa: F401 - pytest fixtures
    FAILING,
    _observe,
    _pr,
    _tip,
    done_ticket_fixture,
    gh_logs_fixture,
    repo_fixture,
    scheduled_fixture,
    session_fixture,
    workspace_fixture,
)
from tests.test_ci_never_started import (
    ANNOTATIONS_BILLING,
    BILLING_MESSAGE,
    EXIT_CODE_MESSAGE,
    JOB_DIED,
    JOB_REAL_FAILURE,
    JOB_REFUSED,
)

#: The job id `test_ci_autofix_loop.FAILING` names in its details URL.
LOOP_JOB_ID = "22"


def _gh_refused(args, **_kwargs) -> subprocess.CompletedProcess:
    """`gh` for a commit GitHub refused: no log, a billing annotation, no steps."""
    argv = " ".join(str(arg) for arg in args)
    if "annotations" in argv:
        return subprocess.CompletedProcess(
            ["gh"], 0, stdout=json.dumps(ANNOTATIONS_BILLING), stderr=""
        )
    if "actions/jobs/" in argv:
        return subprocess.CompletedProcess(
            ["gh"], 0, stdout=JOB_REFUSED.model_dump_json(), stderr=""
        )
    return subprocess.CompletedProcess(["gh"], 1, stdout="", stderr=f"log not found: {LOOP_JOB_ID}")


@pytest.fixture(name="refused_pr")
def refused_pr_fixture(session, workspace, repo, done_ticket, gh_logs):
    """One open PR whose only check GitHub refused to run.

    Built as a fixture rather than in the test body so a setup that stops
    matching GitHub is an ERROR, not a passing assertion.
    """
    gh_logs.side_effect = _gh_refused
    gh_logs.return_value = None
    pr = _pr(done_ticket.branch, _tip(repo, done_ticket.branch), FAILING)
    assert pr.checks, "fixture: the PR must carry the failing check"
    return pr


# -- Criterion 2: the poller does not dispatch a fix turn -----------------------


def test_a_refused_commit_is_recorded_never_started_not_failing(
    session, workspace, done_ticket, refused_pr
):
    result, outcome = _observe(session, done_ticket, workspace, refused_pr)
    assert result.status is CIStatus.NEVER_STARTED
    assert outcome is None, "observe returns before trigger_auto_fix for a non-FAILING result"


def test_the_recorded_result_carries_githubs_sentence(session, workspace, done_ticket, refused_pr):
    """`_record` only attached a summary for FAILING, so the card had nothing to quote."""
    result, _ = _observe(session, done_ticket, workspace, refused_pr)
    assert result.failure_summary, "a never-started result with no summary says nothing"
    assert BILLING_MESSAGE in result.failure_summary


def test_no_fix_attempt_is_written_for_a_refusal(session, workspace, done_ticket, refused_pr):
    _observe(session, done_ticket, workspace, refused_pr)
    assert CIService(session).attempts(done_ticket.id) == []


def test_a_manual_fix_turn_is_refused_with_its_own_reason(
    session, workspace, repo, done_ticket, refused_pr
):
    """Criterion 2: its own `AutoFixRefusal` member, carrying GitHub's sentence.

    Without the member the detail reads "CI is never_started, not failing", and
    NOT_FAILING is in `_QUIET`, so the panel says nothing at all.
    """
    result, _ = _observe(session, done_ticket, workspace, refused_pr)
    outcome = CIService(session).trigger_auto_fix(
        done_ticket, result, branch=done_ticket.branch, repo_root=repo, manual=True
    )
    assert outcome.refusal is AutoFixRefusal.NEVER_STARTED
    assert outcome.refusal is not AutoFixRefusal.NOT_FAILING
    assert BILLING_MESSAGE in outcome.detail
    assert outcome.attempt is None or outcome.attempt.status is not AutoFixStatus.RUNNING


def test_the_refusal_is_not_quiet(session, workspace, repo, done_ticket, refused_pr):
    """Criterion 2 names `_QUIET` because a quiet refusal is the silence we had."""
    assert AutoFixRefusal.NEVER_STARTED not in ci_service_module._QUIET


def test_withheld_says_why_nothing_ran(session, workspace, done_ticket, refused_pr):
    """`withheld` returned None for anything not FAILING — the line the plan missed."""
    _observe(session, done_ticket, workspace, refused_pr)
    session.refresh(done_ticket)
    reason = CIService(session).withheld(done_ticket)
    assert reason is not None, "the CI panel must not go silent on a refusal"
    assert BILLING_MESSAGE in reason


def test_a_refusal_settles_a_running_fix_attempt(session, workspace, done_ticket, refused_pr):
    """`_SETTLING` decides the member, or a running attempt is IN_FLIGHT forever."""
    assert CIStatus.NEVER_STARTED in ci_service_module._SETTLING
    assert ci_service_module._SETTLING[CIStatus.NEVER_STARTED] is AutoFixStatus.FAILED


def test_one_refused_check_beside_one_real_failure_still_dispatches(
    session, workspace, repo, done_ticket, gh_logs
):
    """Criterion 2's mixed commit: the code IS judged, so the loop behaves as today."""
    other = {
        "name": "client-tests",
        "status": "COMPLETED",
        "conclusion": "FAILURE",
        "detailsUrl": "https://github.com/o/r/actions/runs/11/job/33",
    }

    def answer(args, **_kwargs):
        argv = " ".join(str(arg) for arg in args)
        if "annotations" in argv:
            body = ANNOTATIONS_BILLING if f"check-runs/{LOOP_JOB_ID}/" in argv else []
            return subprocess.CompletedProcess(["gh"], 0, stdout=json.dumps(body), stderr="")
        if "actions/jobs/" in argv:
            job = JOB_REFUSED if f"jobs/{LOOP_JOB_ID}" in argv else JOB_REAL_FAILURE
            return subprocess.CompletedProcess(["gh"], 0, stdout=job.model_dump_json(), stderr="")
        if LOOP_JOB_ID in [str(arg) for arg in args]:
            return subprocess.CompletedProcess(
                ["gh"], 1, stdout="", stderr=f"log not found: {LOOP_JOB_ID}"
            )
        return subprocess.CompletedProcess(["gh"], 0, stdout="E   AssertionError\n", stderr="")

    gh_logs.side_effect = answer
    gh_logs.return_value = None
    pr = _pr(done_ticket.branch, _tip(repo, done_ticket.branch), FAILING, other)
    result, _outcome = _observe(session, done_ticket, workspace, pr)
    assert result.status is CIStatus.FAILING


def test_a_github_hiccup_on_the_annotation_read_stays_failing(
    session, workspace, done_ticket, refused_pr, gh_logs
):
    """Risk 2, at the level the operator feels it: silence, never a new verdict."""

    def answer(args, **_kwargs):
        argv = " ".join(str(arg) for arg in args)
        if "annotations" in argv:
            return subprocess.CompletedProcess(["gh"], 1, stdout="", stderr="HTTP 503")
        if "actions/jobs/" in argv:
            return subprocess.CompletedProcess(
                ["gh"], 0, stdout=JOB_REFUSED.model_dump_json(), stderr=""
            )
        return subprocess.CompletedProcess(
            ["gh"], 1, stdout="", stderr=f"log not found: {LOOP_JOB_ID}"
        )

    gh_logs.side_effect = answer
    result, _ = _observe(session, done_ticket, workspace, refused_pr)
    assert result.status is CIStatus.FAILING


def test_a_row_recorded_failing_before_this_verdict_existed_is_rewritten(
    session, workspace, done_ticket, refused_pr
):
    """The `existing` half of the fix: no migration, the next poll repairs it.

    19 `ci_run_results` rows recorded a refusal as `failing` before this verdict
    existed, 15 of them on PRs still open. `_record` re-judges a FAILING row
    while it carries no log — which is what every one of those rows looks like
    — so they are rewritten on the next poll of the same head_sha.
    """
    first, _ = _observe(session, done_ticket, workspace, refused_pr)
    first.status = CIStatus.FAILING
    first.failure_summary = (
        "3 failing check(s): Server, Client, Gates (PR diff). No log for: Server: could not "
        "read its log: log not found: 22"
    )
    first.full_logs = None
    session.add(first)
    session.commit()

    again, _ = _observe(session, done_ticket, workspace, refused_pr)
    assert again.id == first.id, "the same commit, not a new row"
    assert again.status is CIStatus.NEVER_STARTED
    assert BILLING_MESSAGE in (again.failure_summary or "")


def test_a_failing_row_that_captured_a_log_is_not_re_read(
    session, workspace, done_ticket, refused_pr
):
    """The bound on that repair: a row with a log had something run.

    Without this, every failing PR with a stored log would pay a GitHub job
    read on every two-minute poll for an answer that cannot change.
    """
    first, _ = _observe(session, done_ticket, workspace, refused_pr)
    first.status = CIStatus.FAILING
    first.failure_summary = "1 failing check(s): Server"
    first.full_logs = "E   AssertionError: the tail of the log"
    session.add(first)
    session.commit()

    again, _ = _observe(session, done_ticket, workspace, refused_pr)
    assert again.status is CIStatus.FAILING
    assert again.failure_summary == "1 failing check(s): Server"


# -- Criterion 10: the re-judge is bounded ---------------------------------------


def _gh_no_reason(args, **_kwargs) -> subprocess.CompletedProcess:
    """`gh` for a zero-step job GitHub published no reason for: the dead runner.

    The verdict stays FAILING, which is the row criterion 10 bounds: the refusal
    read succeeded and said "not refused", and that answer cannot change.
    """
    argv = " ".join(str(arg) for arg in args)
    if "annotations" in argv:
        return subprocess.CompletedProcess(["gh"], 0, stdout="[]", stderr="")
    if "actions/jobs/" in argv:
        return subprocess.CompletedProcess(
            ["gh"], 0, stdout=JOB_REFUSED.model_dump_json(), stderr=""
        )
    return subprocess.CompletedProcess(["gh"], 1, stdout="", stderr=f"log not found: {LOOP_JOB_ID}")


def _reads(gh_logs, fragment: str) -> int:
    """How many `gh` reads so far were of ``fragment``."""
    return len(
        [
            call
            for call in gh_logs.call_args_list
            if fragment in " ".join(str(a) for a in call[0][0])
        ]
    )


def test_a_failing_row_with_no_log_is_judged_once_not_once_per_poll(
    session, workspace, done_ticket, refused_pr, gh_logs
):
    """Criterion 10: three polls of one head_sha, one judgment.

    The log read fails every time, so the row never captures one, and before
    this bound `_failing_verdict` re-judged any log-less FAILING row on every
    poll: three `gh` reads per two-minute poll, for ever, for an answer a
    finished run cannot change.
    """
    gh_logs.side_effect = _gh_no_reason
    first, _ = _observe(session, done_ticket, workspace, refused_pr)
    assert first.status is CIStatus.FAILING, "fixture: GitHub named no reason, so not a refusal"
    assert not first.full_logs, "fixture: the log read must fail"
    assert _reads(gh_logs, "actions/jobs/") == 1
    assert _reads(gh_logs, "annotations") == 1

    for _ in range(2):
        again, _ = _observe(session, done_ticket, workspace, refused_pr)
        assert again.id == first.id, "the same commit, not a new row"
        assert again.status is CIStatus.FAILING

    assert _reads(gh_logs, "actions/jobs/") == 1, "the job was re-read on a later poll"
    assert _reads(gh_logs, "annotations") == 1, "the annotations were re-read on a later poll"


def test_a_row_recorded_before_this_verdict_existed_is_still_repaired_on_the_first_poll(
    session, workspace, done_ticket, refused_pr, gh_logs
):
    """The bound must not cost the 19 historical rows their one repair.

    A row recorded `failing` with no log before this verdict existed carries no
    mark, which is exactly what earns it the one read that rewrites it.
    """
    first, _ = _observe(session, done_ticket, workspace, refused_pr)
    first.status = CIStatus.FAILING
    first.failure_summary = "1 failing check(s): server-tests. No log for: log not found"
    first.full_logs = None
    session.add(first)
    session.commit()
    before = _reads(gh_logs, "annotations")

    again, _ = _observe(session, done_ticket, workspace, refused_pr)
    assert again.status is CIStatus.NEVER_STARTED
    assert _reads(gh_logs, "annotations") == before + 1, "the repair read must happen once"


# -- Criterion 2 and 3: the merge queue ------------------------------------------


class _Reader:
    """A `JobReader` that records what it was asked to re-run."""

    def __init__(self, jobs: dict[str, ActionsJob], annotations: dict[str, list[str]]) -> None:
        self.jobs = jobs
        self.annotations = annotations
        self.attempts = {job.run_id: job.run_attempt for job in jobs.values()}
        self.reruns: list[int] = []

    def failed_job(self, url: str) -> ActionsJob | None:
        return self.jobs.get(url)

    def actions_run(self, run_id: int) -> ActionsRun:
        return ActionsRun(run_attempt=self.attempts[run_id], status="completed")

    def failure_annotations(self, url: str) -> list[str]:
        return list(self.annotations.get(url, []))

    def rerun_failed_jobs(self, run_id: int) -> str:
        self.reruns.append(run_id)
        self.attempts[run_id] += 1
        return ""


SERVER_URL = "https://github.com/o/r/actions/runs/45/job/server"
CLIENT_URL = "https://github.com/o/r/actions/runs/45/job/client"


def test_a_refused_check_spends_no_github_rerun():
    """Criterion 2: `rerun_lost_checks` returns without calling `rerun_failed_jobs`."""
    reader = _Reader({SERVER_URL: JOB_REFUSED}, {SERVER_URL: [BILLING_MESSAGE]})
    lost = rerun_lost_checks(reader, {"Server": SERVER_URL})
    assert lost.verdict is LostVerdict.REFUSED
    assert reader.reruns == [], "a re-run can never pass a job GitHub refused"
    assert lost.asked is False
    assert BILLING_MESSAGE in lost.detail


def test_a_refused_check_does_not_claim_the_runner_died():
    """The wording is the operator's only reading of the cause."""
    reader = _Reader({SERVER_URL: JOB_REFUSED}, {SERVER_URL: [BILLING_MESSAGE]})
    lost = rerun_lost_checks(reader, {"Server": SERVER_URL})
    assert "the runner died with no result" not in lost.detail


def test_a_dead_runner_keeps_its_single_rerun():
    """Criterion 3, over the existing `_job(died=True)` shape: steps present.

    #946 was ejected on a runner that lost communication 61 minutes in, then
    landed with the same tree. That re-run is not this ticket's to delete.
    """
    reader = _Reader({SERVER_URL: JOB_DIED}, {})
    lost = rerun_lost_checks(reader, {"Server": SERVER_URL})
    assert lost.verdict is LostVerdict.RERUNNING
    assert reader.reruns == [JOB_DIED.run_id]
    assert "the runner died with no result" in lost.detail


def test_a_zero_step_job_github_said_nothing_about_keeps_its_rerun():
    """Criterion 3's second test: zero steps, and the annotations page is empty.

    This is the case a classifier keyed on zero steps gets wrong, and it is the
    one GitHub published no reason for, so a re-run can still tell us something.
    """
    reader = _Reader({SERVER_URL: JOB_REFUSED}, {SERVER_URL: []})
    lost = rerun_lost_checks(reader, {"Server": SERVER_URL})
    assert lost.verdict is LostVerdict.RERUNNING
    assert reader.reruns == [JOB_REFUSED.run_id]


def test_a_real_failure_is_still_judged_and_not_re_run():
    """Unchanged: a suite that ran and failed ejects, annotation or no annotation."""
    reader = _Reader({SERVER_URL: JOB_REAL_FAILURE}, {SERVER_URL: [EXIT_CODE_MESSAGE]})
    lost = rerun_lost_checks(reader, {"Server": SERVER_URL})
    assert lost.verdict is LostVerdict.JUDGED
    assert reader.reruns == []


def test_one_refused_beside_one_dead_runner_is_not_re_run():
    """A mixed stop: the refusal is the fact that governs, because no retry helps."""
    reader = _Reader(
        {SERVER_URL: JOB_REFUSED, CLIENT_URL: JOB_DIED},
        {SERVER_URL: [BILLING_MESSAGE]},
    )
    lost = rerun_lost_checks(reader, {"Server": SERVER_URL, "Client": CLIENT_URL})
    assert lost.verdict is LostVerdict.REFUSED
    assert reader.reruns == []


def test_an_unreadable_annotation_read_does_not_become_a_refusal():
    """The merge queue's half of risk 2: GitHub down is not GitHub refusing."""

    class _Angry(_Reader):
        def failure_annotations(self, url: str) -> list[str]:
            raise GitHubReadError("GitHub did not answer within 30s")

    reader = _Angry({SERVER_URL: JOB_REFUSED}, {})
    with pytest.raises(GitHubReadError):
        rerun_lost_checks(reader, {"Server": SERVER_URL})


# -- Criterion 4: the ship probe -------------------------------------------------


def test_a_refused_pr_is_not_green_to_the_ship_probe():
    """`_NON_GREEN` is (FAILING, PENDING); a refused PR would read as shipped."""
    assert CIStatus.NEVER_STARTED in done_ticket_ship._NON_GREEN


def test_a_refused_pr_does_not_raise_a_failing_ship_violation():
    """Criterion 4: never `ShipReason.FAILING` — that is the false claim itself.

    Reusing FAILING would put the ticket's own false claim back on the Needs-you
    home surface, which criterion 5 removes from the Checks column.
    """
    assert ShipReason.NEVER_STARTED.value == "never_started"
    assert ShipReason.NEVER_STARTED is not ShipReason.FAILING


# -- Criterion 5: the review tier ------------------------------------------------


def _status(**kwargs) -> PullRequestStatus:
    fields = {
        "number": 86,
        "url": "https://github.com/laazer/loremaker/pull/86",
        "title": "Carry a product",
        "state": PullRequestState.OPEN,
        "is_draft": False,
        "base": "main",
        "head": "feature",
        "additions": 1,
        "deletions": 0,
        "changed_files": 1,
        "review": PullRequestReview.REVIEW_REQUIRED,
        "has_conflicts": False,
        "checks": [],
        "body": "",
    }
    return PullRequestStatus(**{**fields, **kwargs})


@pytest.mark.parametrize(
    "review",
    [
        PullRequestReview.REVIEW_REQUIRED,
        PullRequestReview.APPROVED,
        PullRequestReview.NOT_REQUIRED,
    ],
)
def test_a_refused_pr_is_to_review_whatever_its_review_says(review):
    """The branch sits BEFORE the APPROVED arm, or an approved PR reads Ready to merge.

    NEEDS_WORK says "the author owes a fix", which is the claim this ticket stops.
    """
    tier = workspace_pull_requests.tier_for(_status(review=review), CIStatus.NEVER_STARTED)
    assert tier is PullRequestReviewTier.TO_REVIEW


def test_a_refused_draft_is_still_a_draft():
    """Ordering above the new branch is unchanged: draft and conflicts win."""
    assert (
        workspace_pull_requests.tier_for(_status(is_draft=True), CIStatus.NEVER_STARTED)
        is PullRequestReviewTier.DRAFT
    )
    assert (
        workspace_pull_requests.tier_for(_status(has_conflicts=True), CIStatus.NEVER_STARTED)
        is PullRequestReviewTier.CONFLICTING
    )


def test_changes_requested_still_needs_work_on_a_refused_pr():
    """A person asked for changes: that is a claim about the code, and it stands."""
    status = _status(review=PullRequestReview.CHANGES_REQUESTED)
    tier = workspace_pull_requests.tier_for(status, CIStatus.NEVER_STARTED)
    assert tier is PullRequestReviewTier.NEEDS_WORK


def test_a_failing_pr_still_needs_work():
    """Out of scope: a genuinely failing check keeps every path it has today."""
    assert (
        workspace_pull_requests.tier_for(_status(), CIStatus.FAILING)
        is PullRequestReviewTier.NEEDS_WORK
    )


# -- Criterion 8, D8: the card's one closing condition ---------------------------


def _gh_hiccup(args, **_kwargs) -> subprocess.CompletedProcess:
    """`gh` for the same refused commit, with the annotation read failing."""
    argv = " ".join(str(arg) for arg in args)
    if "annotations" in argv:
        return subprocess.CompletedProcess(["gh"], 1, stdout="", stderr="HTTP 503")
    if "actions/jobs/" in argv:
        return subprocess.CompletedProcess(
            ["gh"], 0, stdout=JOB_REFUSED.model_dump_json(), stderr=""
        )
    return subprocess.CompletedProcess(["gh"], 1, stdout="", stderr=f"log not found: {LOOP_JOB_ID}")


@pytest.mark.parametrize("poll", ["skipped", "hiccup"])
def test_the_card_closes_only_when_a_check_run_reached_its_first_step(
    session, workspace, done_ticket, refused_pr, gh_logs, poll
):
    """D8: the card closes the first time a check run reaches its first step.

    `observe` closes it on any verdict that is not NEVER_STARTED or PENDING, and
    two of those verdicts are reached with no check run having run a step:

    * ``skipped`` — a person pressed Skip CI check on the refused commit, which
      is the natural move while every job in the workspace is refused. The next
      poll of that PR closes the workspace's only card naming the account
      action, stamps it `resolved_by="automation"`, and nothing re-files it for
      that commit, because a SKIPPED row is never re-judged.
    * ``hiccup`` — the refusal read failed on a later commit, which leaves the
      verdict FAILING by design (a GitHub hiccup must not invent a verdict).
      That fallback must not also close the card: the refusal is still on, and
      the card flaps out of the inbox and back on the next clean poll.

    Both are tested together because the defect is the closing *condition*, not
    either route to it: a fix that special-cases one leaves the other.
    """
    first, _ = _observe(session, done_ticket, workspace, refused_pr)
    assert first.status is CIStatus.NEVER_STARTED, "fixture: the refusal must be recorded"
    assert pending_cards(session, workspace), "fixture: the refusal must have filed its card"

    if poll == "skipped":
        CIService(session).skip_ci_check(done_ticket.id)
        later = refused_pr
    else:
        gh_logs.side_effect = _gh_hiccup
        later = refused_pr.model_copy(update={"head_sha": "c" * 40})

    session.refresh(done_ticket)
    result, _ = _observe(session, done_ticket, workspace, later)
    assert result.status is not CIStatus.NEVER_STARTED, "fixture: this poll is the non-refusal one"
    assert pending_cards(session, workspace), (
        "no check run reached its first step, so the card that names the account action must "
        f"still be in the inbox (the {poll} poll closed it)"
    )


#: A third-party status context that passed: a Vercel, codecov or Datadog check.
#: It has no runner, no job and no steps — `GhCheck` carries only `context` and
#: `state` for it — so its success is no evidence that GitHub ran anything.
THIRD_PARTY_PASSING = {
    "context": "codecov/project",
    "state": "SUCCESS",
    "targetUrl": "https://codecov.io/gh/o/r/pull/7",
}


def test_a_passing_third_party_status_does_not_close_the_card(
    session, workspace, done_ticket, refused_pr, gh_logs
):
    """D8: a check run reaching its first step is the card's one closing condition.

    `_a_step_ran` reads PASSING as "a runner reached every step of the check
    that passed", but a `statusCheckRollup` entry is not always a check run: a
    legacy StatusContext (codecov, Vercel, Datadog) reports only `context` and
    `state`, has no runner and no steps, and passes while every Actions job in
    the workspace is still refused. A commit whose checks are one such status —
    a PR whose paths trip no workflow's filter — therefore rolls up PASSING with
    no job having run, and closes the workspace's only card naming the account
    action. Nothing re-files it for a commit already judged NEVER_STARTED, so
    the operator loses the one surface that says to clear the billing.
    """
    first, _ = _observe(session, done_ticket, workspace, refused_pr)
    assert first.status is CIStatus.NEVER_STARTED, "fixture: the refusal must be recorded"
    assert pending_cards(session, workspace), "fixture: the refusal must have filed its card"

    later = _pr(done_ticket.branch, "d" * 40, THIRD_PARTY_PASSING)
    session.refresh(done_ticket)
    result, _ = _observe(session, done_ticket, workspace, later)
    assert result.status is CIStatus.PASSING, "fixture: a passing status rolls up PASSING"

    assert pending_cards(session, workspace), (
        "a third-party status has no runner and no steps, so no check run reached its first "
        "step and the card naming the account action must still be in the inbox"
    )


# -- Criterion 2: a read that failed is not "GitHub said no" --------------------


@pytest.mark.parametrize(
    ("failure", "expected_error"),
    [
        pytest.param("error", "API rate limit exceeded", id="the-read-failed"),
        pytest.param("unparseable", "unreadable annotations", id="the-answer-was-unreadable"),
    ],
)
def test_an_annotation_read_that_failed_does_not_strand_a_refused_commit(
    session, workspace, done_ticket, repo, gh_logs, failure, expected_error
):
    """Criterion 2, against a read that did not answer on the commit's first poll.

    `_attach_failure` writes `_ASKED_MARK` whenever `refused_checks` did not
    raise, and `failure_logs` never lets it raise for an annotations read: the
    error goes in `FailureLogs.errors` and the messages come back empty, which
    is indistinguishable from "GitHub published none". So one rate-limited or
    unparseable annotations read on a refused commit's first poll marks the row
    `GitHub was asked ... and it had not`, which is false, and criterion 10's
    bound then refuses every later poll the read that would correct it.

    The commit is `CIStatus.FAILING` for ever, no `CI refused:` card names the
    account action, and `trigger_auto_fix` dispatches the fix turn this ticket
    exists to stop -- while GitHub's billing annotation sits there, readable, on
    every poll after the first.

    Both shapes of a read that did not answer are covered, because they reach
    one line: a fix that only catches `GitHubReadError` leaves the other.
    """
    answered = {"yet": False}

    def answer(args, **_kwargs) -> subprocess.CompletedProcess:
        argv = " ".join(str(arg) for arg in args)
        if "annotations" in argv:
            if not answered["yet"]:
                if failure == "error":
                    raise GitHubReadError("API rate limit exceeded")
                return subprocess.CompletedProcess(["gh"], 0, stdout="{}", stderr="")
            return subprocess.CompletedProcess(
                ["gh"], 0, stdout=json.dumps(ANNOTATIONS_BILLING), stderr=""
            )
        if "actions/jobs/" in argv:
            return subprocess.CompletedProcess(
                ["gh"], 0, stdout=JOB_REFUSED.model_dump_json(), stderr=""
            )
        return subprocess.CompletedProcess(
            ["gh"], 1, stdout="", stderr=f"log not found: {LOOP_JOB_ID}"
        )

    gh_logs.side_effect = answer
    gh_logs.return_value = None
    pr = _pr(done_ticket.branch, _tip(repo, done_ticket.branch), FAILING)

    first, outcome = _observe(session, done_ticket, workspace, pr)
    assert first.status is CIStatus.FAILING, "a read that did not answer is not a verdict (AC1)"
    assert expected_error in (first.failure_summary or ""), "fixture: the read must have failed"
    assert _ASKED_MARK not in (first.failure_summary or ""), (
        "GitHub was asked and did not answer, so the row must not record that it answered -- "
        "the mark is what stops the next poll asking again (criterion 10)"
    )

    # GitHub is healthy again, and the billing annotation is still on the check.
    answered["yet"] = True
    session.refresh(done_ticket)
    later, retry = _observe(session, done_ticket, workspace, pr)
    assert later.id == first.id, "the same commit, not a new row"
    assert later.status is CIStatus.NEVER_STARTED, (
        "the refusal GitHub published is readable on this poll, so the commit GitHub refused "
        "must be NEVER_STARTED, not FAILING for ever"
    )
    assert BILLING_MESSAGE in (later.failure_summary or "")
    assert pending_cards(session, workspace), (
        "a never-started verdict raises the card that names the account action"
    )
    assert retry is None or not retry.dispatched, "no path retries a commit GitHub refused"
