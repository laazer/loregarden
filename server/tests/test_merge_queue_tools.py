"""The merge queue's MCP tools (lg-milestone-that-971): policy first, then the calls.

The policy assertions are the point: status is a read and auto-approves; enqueue
and dequeue are writes and must reach the approvals inbox on a stage run
without the grant, which is "not auto-approved" in the permission bridge.
"""

from __future__ import annotations

import json
from unittest import mock

import pytest
from fastapi.testclient import TestClient
from loregarden.agents.executors.tool_auto_approve import (
    LOREGARDEN_MCP_PREFIX,
    is_auto_approved_mcp_tool,
)
from loregarden.mcp.tool_ids import (
    AUTO_APPROVED_MCP_TOOLS,
    READ_ONLY_MCP_TOOLS,
    STAGE_DEFAULT_MCP_TOOLS,
    TRIAGE_OPS_MCP_TOOLS,
    McpTool,
)
from loregarden.models.domain import (
    MergeQueueEntry,
    MergeQueueState,
    PullRequestState,
    Ticket,
    WorkItemType,
    Workspace,
)
from loregarden.services import merge_queue_requests
from loregarden.services.merge_queue import Candidate, enqueue, transition
from loregarden.services.operations import merge_queue_ops
from loregarden.services.operations.merge_queue_ops import STATUS_HISTORY, EnqueueArgs
from sqlmodel import Session, select

WRITES = (McpTool.ENQUEUE_MERGE, McpTool.DEQUEUE_MERGE)


def test_status_auto_approves():
    assert McpTool.MERGE_QUEUE_STATUS in READ_ONLY_MCP_TOOLS
    assert is_auto_approved_mcp_tool(LOREGARDEN_MCP_PREFIX + McpTool.MERGE_QUEUE_STATUS, {})


@pytest.mark.parametrize("tool", WRITES)
def test_enqueue_and_dequeue_go_to_the_inbox(tool):
    assert tool not in AUTO_APPROVED_MCP_TOOLS
    assert not is_auto_approved_mcp_tool(LOREGARDEN_MCP_PREFIX + tool, {"entry_id": "x"})


@pytest.mark.parametrize("tool", (McpTool.MERGE_QUEUE_STATUS, *WRITES))
def test_they_are_operator_moves_not_stage_defaults(tool):
    """A stage landing the ticket it was dispatched for is the shape 494 has to settle."""
    assert tool in TRIAGE_OPS_MCP_TOOLS
    assert tool not in STAGE_DEFAULT_MCP_TOOLS


def _call(client: TestClient, tool: McpTool, args: dict) -> dict:
    response = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool.value, "arguments": args},
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def _text(reply: dict) -> str:
    assert "error" not in reply, reply
    return reply["result"]["content"][0]["text"]


@pytest.fixture(name="tree")
def tree_fixture(client, isolated_db):
    with Session(isolated_db) as session:
        ws = Workspace(slug="mqt", name="mqt", repo_path="/nonexistent")
        session.add(ws)
        session.commit()
        ticket = Ticket(
            external_id="mqt-1", workspace_id=ws.id, title="t", work_item_type=WorkItemType.FEATURE
        )
        session.add(ticket)
        session.commit()
        return ticket.id


def test_enqueue_status_and_dequeue_over_mcp(client, tree):
    with (
        mock.patch.object(
            merge_queue_requests, "published_branch", return_value=("integration/mqt-1", "e" * 40)
        ),
        mock.patch.object(merge_queue_requests, "GhQueueGitHub") as gh,
    ):
        gh.return_value.open_pull_request.return_value = (3, "https://github.com/o/r/pull/3")
        gh.return_value.read_pull_request.return_value.head_sha = "f" * 40
        enqueued = json.loads(_text(_call(client, McpTool.ENQUEUE_MERGE, {"ticket_id": tree})))

    assert enqueued["outcome"] == "admitted"
    entry_id = enqueued["entry"]["id"]

    status = json.loads(_text(_call(client, McpTool.MERGE_QUEUE_STATUS, {"workspace_slug": "mqt"})))
    assert status["head_id"] == entry_id
    assert [e["pr_number"] for e in status["entries"]] == [3]

    withdrawn = json.loads(
        _text(
            _call(
                client,
                McpTool.DEQUEUE_MERGE,
                {"entry_id": entry_id, "action": "withdraw", "reason": "smoke"},
            )
        )
    )
    retried = json.loads(
        _text(_call(client, McpTool.DEQUEUE_MERGE, {"entry_id": entry_id, "action": "retry"}))
    )
    assert (withdrawn["state"], retried["state"]) == ("withdrawn", "queued")


def test_a_refusal_is_an_error_not_an_empty_answer(client, tree):
    with (
        mock.patch.object(
            merge_queue_requests, "published_branch", return_value=("integration/mqt-1", "e" * 40)
        ),
        mock.patch.object(merge_queue_requests, "GhQueueGitHub") as gh,
    ):
        gh.return_value.open_pull_request.return_value = None
        reply = _call(client, McpTool.ENQUEUE_MERGE, {"ticket_id": tree})

    assert "loregarden_land_ticket" in json.dumps(reply)
    assert "result" not in reply or reply["result"].get("isError"), reply


def test_a_pr_with_no_ticket_is_enqueued_by_number(client, tree):  # noqa: ARG001 - makes mqt
    pr = mock.Mock(
        state=PullRequestState.OPEN,
        base_branch="main",
        head_branch="claude/session-x",
        head_sha="f" * 40,
        url="https://github.com/o/r/pull/4",
    )
    with (
        mock.patch.object(merge_queue_requests, "GhQueueGitHub") as gh,
        mock.patch.object(merge_queue_requests, "fetch_pull_head", return_value=("f" * 40, "")),
        mock.patch.object(merge_queue_requests, "base_branch", return_value="main"),
    ):
        gh.return_value.read_pull_request.return_value = pr
        enqueued = json.loads(
            _text(_call(client, McpTool.ENQUEUE_MERGE, {"pr_number": 4, "workspace_slug": "mqt"}))
        )

    assert enqueued["outcome"] == "admitted"
    assert enqueued["entry"]["ticket_id"] is None
    assert enqueued["entry"]["pr_number"] == 4


@pytest.mark.parametrize(
    "args",
    [{}, {"pr_number": 4}, {"pr_number": 4, "ticket_id": "mqt-1", "workspace_slug": "mqt"}],
)
def test_enqueue_takes_exactly_one_candidate(client, tree, args):  # noqa: ARG001
    reply = _call(client, McpTool.ENQUEUE_MERGE, args)
    assert "result" not in reply or reply["result"].get("isError"), reply


def test_enqueue_refuses_a_ticket_named_with_a_workspace_it_is_not_in(client, tree, isolated_db):
    """The tool once ignored the slug and queued the ticket under its own workspace."""
    with Session(isolated_db) as session:
        session.add(Workspace(slug="elsewhere", name="elsewhere", repo_path="/nonexistent"))
        session.commit()
    with (
        mock.patch.object(
            merge_queue_requests, "published_branch", return_value=("integration/mqt-1", "e" * 40)
        ),
        mock.patch.object(merge_queue_requests, "GhQueueGitHub") as gh,
    ):
        gh.return_value.open_pull_request.return_value = (3, "https://github.com/o/r/pull/3")
        reply = _call(
            client, McpTool.ENQUEUE_MERGE, {"ticket_id": tree, "workspace_slug": "elsewhere"}
        )

    assert "result" not in reply or reply["result"].get("isError"), reply
    with Session(isolated_db) as session:
        assert session.exec(select(MergeQueueEntry)).all() == []


def test_status_lists_at_most_status_history_finished_entries(client, tree, isolated_db):
    """An agent's read is the line plus a few outcomes; the board's page size is refused."""
    with Session(isolated_db) as session:
        ticket = session.get(Ticket, tree)
        ws = session.get(Workspace, ticket.workspace_id)
        for pr in range(1, STATUS_HISTORY + 3):
            entry = enqueue(
                session,
                ticket,
                ws,
                Candidate(pr, f"u/{pr}", "publish/x", "integration/x", f"{pr:040d}", "main"),
            ).entry
            transition(session, entry, entry.state, state=MergeQueueState.WITHDRAWN)
    status = json.loads(_text(_call(client, McpTool.MERGE_QUEUE_STATUS, {"workspace_slug": "mqt"})))
    paged = _call(client, McpTool.MERGE_QUEUE_STATUS, {"workspace_slug": "mqt", "limit": 500})

    assert len(status["entries"]) == STATUS_HISTORY
    assert "result" not in paged or paged["result"].get("isError"), paged


def test_a_pr_number_without_a_workspace_is_refused_before_anything_is_queued(isolated_db):
    with (
        Session(isolated_db) as session,
        mock.patch.object(merge_queue_ops, "enqueue_pull_request") as enqueue_pr,
        pytest.raises(ValueError),
    ):
        merge_queue_ops._admit(session, EnqueueArgs(pr_number=4))
    enqueue_pr.assert_not_called()


def test_a_ticket_with_no_workspace_is_refused_before_anything_is_queued(tree, isolated_db):
    with (
        Session(isolated_db) as session,
        mock.patch.object(merge_queue_ops, "workspace_for_ticket", return_value=None),
        mock.patch.object(merge_queue_ops, "enqueue_ticket") as enqueue_ticket,
        pytest.raises(ValueError),
    ):
        merge_queue_ops._admit(session, EnqueueArgs(ticket_id=tree))
    enqueue_ticket.assert_not_called()
