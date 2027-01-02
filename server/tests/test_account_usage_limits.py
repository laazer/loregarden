"""A usage limit is recorded with its real end, shared by every workspace, and lifted early.

Measured on the live database at 2027-01-01: Claude's weekly refusals of 2026-12-14
were read as failures of the work and marked nothing; Codex's and Claude's weekly
resets resolved to no instant; and a mark held one workspace only. The refusals
below are the CLIs' own words.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from loregarden.models.domain import (
    AgentRun,
    BlockKind,
    ProviderUnavailability,
    ProviderUnavailableCause,
    RunStatus,
    StageStatus,
    Ticket,
    Workspace,
    utcnow,
)
from loregarden.services import (
    provider_fallback,
    provider_limit_release,
    provider_unavailability,
    usage_snapshot_cache,
)
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.parked_stage_resume import resume_usage_limit_waits
from loregarden.services.provider_limit_release import (
    READING_MAX_AGE_SECONDS,
    release_recovered_limits,
)
from loregarden.services.provider_unavailability import (
    clear_unavailability,
    live_unavailability,
    mark_unavailable,
)
from loregarden.services.runs.run_errors import failure_reason, terminal_error
from loregarden.services.runs.run_failure import classify_run_failure
from loregarden.services.seed import seed_database
from loregarden.services.usage_limit_wait import pending_usage_limit_waits, record_usage_limit_wait
from loregarden.services.usage_limits import detect_usage_limit, run_usage_limit
from sqlmodel import Session, select

WEEKLY = "You've hit your weekly limit · resets Dec 17 at 5pm (America/New_York)"
DEC_14 = datetime(2026, 12, 14, 0, 7, tzinfo=timezone.utc)
SCHEDULE = "loregarden.services.parked_stage_resume.schedule_interrupted_resumes"


def _claude_stream(said: str, *, is_error: bool = True, then: str = "") -> str:
    """Claude's closing lines: the sentence sits past 1,000 characters of counters."""
    envelope = {
        "is_error": is_error,
        "usage": {"counters": "x" * 1200},
        "api_error_status": 429,
        "result": said,
        "type": "result",
    }
    return "\n".join(['{"type":"assistant"}', json.dumps(envelope, ensure_ascii=False), then])


NOTICE = '{"type":"system","subtype":"task_notification","status":"stopped","summary":"a test run"}'


@pytest.fixture(autouse=True)
def every_cli_installed_and_no_env_pin():
    env = {k: v for k, v in os.environ.items() if k != "LOREGARDEN_CLI_ADAPTER"}
    with (
        patch.dict(os.environ, env, clear=True),
        patch.object(provider_fallback, "adapter_available", return_value=True),
        patch.object(provider_unavailability, "adapter_available", return_value=True),
    ):
        yield


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        seed_database(session)
        yield session


@pytest.fixture(name="ticket")
def ticket_fixture(session: Session) -> Ticket:
    ticket = session.exec(
        select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
    ).one()
    return ticket


@pytest.fixture(name="home")
def home_fixture(session: Session, ticket: Ticket) -> Workspace:
    workspace = session.get(Workspace, ticket.workspace_id)
    assert workspace is not None
    workspace.cli_adapter = "claude"
    session.add(workspace)
    session.commit()
    return workspace


@pytest.fixture(name="other")
def other_fixture(session: Session, tmp_path) -> Workspace:
    workspace = Workspace(slug="other-ws", name="Other", repo_path=str(tmp_path))
    session.add(workspace)
    session.commit()
    return workspace


@pytest.fixture(name="usage")
def usage_fixture():
    """The usage snapshot the release reads; empty until a test adds a provider."""
    snapshot: dict = {"providers": []}
    with patch.object(
        provider_limit_release, "read_usage_snapshot", return_value=snapshot
    ) as reader:
        snapshot["reader"] = reader
        yield snapshot


def _mark(session: Session, workspace: Workspace, adapter: str = "claude", **changes):
    values = {
        "cause": ProviderUnavailableCause.USAGE_LIMIT,
        "reset_at": utcnow() + timedelta(days=3),
        "detail": WEEKLY,
    } | changes
    return mark_unavailable(session, workspace_id=workspace.id, adapter=adapter, **values)


def _reading(percent: float, *, taken: datetime | None = None, **changes) -> dict:
    meter = {"key": "seven_day", "unit": "percent", "percent_used": percent}
    taken = taken or utcnow() + timedelta(minutes=1)
    return {"provider": "claude", "meters": [meter], "cached_at": taken.isoformat()} | changes


def _run(session: Session, ticket: Ticket, *, started: datetime, command: str) -> AgentRun:
    run = AgentRun(
        run_code=f"run_{started.timestamp():.0f}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="verifier",
        stage_key="testing",
        status=RunStatus.SUCCEEDED,
        started_at=started,
        command=command,
    )
    session.add(run)
    session.commit()
    return run


# ---- reading the refusal ---------------------------------------------------------


@pytest.mark.parametrize("then", ["", NOTICE])
def test_claudes_closing_sentence_is_the_reason_wherever_it_sits(then):
    reason = failure_reason(stderr="", stdout=_claude_stream(WEEKLY, then=then))
    assert WEEKLY in reason
    assert classify_run_failure(reason) is BlockKind.HARNESS


def test_a_successful_envelope_is_not_an_error():
    assert terminal_error(_claude_stream("I raised the weekly limit.", is_error=False)) == ""
    assert terminal_error('{"is_error": tr\n[1, "is_error"]') == ""


def test_the_limit_names_its_window_and_when_it_ends():
    limit = run_usage_limit(RunStatus.FAILED, _claude_stream(WEEKLY, then=NOTICE), "", now=DEC_14)
    assert limit is not None
    assert (limit.scope, limit.quote) == ("weekly limit", WEEKLY)
    assert limit.reset_at == datetime(2026, 12, 17, 22, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("said", "now", "resets"),
    [
        # Claude's five hours, in the zone it states whatever this machine's is.
        (
            "You've hit your session limit · resets 3:40pm (America/New_York)",
            datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc),
            datetime(2026, 12, 14, 20, 40, tzinfo=timezone.utc),
        ),
        # A weekly reset across the new year, either way round.
        (
            "You've hit your weekly limit · resets Jan 2 at 5pm (UTC)",
            datetime(2026, 12, 30, tzinfo=timezone.utc),
            datetime(2027, 1, 2, 17, 0, tzinfo=timezone.utc),
        ),
        (
            "You've hit your weekly limit · resets Dec 30 at 5pm (UTC)",
            datetime(2027, 1, 1, tzinfo=timezone.utc),
            datetime(2026, 12, 30, 17, 0, tzinfo=timezone.utc),
        ),
        # Cursor's month.
        (
            "You've hit your usage limit. Your usage limits will reset when your monthly "
            "cycle ends on 1/20/2027.",
            datetime(2027, 1, 1, tzinfo=timezone.utc),
            datetime(2027, 1, 21, 12, 0, tzinfo=timezone.utc),
        ),
    ],
)
def test_each_providers_reset_wording_resolves(said, now, resets):
    limit = detect_usage_limit(said, now=now)
    assert limit is not None
    assert limit.reset_at == resets


def test_codexs_weekly_reset_is_this_machines_clock():
    limit = detect_usage_limit(
        "You've hit your usage limit. Visit https://chatgpt.com/codex/settings/usage or try "
        "again at Aug 12th, 2026 10:07 AM."
    )
    assert limit is not None
    assert limit.reset_at == datetime(2026, 8, 12, 10, 7).astimezone(timezone.utc)


def test_a_date_with_no_time_and_an_unknown_zone_do_not_invent_one(caplog):
    dateless = detect_usage_limit("You've hit your Opus limit · resets Sep 12")
    assert dateless is not None and dateless.reset_at is None
    odd = detect_usage_limit("You've hit your weekly limit · resets Sep 12 at 3pm (Mars/Base)")
    assert odd is not None and odd.reset_at is not None
    assert "Mars/Base" in caplog.text


def test_a_silent_claude_refusal_marks_claude(session, ticket, home):
    """End to end: the run that read as WORK and marked nothing on 2026-12-14."""
    ends = utcnow() + timedelta(days=3)
    said = f"You've hit your weekly limit · resets {ends:%b} {ends.day} at 5pm (UTC)"
    orch = OrchestrationService(session)
    run = orch.start_run(ticket, stage_key="testing")
    run.command = "claude -p --output-format stream-json"
    session.add(run)
    session.commit()
    orch.complete_run(run, status=RunStatus.FAILED, stdout=_claude_stream(said, then=NOTICE))

    session.refresh(run)
    assert run.failure_kind is BlockKind.HARNESS
    mark = live_unavailability(session, home.id)["claude"]
    assert mark.reset_at == datetime(ends.year, ends.month, ends.day, 17, 0)
    assert len(pending_usage_limit_waits(session)) == 1


# ---- one account, every workspace --------------------------------------------------


def test_a_usage_limit_holds_every_workspace_and_other_causes_only_their_own(session, home, other):
    _mark(session, home)
    _mark(session, home, "codex", cause=ProviderUnavailableCause.MODEL_UNAVAILABLE)
    assert set(live_unavailability(session, other.id)) == {"claude"}
    assert set(live_unavailability(session, home.id)) == {"claude", "codex"}


def test_a_workspaces_own_mark_wins_over_a_shared_one(session, home, other):
    own = _mark(session, home, cause=ProviderUnavailableCause.PROVIDER_ERROR)
    _mark(session, other)
    assert live_unavailability(session, home.id)["claude"].id == own.id


def test_clearing_a_limit_from_any_workspace_clears_it_everywhere(session, home, other):
    _mark(session, home)
    _mark(session, other)
    assert clear_unavailability(session, workspace_id=other.id, adapter="claude", actor="ui")
    assert live_unavailability(session, home.id) == {}
    assert live_unavailability(session, other.id) == {}


# ---- lifted early --------------------------------------------------------------------


def test_a_reading_with_room_lifts_the_limit(session, home, usage):
    _mark(session, home)
    usage["providers"] = [_reading(5.0)]
    assert release_recovered_limits(session) == ["claude"]
    assert live_unavailability(session, home.id) == {}
    usage["reader"].assert_called_once_with(max_age_seconds=READING_MAX_AGE_SECONDS)


@pytest.mark.parametrize(
    "reading",
    [
        _reading(100.0),
        _reading(90.0),
        _reading(5.0, taken=datetime(2026, 1, 1, tzinfo=timezone.utc)),
        _reading(5.0, error="sign in again"),
        _reading(5.0, meters=[]),
        _reading(5.0, cached_at=None),
        {"provider": "claude", "meters": "nonsense"},
        _reading(5.0) | {"provider": "codex"},
    ],
    ids=["full", "nearly", "older", "failed", "no-meters", "undated", "unreadable", "another"],
)
def test_a_reading_that_proves_nothing_keeps_the_limit(session, home, usage, reading):
    _mark(session, home)
    usage["providers"] = [reading]
    assert release_recovered_limits(session) == []
    assert "claude" in live_unavailability(session, home.id)


def test_extra_spend_and_one_models_meter_do_not_count_as_the_plan(session, home, usage):
    _mark(session, home)
    row = _reading(5.0)
    row["meters"] += [
        {"key": "extra_usage", "unit": "dollars", "percent_used": 100.0},
        {"key": "scoped_fable", "unit": "percent", "percent_used": 100.0},
    ]
    usage["providers"] = [row]
    assert release_recovered_limits(session) == ["claude"]


def test_a_later_success_on_the_provider_lifts_the_limit(session, ticket, home, other, usage):
    _mark(session, other)
    now = utcnow()
    _run(session, ticket, started=now - timedelta(hours=1), command="claude -p")
    _run(session, ticket, started=now + timedelta(seconds=5), command="codex exec")
    assert release_recovered_limits(session) == [], "before it, or on another provider"
    _run(session, ticket, started=now + timedelta(seconds=9), command="claude -p")
    assert release_recovered_limits(session) == ["claude"]


def test_a_limit_on_one_model_is_not_lifted_by_the_accounts_total(session, home, usage):
    _mark(session, home, detail="You've hit your Opus limit · resets Sep 12 at 3pm")
    usage["providers"] = [_reading(5.0)]
    assert release_recovered_limits(session) == []


def test_a_release_that_was_wrong_is_not_repeated(session, home, other, usage):
    """Meters that disagree with the refusals would otherwise cost a failed run each pass."""
    _mark(session, home)
    usage["providers"] = [_reading(5.0)]
    assert release_recovered_limits(session) == ["claude"]
    _mark(session, other)
    assert release_recovered_limits(session) == []
    assert "claude" in live_unavailability(session, home.id)


def test_a_refusal_long_after_a_release_is_judged_afresh(session, home, usage):
    mark = _mark(session, home)
    usage["providers"] = [_reading(5.0)]
    release_recovered_limits(session)
    mark.cleared_at = utcnow() - timedelta(days=1)
    session.add(mark)
    session.commit()
    _mark(session, home)
    assert release_recovered_limits(session) == ["claude"]


def test_with_no_limit_in_force_the_usage_reading_is_not_asked_for(session, home, usage):
    _mark(session, home, reset_at=utcnow() - timedelta(minutes=1))
    assert release_recovered_limits(session) == []
    usage["reader"].assert_not_called()


@pytest.mark.parametrize(("allowed", "refreshes"), [(900, 0), (120, 1)])
def test_a_slow_reader_accepts_an_older_snapshot(monkeypatch, allowed, refreshes):
    monkeypatch.setattr(usage_snapshot_cache, "_snapshot", {"providers": []})
    monkeypatch.setattr(usage_snapshot_cache, "_taken_at", 1000.0)
    monkeypatch.setattr(usage_snapshot_cache.time, "monotonic", lambda: 1300.0)
    with patch.object(usage_snapshot_cache, "_start_background_refresh") as refresh:
        usage_snapshot_cache.read_usage_snapshot(max_age_seconds=allowed)
    assert refresh.call_count == refreshes


# ---- what was parked on it starts again -----------------------------------------------


@pytest.fixture(name="parked")
def parked_fixture(session: Session, ticket: Ticket, home: Workspace) -> Ticket:
    mark = _mark(session, home)
    ticket.workflow_stage_key = "testing"
    ticket.workflow_stage_status = StageStatus.BLOCKED
    session.add(ticket)
    session.commit()
    record_usage_limit_wait(session, ticket.id, "testing", run_id="", reset_at=mark.reset_at)
    return ticket


def _resumes(session: Session) -> bool:
    """Whether the pass took the wait up (whether it then drives is the resume's own rule)."""
    with patch(SCHEDULE):
        resume_usage_limit_waits(session)
    return pending_usage_limit_waits(session) == []


def test_a_parked_stage_starts_when_its_provider_is_released(session, parked, usage):
    assert not _resumes(session)
    usage["providers"] = [_reading(5.0)]
    release_recovered_limits(session)
    assert _resumes(session)
    session.refresh(parked)
    assert parked.workflow_stage_status is not StageStatus.BLOCKED


def test_a_parked_stage_keeps_its_time_when_nothing_was_released(session, parked):
    """No mark says why it parked, so a free provider alone must not restart it each pass."""
    session.delete(session.exec(select(ProviderUnavailability)).one())
    session.commit()
    assert not _resumes(session)


def test_a_provider_refused_again_before_the_resume_keeps_the_stage_parked(session, parked, home):
    clear_unavailability(session, workspace_id=home.id, adapter="claude", actor="ui")
    _mark(session, home)
    assert not _resumes(session)
