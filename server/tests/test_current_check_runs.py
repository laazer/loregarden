"""A check re-run on the same commit is judged by its latest run, everywhere it is read.

GitHub's rollup keeps every run of a check. A PR body edit re-runs `PR UX
section` on the same commit, so the superseded failure sat beside the new
success, and the PR cycle card, the merge queue and CI auto-fix all counted a
green PR as failing (PR #1498, 2026-12-18). `current_runs` keeps each check's
latest run, and every model that parses a rollup applies it.
"""

from __future__ import annotations

import pytest
from loregarden.services import ci_checks, merge_queue_github
from loregarden.services.tickets.ticket_pull_request import (
    GhCheck,
    GhPullRequest,
    PullRequestCheckOutcome,
    current_runs,
    pull_request_status,
)


def _run(name: str, conclusion: str, started: str | None, workflow: str = "PR UX section") -> dict:
    return {
        "__typename": "CheckRun",
        "name": name,
        "status": "COMPLETED" if conclusion else "QUEUED",
        "conclusion": conclusion or None,
        "startedAt": started,
        "detailsUrl": f"https://ci/{name}/{started}",
        "workflowName": workflow,
    }


#: PR #1498's rollup, as `gh pr view --json statusCheckRollup` gave it.
FAILED_THEN_PASSED = [
    _run("PR UX section", "FAILURE", "2026-12-18T14:55:52Z"),
    _run("Server (Python)", "SUCCESS", "2026-12-18T14:55:50Z", workflow="CI"),
    _run("PR UX section", "SUCCESS", "2026-12-18T15:04:34Z"),
]


def _gh_pr(checks: list[dict]) -> GhPullRequest:
    return GhPullRequest.model_validate(
        {
            "number": 1498, "url": "https://github.com/o/r/pull/1498", "title": "t",
            "state": "OPEN", "isDraft": False, "baseRefName": "main", "headRefName": "chat/x",
            "additions": 1, "deletions": 1, "changedFiles": 1, "reviewDecision": "",
            "mergeable": "MERGEABLE", "statusCheckRollup": checks, "body": "",
        }
    )  # fmt: skip


def test_a_re_run_that_passed_replaces_the_failure_it_superseded():
    status = pull_request_status(_gh_pr(FAILED_THEN_PASSED))
    assert [(c.name, c.outcome) for c in status.checks] == [
        ("Server (Python)", PullRequestCheckOutcome.PASSING),
        ("PR UX section", PullRequestCheckOutcome.PASSING),
    ]


def test_a_re_run_that_failed_still_fails():
    rollup = [
        _run("PR UX section", "SUCCESS", "2026-12-18T14:55:52Z"),
        _run("PR UX section", "FAILURE", "2026-12-18T15:04:34Z"),
    ]
    assert [c.conclusion for c in current_runs([GhCheck.model_validate(r) for r in rollup])] == [
        "FAILURE"
    ]


def test_a_queued_re_run_is_the_newest_and_reads_pending():
    rollup = [
        _run("PR UX section", "FAILURE", "2026-12-18T14:55:52Z"),
        _run("PR UX section", "", None),
    ]
    status = pull_request_status(_gh_pr(rollup))
    assert [c.outcome for c in status.checks] == [PullRequestCheckOutcome.PENDING]


def test_two_workflows_same_named_jobs_stay_apart():
    rollup = [
        _run("test", "FAILURE", "2026-12-18T14:00:00Z", workflow="CI"),
        _run("test", "SUCCESS", "2026-12-18T15:00:00Z", workflow="Nightly"),
    ]
    kept = current_runs([GhCheck.model_validate(r) for r in rollup])
    assert [(c.workflow_name, c.conclusion) for c in kept] == [
        ("CI", "FAILURE"),
        ("Nightly", "SUCCESS"),
    ]


def _graphql_node(run: dict) -> dict:
    """The same run as a GraphQL `statusCheckRollup` node (`ROLLUP_CHECK_FIELDS`)."""
    node = {key: value for key, value in run.items() if key != "workflowName"}
    node["checkSuite"] = {"workflowRun": {"workflow": {"name": run["workflowName"]}}}
    return node


@pytest.mark.parametrize(
    "parse",
    [
        lambda nodes: ci_checks._GhCheckNodes.model_validate({"nodes": nodes}).nodes,
        lambda nodes: merge_queue_github._Contexts.model_validate({"nodes": nodes}).nodes,
    ],
    ids=["ci_checks", "merge_queue_github"],
)
def test_every_graphql_reader_judges_the_latest_run(parse):
    checks = parse([_graphql_node(run) for run in FAILED_THEN_PASSED])
    assert [(c.workflow_name, c.name, c.conclusion) for c in checks] == [
        ("CI", "Server (Python)", "SUCCESS"),
        ("PR UX section", "PR UX section", "SUCCESS"),
    ]
    assert ci_checks.failing_checks(checks) == []


def test_every_graphql_query_asks_for_what_tells_runs_apart():
    for query in (
        ci_checks.HEAD_CHECKS_FIELDS,
        merge_queue_github._PR_QUERY,
        merge_queue_github._COMMIT_CHECKS_QUERY,
    ):
        assert "startedAt" in query and "workflowRun { workflow { name } }" in query
