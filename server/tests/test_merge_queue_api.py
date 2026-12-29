"""The merge queue over HTTP (lg-milestone-that-970)."""

from __future__ import annotations

import json
from unittest import mock

import pytest
from loregarden.models.domain import (
    MergeQueueEntry,
    MergeQueueState,
    MergeQueueStopReason,
    MergeQueueWait,
    PullRequestState,
    Ticket,
    WorkItemType,
    Workspace,
)
from loregarden.services import merge_queue_gate, merge_queue_requests
from loregarden.services.github_pr_listing import GitHubReadError
from loregarden.services.merge_queue import Candidate, enqueue, transition
from loregarden.services.merge_queue_github import StagedPullRequest
from loregarden.services.tickets.ticket_pull_request import GhCheck
from sqlmodel import Session, select
from tests.merge_queue_helpers import place

REQUIRED = ["Client (TypeScript)", "Server (Python)"]


class _GitHub:
    def __init__(self, *, unreachable: bool = False) -> None:
        self.unreachable = unreachable

    def required_contexts(self, base_branch: str) -> list[str]:
        if self.unreachable:
            raise GitHubReadError("gh timed out after 30s")
        return list(REQUIRED)

    def commit_checks(self, sha: str) -> list[GhCheck]:
        return []

    def read_pull_request(self, number: int) -> StagedPullRequest:
        return StagedPullRequest(
            number=number,
            url=f"https://github.com/o/r/pull/{number}",
            state=PullRequestState.OPEN,
            head_branch="publish/integration/lg-1",
            head_sha="s" * 40,
            head_tree="t" * 40,
            base_branch="main",
            base_sha="b" * 40,
            checks=[GhCheck(name="Server (Python)", status="COMPLETED", conclusion="SUCCESS")],
        )


@pytest.fixture(name="queue")
def queue_fixture(client, isolated_db):
    """A workspace ``mq`` with two entries: a testing head and a queued one behind it.

    Its repository does not exist, so what its commit declares is answered here: nothing.
    """
    with Session(isolated_db) as session:
        ws = Workspace(slug="mq", name="mq", repo_path="/nonexistent")
        session.add(ws)
        session.commit()
        ticket = Ticket(
            external_id="lg-1", workspace_id=ws.id, title="t", work_item_type=WorkItemType.FEATURE
        )
        session.add(ticket)
        session.commit()
        entries = []
        for pr, head in ((7, "a"), (8, "c")):
            entries.append(
                enqueue(
                    session,
                    ticket,
                    ws,
                    Candidate(
                        pr,
                        f"https://github.com/o/r/pull/{pr}",
                        "publish/integration/lg-1",
                        "integration/lg-1",
                        head * 40,
                        "main",
                    ),
                ).entry
            )
        head, behind = entries
        recorded = [{"name": "Server (Python)", "outcome": "pending", "url": ""}]
        place(
            session,
            head,
            MergeQueueState.TESTING,
            wait=MergeQueueWait.CHECKS_RUNNING,
            staged_sha="s" * 40,
            checks_json=json.dumps(recorded),
        )
        ids = head.id, behind.id
    with mock.patch.object(merge_queue_gate, "checks_at", return_value=None):
        yield ids


def test_an_empty_queue_is_an_empty_list_not_an_error(client, isolated_db):
    with Session(isolated_db) as session:
        session.add(Workspace(slug="empty", name="empty", repo_path="/nonexistent"))
        session.commit()

    response = client.get("/api/merge-queue/empty")

    assert response.status_code == 200
    assert response.json() == {"workspace_slug": "empty", "entries": [], "head_id": None}


def test_an_unknown_workspace_is_a_404(client):
    assert client.get("/api/merge-queue/nope").status_code == 404


def test_the_waiting_head_says_what_it_waits_on(client, queue):
    head_id, behind_id = queue

    listed = client.get("/api/merge-queue/mq").json()

    assert listed["head_id"] == head_id
    by_id = {entry["id"]: entry for entry in listed["entries"]}
    assert [entry["id"] for entry in listed["entries"]] == [head_id, behind_id]
    assert by_id[head_id]["wait"] == MergeQueueWait.CHECKS_RUNNING.value
    assert by_id[head_id]["is_head"] and not by_id[behind_id]["is_head"]
    assert by_id[head_id]["can_withdraw"], "waiting on checks is cancellable"


def test_a_stopped_entry_says_why_as_a_kind_and_what_to_do(client, isolated_db, queue):
    head_id, _ = queue
    with Session(isolated_db) as session:
        place(
            session,
            session.get(MergeQueueEntry, head_id),
            MergeQueueState.FAILED,
            stop_reason=MergeQueueStopReason.CHECKS_FAILED,
        )

    entry = client.get(f"/api/merge-queue/entries/{head_id}?live=false").json()

    assert entry["stop_reason"] == "checks_failed"
    assert entry["next_step"].startswith("Read the failing log tail.")


def test_a_reason_kept_from_an_automatic_retry_is_not_a_stop(client, isolated_db, queue):
    """The loop leaves its last reason on an entry it sent back in line."""
    head_id, _ = queue
    with Session(isolated_db) as session:
        entry = session.get(MergeQueueEntry, head_id)
        entry.stop_reason = MergeQueueStopReason.CHECKS_TIMED_OUT
        session.add(entry)
        session.commit()

    listed = client.get("/api/merge-queue/mq").json()["entries"]

    assert {(entry["stop_reason"], entry["next_step"]) for entry in listed} == {("", "")}


def test_each_entry_says_how_many_are_ahead_of_it(client, isolated_db, queue):
    head_id, behind_id = queue
    with Session(isolated_db) as session:
        behind = session.get(MergeQueueEntry, behind_id)
        transition(session, behind, MergeQueueState.QUEUED, state=MergeQueueState.WITHDRAWN)
        ws = session.exec(select(Workspace).where(Workspace.slug == "mq")).one()
        ticket = session.exec(select(Ticket).where(Ticket.external_id == "lg-1")).one()
        last = enqueue(
            session,
            ticket,
            ws,
            Candidate(
                9,
                "https://github.com/o/r/pull/9",
                "publish/integration/lg-1",
                "integration/lg-1",
                "d" * 40,
                "main",
            ),
        ).entry
        last_id = last.id

    listed = client.get("/api/merge-queue/mq").json()
    ahead = {entry["id"]: entry["ahead"] for entry in listed["entries"]}

    assert ahead == {head_id: 0, last_id: 1, behind_id: 0}, "a withdrawn entry holds no place"
    detail = client.get(f"/api/merge-queue/entries/{last_id}?live=false").json()
    assert detail["ahead"] == 1


def test_the_heads_detail_reads_its_checks_live(client, queue):
    head_id, _ = queue

    with mock.patch.object(merge_queue_requests, "_github", return_value=_GitHub()):
        detail = client.get(f"/api/merge-queue/entries/{head_id}").json()

    assert detail["checks_live"] is True
    assert {(c["name"], c["outcome"]) for c in detail["checks"]} == {
        ("Server (Python)", "passing"),
        ("Client (TypeScript)", "pending"),
    }


def test_a_live_read_that_fails_is_a_502_not_the_recorded_checks(client, queue):
    head_id, _ = queue

    with mock.patch.object(merge_queue_requests, "_github", return_value=_GitHub(unreachable=True)):
        response = client.get(f"/api/merge-queue/entries/{head_id}")

    assert response.status_code == 502
    assert "gh timed out" in response.json()["detail"]


def test_a_failed_entry_can_be_retried_to_the_back(client, isolated_db, queue):
    head_id, behind_id = queue
    with Session(isolated_db) as session:
        head = session.get(MergeQueueEntry, head_id)
        transition(
            session, head, MergeQueueState.TESTING, state=MergeQueueState.FAILED, detail="red"
        )

    failed = client.get(f"/api/merge-queue/entries/{head_id}?live=false").json()
    assert (failed["state"], failed["can_retry"], failed["can_withdraw"]) == ("failed", True, False)

    retried = client.post(f"/api/merge-queue/entries/{head_id}/retry")
    assert retried.status_code == 200
    listed = client.get("/api/merge-queue/mq").json()
    assert [e["id"] for e in listed["entries"][:2]] == [behind_id, head_id]
    assert client.post(f"/api/merge-queue/entries/{behind_id}/retry").status_code == 409


def test_withdraw_takes_an_entry_out_and_refuses_twice(client, queue):
    _, behind_id = queue

    first = client.post(f"/api/merge-queue/entries/{behind_id}/withdraw", json={"reason": "op"})
    second = client.post(f"/api/merge-queue/entries/{behind_id}/withdraw", json={})

    assert first.status_code == 200 and first.json()["state"] == "withdrawn"
    assert second.status_code == 409


def test_enqueue_without_an_open_pr_is_a_409_naming_how_to_publish(client, queue):
    with (
        mock.patch.object(
            merge_queue_requests, "published_branch", return_value=("integration/lg-1", "e" * 40)
        ),
        mock.patch.object(merge_queue_requests, "GhQueueGitHub") as gh,
    ):
        gh.return_value.open_pull_request.return_value = None
        response = client.post("/api/merge-queue/mq/entries", json={"ticket_id": "lg-1"})

    assert response.status_code == 409
    assert "loregarden_land_ticket" in response.json()["detail"]


def test_enqueue_when_github_cannot_answer_is_a_502(client, queue):
    with (
        mock.patch.object(
            merge_queue_requests, "published_branch", return_value=("integration/lg-1", "e" * 40)
        ),
        mock.patch.object(merge_queue_requests, "GhQueueGitHub") as gh,
    ):
        gh.return_value.open_pull_request.side_effect = GitHubReadError("no network")
        response = client.post("/api/merge-queue/mq/entries", json={"ticket_id": "lg-1"})

    assert response.status_code == 502


def test_enqueue_with_an_open_pr_admits_it(client, queue):
    with (
        mock.patch.object(
            merge_queue_requests, "published_branch", return_value=("integration/lg-1", "e" * 40)
        ),
        mock.patch.object(merge_queue_requests, "GhQueueGitHub") as gh,
    ):
        gh.return_value.open_pull_request.return_value = (9, "https://github.com/o/r/pull/9")
        # The publish ref's own head: the cut, not the integration tip.
        gh.return_value.read_pull_request.return_value.head_sha = "f" * 40
        response = client.post("/api/merge-queue/mq/entries", json={"ticket_id": "lg-1"})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["outcome"] == "admitted"
    assert (body["entry"]["pr_number"], body["entry"]["head_sha"]) == (9, "e" * 40)


def _child_of(isolated_db, parent_external_id: str) -> str:
    with Session(isolated_db) as session:
        parent = session.exec(select(Ticket).where(Ticket.external_id == parent_external_id)).one()
        child = Ticket(
            external_id="lg-2",
            workspace_id=parent.workspace_id,
            title="child",
            work_item_type=WorkItemType.TASK,
            parent_ticket_id=parent.id,
        )
        session.add(child)
        session.commit()
        return child.id


def test_a_child_ticket_reads_its_trees_entry_and_how_many_are_ahead(client, isolated_db, queue):
    child_id = _child_of(isolated_db, "lg-1")

    response = client.get(f"/api/merge-queue/tickets/{child_id}")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["root_external_id"] == "lg-1"
    assert body["entry"]["pr_number"] == 8, "the tree's latest entry, not its first"
    assert body["entry"]["state"] == "queued"
    assert body["ahead"] == 1


def test_a_ticket_never_queued_has_no_entry(client, isolated_db):
    with Session(isolated_db) as session:
        ws = Workspace(slug="quiet", name="quiet", repo_path="/nonexistent")
        session.add(ws)
        session.commit()
        ticket = Ticket(
            external_id="q-1", workspace_id=ws.id, title="t", work_item_type=WorkItemType.FEATURE
        )
        initiative = Ticket(
            external_id="q-2", workspace_id=None, title="i", work_item_type=WorkItemType.INITIATIVE
        )
        session.add_all([ticket, initiative])
        session.commit()
        ids = (ticket.id, initiative.id)

    for ticket_id in ids:
        body = client.get(f"/api/merge-queue/tickets/{ticket_id}").json()
        assert (body["entry"], body["ahead"]) == (None, 0)


def test_an_unknown_ticket_is_a_404(client):
    assert client.get("/api/merge-queue/tickets/nope-404").status_code == 404


def test_the_overview_lists_each_workspace_that_has_held_an_entry(client, isolated_db, queue):
    with Session(isolated_db) as session:
        session.add(Workspace(slug="never-queued", name="n", repo_path="/nonexistent"))
        session.commit()

    body = client.get("/api/merge-queue").json()

    assert [view["workspace_slug"] for view in body["queues"]] == ["mq"]
    assert [entry["pr_number"] for entry in body["queues"][0]["entries"]] == [7, 8]


def _gh_view(pr_number: int, *, returncode: int = 0, stderr: str = ""):
    payload = {
        "number": pr_number,
        "url": f"https://github.com/o/r/pull/{pr_number}",
        "title": "Rename the editor",
        "state": "OPEN",
        "headRefName": "publish/integration/lg-1",
        "statusCheckRollup": [
            {"name": "Server (Python)", "status": "COMPLETED", "conclusion": "SUCCESS"}
        ],
    }
    proc = mock.Mock(
        returncode=returncode, stdout="" if returncode else json.dumps(payload), stderr=stderr
    )
    return mock.patch("loregarden.services.tickets.ticket_pull_request.run_gh", return_value=proc)


def test_pr_cycle_reads_the_branchs_pr_and_its_queue_entry(client, queue):
    head_id, _ = queue
    with _gh_view(7) as run_gh:
        response = client.get(
            "/api/merge-queue/mq/pr-cycle", params={"branch": "publish/integration/lg-1"}
        )

    assert response.status_code == 200
    body = response.json()
    assert run_gh.call_args.args[0][:3] == ["pr", "view", "publish/integration/lg-1"]
    assert body["pull_request"]["lookup"] == "found"
    assert body["pull_request"]["pull_request"]["checks"] == [
        {"name": "Server (Python)", "outcome": "passing", "url": ""}
    ]
    assert body["entry"]["id"] == head_id
    assert body["entry"]["state"] == "testing"


def test_pr_cycle_asks_by_number_when_given_one(client, queue):
    _, behind_id = queue
    with _gh_view(8) as run_gh:
        response = client.get(
            "/api/merge-queue/mq/pr-cycle", params={"branch": "x", "pr_number": 8}
        )

    assert run_gh.call_args.args[0][:3] == ["pr", "view", "8"]
    assert response.json()["entry"]["id"] == behind_id


def test_pr_cycle_for_a_pr_never_queued_has_no_entry(client, queue):
    with _gh_view(99):
        body = client.get("/api/merge-queue/mq/pr-cycle", params={"branch": "chat/x"}).json()

    assert body["pull_request"]["lookup"] == "found"
    assert body["entry"] is None


def test_pr_cycle_keeps_no_pr_apart_from_a_failed_read(client, queue):
    with _gh_view(0, returncode=1, stderr='no pull requests found for branch "chat/x"'):
        none = client.get("/api/merge-queue/mq/pr-cycle", params={"branch": "chat/x"}).json()
    with _gh_view(0, returncode=1, stderr="HTTP 502: bad gateway"):
        failed = client.get("/api/merge-queue/mq/pr-cycle", params={"branch": "chat/x"}).json()

    assert none["pull_request"] == {"lookup": "none", "pull_request": None, "error": ""}
    assert failed["pull_request"]["lookup"] == "failed"
    assert failed["pull_request"]["error"] == "HTTP 502: bad gateway"
    assert failed["entry"] is None


def test_pr_cycle_for_an_unknown_workspace_is_a_404(client):
    assert client.get("/api/merge-queue/nope/pr-cycle", params={"branch": "x"}).status_code == 404


def _ticket_in_another_workspace(isolated_db) -> str:
    with Session(isolated_db) as session:
        other = Workspace(slug="other", name="other", repo_path="/nonexistent")
        session.add(other)
        session.commit()
        ticket = Ticket(
            external_id="ot-1",
            workspace_id=other.id,
            title="elsewhere",
            work_item_type=WorkItemType.FEATURE,
        )
        session.add(ticket)
        session.commit()
        return ticket.id


@pytest.mark.parametrize("by", ["id", "external_id"])
def test_enqueue_refuses_a_ticket_from_another_workspace_rather_than_queue_it_here(
    client, isolated_db, queue, by
):
    """The route once queued whatever ticket it resolved under the URL's workspace."""
    ticket_id = _ticket_in_another_workspace(isolated_db)
    with (
        mock.patch.object(
            merge_queue_requests, "published_branch", return_value=("integration/ot-1", "e" * 40)
        ),
        mock.patch.object(merge_queue_requests, "GhQueueGitHub") as gh,
    ):
        gh.return_value.open_pull_request.return_value = (9, "https://github.com/o/r/pull/9")
        response = client.post(
            "/api/merge-queue/mq/entries",
            json={"ticket_id": ticket_id if by == "id" else "ot-1"},
        )

    assert response.status_code == 400, response.text
    with Session(isolated_db) as session:
        queued = session.exec(
            select(MergeQueueEntry).where(MergeQueueEntry.ticket_id == ticket_id)
        ).all()
    assert queued == []
