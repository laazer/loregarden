"""Drive: an initiative's triage thread wakes itself when the initiative stalls.

The thread is woken by the autopilot's own tick, holds while anything else is
using it, wakes once per new stall condition, and turns itself off with a
reason on the thread when the ledger is finished or its wakes stop moving it.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from loregarden.api.initiatives import DRIVE_ON_REFUSED
from loregarden.models.domain import (
    AutopilotAction,
    AutopilotEvent,
    AutopilotUpdate,
    BaxterChatMessage,
    BaxterChatScope,
    BaxterChatSession,
    DriveCondition,
    DriveLedgerCounts,
    DriveTrigger,
    DriveWakeOutcome,
    InitiativeDriveWake,
    InitiativePlan,
    ShipProbe,
    ShipViolation,
    Ticket,
    TicketState,
    Workspace,
)
from loregarden.models.domain.enums import PrListingState, ShipReason, utcnow
from loregarden.services import initiative_drive
from loregarden.services.autopilot_schedule import _tick
from loregarden.services.baxter_chat_run_service import (
    execute_baxter_chat_turn_background,
    start_baxter_chat_turn,
)
from loregarden.services.baxter_chat_service import ChatTurnOutcome, chat_session_snapshot
from loregarden.services.drive_side_worktrees import SideWork
from loregarden.services.initiative_autopilot import BREAKER_LIMIT, set_autopilot
from loregarden.services.initiative_drive import (
    DRIVE_LANDING_STALL_SECONDS,
    DRIVE_NO_PROGRESS_WAKES,
    DRIVE_WAKE_MIN_INTERVAL_SECONDS,
    DriveTick,
    run_drive,
    set_drive,
)
from loregarden.services.initiative_drive_wakes import (
    NAMED_PER_TRIGGER,
    condition_lines,
    current_ledger,
    ledger_counts,
    moves_from,
)
from loregarden.services.orchestration_profile import GitAutomationConfig
from sqlmodel import Session, col, select
from tests.test_initiative_graph import (  # noqa: F401 - fixtures are used by name
    _initiative,
    _item,
    _milestone,
    queue_fixture,
    workspaces_fixture,
)

INTERVAL = timedelta(seconds=DRIVE_WAKE_MIN_INTERVAL_SECONDS)


@pytest.fixture
def initiative(db_session: Session, workspaces) -> Ticket:
    here, _ = workspaces
    initiative = _initiative(db_session)
    milestone = _milestone(db_session, here, "M", initiative)
    _item(db_session, here, milestone, "ready-1")
    return initiative


@pytest.fixture
def milestone(db_session: Session, initiative: Ticket) -> Ticket:
    return db_session.exec(
        select(Ticket).where(Ticket.parent_ticket_id == initiative.id, Ticket.title == "M")
    ).one()


@pytest.fixture
def thread(db_session: Session, workspaces, initiative: Ticket) -> BaxterChatSession:
    here, _ = workspaces
    row = BaxterChatSession(
        workspace_id=here.id,
        scope=BaxterChatScope.GLOBAL,
        initiative_id=initiative.id,
        title="Drive Ship it",
    )
    db_session.add(row)
    db_session.commit()
    return row


@pytest.fixture
def answering_model(monkeypatch) -> None:
    """A woken turn that answers. Without it the local adapter fails the turn,
    and a failed turn is a stall of its own (`DriveTrigger.TURN_FAILED`)."""

    def model(_session, _workspace, **_kwargs):
        return ChatTurnOutcome(reply="Looked. Moved nothing.", run_id="", acting=False)

    monkeypatch.setattr(
        "loregarden.services.baxter_chat_run_service.invoke_baxter_chat_model", model
    )


def _block(session: Session, workspace: Workspace, parent: Ticket, name: str) -> Ticket:
    return _item(session, workspace, parent, name, state=TicketState.BLOCKED)


def _wakes(session: Session, initiative: Ticket) -> list[InitiativeDriveWake]:
    session.expire_all()
    return list(
        session.exec(
            select(InitiativeDriveWake)
            .where(InitiativeDriveWake.initiative_id == initiative.id)
            .order_by(col(InitiativeDriveWake.created_at))
        ).all()
    )


def _system_messages(session: Session, thread: BaxterChatSession) -> list[str]:
    return [
        m.content
        for m in session.exec(
            select(BaxterChatMessage).where(
                BaxterChatMessage.session_id == thread.id, BaxterChatMessage.role == "system"
            )
        ).all()
    ]


def _finish_turn(session: Session, wake: InitiativeDriveWake) -> None:
    """Run the woken turn on the local adapter, as the background worker would."""
    assert wake.assistant_message_id
    execute_baxter_chat_turn_background(wake.assistant_message_id)
    session.expire_all()


def _trip_breaker(session: Session, workspaces, initiative: Ticket, milestone: Ticket) -> None:
    here, _ = workspaces
    set_autopilot(session, initiative.id, AutopilotUpdate(enabled=True), actor="t")
    for i in range(BREAKER_LIMIT):
        ticket = _block(session, here, milestone, f"broken-{i}")
        session.add(
            AutopilotEvent(
                initiative_id=initiative.id, action=AutopilotAction.DISPATCHED, ticket_id=ticket.id
            )
        )
    session.commit()


def test_a_breaker_trip_wakes_the_triage_thread_in_the_same_tick(
    db_session, workspaces, queue, initiative, milestone, thread
):
    _trip_breaker(db_session, workspaces, initiative, milestone)
    set_drive(db_session, initiative.id, enabled=True)

    _tick()

    db_session.expire_all()
    plan = db_session.get(InitiativePlan, initiative.id)
    assert plan is not None and not plan.autopilot and plan.paused_reason
    [wake] = _wakes(db_session, initiative)
    assert wake.trigger is DriveTrigger.AUTOPILOT_PAUSED
    assert wake.outcome is DriveWakeOutcome.RUNNING
    triggers = {c["trigger"] for c in json.loads(wake.conditions_json)}
    assert triggers == {"autopilot_paused", "member_blocked"}
    reply = db_session.get(BaxterChatMessage, wake.assistant_message_id)
    assert reply is not None and reply.session_id == thread.id and reply.status == "pending"
    assert reply.run_id == wake.run_id
    # No user row: the operator did not speak.
    assert not db_session.exec(
        select(BaxterChatMessage).where(
            BaxterChatMessage.session_id == thread.id, BaxterChatMessage.role == "user"
        )
    ).all()


def test_with_drive_off_a_breaker_trip_wakes_nothing(
    db_session, workspaces, queue, initiative, milestone, thread
):
    _trip_breaker(db_session, workspaces, initiative, milestone)

    _tick()

    assert _wakes(db_session, initiative) == []
    assert run_drive(db_session, initiative.id) is DriveTick.OFF


def test_a_woken_turn_settles_its_wake_and_shows_as_an_activity_row(
    db_session, workspaces, initiative, milestone, thread, monkeypatch
):
    here, _ = workspaces
    asked: list[str] = []

    def model(_session, _workspace, *, content, **_kwargs):
        asked.append(content)
        return ChatTurnOutcome(
            reply="3 of 5 settled on main. Moved nothing.", run_id="", acting=False
        )

    monkeypatch.setattr(
        "loregarden.services.baxter_chat_run_service.invoke_baxter_chat_model", model
    )
    start_baxter_chat_turn(db_session, thread, "an old question")
    pending = db_session.exec(
        select(BaxterChatMessage).where(BaxterChatMessage.status == "pending")
    ).one()
    execute_baxter_chat_turn_background(pending.id)
    asked.clear()
    _block(db_session, here, milestone, "stuck")
    set_drive(db_session, initiative.id, enabled=True)
    assert run_drive(db_session, initiative.id) is DriveTick.WOKE
    [wake] = _wakes(db_session, initiative)

    _finish_turn(db_session, wake)

    # The wake is the turn's question, not the operator's last message.
    [content] = asked
    assert content.startswith("[Drive] The control plane woke this thread: Ship it stalled.")
    assert "- stuck is blocked (stuck)" in content
    assert "an old question" not in content
    [wake] = _wakes(db_session, initiative)
    assert wake.outcome is DriveWakeOutcome.NO_PROGRESS
    assert wake.settled_at is not None
    assert DriveLedgerCounts.model_validate_json(wake.ledger_after_json).stuck == 1
    snapshot = chat_session_snapshot(db_session, db_session.get(BaxterChatSession, thread.id))
    [row] = [m for m in snapshot["messages"] if m["wake"] is not None]
    assert row["id"] == wake.assistant_message_id
    assert row["wake"]["trigger"] == "member_blocked"
    assert row["wake"]["ledger_before"]["stuck"] == 1


def test_a_condition_seen_once_does_not_wake_again(
    db_session, workspaces, initiative, milestone, thread, answering_model
):
    here, _ = workspaces
    _block(db_session, here, milestone, "stuck")
    set_drive(db_session, initiative.id, enabled=True)
    t0 = utcnow()
    assert run_drive(db_session, initiative.id, now=t0) is DriveTick.WOKE
    _finish_turn(db_session, _wakes(db_session, initiative)[0])

    assert run_drive(db_session, initiative.id, now=t0 + 3 * INTERVAL) is DriveTick.QUIET
    assert len(_wakes(db_session, initiative)) == 1


def test_a_wake_inside_the_minimum_interval_is_held_and_fires_later(
    db_session, workspaces, initiative, milestone, thread, answering_model
):
    here, _ = workspaces
    _block(db_session, here, milestone, "first")
    set_drive(db_session, initiative.id, enabled=True)
    t0 = utcnow()
    assert run_drive(db_session, initiative.id, now=t0) is DriveTick.WOKE
    _finish_turn(db_session, _wakes(db_session, initiative)[0])
    _block(db_session, here, milestone, "second")

    assert run_drive(db_session, initiative.id, now=t0 + timedelta(seconds=60)) is DriveTick.HELD
    assert len(_wakes(db_session, initiative)) == 1

    assert run_drive(db_session, initiative.id, now=t0 + INTERVAL * 1.1) is DriveTick.WOKE
    latest = _wakes(db_session, initiative)[-1]
    assert [c["label"].split()[0] for c in json.loads(latest.conditions_json)] == ["second"]


def test_a_running_operator_turn_holds_the_wake(
    db_session, workspaces, initiative, milestone, thread
):
    here, _ = workspaces
    start_baxter_chat_turn(db_session, thread, "what is blocked?")
    _block(db_session, here, milestone, "stuck")
    set_drive(db_session, initiative.id, enabled=True)

    assert run_drive(db_session, initiative.id) is DriveTick.HELD
    assert _wakes(db_session, initiative) == []


def test_one_wake_is_in_flight_at_a_time(db_session, workspaces, initiative, milestone, thread):
    here, _ = workspaces
    _block(db_session, here, milestone, "first")
    set_drive(db_session, initiative.id, enabled=True)
    t0 = utcnow()
    assert run_drive(db_session, initiative.id, now=t0) is DriveTick.WOKE
    _block(db_session, here, milestone, "second")

    # Its turn has not run: still held long after the interval.
    assert run_drive(db_session, initiative.id, now=t0 + 5 * INTERVAL) is DriveTick.HELD
    assert len(_wakes(db_session, initiative)) == 1


def test_a_landing_off_main_wakes_only_past_the_threshold(
    db_session, workspaces, initiative, milestone, thread
):
    here, _ = workspaces
    landed = _item(db_session, here, milestone, "landed", state=TicketState.DONE)
    landed.landed_sha = "abc123"
    now = utcnow()
    landed.resolved_at = now - timedelta(seconds=DRIVE_LANDING_STALL_SECONDS / 2)
    db_session.add(landed)
    db_session.commit()
    set_drive(db_session, initiative.id, enabled=True)

    assert run_drive(db_session, initiative.id, now=now) is DriveTick.QUIET

    later = now + timedelta(seconds=DRIVE_LANDING_STALL_SECONDS)
    assert run_drive(db_session, initiative.id, now=later) is DriveTick.WOKE
    [wake] = _wakes(db_session, initiative)
    assert wake.trigger is DriveTrigger.LANDING_STALLED
    assert "landed, not on main" in json.loads(wake.conditions_json)[0]["label"]


def test_an_idle_autopilot_with_ready_work_wakes_the_thread(
    db_session, workspaces, queue, initiative, thread
):
    set_autopilot(db_session, initiative.id, AutopilotUpdate(enabled=True), actor="t")
    db_session.add(
        AutopilotEvent(
            initiative_id=initiative.id,
            action=AutopilotAction.IDLE,
            detail="on, but nothing it may start can start: ready-1: refused",
        )
    )
    db_session.commit()
    set_drive(db_session, initiative.id, enabled=True)

    assert run_drive(db_session, initiative.id) is DriveTick.WOKE
    [wake] = _wakes(db_session, initiative)
    assert wake.trigger is DriveTrigger.AUTOPILOT_IDLE


def _past_wakes_without_progress(
    session: Session, initiative: Ticket, thread: BaxterChatSession, count: int
) -> None:
    counts = ledger_counts(current_ledger(session, initiative.id)).model_dump_json()
    start = utcnow() - INTERVAL * (count + 2)
    for i in range(count):
        session.add(
            InitiativeDriveWake(
                initiative_id=initiative.id,
                chat_session_id=thread.id,
                trigger=DriveTrigger.MEMBER_BLOCKED,
                outcome=DriveWakeOutcome.NO_PROGRESS,
                ledger_before_json=counts,
                ledger_after_json=counts,
                created_at=start + INTERVAL * i,
                settled_at=start + INTERVAL * i,
            )
        )
    session.commit()


def test_wakes_that_move_nothing_stop_drive_with_a_reason(
    db_session, workspaces, initiative, milestone, thread
):
    here, _ = workspaces
    plan = set_drive(db_session, initiative.id, enabled=True)
    plan.drive_since = utcnow() - INTERVAL * (DRIVE_NO_PROGRESS_WAKES + 5)
    db_session.add(plan)
    db_session.commit()
    _past_wakes_without_progress(db_session, initiative, thread, DRIVE_NO_PROGRESS_WAKES)
    _block(db_session, here, milestone, "stuck")

    assert run_drive(db_session, initiative.id) is DriveTick.STOPPED

    db_session.expire_all()
    plan = db_session.get(InitiativePlan, initiative.id)
    assert plan is not None and not plan.drive
    assert "moved nothing" in plan.drive_stopped_reason
    stop = _wakes(db_session, initiative)[-1]
    assert stop.outcome is DriveWakeOutcome.STOPPED_NO_PROGRESS
    assert stop.assistant_message_id is None
    [message] = _system_messages(db_session, thread)
    assert message.startswith("Drive stopped for Ship it")
    assert "stuck is blocked" in message
    assert "and " not in message.split("Still stalled on:")[1].split("What I need")[0]
    assert "What I need from you" in message
    # Stopped means stopped: the next tick wakes nothing.
    assert run_drive(db_session, initiative.id) is DriveTick.OFF


def test_fewer_wakes_than_the_limit_do_not_stop_drive(
    db_session, workspaces, initiative, milestone, thread
):
    here, _ = workspaces
    plan = set_drive(db_session, initiative.id, enabled=True)
    plan.drive_since = utcnow() - INTERVAL * (DRIVE_NO_PROGRESS_WAKES + 5)
    db_session.add(plan)
    db_session.commit()
    _past_wakes_without_progress(db_session, initiative, thread, DRIVE_NO_PROGRESS_WAKES - 1)
    _block(db_session, here, milestone, "stuck")

    assert run_drive(db_session, initiative.id) is DriveTick.WOKE


def test_wakes_before_drive_was_turned_back_on_do_not_count(
    db_session, workspaces, initiative, milestone, thread
):
    here, _ = workspaces
    _past_wakes_without_progress(db_session, initiative, thread, DRIVE_NO_PROGRESS_WAKES)
    set_drive(db_session, initiative.id, enabled=True)
    _block(db_session, here, milestone, "stuck")

    assert run_drive(db_session, initiative.id) is DriveTick.WOKE


def test_a_finished_ledger_stops_drive_and_says_nothing_is_needed(
    db_session, workspaces, initiative, thread
):
    for ticket in db_session.exec(select(Ticket).where(Ticket.external_id == "ready-1")).all():
        ticket.state = TicketState.DONE
        ticket.on_base_sha = "deadbeef"
        db_session.add(ticket)
    db_session.commit()
    set_drive(db_session, initiative.id, enabled=True)

    assert run_drive(db_session, initiative.id) is DriveTick.STOPPED

    db_session.expire_all()
    assert not db_session.get(InitiativePlan, initiative.id).drive
    [message] = _system_messages(db_session, thread)
    assert "is finished" in message and "nothing is needed from you" in message


def test_no_triage_thread_stops_drive_with_the_reason_on_the_plan(
    db_session, workspaces, initiative, milestone
):
    here, _ = workspaces
    _block(db_session, here, milestone, "stuck")
    set_drive(db_session, initiative.id, enabled=True)

    assert run_drive(db_session, initiative.id) is DriveTick.STOPPED

    db_session.expire_all()
    plan = db_session.get(InitiativePlan, initiative.id)
    assert not plan.drive and plan.drive_stopped_reason == "no triage thread to wake"


def test_a_wake_that_outlived_its_turn_is_settled_by_the_next_tick(
    db_session, workspaces, initiative, milestone, thread
):
    here, _ = workspaces
    _block(db_session, here, milestone, "stuck")
    set_drive(db_session, initiative.id, enabled=True)
    run_drive(db_session, initiative.id)
    [wake] = _wakes(db_session, initiative)
    reply = db_session.get(BaxterChatMessage, wake.assistant_message_id)
    reply.status = "failed"  # settled without its wake, as a crash between the two leaves it
    db_session.add(reply)
    db_session.commit()

    run_drive(db_session, initiative.id, now=utcnow() + INTERVAL * 2)

    [wake, *_] = _wakes(db_session, initiative)
    assert wake.outcome is DriveWakeOutcome.FAILED


def test_a_wake_that_cannot_start_says_so_on_the_thread(
    db_session, workspaces, initiative, milestone, thread, monkeypatch
):
    here, _ = workspaces
    _block(db_session, here, milestone, "stuck")
    set_drive(db_session, initiative.id, enabled=True)

    def refuse(*_args, **_kwargs):
        raise RuntimeError("no workspace answers")

    monkeypatch.setattr("loregarden.services.initiative_drive.mint_unprompted_turn", refuse)

    run_drive(db_session, initiative.id)

    [wake] = _wakes(db_session, initiative)
    assert wake.outcome is DriveWakeOutcome.FAILED
    assert _system_messages(db_session, thread) == [
        "Drive could not start a turn on this thread: no workspace answers"
    ]


def test_moves_are_the_write_calls_in_the_turn_transcript():
    transcript = "\n".join(
        [
            "Looking at the ledger.",
            "· mcp__loregarden__loregarden_get_initiative_plan",
            "· mcp__loregarden__loregarden_requeue_ticket · lg-thing-12",
            "· Read · server/x.py",
            "· Edit · server/x.py",
            "· Bash · git push -u origin HEAD",
            "· Bash · git status",
            "· mcp__loregarden__loregarden_enqueue_merge",
        ]
    )
    assert moves_from(transcript) == [
        "requeue_ticket lg-thing-12",
        "edit server/x.py",
        "git push -u origin HEAD",
        "enqueue_merge",
    ]


def test_turning_drive_on_clears_its_last_stop(db_session, initiative, thread):
    plan = set_drive(db_session, initiative.id, enabled=True)
    plan.drive = False
    plan.drive_stopped_reason = "finished"
    plan.drive_seen_json = '["member_blocked:x"]'
    db_session.add(plan)
    db_session.commit()

    plan = set_drive(db_session, initiative.id, enabled=True)

    assert plan.drive and plan.drive_stopped_reason == "" and plan.drive_seen_json == "[]"
    assert isinstance(plan.drive_since, datetime)


def test_the_drive_switch_on_the_initiatives_api(client: TestClient, initiative, thread):
    response = client.patch(
        f"/api/initiatives/{initiative.id}/drive",
        json={"enabled": True},
        headers={"Origin": "http://localhost:5173"},
    )

    assert response.status_code == 200, response.text
    drive = response.json()["drive"]
    assert drive["enabled"] is True
    assert drive["has_thread"] is True
    assert drive["last_wake"] is None
    refused = client.patch(f"/api/initiatives/{initiative.id}/drive", json={})
    assert refused.status_code == 422


def test_only_a_browser_turns_drive_on(client: TestClient, db_session, initiative, thread):
    """2026-12-15: the Drive thread's agent read Drive off and curled it back on.

    A browser sends ``Origin`` on every PATCH; an agent's ``curl`` sends none."""
    url = f"/api/initiatives/{initiative.id}/drive"

    refused = client.patch(url, json={"enabled": True})

    assert refused.status_code == 403
    assert refused.json()["detail"] == DRIVE_ON_REFUSED
    plan = db_session.get(InitiativePlan, initiative.id)
    assert plan is None or plan.drive is False
    assert (
        client.patch(url, json={"enabled": True}, headers={"Origin": "tauri://localhost"}).json()[
            "drive"
        ]["enabled"]
        is True
    )
    turned_off = client.patch(url, json={"enabled": False})
    assert turned_off.status_code == 200, turned_off.text
    assert turned_off.json()["drive"]["enabled"] is False


def test_a_wake_names_a_few_conditions_per_trigger_and_counts_the_rest():
    landings = [
        DriveCondition(
            key=f"landing_stalled:{i}", trigger=DriveTrigger.LANDING_STALLED, label=f"lg-{i} sat"
        )
        for i in range(NAMED_PER_TRIGGER + 29)
    ]
    paused = DriveCondition(
        key="autopilot_paused:e", trigger=DriveTrigger.AUTOPILOT_PAUSED, label="breaker"
    )

    lines = condition_lines([*landings, paused])

    assert lines[0] == "- breaker"
    assert len(lines) == 1 + NAMED_PER_TRIGGER + 1
    assert lines[-1] == "- and 29 more like these (landing_stalled)"


# ---- a red carrying PR (ci_failing) --------------------------------------
# Before this a thread learned a push was red only through a wait it registered
# on CI itself; on PR #1393 (2026-12-15) the run went red with 17 new failures
# while the thread's waits sat capped. The read is the ship probe the reconcile
# pass records, so a Drive tick asks GitHub nothing.

PR_URL = "https://github.com/owner/repo/pull/1393"
CHECKS = ["Server tests (1)", "Server tests (2)", "Server tests (4)", "Server (Python)", "CI"]


@pytest.fixture
def done_item(db_session: Session, workspaces, milestone: Ticket) -> Ticket:
    here, _ = workspaces
    item = _item(db_session, here, milestone, "carried", state=TicketState.DONE)
    item.landed_sha = "abc123"
    item.resolved_at = utcnow()
    db_session.add(item)
    db_session.commit()
    return item


def _record_probe(
    session: Session,
    workspace: Workspace,
    ticket: Ticket,
    *,
    head_sha: str,
    reason: ShipReason = ShipReason.FAILING,
) -> None:
    row = session.exec(select(ShipProbe).where(ShipProbe.workspace_id == workspace.id)).first()
    row = row or ShipProbe(workspace_id=workspace.id)
    row.listing_state = PrListingState.COMPLETE
    row.set_violations(
        [
            ShipViolation(
                ticket_id=ticket.id,
                external_id=ticket.external_id,
                title=ticket.title,
                reason=reason,
                pr_number=1393,
                pr_url=PR_URL,
                check_names=CHECKS,
                carrying_branch="integration/lg-carry-product-817",
                head_sha=head_sha,
            )
        ]
    )
    session.add(row)
    session.commit()


def _labels(wake) -> list[str]:
    return [c["label"] for c in json.loads(wake.conditions_json)]


def test_a_red_carrying_pr_wakes_the_thread_naming_its_failing_checks(
    db_session, workspaces, initiative, thread, done_item
):
    here, _ = workspaces
    _record_probe(db_session, here, done_item, head_sha="2aa457006163ada8")
    set_drive(db_session, initiative.id, enabled=True)

    assert run_drive(db_session, initiative.id) is DriveTick.WOKE

    [wake] = _wakes(db_session, initiative)
    assert wake.trigger is DriveTrigger.CI_FAILING
    [label] = _labels(wake)
    assert label.startswith("PR #1393 (`integration/lg-carry-product-817`, carrying 1 done item)")
    assert "2aa457006" in label
    assert "Server tests (1), Server tests (2), Server tests (4), Server (Python), CI" in label


def test_each_red_head_wakes_once(
    db_session, workspaces, initiative, thread, done_item, answering_model
):
    here, _ = workspaces
    _record_probe(db_session, here, done_item, head_sha="aaaaaaaaaaaa")
    set_drive(db_session, initiative.id, enabled=True)
    t0 = utcnow()
    assert run_drive(db_session, initiative.id, now=t0) is DriveTick.WOKE
    _finish_turn(db_session, _wakes(db_session, initiative)[0])

    # The same red head is the same condition: no second wake.
    assert run_drive(db_session, initiative.id, now=t0 + 2 * INTERVAL) is DriveTick.QUIET

    # A new push that is still red is news.
    _record_probe(db_session, here, done_item, head_sha="bbbbbbbbbbbb")
    assert run_drive(db_session, initiative.id, now=t0 + 4 * INTERVAL) is DriveTick.WOKE
    latest = _wakes(db_session, initiative)[-1]
    assert latest.trigger is DriveTrigger.CI_FAILING
    assert "bbbbbbbbb" in _labels(latest)[0]


def test_a_pending_ship_does_not_wake(db_session, workspaces, initiative, thread, done_item):
    here, _ = workspaces
    _record_probe(db_session, here, done_item, head_sha="cccccccccccc", reason=ShipReason.PENDING)
    set_drive(db_session, initiative.id, enabled=True)

    assert run_drive(db_session, initiative.id) is DriveTick.QUIET


def test_a_red_pr_carrying_no_item_of_this_initiative_does_not_wake(
    db_session, workspaces, initiative, thread
):
    here, other = workspaces
    elsewhere = _milestone(db_session, other, "Elsewhere", _initiative(db_session))
    stranger = _item(db_session, other, elsewhere, "elsewhere", state=TicketState.DONE)
    _record_probe(db_session, here, stranger, head_sha="dddddddddddd")
    set_drive(db_session, initiative.id, enabled=True)

    assert run_drive(db_session, initiative.id) is DriveTick.QUIET


# ---- unpushed commits in a checkout the thread added ---------------------


def test_drive_wakes_naming_the_checkout_and_asks_for_the_trees_published_branch(
    db_session: Session, workspaces, initiative, milestone: Ticket, thread, monkeypatch
):
    here, _ = workspaces
    root = _item(db_session, here, milestone, "carried", state=TicketState.DONE)
    root.landed_sha = "abc123"
    root.resolved_at = utcnow()
    db_session.add(root)
    db_session.commit()
    asked: list[set[str]] = []

    def side_work(_repo_root, _base, branches):  # stands in for git over real worktrees
        asked.append(set(branches))
        return SideWork(path="/tmp/lg817-pub", head="2aa457006163ada8", onto="origin/x", commits=3)

    monkeypatch.setattr(initiative_drive, "unpushed_side_work", side_work)
    monkeypatch.setattr(
        initiative_drive,
        "resolve_git_automation",
        lambda _ws: GitAutomationConfig(commit=True, push=True),
    )
    set_drive(db_session, initiative.id, enabled=True)

    assert run_drive(db_session, initiative.id) is DriveTick.WOKE

    [wake] = _wakes(db_session, initiative)
    assert wake.trigger is DriveTrigger.THREAD_UNPUSHED
    [label] = [c["label"] for c in json.loads(wake.conditions_json)]
    assert label == (
        "3 commits in `/tmp/lg817-pub` on top of `origin/x` were never pushed (HEAD 2aa457006)"
    )
    assert any(any(b.startswith("publish/integration/") for b in branches) for branches in asked)
