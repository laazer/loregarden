"""A job GitHub refused to run is not a result about the code (lg-carry-product-3563).

The reason GitHub gives for refusing lives in the check run's annotations, which
this module never read: `gh run view --job <id> --log-failed` answers
`log not found: <job id>` for a job that never started, and that became an entry
in `FailureLogs.errors` with no text at all. So every reader saw FAILURE, found
no log, and cut again.

These tests cover criteria 1, 2 and 3: the annotation read, the verdict, and the
dead-runner sub-case the verdict must NOT swallow.

The API they pin, which does not exist yet:

* ``CIStatus.NEVER_STARTED``
* ``ci_checks.FailureLogs.annotations: dict[str, list[str]]`` — `check_key` (the
  check RUN, not its display name) to its failure-level annotation messages, a
  field distinct from ``text`` and ``errors``
* ``ci_never_started.failure_annotations(repo_root, job_id) -> list[str]`` — one
  REST read, first page, failure level only; raises ``GitHubReadError``
* ``ci_never_started.refused_by_github(job, *, log, messages) -> bool`` — the
  classifier: no steps, no readable log, at least one failure-level message
* ``ci_checks.rollup(checks, refused=())`` / ``required_rollup(checks, refused=())``
  — the verdict is passed in, not fetched (spec R2)

**Samples.** Every annotation and job payload below was read from live GitHub on
2027-01-01 with the command in its own comment, then trimmed. The near miss is
`ANNOTATIONS_REAL_FAILURE`: an ordinary pytest failure also carries a
failure-level annotation ("Process completed with exit code 1."), so a classifier
that keys on the annotation alone calls a real test failure never-started.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import CIStatus
from loregarden.services import github_pr_listing
from loregarden.services.actions_jobs import ActionsJob
from loregarden.services.ci_checks import (
    check_key,
    failure_logs,
    refused_checks,
    required_rollup,
    rollup,
)
from loregarden.services.ci_never_started import failure_annotations, refused_by_github
from loregarden.services.github_pr_listing import GitHubReadError
from loregarden.services.tickets.ticket_pull_request import GhCheck

# -- Recorded GitHub payloads ---------------------------------------------------

#: The billing refusal. `gh api repos/laazer/loremaker/check-runs/162115603768/annotations`
#: (2027-01-01). One entry, failure level, 173 characters of prose for a person.
BILLING_MESSAGE = (
    "The job was not started because recent account payments have failed or your "
    "spending limit needs to be increased. Please check the 'Billing & plans' "
    "section in your settings"
)
ANNOTATIONS_BILLING = [
    {
        "path": ".github",
        "blob_href": "https://github.com/laazer/loremaker/blob/e36f1383/.github",
        "start_line": 1,
        "start_column": None,
        "end_line": 1,
        "end_column": None,
        "annotation_level": "failure",
        "title": "",
        "message": BILLING_MESSAGE,
        "raw_details": "",
    }
]

#: A PASSING check's annotations. `gh api repos/laazer/loregarden/check-runs/164585528946/
#: annotations` (2027-01-01). Warning and notice levels only — this is the text an
#: unfiltered read would put into every CI brief.
NODE_20_MESSAGE = (
    "Node.js 20 is deprecated. The following actions target Node.js 20 but are "
    "being forced to run on Node.js 24: actions/checkout@v4. For more information "
    "see: https://github.blog/changelog/2025-09-19-deprecation-of-node-20-on-github-"
    "actions-runners/"
)
ANNOTATIONS_GREEN = [
    {"annotation_level": "warning", "title": "", "message": NODE_20_MESSAGE},
    {
        "annotation_level": "notice",
        "title": "Server tests reused",
        "message": "Server (Python) passed on this tree (a659920d5e3b) for #1699 at 014edf2e2110",
    },
]

#: THE NEAR MISS. A genuine pytest failure, 15 steps, a log `gh` can read — and a
#: failure-level annotation of its own. `gh api repos/laazer/loregarden/check-runs/
#: 164609908741/annotations` (2027-01-01).
EXIT_CODE_MESSAGE = "Process completed with exit code 1."
ANNOTATIONS_REAL_FAILURE = [
    {"annotation_level": "warning", "title": "", "message": NODE_20_MESSAGE},
    {"annotation_level": "failure", "title": "", "message": EXIT_CODE_MESSAGE},
]

#: The refused job. `gh api repos/laazer/loremaker/actions/jobs/162115603768`
#: (2027-01-01): completed, failure, attempt 1, and no steps at all.
JOB_REFUSED = ActionsJob.model_validate({"run_id": 52408863062, "run_attempt": 1, "steps": []})

#: The near miss's job. `gh api repos/laazer/loregarden/actions/jobs/164609908741`
#: (2027-01-01), trimmed to the steps that matter: nine that passed, then Pytest.
JOB_REAL_FAILURE = ActionsJob.model_validate(
    {
        "run_id": 53157369001,
        "run_attempt": 1,
        "steps": [
            {"name": "Set up job", "status": "completed", "conclusion": "success"},
            {"name": "Install dependencies", "status": "completed", "conclusion": "success"},
            {"name": "Pytest", "status": "completed", "conclusion": "failure"},
        ],
    }
)

#: A runner that died: steps present, one of them never ended (#946). Zero steps is
#: not what separates these two, which is why the classifier reads the annotation.
JOB_DIED = ActionsJob.model_validate(
    {
        "run_id": 53157369001,
        "run_attempt": 1,
        "steps": [
            {"name": "Ruff", "status": "completed", "conclusion": "success"},
            {"name": "Pytest", "status": "in_progress", "conclusion": None},
        ],
    }
)

#: The second never-started cause this ticket records, so the verdict cannot be
#: keyed on the words "Billing" or "spending limit".
ENOSPC_MESSAGE = "No space left on device"

JOB_ID = "162115603768"
JOB_URL = f"https://github.com/laazer/loremaker/actions/runs/52408863062/job/{JOB_ID}"
#: What `gh run view --job <id> --log-failed` answers for a job that never started.
LOG_NOT_FOUND = f"log not found: {JOB_ID}"
REAL_LOG = "FAILED tests/test_x.py::test_y - assert 1 == 2\n"


def _check(name: str, conclusion: str, *, url: str = JOB_URL) -> GhCheck:
    return GhCheck.model_validate(
        {"name": name, "status": "COMPLETED", "conclusion": conclusion, "detailsUrl": url}
    )


def _ok(stdout: str) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["gh"], 0, stdout=stdout, stderr="")


def _fail(stderr: str) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["gh"], 1, stdout="", stderr=stderr)


class _Gh:
    """`gh` answering the two reads this path makes, and recording both.

    A stub rather than a mock of the module under test: `failure_logs` calls the
    real `read_gh`, so the argv it builds, its parsing and its error handling all
    run. ``calls`` is here for the one assertion that is about a read NOT made.
    """

    def __init__(self, *, log: object = REAL_LOG, annotations: object = None) -> None:
        self.log = log
        self.annotations = [] if annotations is None else annotations
        self.calls: list[list[str]] = []

    def __call__(self, args, **_kwargs) -> subprocess.CompletedProcess:
        self.calls.append(list(args))
        answer = self.annotations if self._is_annotations(args) else self.log
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, subprocess.CompletedProcess):
            return answer
        return _ok(answer if isinstance(answer, str) else json.dumps(answer))

    @staticmethod
    def _is_annotations(args) -> bool:
        return any("annotations" in str(arg) for arg in args)

    @property
    def annotation_reads(self) -> list[list[str]]:
        return [call for call in self.calls if self._is_annotations(call)]


@pytest.fixture(name="gh")
def gh_fixture():
    """Patch `run_gh`, the one process boundary, and hand the test the stub."""

    def _install(**kwargs) -> _Gh:
        stub = _Gh(**kwargs)
        patcher = mock.patch.object(github_pr_listing, "run_gh", side_effect=stub)
        patcher.start()
        stubs.append(patcher)
        return stub

    stubs: list = []
    try:
        yield _install
    finally:
        for patcher in stubs:
            patcher.stop()


# -- Criterion 1: the annotation read -------------------------------------------


def test_a_refused_jobs_annotation_is_reported_apart_from_the_errors(gh):
    """The whole defect: the one string naming the cause is fetched and carried."""
    gh(log=_fail(LOG_NOT_FOUND), annotations=ANNOTATIONS_BILLING)
    logs = failure_logs(Path("/repo"), [_check("Server", "FAILURE")])
    assert logs.annotations == {JOB_ID: [BILLING_MESSAGE]}
    # The log read still failed, and still says so: the annotation is extra, not
    # a replacement. A defect that reports the reason and hides that no log was
    # read would pass a test asserting only the first of these.
    assert any(LOG_NOT_FOUND in error for error in logs.errors)
    assert logs.text == ""
    assert BILLING_MESSAGE not in logs.text
    assert not any(BILLING_MESSAGE in error for error in logs.errors)


def test_the_annotation_is_read_with_the_job_id_the_details_url_names(gh):
    """`actions_job_id` already yields the id the annotations endpoint accepts.

    Pinned because the plan dropped a second source for this argument
    (`CheckRun.databaseId`) on the evidence that these are the same number.
    """
    stub = gh(log=_fail(LOG_NOT_FOUND), annotations=ANNOTATIONS_BILLING)
    failure_logs(Path("/repo"), [_check("Server", "FAILURE")])
    (read,) = stub.annotation_reads
    assert any(arg.endswith(f"check-runs/{JOB_ID}/annotations") for arg in read)


@pytest.mark.parametrize("log", [_fail(LOG_NOT_FOUND), _ok(""), _ok("   \n")])
def test_an_unreadable_or_empty_log_both_ask_for_the_annotation(gh, log):
    """Criterion 1 names two triggers: the read failed, or it came back empty.

    Whitespace is the boundary an `if log:` guard gets wrong — `gh` exiting 0 with
    a blank line is no log, not a log.
    """
    gh(log=log, annotations=ANNOTATIONS_BILLING)
    logs = failure_logs(Path("/repo"), [_check("Server", "FAILURE")])
    assert logs.annotations == {JOB_ID: [BILLING_MESSAGE]}


def test_warning_and_notice_annotations_appear_in_no_field(gh):
    """Three passing loregarden checks carry 2, 1 and 11 of these."""
    gh(log=_fail(LOG_NOT_FOUND), annotations=ANNOTATIONS_GREEN)
    logs = failure_logs(Path("/repo"), [_check("Server", "FAILURE")])
    assert logs.annotations == {}
    whole = logs.text + " ".join(logs.errors) + json.dumps(logs.annotations)
    assert "Node.js 20" not in whole
    assert "Server tests reused" not in whole


def test_a_check_whose_log_reads_is_never_asked_for_annotations(gh):
    """Kills "read the annotations for every failing check".

    An ordinary pytest failure carries a failure-level annotation of its own
    (`ANNOTATIONS_REAL_FAILURE`), so asking unconditionally would put
    "Process completed with exit code 1." on the brief for every red PR and
    hand the classifier a message on a job that ran.
    """
    stub = gh(log=REAL_LOG, annotations=ANNOTATIONS_REAL_FAILURE)
    logs = failure_logs(Path("/repo"), [_check("Server", "FAILURE")])
    assert stub.annotation_reads == []
    assert logs.annotations == {}
    assert REAL_LOG.strip() in logs.text


def test_a_passing_check_is_not_asked_for_annotations(gh):
    stub = gh(log=REAL_LOG, annotations=ANNOTATIONS_REAL_FAILURE)
    logs = failure_logs(Path("/repo"), [_check("Server", "SUCCESS")])
    assert stub.calls == []
    assert logs.annotations == {}


@pytest.mark.parametrize(
    "answer",
    [_fail("HTTP 404: Not Found"), _fail("gh: Not Found (HTTP 404)"), _fail("HTTP 503")],
)
def test_a_failed_annotation_read_yields_no_messages_and_an_error(gh, answer):
    """Risk 2: a GitHub hiccup must not become a verdict no path retries.

    Failing in this direction turns a hiccup into silence, not into a verdict.
    """
    gh(log=_fail(LOG_NOT_FOUND), annotations=answer)
    logs = failure_logs(Path("/repo"), [_check("Server", "FAILURE")])
    assert logs.annotations == {}
    assert any("Server" in error for error in logs.errors)
    assert len(logs.errors) == 2, "the log read and the annotation read each say so"


def test_an_annotation_read_that_cannot_be_parsed_does_not_raise(gh):
    """Corrupt input: `failure_logs` names the trouble, it does not propagate it."""
    gh(log=_fail(LOG_NOT_FOUND), annotations=_ok("not json at all"))
    logs = failure_logs(Path("/repo"), [_check("Server", "FAILURE")])
    assert logs.annotations == {}
    assert any("Server" in error for error in logs.errors)


def test_an_annotations_page_with_nothing_on_it_is_not_an_error(gh):
    """The empty boundary: GitHub published nothing, which is criterion 3's case."""
    gh(log=_fail(LOG_NOT_FOUND), annotations=[])
    logs = failure_logs(Path("/repo"), [_check("Server", "FAILURE")])
    assert logs.annotations == {}
    assert len(logs.errors) == 1, "only the log read failed"


def test_a_check_that_is_not_an_actions_job_is_unchanged(gh):
    stub = gh(log=_fail(LOG_NOT_FOUND), annotations=ANNOTATIONS_BILLING)
    logs = failure_logs(Path("/repo"), [_check("Codecov", "FAILURE", url="https://cc.io/1")])
    assert stub.calls == []
    assert logs.annotations == {}
    assert any("not a GitHub Actions job" in error for error in logs.errors)


def test_each_checks_messages_are_attributed_to_it(gh):
    """Two refused checks on one commit: neither message is filed under the other."""
    other = "https://github.com/laazer/loremaker/actions/runs/52408863062/job/999"

    def answer(args, **_kwargs):
        if "annotations" not in " ".join(str(a) for a in args):
            return _fail(LOG_NOT_FOUND)
        message = BILLING_MESSAGE if JOB_ID in " ".join(str(a) for a in args) else ENOSPC_MESSAGE
        return _ok(json.dumps([{"annotation_level": "failure", "message": message, "title": ""}]))

    with mock.patch.object(github_pr_listing, "run_gh", side_effect=answer):
        logs = failure_logs(
            Path("/repo"), [_check("Server", "FAILURE"), _check("Client", "FAILURE", url=other)]
        )
    assert logs.annotations == {JOB_ID: [BILLING_MESSAGE], "999": [ENOSPC_MESSAGE]}


def test_two_failing_runs_of_one_name_are_told_apart_end_to_end():
    """Criterion 2, the whole class: one refused run beside one GitHub said nothing about.

    Both runs are called `Server`, both have zero steps and no readable log, and
    only one of them carries a failure-level annotation. Keyed on the name, the
    refused run's billing sentence is read as the other run's reason too, both
    go into `refused`, and the commit reads NEVER_STARTED with a check on it
    that GitHub never explained — the dead-runner sub-case criterion 3 keeps.
    """
    refused_url = JOB_URL
    silent_url = JOB_URL.replace(JOB_ID, "777")
    checks = [_check("Server", "FAILURE"), _check("Server", "FAILURE", url=silent_url)]

    def answer(args, **_kwargs):
        argv = " ".join(str(arg) for arg in args)
        if "annotations" in argv:
            page = ANNOTATIONS_BILLING if f"check-runs/{JOB_ID}/" in argv else []
            return _ok(json.dumps(page))
        if "actions/jobs/" in argv:
            return _ok(JOB_REFUSED.model_dump_json())
        return _fail(LOG_NOT_FOUND)

    with mock.patch.object(github_pr_listing, "run_gh", side_effect=answer):
        logs = failure_logs(Path("/repo"), checks)
        refused = refused_checks(Path("/repo"), checks, logs)

    assert set(logs.annotations) == {JOB_ID}, "the silent run has no reason of its own"
    assert set(refused) == {JOB_ID}, f"only the run GitHub named was refused ({refused_url})"
    assert rollup(checks, refused=tuple(refused)) is CIStatus.FAILING


def test_failure_annotations_reads_only_the_first_page(gh):
    """Annotation pagination is out of scope: no `--paginate`, no pager."""
    stub = gh(annotations=ANNOTATIONS_BILLING)
    assert failure_annotations(Path("/repo"), JOB_ID) == [BILLING_MESSAGE]
    (read,) = stub.annotation_reads
    assert "--paginate" not in read


def test_failure_annotations_raises_rather_than_returning_empty(gh):
    """ "GitHub published none" and "GitHub could not be asked" stay distinguishable."""
    gh(annotations=_fail("HTTP 404"))
    with pytest.raises(GitHubReadError, match="404"):
        failure_annotations(Path("/repo"), JOB_ID)


# -- Criterion 2 and 3: the classifier ------------------------------------------


@pytest.mark.parametrize("message", [BILLING_MESSAGE, ENOSPC_MESSAGE])
def test_no_steps_no_log_and_a_failure_annotation_is_a_refusal(message):
    """Both recorded causes, and the verdict reads the level, never the words."""
    assert refused_by_github(JOB_REFUSED, log="", messages=[message]) is True


def test_a_real_test_failure_is_not_a_refusal_even_with_its_own_annotation():
    """THE NEAR MISS. 15 steps, a readable log, and a failure-level annotation.

    Kills a classifier keyed on the annotation alone. Recorded today on
    laazer/loregarden job 164609908741.
    """
    assert refused_by_github(JOB_REAL_FAILURE, log=REAL_LOG, messages=[EXIT_CODE_MESSAGE]) is False


def test_a_job_with_steps_whose_log_could_not_be_read_is_not_a_refusal():
    """The log read fails for reasons other than a missing job.

    Five merge-queue ejections carry "run N is still in progress" and nothing
    else. Steps present means a runner reached them, so this is not a refusal
    however the log read went.
    """
    assert refused_by_github(JOB_REAL_FAILURE, log="", messages=[EXIT_CODE_MESSAGE]) is False
    assert refused_by_github(JOB_DIED, log="", messages=[EXIT_CODE_MESSAGE]) is False


def test_a_readable_log_is_not_a_refusal_even_with_no_steps():
    """Contradictory input: believe the log. Something ran and said something."""
    assert refused_by_github(JOB_REFUSED, log=REAL_LOG, messages=[BILLING_MESSAGE]) is False


def test_no_failure_level_annotation_is_not_a_refusal():
    """Criterion 3's sub-case: zero steps and GitHub said nothing."""
    assert refused_by_github(JOB_REFUSED, log="", messages=[]) is False


def test_a_job_github_would_not_show_is_not_a_refusal():
    """Null input: `failed_job` answers None for a check with no Actions job."""
    assert refused_by_github(None, log="", messages=[BILLING_MESSAGE]) is False


def test_the_classifier_is_deterministic():
    """Same input, same answer, and no argument is consumed in the asking."""
    messages = [BILLING_MESSAGE]
    first = refused_by_github(JOB_REFUSED, log="", messages=messages)
    assert refused_by_github(JOB_REFUSED, log="", messages=messages) is first
    assert messages == [BILLING_MESSAGE]


# -- Criterion 2: the rollup ----------------------------------------------------

_FAILING = _check("Server", "FAILURE")
_OTHER_FAILING = _check("Client", "FAILURE", url=JOB_URL.replace(JOB_ID, "999"))
_PASSING = _check("Gates", "SUCCESS", url=JOB_URL.replace(JOB_ID, "555"))
#: A second failing run of the SAME display name: the collision criterion 2 names.
_TWIN_FAILING = _check("Server", "FAILURE", url=JOB_URL.replace(JOB_ID, "777"))
_RUNNING = GhCheck.model_validate({"name": "Late", "status": "IN_PROGRESS", "conclusion": ""})
_SKIPPED = GhCheck.model_validate(
    {"name": "Skipped", "status": "COMPLETED", "conclusion": "SKIPPED"}
)


@pytest.mark.parametrize(
    ("checks", "refused", "expected"),
    [
        # Every failing check was refused: nothing judged the code.
        ([_FAILING], (JOB_ID,), CIStatus.NEVER_STARTED),
        ([_FAILING, _PASSING], (JOB_ID,), CIStatus.NEVER_STARTED),
        ([_FAILING, _SKIPPED], (JOB_ID,), CIStatus.NEVER_STARTED),
        ([_FAILING, _OTHER_FAILING], (JOB_ID, "999"), CIStatus.NEVER_STARTED),
        # One refused beside one genuinely failed: the code IS judged. Criterion 2.
        ([_FAILING, _OTHER_FAILING], (JOB_ID,), CIStatus.FAILING),
        # Pending still wins over everything: the run has not finished answering.
        ([_FAILING, _RUNNING], (JOB_ID,), CIStatus.PENDING),
        # No refusal named: today's answers, unchanged.
        ([_FAILING], (), CIStatus.FAILING),
        ([_PASSING], (), CIStatus.PASSING),
        ([_SKIPPED], (), CIStatus.SKIPPED),
        ([], (), CIStatus.PENDING),
        # Two failing runs of ONE display name, one of them refused: the code was
        # judged, by the run that was not refused. Criterion 2's collision.
        ([_FAILING, _TWIN_FAILING], (JOB_ID,), CIStatus.FAILING),
        ([_FAILING, _TWIN_FAILING], (JOB_ID, "777"), CIStatus.NEVER_STARTED),
        # A check run that is not failing decides nothing.
        ([_FAILING, _PASSING], ("555",), CIStatus.FAILING),
        ([_PASSING], (JOB_ID,), CIStatus.PASSING),
    ],
)
def test_rollup_reads_a_refused_check_apart_from_a_failed_one(checks, refused, expected):
    assert rollup(checks, refused=refused) is expected


def test_check_key_is_the_run_and_check_name_is_only_what_it_is_called():
    """Criterion 2: a display name is not an identity, and two runs can share one."""
    assert check_key(_FAILING) == JOB_ID
    assert check_key(_TWIN_FAILING) == "777"
    assert check_key(_FAILING) != check_key(_TWIN_FAILING)
    nameless = GhCheck.model_validate({"context": "codecov", "state": "FAILURE"})
    assert check_key(nameless) == "codecov", "no Actions job and no URL: all GitHub gave"


def test_rollup_without_a_refusal_argument_is_todays_answer():
    """Every existing caller must keep compiling and keep its verdict."""
    assert rollup([_FAILING]) is CIStatus.FAILING


def test_required_rollup_carries_the_refusal_through():
    """`required_rollup` delegates, so the argument must reach `rollup`."""
    assert required_rollup([_FAILING], refused=(JOB_ID,)) is CIStatus.NEVER_STARTED
    assert required_rollup([_FAILING], refused=()) is CIStatus.FAILING


def test_never_started_is_its_own_member_and_not_spelled_like_a_failure():
    """The value reaches the database and three client unions; pin it once."""
    assert CIStatus.NEVER_STARTED.value == "never_started"
    assert CIStatus.NEVER_STARTED is not CIStatus.FAILING
