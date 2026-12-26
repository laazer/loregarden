"""The prod-shape scenario carries occupied lanes, at production's shape.

`lg-hive-workplace-900`, requirement **R30**. The Floor is a data-heavy surface,
so a jest test has to render it over the API's own response — and today the
scenario has **zero** `AgentSlot` rows and **zero** running runs, so
`/api/parallel/status` returns an empty board and a fixture of it would prove
nothing.

The shape is production's, measured read-only 2026-11-27: `lane_count` 6, six
slots, **two** occupied, in two different workspaces, one of the two with
`last_seen_at` null (live: 2 of 561). Not the ceiling — CLAUDE.md: "a scenario
that disagrees with production is worse than none". The ceiling (12) is the jest
test's, fanned from this fixture's own run shape (R31).

These tests are written before the behaviour exists.
"""

from __future__ import annotations

import json

import pytest
from loregarden.models.domain import AgentSlot, QueueSettings, Workspace
from loregarden.services.lane_count import SETTINGS_ID, lane_count
from sqlmodel import Session, select
from tests.prod_shape_templates import build_prod_shape_template, restore_prod_shape
from tests.repo_paths import OWN_CHECKOUT_ROOT

FIXTURES = OWN_CHECKOUT_ROOT / "client" / "src" / "test" / "fixtures" / "prod-shape"
PARALLEL_STATUS = FIXTURES / "parallel-status.json"


@pytest.fixture(name="scenario_db", scope="module")
def scenario_db_fixture(tmp_path_factory, schema_template):
    return build_prod_shape_template(tmp_path_factory.mktemp("lanes-prod-shape"), schema_template)


@pytest.fixture(name="session")
def session_fixture(isolated_db, scenario_db):
    restore_prod_shape(scenario_db, isolated_db, graphs=False)
    with Session(isolated_db) as session:
        yield session


# --------------------------------------------------------------------------
# R30-a — the scenario's shape
# --------------------------------------------------------------------------


def test_the_scenario_configures_six_lanes(session):
    """R30-a. Six is the live setting; the default is 3 and the ceiling is 12,
    so a scenario that leaves this unset is not production's shape."""
    assert session.get(QueueSettings, SETTINGS_ID) is not None
    assert lane_count(session) == 6


def test_the_scenario_has_six_slots_of_which_two_are_occupied(session):
    """R30-a. Six rows, two held — not "at least one", because the surface's
    question ("who is working right now") has a different answer at 2 than at 6.
    """
    slots = session.exec(select(AgentSlot).order_by(AgentSlot.slot_number)).all()

    assert len(slots) == 6
    assert [slot.slot_number for slot in slots] == [1, 2, 3, 4, 5, 6]
    assert sum(1 for slot in slots if not slot.is_available) == 2


def test_the_two_occupants_are_one_lane_and_one_single_stage_run(session):
    """R30-a. Both occupant kinds, because `_occupant_card` builds two different
    cards and a fixture holding only one never exercises the other.
    """
    held = session.exec(select(AgentSlot).where(AgentSlot.is_available == False)).all()  # noqa: E712

    lanes = [slot for slot in held if slot.current_orchestration_run_id]
    stages = [
        slot for slot in held if slot.current_run_id and not slot.current_orchestration_run_id
    ]

    assert len(lanes) == 1, "one slot held by an orchestration lane"
    assert len(stages) == 1, "one slot held by a single-stage run"


def test_the_two_occupants_are_in_two_different_workspaces(session):
    """R30-a. The slot pool is machine-wide and every row has to name its own
    workspace; one workspace in the fixture leaves that unverifiable.
    """
    held = session.exec(select(AgentSlot).where(AgentSlot.is_available == False)).all()  # noqa: E712
    workspaces = set()
    for slot in held:
        run_id = slot.current_run_id
        orch_id = slot.current_orchestration_run_id
        row = _occupant_row(session, run_id=run_id, orchestration_run_id=orch_id)
        workspaces.add(row.workspace_id)

    assert len(workspaces) == 2, "two occupants, two workspaces"
    slugs = {session.get(Workspace, workspace_id).slug for workspace_id in workspaces}
    assert len(slugs) == 2


def test_every_occupied_slot_carries_an_assigned_at(session):
    """Without it `elapsed_seconds` is 0 and R1's order has nothing to sort on."""
    held = session.exec(select(AgentSlot).where(AgentSlot.is_available == False)).all()  # noqa: E712
    assert held
    assert all(slot.assigned_at is not None for slot in held)


def _occupant_row(session: Session, *, run_id: str | None, orchestration_run_id: str | None):
    from loregarden.models.domain import AgentRun, OrchestrationRun

    if orchestration_run_id:
        return session.get(OrchestrationRun, orchestration_run_id)
    return session.get(AgentRun, run_id)


# --------------------------------------------------------------------------
# R30-c — what the recorded fixture carries
# --------------------------------------------------------------------------


def _recorded() -> dict:
    assert PARALLEL_STATUS.is_file(), (
        f"{PARALLEL_STATUS} is missing — add /api/parallel/status to "
        "test_prod_shape_fixtures.ENDPOINTS and record with LOREGARDEN_RECORD_FIXTURES=1"
    )
    return json.loads(PARALLEL_STATUS.read_text(encoding="utf-8"))


def test_the_endpoint_is_registered_for_recording():
    """R30. A fixture nobody records goes stale silently; the parametrized
    `test_fixture_matches_the_api` is what keeps it honest."""
    from tests.test_prod_shape_fixtures import ENDPOINTS

    assert "parallel-status.json" in ENDPOINTS
    assert ENDPOINTS["parallel-status.json"][0] == "/api/parallel/status"


def test_the_recorder_pins_the_now_relative_and_timestamp_fields():
    """R30's constraint, and the reason a second check run fails without it:
    `assigned_at`/`last_seen_at` are timestamps (`_VOLATILE` substitutes a
    string), and `elapsed_seconds` is an **int** counted from now — substituting
    a timestamp string for it would change its type, so it needs `_ZEROED`.
    """
    from tests import test_prod_shape_fixtures as recorder

    assert {"assigned_at", "last_seen_at"} <= recorder._VOLATILE
    assert "elapsed_seconds" in getattr(recorder, "_ZEROED", set())


def test_the_recorded_runs_carry_every_label_the_floor_reads():
    """R30-c. The Floor's row label is "<workspace> · <ticket title>" and its
    three tags are agent, stage, status — a fixture missing any of them renders
    a row of em-dashes and the volume test would still pass.
    """
    payload = _recorded()
    runs = payload["active_runs"]

    assert len(runs) == 2
    for run in runs:
        for key in (
            "run_id",
            "ticket_id",
            "ticket_title",
            "agent_name",
            "stage_key",
            "workspace_name",
            "status",
            "assigned_at",
            "last_seen_at",
            "elapsed_seconds",
        ):
            assert key in run, f"{key} missing from a recorded active run"
        assert run["ticket_title"]
        assert run["workspace_name"]


def test_exactly_one_recorded_run_has_no_last_seen_at():
    """R30-c. The unknown case has to be in the fixture, or the three-way
    unknown/stale/idle rendering is never exercised at production shape. Live:
    2 of 561 runs carry no stamp.
    """
    runs = _recorded()["active_runs"]

    nulls = [run for run in runs if run["last_seen_at"] is None]
    assert len(nulls) == 1
    assert len([run for run in runs if run["last_seen_at"] is not None]) == 1


def test_the_recorded_runs_name_two_workspaces():
    """R30-a, read back off the recording rather than out of the database."""
    runs = _recorded()["active_runs"]
    assert len({run["workspace_name"] for run in runs}) == 2


def test_the_recorded_elapsed_seconds_are_pinned_to_zero():
    """Mutation guard on R30-b: a fixture whose `elapsed_seconds` still carries
    a real count passes on the run that recorded it and fails a day later. The
    pin is what makes "re-run without re-recording" a meaningful check.
    """
    runs = _recorded()["active_runs"]
    assert [run["elapsed_seconds"] for run in runs] == [0, 0]
