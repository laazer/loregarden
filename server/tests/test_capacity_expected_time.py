"""A claim says how long it needs, and the board says when it has gone past that."""

from __future__ import annotations

import json
from datetime import timedelta
from unittest import mock

import pytest
from loregarden.config import settings
from loregarden.db.versions.lease_expected_time import m_lease_expected_time
from loregarden.mcp.docker_capacity_tool import reserve_docker_capacity_tool
from loregarden.mcp.tool_args import normalize_reserve_docker_capacity
from loregarden.models.domain import (
    CapacityPool,
    DockerCeilingSource,
    DockerFootprint,
    DockerHolderKind,
    DockerLease,
    DockerLeaseEndReason,
    DockerLeaseStatus,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.capacity import docker_leases
from loregarden.services.capacity.capacity_children import reserve_child
from loregarden.services.capacity.capacity_run import CapacityRequest, acquire
from loregarden.services.capacity.docker_board import capacity_status
from loregarden.services.capacity.docker_ledger import load_pool
from loregarden.services.capacity.expected_time import parse_duration
from sqlalchemy import create_engine, text
from sqlmodel import Session


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="host", autouse=True)
def host_fixture(session):
    """A 9-cpu machine, pinned so this one's size and load decide nothing."""
    with (
        mock.patch.object(settings, "host_capacity_cpus", 9.0),
        mock.patch.object(settings, "host_capacity_memory_mb", 16384),
        mock.patch.object(settings, "host_capacity_max_leases", 9),
    ):
        for pool in CapacityPool:
            row = load_pool(session, pool)
            row.ceiling_cpus, row.ceiling_memory_mb, row.ceiling_leases = 9.0, 16384, 9
            row.ceiling_source = DockerCeilingSource.CONFIG_OVERRIDE
            session.add(row)
        session.commit()
        yield


LABEL = "pre-push server-tests · claude/a"


def _past(session, label: str, *minutes: int) -> None:
    now = utcnow()
    for index, held in enumerate(minutes):
        released = now - timedelta(hours=len(minutes) - index)
        session.add(
            DockerLease(
                holder_label=label,
                pool=CapacityPool.HOST,
                footprint=DockerFootprint.HEAVY,
                status=DockerLeaseStatus.RELEASED,
                end_reason=DockerLeaseEndReason.RELEASED,
                position=index,
                granted_at=released - timedelta(minutes=held),
                released_at=released,
            )
        )
    session.commit()


def _reserve(session, **overrides):
    claim = {
        "holder_label": LABEL,
        "footprint": DockerFootprint.CUSTOM,
        "cpus": 1.0,
        "memory_mb": 512,
        "pool": CapacityPool.HOST,
    } | overrides
    return docker_leases.reserve(session, **claim)


def _row(session, lease_id: str, *, held_minutes: int) -> dict:
    lease = session.get(DockerLease, lease_id)
    lease.granted_at = utcnow() - timedelta(minutes=held_minutes)
    session.add(lease)
    session.commit()
    return next(r for r in capacity_status(session)["holders"] if r["lease_id"] == lease_id)


def test_a_stated_time_is_kept_and_marked_only_once_passed(session):
    _past(session, LABEL, 5, 5, 5)
    claim = _reserve(session, expected_seconds=45 * 60)

    within = _row(session, claim.lease_id, held_minutes=30)
    assert (within["expected_seconds"], within["expected_from_history"]) == (2700, False)
    assert within["over_expected_seconds"] is None

    past = _row(session, claim.lease_id, held_minutes=52)
    assert past["over_expected_seconds"] == pytest.approx(7 * 60, abs=5)


def test_without_one_the_longest_recent_run_of_the_same_work_stands_in(session):
    _past(session, "pre-push server-tests · claude/other", 90, *[10] * 9, 22)
    _past(session, "pre-push client-tests · claude/a", 200, 200, 200)

    row = _row(session, _reserve(session).lease_id, held_minutes=30)

    # The 90 is older than the last ten, and the 200s are other work.
    assert (row["expected_seconds"], row["expected_from_history"]) == (22 * 60, True)
    assert row["over_expected_seconds"] == pytest.approx(8 * 60, abs=5)
    # A minute past a figure nobody chose is noise, not news.
    assert _row(session, row["lease_id"], held_minutes=23)["over_expected_seconds"] is None


@pytest.mark.parametrize(
    ("label", "minutes"),
    [("pre-push server-tests · claude/a", (10, 10)), ("pre-push other-tests · x", (10, 10, 10))],
)
def test_too_little_like_it_gives_no_time_and_no_mark(session, label, minutes):
    _past(session, label, *minutes)
    row = _row(session, _reserve(session).lease_id, held_minutes=600)
    assert row["expected_seconds"] is None and row["over_expected_seconds"] is None


def test_a_claim_held_for_a_whole_run_has_no_length_to_pass(session):
    _past(session, "run orch_1 · loregarden", 5, 5, 5)
    claim = _reserve(
        session,
        holder_label="run orch_2 · loregarden",
        holder_kind=DockerHolderKind.ORCHESTRATION,
        takes_slot=False,
    )
    assert _row(session, claim.lease_id, held_minutes=600)["over_expected_seconds"] is None


def test_every_way_of_reserving_carries_it(session):
    request = CapacityRequest(label="suite", cpus=1.0, memory_mb=512, expected_seconds=600)
    ran = acquire(session, request, report=print)
    child = reserve_child(
        session,
        parent_lease_id=ran.lease_id,
        holder_label="inner",
        cpus=0.5,
        memory_mb=256,
        expected_seconds=300,
    )
    arguments = {"holder_label": "stack", "cpus": 1, "memory_mb": 256, "expected_seconds": 900}
    tool = json.loads(
        reserve_docker_capacity_tool(session, normalize_reserve_docker_capacity(arguments))
    )

    kept = [
        session.get(DockerLease, lease).expected_seconds
        for lease in (ran.lease_id, child.lease_id, tool["lease_id"])
    ]
    assert kept == [600, 300, 900]


def test_a_waiter_is_never_past_its_time(session):
    _reserve(session, holder_label="big", cpus=8.0)
    queued = _reserve(session, holder_label="next", cpus=8.0, expected_seconds=1)
    assert not queued.granted, queued
    row = capacity_status(session)["waiting"][0]
    assert (row["expected_seconds"], row["over_expected_seconds"]) == (1, None)


@pytest.mark.parametrize(
    ("written", "seconds"), [("45m", 2700), ("1h30m", 5400), ("90s", 90), ("2700", 2700)]
)
def test_a_time_is_read_as_written(written, seconds):
    assert parse_duration(written) == seconds


@pytest.mark.parametrize("written", ["", "0", "0m", "-5m", "soon", "1.5h", "30m1h"])
def test_anything_else_is_refused(written):
    with pytest.raises(ValueError, match="45m"):
        parse_duration(written)


def test_the_columns_are_added_to_an_existing_ledger_and_again_is_a_no_op():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE docker_leases (id TEXT PRIMARY KEY)"))
        conn.execute(text("INSERT INTO docker_leases VALUES ('old')"))
        m_lease_expected_time(conn)
        m_lease_expected_time(conn)
        row = conn.execute(
            text("SELECT expected_seconds, expected_from_history FROM docker_leases")
        ).one()
    assert tuple(row) == (None, 0)
