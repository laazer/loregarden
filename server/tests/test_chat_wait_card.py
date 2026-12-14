"""What a chat's wait card is given to show (lg-code-knowledge-1055).

The card on 1055's triage chat read "6h 59m left" on a 2h ceiling and nothing
else: the deadline went out as naive UTC, which a browser parses as its own
wall clock, and the waiter (a `kill -0` loop) writes no output until it exits,
so the landing it waited on — 17% through its suite — was invisible.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import pytest
from loregarden.models.domain import (
    ChatSurface,
    DockerFootprint,
    DockerHolderKind,
    DockerLease,
    DockerLeaseStatus,
    LandingPhase,
    TicketState,
    utcnow,
)
from loregarden.models.domain.chat_wait_enums import ChatWaitStatus
from loregarden.models.domain.chat_wait_tables import ChatWait
from loregarden.services import chat_wait
from loregarden.services.chat_wait import last_log_line, wait_payload
from loregarden.services.land_verification import LAND_VERIFY_TRANSITION
from loregarden.services.landing_status import (
    TicketLandingStatus,
    landing_summary,
)
from loregarden.services.triage_service import triage_snapshot
from loregarden.testing.factories import make_ticket, make_workspace
from sqlmodel import Session
from tests.worktree_helpers import at_terminal_stage, make_run


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


def _wait(log_path: str, **fields) -> ChatWait:
    registered = datetime(2026, 11, 17, 22, 2, 47)  # naive, as SQLite hands it back
    return ChatWait(
        surface=ChatSurface.TICKET_TRIAGE,
        thread_key="t",
        origin_run_id="r",
        pid=1,
        pid_identity="",
        command="wait for land_ticket",
        log_path=log_path,
        registered_at=registered,
        deadline=registered + timedelta(hours=2),
        **fields,
    )


def test_the_stamps_carry_their_utc_offset(tmp_path):
    payload = wait_payload(_wait(str(tmp_path / "none.log")))

    deadline = datetime.fromisoformat(payload["deadline"])
    assert deadline.utcoffset() == timedelta(0), (
        f"{payload['deadline']!r} has no offset, so a browser reads it as local time"
    )
    assert deadline == datetime(2026, 11, 18, 0, 2, 47, tzinfo=timezone.utc)
    assert datetime.fromisoformat(payload["registered_at"]).utcoffset() == timedelta(0)


def test_the_last_line_is_the_last_one_written_without_its_escapes(tmp_path):
    log = tmp_path / "push.log"
    log.write_text(
        "capacity: waiting — 2 ahead\n\x1b[38;2;0;0;0m│\x1b[m pre-push server-tests [5/5]\n\n  \n"
    )

    assert last_log_line(str(log)) == "│ pre-push server-tests [5/5]"


def test_a_redrawn_progress_line_shows_its_latest_draw(tmp_path):
    log = tmp_path / "bar.log"
    log.write_text("[1/5] 20%\r[2/5] 40%\r[3/5] 60%")

    assert last_log_line(str(log)) == "[3/5] 60%"


def test_only_the_tail_of_a_long_log_is_read_and_the_line_is_capped(tmp_path):
    log = tmp_path / "long.log"
    log.write_text("x" * 1_000_000 + "\n" + "y" * 1000 + "\n")

    line = last_log_line(str(log))

    assert set(line) == {"y"}
    assert len(line) == chat_wait._LOG_LINE_CHARS


def test_a_log_not_written_yet_has_no_line(tmp_path):
    assert last_log_line(str(tmp_path / "absent.log")) == ""
    assert wait_payload(_wait(str(tmp_path / "absent.log")))["log_line"] == ""


def test_an_unreadable_log_says_so_rather_than_reading_as_empty(tmp_path, caplog):
    directory = tmp_path / "a-directory"
    directory.mkdir()

    with caplog.at_level(logging.WARNING, logger=chat_wait.__name__):
        line = last_log_line(str(directory))

    assert line.startswith("(log unreadable"), line
    assert [r.levelno for r in caplog.records if r.name == chat_wait.__name__] == [logging.WARNING]


@pytest.mark.parametrize(
    ("phase", "fields", "expected"),
    [
        (LandingPhase.NOT_LANDING, {}, ""),
        (LandingPhase.MERGING, {}, "Landing on integration/x: merging"),
        (
            LandingPhase.WAITING_FOR_CAPACITY,
            {"ahead_count": 2},
            "Landing on integration/x: waiting for capacity, 2 ahead",
        ),
        (LandingPhase.VERIFYING, {}, "Landing on integration/x: verifying"),
        (
            LandingPhase.VERIFYING,
            {"progress": "pytest (5/5) · 2220/13321 (16%)"},
            "Landing on integration/x: verifying · pytest (5/5) · 2220/13321 (16%)",
        ),
    ],
)
def test_every_landing_phase_has_its_one_line(phase, fields, expected):
    status = TicketLandingStatus(phase=phase, target="integration/x", **fields)

    assert landing_summary(status) == expected


def test_a_ticket_chat_waiting_while_its_ticket_lands_shows_the_landing(session, tmp_path):
    workspace = make_workspace(session, slug="wait-card")
    ticket = make_ticket(
        session, workspace_id=workspace.id, external_id="lg-wait-1", state=TicketState.IN_PROGRESS
    )
    at_terminal_stage(session, ticket)
    session.refresh(ticket)
    origin = make_run(session, workspace, ticket, "run_wait1", agent_id="triage")
    log = tmp_path / "land-wait.log"
    log.write_text("")
    session.add(
        ChatWait(
            surface=ChatSurface.TICKET_TRIAGE,
            thread_key=ticket.id,
            origin_run_id=origin.id,
            pid=1,
            pid_identity="",
            command="wait for land_ticket lg-wait-1",
            log_path=str(log),
            deadline=utcnow() + timedelta(hours=2),
        )
    )
    session.add(
        DockerLease(
            holder_kind=DockerHolderKind.AD_HOC,
            holder_label=f"gates {LAND_VERIFY_TRANSITION} 0123456789ab · wait-card · lg-wait-1",
            ticket_id=ticket.id,
            status=DockerLeaseStatus.HELD,
            footprint=DockerFootprint.HEAVY,
            cpus=4.0,
            memory_mb=8192,
            position=0,
            granted_at=utcnow(),
            progress_step="pytest (5/5)",
            progress_done=2220,
            progress_total=13321,
        )
    )
    session.commit()

    wait = triage_snapshot(session, ticket)["wait"]

    assert wait is not None
    landing = wait["landing"]
    assert landing is not None, "the ticket is landing; the card must say so"
    assert "verifying · pytest (5/5)" in landing["summary"]
    assert (landing["done"], landing["total"]) == (2220, 13321)
    assert wait["log_line"] == ""


def test_a_ticket_chat_with_no_landing_sends_none(session, tmp_path):
    workspace = make_workspace(session, slug="wait-card-idle")
    ticket = make_ticket(session, workspace_id=workspace.id, external_id="lg-wait-2")
    origin = make_run(session, workspace, ticket, "run_wait2", agent_id="triage")
    session.add(
        ChatWait(
            surface=ChatSurface.TICKET_TRIAGE,
            thread_key=ticket.id,
            origin_run_id=origin.id,
            pid=1,
            pid_identity="",
            command="git push",
            log_path=str(tmp_path / "push.log"),
            deadline=utcnow() + timedelta(hours=2),
        )
    )
    session.commit()

    assert triage_snapshot(session, ticket)["wait"]["landing"] is None


# The card's log modal reads the wait's own log through a route that takes the
# wait's id, never a path.


def test_the_payload_names_the_wait_so_its_log_can_be_opened(tmp_path):
    wait = _wait(str(tmp_path / "push.log"))

    assert wait_payload(wait)["id"] == wait.id


def test_the_log_modal_reads_the_end_of_the_log_as_a_terminal_shows_it(tmp_path):
    log = tmp_path / "push.log"
    log.write_text("\x1b[32mstarting\x1b[m\r\n[1/3] 10%\r[2/3] 60%\r[3/3] 100%\nok\n")

    read = chat_wait.read_wait_log(_wait(str(log), status=ChatWaitStatus.OUTSTANDING))

    assert read.exists and not read.truncated
    assert read.text == "starting\n[3/3] 100%\nok\n"
    assert read.size_bytes == log.stat().st_size


def test_a_long_log_is_read_from_its_end_and_says_it_was_cut(tmp_path):
    log = tmp_path / "long.log"
    log.write_text("a" * 5000 + "TAIL")

    read = chat_wait.read_wait_log(_wait(str(log), status=ChatWaitStatus.OUTSTANDING), max_bytes=10)

    assert read.truncated
    assert read.text == "aaaaaaTAIL"


def test_a_log_not_written_yet_reads_as_absent_not_as_empty(tmp_path):
    read = chat_wait.read_wait_log(
        _wait(str(tmp_path / "absent.log"), status=ChatWaitStatus.OUTSTANDING)
    )

    assert not read.exists
    assert read.text == ""


def _home_wait(session, log_path: str) -> ChatWait:
    workspace = make_workspace(session, slug="wait-log")
    origin = make_run(session, workspace, None, "run_waitlog", agent_id="triage")
    wait = ChatWait(
        surface=ChatSurface.HOME,
        thread_key="thread-1",
        origin_run_id=origin.id,
        pid=1,
        pid_identity="",
        command="git push -u origin HEAD",
        log_path=log_path,
        deadline=utcnow() + timedelta(hours=2),
    )
    session.add(wait)
    session.commit()
    session.refresh(wait)
    return wait


def test_the_route_serves_the_waits_own_log(client, isolated_db, tmp_path):
    log = tmp_path / "push.log"
    log.write_text("pre-push server-tests [5/5]\n")
    with Session(isolated_db) as session:
        wait_id = _home_wait(session, str(log)).id

    response = client.get(f"/api/chat-waits/{wait_id}/log")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["text"] == "pre-push server-tests [5/5]\n"
    assert body["status"] == "outstanding"
    assert body["log_path"] == str(log)


def test_the_route_says_when_there_is_no_such_wait(client):
    response = client.get("/api/chat-waits/no-such-wait/log")

    assert response.status_code == 404
    assert "no-such-wait" in response.json()["detail"]


def test_the_route_reports_an_unreadable_log_rather_than_an_empty_one(
    client, isolated_db, tmp_path
):
    directory = tmp_path / "a-directory"
    directory.mkdir()
    with Session(isolated_db) as session:
        wait_id = _home_wait(session, str(directory)).id

    response = client.get(f"/api/chat-waits/{wait_id}/log")

    assert response.status_code == 500
    assert "Could not read" in response.json()["detail"]
