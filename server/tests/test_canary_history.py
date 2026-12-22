"""The canary history the Workspaces table and a workspace's dashboard read."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from loregarden.config import settings
from loregarden.models.domain import (
    CanaryFailurePoint,
    CanaryStatus,
    CanarySwitch,
    Ticket,
    Workspace,
    WorkspaceCanaryRun,
)
from loregarden.services import canary_history
from loregarden.services.orchestration_profile import (
    OrchestrationProfile,
    ProfileUnreadableError,
)
from sqlmodel import Session, select


@pytest.fixture(name="canary_on")
def canary_on_fixture(monkeypatch):
    monkeypatch.setattr(settings, "nightly_canary_enabled", True)
    monkeypatch.setattr(settings, "sandbox", False)


@pytest.fixture(name="workspace")
def workspace_fixture(client, isolated_db) -> Workspace:
    with Session(isolated_db) as session:
        workspace = session.exec(select(Workspace)).first()
        assert workspace is not None
        session.expunge(workspace)
        return workspace


def _night(session: Session, workspace: Workspace, night: str, **fields) -> WorkspaceCanaryRun:
    row = WorkspaceCanaryRun(workspace_id=workspace.id, night=night, **fields)
    session.add(row)
    session.commit()
    return row


def test_a_workspace_lists_its_nights_newest_first_and_links_only_tickets_that_still_exist(
    client, isolated_db, workspace, canary_on
):
    with Session(isolated_db) as session:
        kept = Ticket(
            workspace_id=workspace.id, title="canary", external_id=f"lg-canary-{uuid4().hex[:6]}"
        )
        session.add(kept)
        session.commit()
        _night(
            session,
            workspace,
            "2026-12-08",
            status=CanaryStatus.PASSED,
            canary_ticket_id=str(uuid4()),  # purged with its pass
            canary_ticket_external_id="lg-gone-1",
            total_tokens=900,
        )
        _night(
            session,
            workspace,
            "2026-12-09",
            status=CanaryStatus.FAILED,
            failed_at=CanaryFailurePoint.STAGE,
            failed_stage="implement",
            cause="handoff refused",
            canary_ticket_id=kept.id,
            canary_ticket_external_id=kept.external_id,
        )
        _night(session, workspace, "2026-12-07", status=CanaryStatus.MISSED)
        kept_id = kept.id

    body = client.get(f"/api/canaries/{workspace.slug}").json()

    assert body["switch"] == CanarySwitch.ON
    assert body["utc_hour"] == settings.nightly_canary_utc_hour
    assert [n["night"] for n in body["nights"]] == ["2026-12-09", "2026-12-08", "2026-12-07"]
    failed, passed, _missed = body["nights"]
    assert (failed["status"], failed["failed_at"], failed["failed_stage"], failed["cause"]) == (
        "failed",
        "stage",
        "implement",
        "handoff refused",
    )
    assert failed["ticket_id"] == kept_id
    assert passed["ticket_id"] is None, "a purged ticket is not linked"
    assert passed["ticket_external_id"] == "lg-gone-1"


def test_the_table_read_caps_each_workspace_at_its_nights(
    client, isolated_db, workspace, canary_on
):
    with Session(isolated_db) as session:
        for day in range(1, 11):
            _night(session, workspace, f"2026-11-{day:02d}", status=CanaryStatus.PASSED)

    rows = client.get("/api/canaries", params={"nights": 3}).json()

    [mine] = [row for row in rows if row["workspace_slug"] == workspace.slug]
    assert [n["night"] for n in mine["nights"]] == ["2026-11-10", "2026-11-09", "2026-11-08"]
    others = [row for row in rows if row["workspace_slug"] != workspace.slug]
    assert all(row["nights"] == [] for row in others), "one workspace's nights are not another's"


def test_an_unknown_workspace_is_a_404(client):
    assert client.get("/api/canaries/no-such-workspace").status_code == 404


@pytest.mark.parametrize("nights", [0, canary_history.MAX_NIGHTS + 1])
def test_nights_out_of_range_is_refused(client, nights):
    assert client.get("/api/canaries", params={"nights": nights}).status_code == 422


def test_the_switch_names_what_keeps_a_canary_from_starting(monkeypatch, workspace, isolated_db):
    with Session(isolated_db) as session:
        on = OrchestrationProfile(slug="on")
        off = OrchestrationProfile(slug="off")
        off.canary.enabled = False
        resolve = "loregarden.services.canary_history.resolve_orchestration_profile"

        monkeypatch.setattr(settings, "sandbox", False)
        monkeypatch.setattr(settings, "nightly_canary_enabled", True)
        with patch(resolve, return_value=on):
            assert canary_history.canary_switch(session, workspace) is CanarySwitch.ON
        with patch(resolve, return_value=off):
            assert (
                canary_history.canary_switch(session, workspace) is CanarySwitch.OFF_FOR_WORKSPACE
            )
        # An unreadable profile does not stop the canary: it starts and fails at setup.
        with patch(resolve, side_effect=ProfileUnreadableError(Path("profile.yaml"), "bad yaml")):
            assert canary_history.canary_switch(session, workspace) is CanarySwitch.ON

        monkeypatch.setattr(settings, "nightly_canary_enabled", False)
        with patch(resolve, return_value=on):
            assert canary_history.canary_switch(session, workspace) is CanarySwitch.OFF_EVERYWHERE

        monkeypatch.setattr(settings, "sandbox", True)
        assert canary_history.canary_switch(session, workspace) is CanarySwitch.SANDBOX
