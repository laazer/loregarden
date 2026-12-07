"""Which commit the server booted on and the page loaded, each against main.

"Is there a way to tell if the server picked the changes up?" had no answer in
the app: the checkout's head moves on every follow-main tick, while the process
reloads only for `server/` changes and only once runs are idle. These run the
version read over a real repository whose `origin/main` has moved past the
running build.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import pytest
from fastapi.testclient import TestClient
from loregarden.dev_supervisor import STATE_DIR
from loregarden.models.domain import FollowMainState
from loregarden.services.follow_main_status import FOLLOW_FILE
from loregarden.services.running_version import running_version
from tests.worktree_helpers import commit_on, git, make_repo


@dataclass
class History:
    repo: Path
    #: The build both halves loaded.
    booted: str
    #: main's tip: one server change, two client changes and a docs change later.
    main: str


@pytest.fixture(name="history")
def history_fixture(tmp_path: Path) -> History:
    repo = make_repo(tmp_path)
    commit_on(repo, "main", "server/app.py", "server v1")
    booted = commit_on(repo, "main", "client/app.tsx", "client v1")
    commit_on(repo, "main", "server/app.py", "server v2")
    commit_on(repo, "main", "client/app.tsx", "client v2")
    commit_on(repo, "main", "client/app.css", "client css")
    main = commit_on(repo, "main", "docs/notes.md", "docs only")
    git(repo, "update-ref", "refs/remotes/origin/main", main)
    return History(repo=repo, booted=booted, main=main)


BOOTED_AT = datetime(2026, 12, 2, tzinfo=timezone.utc)


def _booted_on(head: str, booted_at: datetime | None = BOOTED_AT):
    return mock.patch(
        "loregarden.services.running_version.running_build", return_value=(head, booted_at)
    )


def test_a_server_booted_before_a_server_change_counts_only_that_change(history: History):
    with _booted_on(history.booted):
        version = running_version(history.repo, "main", "")

    assert version.main is not None and version.main.sha == history.main
    assert version.server.running is not None and version.server.running.sha == history.booted
    assert version.server.behind == 1
    assert version.server.error == ""
    assert version.client is None


def test_the_page_counts_the_client_changes_it_has_not_loaded(history: History):
    with _booted_on(history.main):
        version = running_version(history.repo, "main", history.booted[:12])

    assert version.server.behind == 0
    assert version.client is not None
    assert version.client.running is not None and version.client.running.sha == history.booted
    assert version.client.behind == 2


@pytest.mark.parametrize(
    ("head", "booted_at", "message"),
    [
        ("", None, "has not recorded"),
        ("", datetime(2026, 12, 2, tzinfo=timezone.utc), "could not read"),
    ],
)
def test_an_unknown_server_build_is_an_error_not_up_to_date(
    history: History, head: str, booted_at: datetime | None, message: str
):
    with _booted_on(head, booted_at):
        version = running_version(history.repo, "main", "")

    assert version.server.behind is None
    assert message in version.server.error


def test_a_page_commit_the_checkout_does_not_have_is_an_error(history: History):
    with _booted_on(history.main):
        version = running_version(history.repo, "main", "0" * 40)

    assert version.client is not None
    assert version.client.behind is None
    assert version.client.error


def test_a_missing_main_ref_is_reported(history: History):
    with _booted_on(history.main):
        version = running_version(history.repo, "trunk", "")

    assert version.main is None
    assert "origin/trunk" in version.main_error
    assert version.server.behind is None and version.server.error


def test_follow_mains_last_outcome_comes_along(history: History):
    state_dir = history.repo / STATE_DIR
    state_dir.mkdir(parents=True)
    (state_dir / FOLLOW_FILE).write_text(
        '{"state": "waiting_for_idle", "detail": "2 runs in flight", "head": "", "at": "2026-12-02T13:54:14Z"}',
        encoding="utf-8",
    )
    with _booted_on(history.booted):
        version = running_version(history.repo, "main", "")

    assert version.follow is not None
    assert version.follow.state is FollowMainState.WAITING_FOR_IDLE
    assert version.follow.detail == "2 runs in flight"


@pytest.mark.parametrize("client_sha", ["--output=/tmp/x", "HEAD", "abc"])
def test_only_a_commit_id_reaches_git(client: TestClient, client_sha: str):
    resp = client.get("/api/system/version", params={"client": client_sha})

    assert resp.status_code == 400
    assert "not a commit id" in resp.json()["detail"]


def test_the_endpoint_answers_for_the_running_server(client: TestClient):
    resp = client.get("/api/system/version")

    assert resp.status_code == 200
    body = resp.json()
    assert set(body) >= {"main", "server", "booted_at", "client", "follow"}
    assert body["client"] is None
