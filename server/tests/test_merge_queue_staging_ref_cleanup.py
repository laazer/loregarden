"""After a landing the queue deletes its staging ref on GitHub, and says so when it cannot.

`delete_staging_ref` returns "" when the ref is gone (deleted now, or already),
and otherwise a reason the landing's detail carries as its cleanup. Every queue
test patches it out, so these drive it against a stubbed `gh`.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest import mock

import pytest
from loregarden.services import merge_queue_loop
from loregarden.services.merge_queue_loop import delete_staging_ref

BRANCH = "merge-queue/pr-42"


def _gh(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["gh"], returncode, stdout=stdout, stderr=stderr)


def _delete(answer: object) -> tuple[str, mock.MagicMock]:
    stub = mock.MagicMock(side_effect=[answer])
    with mock.patch.object(merge_queue_loop, "run_gh", stub):
        return delete_staging_ref(Path("/repo"), BRANCH), stub


def test_a_deleted_ref_is_done_and_the_delete_names_that_branch() -> None:
    said, gh = _delete(_gh(0))
    assert said == ""
    args = gh.call_args.args[0]
    assert args[:3] == ["api", "-X", "DELETE"]
    assert args[3].endswith(f"/git/refs/heads/{BRANCH}")


def test_no_branch_asks_github_nothing() -> None:
    gh = mock.MagicMock()
    with mock.patch.object(merge_queue_loop, "run_gh", gh):
        assert delete_staging_ref(Path("/repo"), "") == ""
    gh.assert_not_called()


def test_a_ref_already_gone_is_done() -> None:
    said, _ = _delete(_gh(1, stderr="gh: Reference does not exist (HTTP 422)"))
    assert said == ""


@pytest.mark.parametrize(
    ("stdout", "stderr", "reason"),
    [
        ("", "HTTP 403: Resource not accessible", "HTTP 403: Resource not accessible"),
        ('{"message": "Bad credentials"}', "", '{"message": "Bad credentials"}'),
        ("", "", "gh api DELETE failed"),
    ],
)
def test_a_refused_delete_says_why(stdout: str, stderr: str, reason: str) -> None:
    said, _ = _delete(_gh(1, stdout=stdout, stderr=stderr))
    assert said == f"could not delete {BRANCH}: {reason}"


@pytest.mark.parametrize(
    "error",
    [FileNotFoundError("gh"), subprocess.TimeoutExpired(["gh"], 30)],
)
def test_a_gh_that_could_not_run_says_so(error: Exception) -> None:
    said, _ = _delete(error)
    assert said.startswith(f"could not delete {BRANCH}: gh did not run: ")
