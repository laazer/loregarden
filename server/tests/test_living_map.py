"""The living map: filing records onto a chat's or a ticket's map, and reading it back."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest import mock

import pytest
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    BaxterChatMessage,
    BaxterChatSession,
    MapItemKind,
    MapItemState,
    MapScope,
    RunStatus,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.living_map.store import MapNotFound, living_map
from loregarden.services.memory_store import ObsidianMemoryStore
from loregarden.testing.factories import make_agent_run, make_ticket, make_workspace

T0 = utcnow() - timedelta(hours=2)


def _parts(*parts: dict) -> str:
    return json.dumps(list(parts))


@pytest.fixture
def chat(db_session):
    workspace = make_workspace(db_session, slug="lm")
    thread = BaxterChatSession(workspace_id=workspace.id, title="Plan the release")
    db_session.add(thread)
    db_session.commit()
    say = _sayer(db_session, thread.id)
    say(
        "assistant",
        0,
        {"primitive": "ticket", "ticket_id": "lg-x-1", "title": "Release checklist"},
        {
            "primitive": "todo_list",
            "plan_id": "plan-1",
            "items": [
                {"id": "a", "text": "Cut the branch", "checked": True},
                {"id": "b", "text": "Tag it"},
            ],
        },
        {"primitive": "qa", "items": [{"id": "q1", "question": "Ship on Friday?"}]},
    )
    say("user", 1)
    say(
        "assistant",
        2,
        {"primitive": "qa", "items": [{"id": "q2", "question": "Who announces it?"}]},
    )
    return thread, say


def _sayer(db_session, session_id: str):
    def say(role: str, minute: int, *parts: dict) -> BaxterChatMessage:
        message = BaxterChatMessage(
            session_id=session_id,
            role=role,
            content="…",
            parts_json=_parts(*parts),
            created_at=T0 + timedelta(minutes=minute),
        )
        db_session.add(message)
        db_session.commit()
        return message

    return say


def _rows(view):
    return [(item.seq, item.kind, item.state, item.title) for item in view.items]


def test_a_chat_map_files_its_topics_tasks_and_questions_in_order(db_session, chat):
    thread, _ = chat
    view = living_map(db_session, MapScope.CHAT, thread.id)

    # The reply's own order: the plan's steps in the order the card lists them,
    # then the question that followed the card.
    assert _rows(view) == [
        (1, MapItemKind.TOPIC, MapItemState.OPEN, "Release checklist"),
        (2, MapItemKind.TOPIC, MapItemState.OPEN, "Agent todo list"),
        (3, MapItemKind.TASK, MapItemState.SETTLED, "Cut the branch"),
        (4, MapItemKind.TASK, MapItemState.OPEN, "Tag it"),
        (5, MapItemKind.QUESTION, MapItemState.SETTLED, "Ship on Friday?"),
        (6, MapItemKind.QUESTION, MapItemState.WAITING, "Who announces it?"),
    ]
    ticket_topic, plan_topic = view.items[0], view.items[1]
    # A plan's steps hang off the plan; everything else after the ticket card
    # hangs off the ticket, the plan included.
    assert {item.topic_id for item in view.items[2:4]} == {plan_topic.id}
    assert {item.topic_id for item in view.items[4:]} == {ticket_topic.id}
    assert view.title == "Plan the release"
    assert [(s.name, s.count, s.ok) for s in view.sources] == [("chat parts", 6, True)]


def test_a_plans_steps_are_filed_in_card_order_not_by_step_id(db_session):
    workspace = make_workspace(db_session, slug="lm-order")
    thread = BaxterChatSession(workspace_id=workspace.id, title="Land it")
    db_session.add(thread)
    db_session.commit()
    _sayer(db_session, thread.id)(
        "assistant",
        0,
        {
            "primitive": "todo_list",
            "title": "Agent execution plan",
            "plan_id": "land",
            "items": [
                {"id": "push", "text": "Push the branch"},
                {"id": "pr", "text": "Open the PR"},
                {"id": "loopcap", "text": "Find the cause", "checked": True},
                {"id": "dedupe", "text": "Collapse the duplicates"},
            ],
        },
        {"primitive": "qa", "items": [{"id": "a", "question": "Collapse them?"}]},
    )

    view = living_map(db_session, MapScope.CHAT, thread.id)

    assert [item.title for item in view.items] == [
        "Agent execution plan",
        "Push the branch",
        "Open the PR",
        "Find the cause",
        "Collapse the duplicates",
        "Collapse them?",
    ]


def test_a_ticket_list_caption_is_not_a_topic_and_takes_no_questions(db_session, chat):
    thread, say = chat
    say(
        "assistant",
        3,
        {"primitive": "ticket_list", "ticket_ids": ["lg-x-1"], "title": "Filed this turn"},
        {"primitive": "qa", "items": [{"id": "q3", "question": "Land it today?"}]},
    )

    view = living_map(db_session, MapScope.CHAT, thread.id)

    # Filed as a card the turn sent, never as a heading for what follows it.
    (caption,) = [item for item in view.items if item.title == "Filed this turn"]
    assert caption.kind == MapItemKind.CARD
    assert caption.card_kind == "ticket_list"
    ticket_topic = next(item for item in view.items if item.title == "Release checklist")
    assert view.items[-1].title == "Land it today?"
    assert view.items[-1].topic_id == ticket_topic.id


def test_every_chat_item_names_the_message_that_shows_it(db_session, chat):
    thread, say = chat
    later = say(
        "assistant",
        3,
        {"primitive": "qa", "items": [{"id": "q3", "question": "Land it today?"}]},
    )

    view = living_map(db_session, MapScope.CHAT, thread.id)

    assert all(item.message_id for item in view.items)
    assert view.items[-1].message_id == later.id


def test_every_card_a_turn_sent_is_filed_once_with_its_kind_and_message(db_session, chat):
    # The workbench lists the map alone, so a card missing here is missing
    # from the workbench, and a card filed twice is listed twice.
    thread, say = chat
    sent = say(
        "assistant",
        3,
        {"primitive": "text", "content": "Here is the board."},
        {"primitive": "thinking", "content": "…"},
        {"primitive": "kanban", "title": "Release board", "ticket_ids": ["lg-x-1"]},
        {"primitive": "edit", "content": "new text"},
        {"primitive": "qa", "items": [{"id": "q3", "question": "Land it today?"}]},
    )
    # What the operator typed is not a card Baxter sent.
    say("user", 4, {"primitive": "kanban", "title": "Pasted board"})

    view = living_map(db_session, MapScope.CHAT, thread.id)

    cards = [(i.card_kind, i.title, i.message_id) for i in view.items if i.kind == MapItemKind.CARD]
    assert cards == [
        ("kanban", "Release board", sent.id),
        # A card that names nothing is named by its kind.
        ("edit", "edit", sent.id),
    ]
    # A question card is its questions, in their state, and never also a card.
    question = next(i for i in view.items if i.title == "Land it today?")
    assert (question.kind, question.card_kind) == (MapItemKind.QUESTION, "qa")
    assert all(i.card_kind for i in view.items)
    assert len({i.id for i in view.items}) == len(view.items)


def test_each_card_sent_is_carried_by_one_row_and_counted_as_the_thread_counts_it(db_session, chat):
    # The Sent lens counts these keys, and it must count what the old Cards
    # list counted: one per card the thread shows, a re-emitted plan once.
    thread, say = chat
    ticket = {"primitive": "ticket", "ticket_id": "lg-x-9", "title": "Kiln"}
    plan = {
        "primitive": "todo_list",
        "plan_id": "Ship",
        "title": "Ship it",
        "items": [{"id": "a", "text": "Build"}, {"id": "b", "text": "Land"}],
    }
    first = say(
        "assistant",
        3,
        ticket,
        {"primitive": "kanban", "title": "Release board"},
        {
            "primitive": "qa",
            "items": [{"id": "q1", "question": "Today?"}, {"id": "q2", "question": "Who?"}],
        },
        plan,
    )
    later = say(
        "assistant",
        4,
        ticket,
        {
            **plan,
            "items": [{"id": "a", "text": "Build", "checked": True}, {"id": "b", "text": "Land"}],
        },
        {"primitive": "todo_list", "owner": "user", "items": [{"id": "c", "text": "Mine"}]},
    )

    view = living_map(db_session, MapScope.CHAT, thread.id)

    mine = {first.id, later.id}
    carried = {i.title: i.card_keys for i in view.items if i.card_keys and i.message_id in mine}
    assert carried == {
        # Relayed twice: one row, two cards.
        "Kiln": [f"{first.id}:0", f"{later.id}:0"],
        "Release board": [f"{first.id}:1"],
        # A question card is its first question's row, not a row of its own.
        "Today?": [f"{first.id}:2"],
        # Re-emitted under its id: one card, as the thread shows only the latest.
        "Ship it": ["plan:id:ship"],
        "Your checklist": [f"{later.id}:2"],
    }
    assert len({key for keys in carried.values() for key in keys}) == 6


def test_an_agents_question_takes_its_state_from_the_inbox_and_is_one_item(db_session, chat):
    thread, say = chat
    ticket = make_ticket(db_session, workspace_id=make_workspace(db_session, slug="lm-q").id)
    row = Approval(
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        kind=ApprovalKind.OPERATOR_QUESTION,
        status=ApprovalStatus.PENDING,
        title="Which print engine?",
    )
    db_session.add(row)
    db_session.commit()
    card = {"primitive": "operator_question", "approval_id": row.id, "ticket_id": ticket.id}
    say("assistant", 3, card)
    say("assistant", 4, card)
    say("assistant", 5, {"primitive": "operator_question", "approval_id": "gone", "ticket_id": "t"})

    waiting = living_map(db_session, MapScope.CHAT, thread.id)
    row.status = ApprovalStatus.APPROVED
    db_session.add(row)
    db_session.commit()
    answered = living_map(db_session, MapScope.CHAT, thread.id)

    asked = [i for i in waiting.items if i.title == "Which print engine?"]
    assert [(i.kind, i.state, i.card_kind) for i in asked] == [
        (MapItemKind.QUESTION, MapItemState.WAITING, "operator_question")
    ]
    assert next(i for i in answered.items if i.id == asked[0].id).state == MapItemState.SETTLED
    # A question whose inbox row is gone can no longer be answered.
    assert waiting.items[-1].state == MapItemState.DROPPED


def test_a_plan_with_every_step_done_is_settled(db_session, chat):
    thread, say = chat
    say(
        "assistant",
        5,
        {
            "primitive": "todo_list",
            "plan_id": "plan-1",
            "items": [
                {"id": "a", "text": "Cut the branch", "checked": True},
                {"id": "b", "text": "Tag it", "checked": True},
            ],
        },
    )

    view = living_map(db_session, MapScope.CHAT, thread.id)

    plan = next(i for i in view.items if i.title == "Agent todo list")
    assert plan.state == MapItemState.SETTLED
    assert next(i for i in view.items if i.title == "Release checklist").state == MapItemState.OPEN


def test_a_question_is_answered_by_the_reply_after_it(db_session, chat):
    thread, say = chat
    first = living_map(db_session, MapScope.CHAT, thread.id)
    assert first.items[-1].state == MapItemState.WAITING

    say("user", 3)
    after = living_map(db_session, MapScope.CHAT, thread.id)

    assert after.items[-1].state == MapItemState.SETTLED
    assert after.items[-1].seq == first.items[-1].seq


def test_filing_twice_files_nothing_new_and_changes_nothing(db_session, chat):
    thread, _ = chat
    first = living_map(db_session, MapScope.CHAT, thread.id)
    second = living_map(db_session, MapScope.CHAT, thread.id)

    assert [i.model_dump() for i in second.items] == [i.model_dump() for i in first.items]


def test_a_new_record_appends_at_the_tip_and_nothing_drawn_moves(db_session, chat):
    thread, say = chat
    before = living_map(db_session, MapScope.CHAT, thread.id)

    say(
        "assistant", 4, {"primitive": "qa", "items": [{"id": "q3", "question": "Draft the notes?"}]}
    )
    after = living_map(db_session, MapScope.CHAT, thread.id)

    assert len(after.items) == len(before.items) + 1
    assert [(i.id, i.seq) for i in after.items[:-1]] == [(i.id, i.seq) for i in before.items]
    assert after.items[-1].seq == before.items[-1].seq + 1
    assert after.items[-1].title == "Draft the notes?"


def test_a_record_from_earlier_still_appends_at_the_tip(db_session, chat):
    # Append-stable means by arrival, not by timestamp: a record that turns up
    # late with an early time must not push anything already drawn down.
    thread, say = chat
    before = living_map(db_session, MapScope.CHAT, thread.id)

    say("assistant", -30, {"primitive": "qa", "items": [{"id": "q0", "question": "Late arrival?"}]})
    after = living_map(db_session, MapScope.CHAT, thread.id)

    assert [(i.id, i.seq) for i in after.items[:-1]] == [(i.id, i.seq) for i in before.items]
    assert after.items[-1].title == "Late arrival?"


def test_a_plan_reemitted_under_its_id_updates_its_tasks_rather_than_adding_them(db_session, chat):
    thread, say = chat
    before = living_map(db_session, MapScope.CHAT, thread.id)

    say(
        "assistant",
        5,
        {
            "primitive": "todo_list",
            "plan_id": "plan-1",
            "items": [
                {"id": "a", "text": "Cut the branch", "checked": True},
                {"id": "b", "text": "Tag it", "checked": True},
            ],
        },
    )
    after = living_map(db_session, MapScope.CHAT, thread.id)

    assert len(after.items) == len(before.items)
    tag = next(i for i in after.items if i.title == "Tag it")
    assert tag.state == MapItemState.SETTLED
    assert tag.seq == next(i for i in before.items if i.title == "Tag it").seq


def test_an_unreadable_part_is_reported_not_dropped_quietly(db_session, chat):
    thread, say = chat
    say("assistant", 6, {"primitive": "qa", "items": []})

    view = living_map(db_session, MapScope.CHAT, thread.id)

    (report,) = view.sources
    assert report.ok is False
    assert "1 chat part(s) could not be read" in report.error


@pytest.fixture
def ticket(db_session, tmp_path):
    workspace = make_workspace(db_session, slug="lm")
    item = make_ticket(
        db_session, workspace_id=workspace.id, external_id="lm-map-1", title="Map me"
    )

    def approval(
        kind: ApprovalKind, status: ApprovalStatus, title: str, minute: int, stage: str
    ) -> None:
        db_session.add(
            Approval(
                ticket_id=item.id,
                workspace_id=workspace.id,
                kind=kind,
                status=status,
                title=title,
                stage_key=stage,
                created_at=T0 + timedelta(minutes=minute),
            )
        )
        db_session.commit()

    make_agent_run(
        db_session,
        workspace_id=workspace.id,
        ticket_id=item.id,
        run_code="RUN-7",
        agent_id="spec",
        stage_key="spec",
        status=RunStatus.SUCCEEDED,
        started_at=T0 + timedelta(minutes=1),
    )
    approval(ApprovalKind.CLI_QUESTION, ApprovalStatus.APPROVED, "Which schema?", 2, "spec")
    approval(ApprovalKind.CLI_PERMISSION, ApprovalStatus.APPROVED, "Run pytest", 3, "spec")
    approval(ApprovalKind.WORKFLOW_GATE, ApprovalStatus.PENDING, "Sign off the spec", 4, "spec")
    make_agent_run(
        db_session,
        workspace_id=workspace.id,
        ticket_id=item.id,
        run_code="RUN-8",
        agent_id="backend_implementer",
        stage_key="implement",
        status=RunStatus.FAILED,
        started_at=T0 + timedelta(minutes=5),
    )
    store = ObsidianMemoryStore(tmp_path)
    store.append_checkpoint(
        workspace_slug="lm", ticket_id="lm-map-1", run_id="RUN-7", entry="Assumed UTC everywhere"
    )
    return item, store


def test_a_ticket_map_files_stage_topics_runs_approvals_and_checkpoints(db_session, ticket):
    item, store = ticket
    with mock.patch.object(ObsidianMemoryStore, "from_settings", return_value=store):
        view = living_map(db_session, MapScope.TICKET, "lm-map-1")

    kinds = [(i.kind, i.state, i.title) for i in view.items]
    assert (MapItemKind.QUESTION, MapItemState.SETTLED, "Which schema?") in kinds
    assert (MapItemKind.WAIT, MapItemState.WAITING, "Sign off the spec") in kinds
    assert (MapItemKind.CHANGE, MapItemState.SETTLED, "spec ran spec") in kinds
    assert (MapItemKind.CHANGE, MapItemState.FAILED, "backend_implementer ran implement") in kinds
    assert (MapItemKind.ASSUMPTION, MapItemState.SETTLED, "Assumed UTC everywhere") in kinds
    # Tool-permission prompts are left off.
    assert all(i.title != "Run pytest" for i in view.items)
    topics = {i.id: i.title for i in view.items if i.kind == MapItemKind.TOPIC}
    assert sorted(topics.values()) == ["implement", "spec"]
    by_title = {i.title: i for i in view.items}
    # The checkpoint's run (RUN-7, a spec run) puts it under the spec stage.
    assert topics[by_title["Assumed UTC everywhere"].topic_id] == "spec"
    assert topics[by_title["Sign off the spec"].topic_id] == "spec"
    # Each topic comes before the items that hang off it.
    for i in view.items:
        if i.topic_id:
            assert next(t for t in view.items if t.id == i.topic_id).seq < i.seq
    assert [s.name for s in view.sources] == ["approvals", "agent runs", "checkpoints"]
    assert view.scope_id == item.id
    # A ticket has no thread to show an item in.
    assert all(i.message_id is None for i in view.items)


def test_a_ticket_map_says_when_checkpoints_cannot_be_read(db_session, ticket):
    with mock.patch.object(ObsidianMemoryStore, "from_settings", return_value=None):
        view = living_map(db_session, MapScope.TICKET, "lm-map-1")

    report = next(s for s in view.sources if s.name == "checkpoints")
    assert report.ok is False
    assert "No Obsidian vault" in report.error
    assert all(i.kind != MapItemKind.ASSUMPTION for i in view.items)


def test_an_unknown_chat_or_ticket_is_not_found(db_session):
    with pytest.raises(MapNotFound):
        living_map(db_session, MapScope.CHAT, "no-such-chat")
    with pytest.raises(MapNotFound):
        living_map(db_session, MapScope.TICKET, "lm-none-404")


def test_the_api_serves_a_map_and_names_what_is_missing(client, db_session, chat):
    thread, _ = chat

    ok = client.post(f"/api/living-map/chat/{thread.id}")
    missing = client.post("/api/living-map/chat/no-such-chat")
    bad_scope = client.post("/api/living-map/nowhere/x")

    assert ok.status_code == 200
    assert [item["kind"] for item in ok.json()["items"]][:2] == ["topic", "topic"]
    assert missing.status_code == 404
    assert "no-such-chat" in missing.json()["detail"]
    assert bad_scope.status_code == 422


@pytest.mark.parametrize(
    ("raw", "label"),
    [
        ({"primitive": "kanban", "title": "  Board  ", "ticket_ids": []}, "Board"),
        (
            {
                "primitive": "review_shots",
                "ticket_id": "0123abcd-0000-4000-8000-000000000000",
                "shots": [{"capture_id": f"{'a' * 32}.png", "caption": "The pane"}],
            },
            "The pane",
        ),
        ({"primitive": "ticket_workflow", "ticket_id": "lg-x-1"}, "lg-x-1"),
        ({"primitive": "pr_cycle", "workspace_slug": "lg", "branch": "b"}, "pr cycle"),
    ],
)
def test_a_card_is_named_as_the_thread_names_it(raw, label):
    # Mirrors the browser's `primitiveLabel`: a screenshot card by its caption,
    # never the ticket id it is filed under; a nameless card by its kind.
    from loregarden.services.living_map.records import _PART, _card_label

    assert _card_label(_PART.validate_python(raw)) == label
