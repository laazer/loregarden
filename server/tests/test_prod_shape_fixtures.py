"""Record what the UI fetches, from the real API over the production-shaped scenario.

Frontend tests that render a page with three hand-written rows cannot see the
page fail at production volume. These fixtures are the API's own responses over
`loregarden.testing.prod_shape`, so a jest test can render the Monitor with its
94 findings or the Memory map with its 34 unlinked records.

    LOREGARDEN_RECORD_FIXTURES=1 pytest tests/test_prod_shape_fixtures.py   # write
    pytest tests/test_prod_shape_fixtures.py                                # check

Checking fails when the committed files no longer match what the API returns —
a response shape changed, or the scenario did — so a jest test can never keep
passing against a picture of the API that stopped being true.
"""

from __future__ import annotations

import json
import os
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import pytest
from fastapi.testclient import TestClient
from loregarden.config import settings
from loregarden.db.session import get_session
from loregarden.main import app
from loregarden.models.domain import AgentRun, Artifact, Ticket
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.enums_exit_actions import RuntimeAvailability
from loregarden.services import initiative_suggestions, provider_fallback_settings
from loregarden.services.observed_outcome import settle_observed_outcomes
from loregarden.testing.prod_shape import (
    CALIBRATION,
    ci_history_ticket,
    prod_shape_id,
)
from loregarden.testing.prod_shape_activity import WINDOW as ACTIVITY_WINDOW
from sqlalchemy import func
from sqlmodel import Session, col, create_engine, select
from tests.prod_shape_templates import (
    ProdShapeTemplate,
    build_prod_shape_template,
    restore_prod_shape,
)
from tests.repo_paths import OWN_CHECKOUT_ROOT

# The fixtures are committed in *this* tree, so they are located from this file rather than
# through `REPO_ROOT`, which an inherited `LOREGARDEN_REPO_ROOT` can point at another checkout.
FIXTURES = OWN_CHECKOUT_ROOT / "client" / "src" / "test" / "fixtures" / "prod-shape"
RECORD = os.environ.get("LOREGARDEN_RECORD_FIXTURES") == "1"

#: Written at record time and therefore different on every run; pinned so the
#: comparison is about shape and content, not the clock.
_VOLATILE = {
    "checked_at",
    "created_at",
    "updated_at",
    "last_event_at",
    "since",
    "enqueued_at",
    "state_changed_at",
    # A lane's claim and a run's liveness stamp, both written at build time.
    "assigned_at",
    "last_seen_at",
    # An agent's newest run, which a held lane's run (stamped at build time) can be.
    "last_run_at",
    "recorded_at",
    "reset_at",
}
#: The offset form the feed actually emits. Not a bare `...T00:00:00` and not a
#: `Z`: the server normalises its stamps through `comparable_utc`, whose
#: `isoformat()` writes `+00:00`, and a pin that supplied an offset the wire did
#: not would hide exactly the defect this records — an offsetless ISO date-time
#: is not an instant, and a browser reads it as local time.
_PINNED = "2026-09-28T00:00:00+00:00"

#: Counted from *now* at request time rather than written into a row, so pinning
#: them to a timestamp is not available: `_VOLATILE` substitutes a string, and
#: these are numbers. Zeroed instead, which keeps the type and makes "check again
#: tomorrow without re-recording" a meaningful check.
#:
#: The estimates are here because they are *derived* from the elapsed clock
#: (`queue_status._attach_cost_estimates`: a lane's duration is elapsed plus
#: what is left, and a stage's remaining is its median minus elapsed), so a
#: recording that kept them would match only while the recorder's own
#: sub-second remainder stayed on the same side of a whole second.
_ZEROED = {
    "elapsed_seconds",
    "wait_seconds",
    "estimated_duration_seconds",
    "estimated_remaining_seconds",
    "estimated_clear_seconds",
    "estimated_wait_seconds",
    "longest_wait_seconds",
}
_PINNED_NUMBER = 0

#: Ids the scenario does not fix (`make_workspace` mints a fresh one per build),
#: pinned in every fixture, stamped ones included: no page reads them.
_RANDOM_IDS = {"workspace_id"}
_PINNED_ID = "prod-shape-workspace"

#: fixture file -> the request a page makes.
ENDPOINTS = {
    "monitor-findings.json": ("/api/monitor/findings", {}),
    "initiatives.json": ("/api/initiatives", {}),
    "attachable-milestones.json": ("/api/initiatives/attachable-milestones", {}),
    "memory-graph-loregarden.json": ("/api/memory/graph", {"workspace_slug": "loregarden"}),
    # The ticket carrying the scenario's first plan document; resolved per run.
    "ticket-artifacts.json": ("/api/tickets/{plan_ticket}/artifacts", {}),
    "initiative-suggestions.json": ("/api/initiatives/suggestions", {}),
    # The scenario's worked ticket, at the live p90 of runs and artifact rows.
    "ticket-history-artifacts.json": ("/api/tickets/{worked_ticket}/artifacts", {}),
    "ticket-history-ledger.json": ("/api/tickets/{worked_ticket}/ledger", {}),
    # Settings → Agent runtime: the fallback order and the providers out now.
    "fallback-chain-loregarden.json": ("/api/workspaces/loregarden/fallback-chain", {}),
    # The Baxter dock's Handoffs tab: the worked ticket's chain, and the
    # workspace's newest handoffs.
    "handoffs-worked-ticket.json": ("/api/handoffs", {"ticket_id": "{worked_ticket}"}),
    "handoffs-loregarden.json": ("/api/handoffs", {"workspace": "loregarden"}),
    # The ticket whose CI auto-fix loop ran to its retry limit.
    "ticket-ci-status.json": ("/api/ci/status/{ci_ticket}", {}),
    # The dashboard's "since you were away", over the live two-week volume.
    "workspace-activity-loregarden.json": (
        "/api/workspaces/loregarden/activity",
        {"since": "{since}"},
    ),
    "workspace-activity-blobert.json": ("/api/workspaces/blobert/activity", {"since": "{since}"}),
    # Every ticket as one forest: what the Work items table builds its rows from.
    "ticket-tree.json": ("/api/tickets/tree", {}),
    # What the workspace dashboard groups by root blocker: every ticket waiting
    # on other tickets, in any state.
    "tickets-waiting-on-tickets.json": (
        "/api/tickets",
        {"workspace": "loregarden", "blocked_on": "tickets"},
    ),
    # The reference library: every source serving loregarden, and its deepest
    # source (24 passes, 71 linked tickets, 41 unresolved legacy references).
    # A parent's Timeline: every child of the scenario's largest parent, with
    # each child's stages, as the stage board reads them.
    "tickets-under-the-largest-parent.json": (
        "/api/tickets",
        {"parent_ticket_id": "{largest_parent}"},
    ),
    "reference-library-loregarden.json": (
        "/api/reference-library",
        {"workspace_slug": "loregarden"},
    ),
    "reference-library-deep-source.json": ("/api/reference-library/{survey_deep}", {}),
    # The workspace dashboard's merge queue: a head waiting on its checks, two
    # behind it, one of each way an entry stops, and the recent merges.
    "merge-queue-loregarden.json": ("/api/merge-queue/loregarden", {}),
    # Home and the Lanes page: every workspace's queue that has held an entry.
    "merge-queue-overview.json": ("/api/merge-queue", {}),
    # The Workspaces table's Canary column, and loregarden's dashboard Canary section.
    "canaries.json": ("/api/canaries", {}),
    "canaries-loregarden.json": ("/api/canaries/loregarden", {}),
    # Agent Studio's Agents index: every agent, and the observed-outcome
    # posterior it is ranked by. Two reads, as the page makes them — the stats
    # are a second query so a failure there still leaves the editor one click
    # away (lg-verdict-outcome-137, U4).
    "studio-agents.json": ("/api/studio/agents", {}),
    "studio-agent-run-stats.json": ("/api/studio/agent-run-stats", {}),
    # The Machine Floor and the Lanes board: the shared slot pool with two of
    # its six lanes held (`loregarden.testing.prod_shape_lanes`).
    "parallel-status.json": ("/api/parallel/status", {}),
}

#: Fixtures whose timestamps the scenario stamps itself, so they are reproducible
#: as recorded — and must stay unpinned, because where a row sits on the ticket's
#: timeline is read from them.
_STAMPED = {
    "ticket-history-artifacts.json",
    "ticket-history-ledger.json",
    "ticket-ci-status.json",
    "handoffs-worked-ticket.json",
    "handoffs-loregarden.json",
}

#: Fixtures whose response is computed from "now" (the sprint's dates), recorded
#: with the clock pinned. The scenario's own timestamps are stamped at build
#: time, after the pin, so pace still measures every completion in the window.
_CLOCKED = {"initiative-suggestions.json"}

#: Fixtures that report what this machine has installed and signed in to,
#: recorded against a fixed machine so CI and a laptop record the same file:
#: LM Studio absent, Codex with no credential the probe can read.
_PROBED = {"fallback-chain-loregarden.json"}

#: Fixtures that report whether this server starts canaries, recorded as the
#: live server is (on); the suite switches the canary off for every test.
_CANARY_ON = {"canaries.json", "canaries-loregarden.json"}


def _probed_credentials() -> dict[str, RuntimeAvailability]:
    return {
        "claude_profile": RuntimeAvailability.AVAILABLE,
        "cursor_profile": RuntimeAvailability.AVAILABLE,
        "codex_profile": RuntimeAvailability.UNAVAILABLE,
    }


def _pin_ids(value):
    if isinstance(value, dict):  # py-org: allow-isinstance
        return {
            k: (_PINNED_ID if k in _RANDOM_IDS and v else _pin_ids(v)) for k, v in value.items()
        }
    if isinstance(value, list):  # py-org: allow-isinstance
        return [_pin_ids(v) for v in value]
    return value


def _pin_field(key, value):
    if key in _VOLATILE and value:
        return _PINNED
    if key in _ZEROED and value:
        return _PINNED_NUMBER
    return _pin(value)


def _pin(value):
    if isinstance(value, dict):  # py-org: allow-isinstance
        return {k: _pin_field(k, v) for k, v in value.items()}
    if isinstance(value, list):  # py-org: allow-isinstance
        return [_pin(v) for v in value]
    return value


def _settle_observed_outcomes(database: Path) -> None:
    """Grade every run in the template, as the reconcile pass has on a live database.

    The scenario itself deliberately ships ungraded: `test_observed_outcome`
    drives the settle pass over it and asserts all four rungs are reachable
    from its recorded inputs, which it could not if the build had graded them
    already. These fixtures are what the API answers *in production*, where the
    reconcile pass has run — so the grading happens once here, on the module's
    template, rather than in every test's setup (lg-verdict-outcome-137, U4).
    """
    engine = create_engine(f"sqlite:///{database}")
    try:
        with Session(engine) as session:
            while settle_observed_outcomes(session):
                session.commit()
            session.commit()
    finally:
        engine.dispose()


@pytest.fixture(name="bare_prod_shape", scope="module")
def bare_prod_shape_fixture(tmp_path_factory, schema_template) -> ProdShapeTemplate:
    """The scenario alone, over the bare schema, built once per module; see
    `tests/prod_shape_templates.py`. Graded once, here, for the reason below."""
    template = build_prod_shape_template(
        tmp_path_factory.mktemp("bare-prod-shape"), schema_template
    )
    _settle_observed_outcomes(template.database)
    return template


@pytest.fixture(name="api")
def api_fixture(isolated_db, bare_prod_shape):
    """The real app over the scenario alone — no bootstrap seed, whose ids are random."""

    def session_override():
        with Session(isolated_db) as session:
            yield session

    restore_prod_shape(bare_prod_shape, isolated_db, graphs=True)
    app.dependency_overrides[get_session] = session_override
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize("name", sorted(ENDPOINTS))
def test_fixture_matches_the_api(api, isolated_db, name):
    path, params = ENDPOINTS[name]
    with Session(isolated_db) as session:
        plan_ticket = session.get(Artifact, prod_shape_id("plan", 0)).ticket_id
        worked_ticket = session.get(AgentRun, prod_shape_id("worked-run", 0)).ticket_id
        ci_ticket = ci_history_ticket(session)
        largest_parent = session.exec(
            select(Ticket.parent_ticket_id)
            .where(col(Ticket.parent_ticket_id).is_not(None))
            .group_by(Ticket.parent_ticket_id)
            .order_by(func.count().desc(), Ticket.parent_ticket_id)
        ).first()
    with ExitStack() as stack:
        if name in _CLOCKED:
            pinned = datetime.fromisoformat(_PINNED.replace("Z", "+00:00")).astimezone(timezone.utc)
            stack.enter_context(
                mock.patch.object(initiative_suggestions, "clock", return_value=pinned)
            )
        if name in _CANARY_ON:
            stack.enter_context(mock.patch.object(settings, "nightly_canary_enabled", True))
            stack.enter_context(mock.patch.object(settings, "sandbox", False))
        if name in _PROBED:
            stack.enter_context(
                mock.patch.object(
                    provider_fallback_settings,
                    "adapter_available",
                    side_effect=lambda adapter: adapter != "lmstudio",
                )
            )
            stack.enter_context(
                mock.patch.object(
                    provider_fallback_settings, "probe_credentials", _probed_credentials
                )
            )
        response = api.get(
            path.format(
                plan_ticket=plan_ticket,
                worked_ticket=worked_ticket,
                ci_ticket=ci_ticket,
                survey_deep=prod_shape_id("survey-source", 0),
            ),
            # "Since" is relative to the build, as the scenario's events are.
            params={
                key: value.format(
                    since=(utcnow() - ACTIVITY_WINDOW).isoformat(),
                    largest_parent=largest_parent,
                    worked_ticket=worked_ticket,
                )
                for key, value in params.items()
            },
        )
    assert response.status_code == 200, response.text
    payload = _pin_ids(response.json())
    payload = payload if name in _STAMPED else _pin(payload)
    body = json.dumps(payload, indent=1, sort_keys=True) + "\n"

    target = FIXTURES / name
    if RECORD:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
        return
    assert target.is_file(), f"{target} is missing — run with LOREGARDEN_RECORD_FIXTURES=1"
    assert target.read_text(encoding="utf-8") == body, (
        f"{name} no longer matches the API over the prod-shape scenario. If the change is "
        "intended, re-record with LOREGARDEN_RECORD_FIXTURES=1 and review the jest tests "
        "that read it."
    )


def test_worked_ticket_matches_its_calibration(bare_prod_shape):
    """The history the Timeline and Outputs fixtures are recorded from is the
    live p90 — a drifted scenario is a fixture again."""
    summary = bare_prod_shape.summary
    assert summary.worked_runs == CALIBRATION.worked_runs
    assert summary.worked_artifacts == CALIBRATION.worked_artifacts
