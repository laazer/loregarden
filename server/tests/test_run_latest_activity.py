"""A running slot's card says what the run last did and how long it has been quiet.

Home's Running now cards and the sidebar said only "running · 9m 7s", so a busy
run and a hung one looked the same (blob-sprite-studio-190).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest
from loregarden.models.domain import AgentRun, RunLogLine, RunStatus, Workspace
from loregarden.services.queue_status import _attach_activity
from loregarden.services.runs.run_latest_activity import ACTIVITY_CHARS, latest_activity
from sqlmodel import Session

#: The clock the module reads, frozen so a quiet span is an exact number, not a range.
NOW = datetime(2026, 12, 2, 20, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def frozen_clock():
    with patch("loregarden.services.runs.run_latest_activity.utcnow", return_value=NOW):
        yield


@pytest.fixture(name="run")
def run_fixture(db_session: Session) -> AgentRun:
    workspace = Workspace(slug=f"act-{uuid4()}", name="Activity", repo_path="/tmp/activity")
    db_session.add(workspace)
    db_session.commit()
    run = AgentRun(
        workspace_id=workspace.id,
        run_code=f"run_{uuid4().hex[:6]}",
        agent_id="sprite-artist",
        skill_name="",
        stage_key="generate",
        status=RunStatus.RUNNING,
        command="",
        stdout="",
        stderr="",
    )
    db_session.add(run)
    db_session.commit()
    return run


def _line(session: Session, run: AgentRun, seq: int, tag: str, text: str, minutes_ago: float):
    session.add(
        RunLogLine(
            run_id=run.id,
            seq=seq,
            tag=tag,
            text=text,
            created_at=NOW - timedelta(minutes=minutes_ago),
        )
    )
    session.commit()


def test_the_latest_readable_line_and_the_quiet_since_any_line(db_session, run):
    _line(db_session, run, 1, "OUT", "Idle check passed; starting walk.\nmore detail", 9)
    _line(db_session, run, 2, "TOOL", "call · Bash · generate", 6)
    _line(db_session, run, 3, "THINK", "Each generation may take up to 300 seconds.", 5)

    activity = latest_activity(db_session, run.id)

    assert activity is not None
    # Reasoning counts as activity for the clock, but is not what the card quotes.
    assert activity.text == "call · Bash · generate"
    assert activity.quiet_seconds == 300


def test_only_the_first_line_of_a_message_is_quoted_and_it_is_clipped(db_session, run):
    _line(db_session, run, 1, "OUT", "x" * 400 + "\nsecond line", 0)

    activity = latest_activity(db_session, run.id)

    assert activity is not None
    assert len(activity.text) <= ACTIVITY_CHARS
    assert "second line" not in activity.text


def test_a_run_with_no_log_yet_has_no_activity(db_session, run):
    assert latest_activity(db_session, run.id) is None


def test_the_queue_snapshot_carries_activity_for_each_slot(db_session, run):
    _line(db_session, run, 1, "OUT", "Walk passed.", 12)
    cards = [{"run_id": run.id}, {"run_id": ""}]

    _attach_activity(db_session, cards)

    assert cards[0]["activity_text"] == "Walk passed."
    assert cards[0]["activity_quiet_seconds"] == 720
    assert cards[1] == {"run_id": "", "activity_text": "", "activity_quiet_seconds": None}
