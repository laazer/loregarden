"""A chat turn that declares its ticket publishes a commit the done ledger can settle.

`subject_for_chat_session` named the conversation and the run and no ticket, so
no fix a Home chat turn landed could settle itself: every one cost a hand
`record_delivery` call (lg-carry-product-3396). The declaration is the turn's
own — nothing here reads the diff, the branch name or the thread title.
"""

from __future__ import annotations

import pytest
from loregarden.models.domain import (
    BaxterChatScope,
    BaxterChatSession,
    Ticket,
    TicketState,
    WorkItemType,
)
from loregarden.services.chat_turn_tickets import declare_turn_ticket, declared_ticket_ids
from loregarden.services.delivered_by_trailer import deliveries_on_the_base, record_deliveries
from loregarden.services.git.git_automation import subject_for_chat_session
from loregarden.services.operations import Caller, OperationId, Transport, run_operation
from sqlmodel import Session
from tests.tree_publish_helpers import make_workspace, repo_with_remote
from tests.worktree_helpers import git, make_run, make_tree_ticket


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return repo_with_remote(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    return make_workspace(session, repo, "chat-trailer")


@pytest.fixture(name="chat")
def chat_fixture(session, workspace):
    initiative = Ticket(
        external_id="init-chat-trailer-1",
        work_item_type=WorkItemType.INITIATIVE,
        title="Drive it",
        workspace_id=None,
    )
    session.add(initiative)
    session.commit()
    chat = BaxterChatSession(
        workspace_id=workspace.id,
        scope=BaxterChatScope.GLOBAL,
        initiative_id=initiative.id,
        title="Drive this initiative to done",
    )
    session.add(chat)
    session.commit()
    session.refresh(chat)
    return chat


def _run(session, workspace, code="r1"):
    return make_run(session, workspace, None, code, agent_id="triage")


def _done(session, workspace, external_id):
    ticket = make_tree_ticket(session, workspace, external_id)
    ticket.state = TicketState.DONE
    session.add(ticket)
    session.commit()
    return ticket


def test_a_declared_ticket_is_a_trailer_line_in_the_commit_and_the_pr_body(
    session, workspace, chat
):
    run = _run(session, workspace)
    ticket = make_tree_ticket(session, workspace, "lg-chat-trailer-1")

    declare_turn_ticket(session, run.id, ticket)
    subject = subject_for_chat_session(session, run, chat)

    assert subject.commit_message == (
        "chat: Drive this initiative to done\n\nTicket: lg-chat-trailer-1"
    )
    assert "\nTicket: lg-chat-trailer-1\n" in subject.pr_body
    # The title is the thread's, unchanged: the trailer is for the machine that
    # reads `git log`, not for the PR list.
    assert subject.pr_title == "chat: Drive this initiative to done"


def test_a_turn_that_declares_nothing_publishes_todays_subject_byte_for_byte(
    session, workspace, chat
):
    """The rail never guesses: no declaration, no `Ticket:` line anywhere."""
    run = _run(session, workspace)
    # A ticket exists in the same workspace, on the thread's own initiative, and
    # is not named: existing is not declaring.
    make_tree_ticket(session, workspace, "lg-chat-trailer-undeclared")

    subject = subject_for_chat_session(session, run, chat)

    assert subject.commit_message == "chat: Drive this initiative to done"
    assert subject.pr_body == "\n".join(
        [
            "Work from the Home chat thread **Drive this initiative to done**.",
            "",
            f"- Chat session: `{chat.id}`",
            f"- Run: `{run.run_code}`",
            "",
            "_Opened automatically by the Loregarden chat rail._",
        ]
    )
    assert "Ticket:" not in subject.commit_message + subject.pr_body


def test_several_declared_tickets_each_get_one_line_in_declaration_order(session, workspace, chat):
    run = _run(session, workspace)
    first = make_tree_ticket(session, workspace, "lg-chat-trailer-a")
    second = make_tree_ticket(session, workspace, "lg-chat-trailer-b")

    declare_turn_ticket(session, run.id, first)
    declare_turn_ticket(session, run.id, second)
    # Said twice is said once: a repeat declaration must not double the line.
    repeat = declare_turn_ticket(session, run.id, first)

    assert repeat["already_declared"] is True
    assert declared_ticket_ids(session, run.id) == ["lg-chat-trailer-a", "lg-chat-trailer-b"]
    assert subject_for_chat_session(session, run, chat).commit_message == (
        "chat: Drive this initiative to done\n\n"
        "Ticket: lg-chat-trailer-a\nTicket: lg-chat-trailer-b"
    )


def test_another_runs_declaration_is_not_this_turns_trailer(session, workspace, chat):
    """The declaration is bound to the run, so a previous turn's does not leak."""
    earlier = _run(session, workspace, "r1")
    later = _run(session, workspace, "r2")
    declare_turn_ticket(session, earlier.id, make_tree_ticket(session, workspace, "lg-chat-old"))

    assert declared_ticket_ids(session, later.id) == []
    assert "Ticket:" not in subject_for_chat_session(session, later, chat).commit_message


def test_the_tool_refuses_a_thread_with_no_running_turn(session, workspace, chat):
    """Nothing publishes a declaration made outside a turn, so it is refused by name."""
    make_tree_ticket(session, workspace, "lg-chat-trailer-noturn")

    answer = run_operation(
        session,
        OperationId.CHAT_TURN_TICKET_DECLARE,
        {"chat_session_id": chat.id, "ticket_id": "lg-chat-trailer-noturn"},
        Caller(transport=Transport.MCP),
    )

    assert answer["ok"] is False
    assert "no running Home chat turn" in answer["reason"]
    assert answer["declared"] == []


def test_a_chat_published_commit_settles_its_ticket_with_no_record_delivery_call(
    session, workspace, chat, repo
):
    """End to end over a throwaway repo: declare, publish the subject's message, settle."""
    run = _run(session, workspace)
    ticket = _done(session, workspace, "lg-chat-trailer-landed")
    declare_turn_ticket(session, run.id, ticket)

    message = subject_for_chat_session(session, run, chat).commit_message
    (repo / "fix.txt").write_text("the fix")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    git(repo, "push", "-q", "origin", "main")
    sha = git(repo, "rev-parse", "HEAD").stdout.strip()

    found = deliveries_on_the_base(session, workspace)

    assert [(d.ticket.id, d.commit) for d in found] == [(ticket.id, sha)]
    assert record_deliveries(session, found) == 1
    session.refresh(ticket)
    assert (ticket.landed_sha, ticket.on_base_sha) == ("", sha)
