"""The operator's switch for nightly canaries: one effective value, stored from Settings."""

from __future__ import annotations

import pytest
from loregarden.config import settings
from loregarden.models.domain import CanarySettings, CanarySwitch, CanarySwitchSource, Workspace
from loregarden.services import canary_history
from loregarden.services.canary_settings import (
    SETTINGS_ID,
    canaries_enabled,
    canary_setting,
    store_canaries_enabled,
)
from loregarden.services.operations import OperationId
from loregarden.services.operations.call import run_operation
from loregarden.services.operations.spec import Caller, OperationUnavailable, Transport
from loregarden.services.orchestration_profile import OrchestrationProfile
from sqlmodel import Session, select


@pytest.fixture(autouse=True)
def not_a_sandbox(monkeypatch):
    monkeypatch.setattr(settings, "sandbox", False)


@pytest.mark.parametrize("default", [True, False])
def test_an_absent_row_falls_back_to_the_server_default(db_session: Session, monkeypatch, default):
    monkeypatch.setattr(settings, "nightly_canary_enabled", default)
    assert db_session.get(CanarySettings, SETTINGS_ID) is None
    assert canaries_enabled(db_session) is default
    shown = canary_setting(db_session)
    assert shown.enabled is default
    assert shown.source is CanarySwitchSource.SERVER_DEFAULT
    assert shown.updated_at is None


@pytest.mark.parametrize("default", [True, False])
def test_a_stored_choice_wins_over_the_server_default(db_session: Session, monkeypatch, default):
    monkeypatch.setattr(settings, "nightly_canary_enabled", default)
    shown = store_canaries_enabled(db_session, not default)
    assert canaries_enabled(db_session) is (not default)
    assert shown.enabled is (not default)
    assert shown.source is CanarySwitchSource.STORED
    assert shown.server_default is default
    assert shown.updated_at is not None


def test_storing_twice_keeps_one_row(db_session: Session):
    store_canaries_enabled(db_session, True)
    store_canaries_enabled(db_session, False)
    rows = db_session.exec(select(CanarySettings)).all()
    assert [(row.id, row.enabled) for row in rows] == [(SETTINGS_ID, False)]


def test_a_sandbox_never_runs_one_whatever_is_stored(db_session: Session, monkeypatch):
    workspace = db_session.exec(select(Workspace)).first() or Workspace(slug="w", name="w")
    store_canaries_enabled(db_session, True)
    monkeypatch.setattr(settings, "sandbox", True)
    assert canary_history.canary_switch(db_session, workspace) is CanarySwitch.SANDBOX
    assert canary_setting(db_session).sandbox is True


def test_the_history_reads_the_stored_switch(db_session: Session, monkeypatch):
    monkeypatch.setattr(settings, "nightly_canary_enabled", True)
    monkeypatch.setattr(
        canary_history,
        "resolve_orchestration_profile",
        lambda _workspace: OrchestrationProfile(slug="on"),
    )
    workspace = Workspace(slug="w", name="w")
    assert canary_history.canary_switch(db_session, workspace) is CanarySwitch.ON
    store_canaries_enabled(db_session, False)
    assert canary_history.canary_switch(db_session, workspace) is CanarySwitch.OFF_EVERYWHERE


def test_settings_reads_and_sets_the_switch_over_rest(client, monkeypatch):
    monkeypatch.setattr(settings, "nightly_canary_enabled", False)
    before = client.get("/api/canary-setting")
    assert before.status_code == 200
    assert before.json()["enabled"] is False
    assert before.json()["source"] == "server_default"
    assert before.json()["utc_hour"] == settings.nightly_canary_utc_hour

    put = client.put("/api/canary-setting", json={"enabled": True})
    assert put.status_code == 200
    assert put.json()["enabled"] is True
    assert put.json()["source"] == "stored"
    assert client.get("/api/canary-setting").json()["enabled"] is True


@pytest.mark.parametrize("body", [{}, {"enabled": "maybe"}])
def test_a_put_without_a_boolean_is_refused(client, body):
    assert client.put("/api/canary-setting", json=body).status_code == 422


@pytest.mark.parametrize("operation", [OperationId.CANARY_SETTING, OperationId.CANARY_SETTING_SET])
def test_an_agent_cannot_reach_the_switch(db_session: Session, operation):
    args = {"enabled": True} if operation is OperationId.CANARY_SETTING_SET else {}
    with pytest.raises(OperationUnavailable):
        run_operation(db_session, operation, args, Caller(Transport.MCP))
    assert db_session.get(CanarySettings, SETTINGS_ID) is None
