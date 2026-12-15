"""lg-carry-product-3353: the ledger says when two pushes of one ref are live.

The read-only half of the guard. `push_once.py` stops the pair; this reports one
that happened anyway — a push from a checkout predating the guard, or one that
waited the lock out — and the report kills nothing.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from loregarden.models.domain.docker_tables import DockerLease
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.enums_capacity import (
    CapacityPool,
    DockerLeaseStatus,
)
from loregarden.services.duplicate_push_invariant import (
    NO_TWO_PUSHES_OF_ONE_REF_RUN_TWO_SUITES,
    duplicate_push_suites,
    live_duplicate_push_count,
)
from sqlmodel import Session

NOW = utcnow()


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


def _lease(session: Session, label: str, *, pid: int, status=DockerLeaseStatus.HELD, age=0):
    lease = DockerLease(
        status=status,
        pool=CapacityPool.HOST,
        holder_label=label,
        holder_pid=pid,
        granted_at=NOW - timedelta(seconds=age),
        requested_at=NOW - timedelta(seconds=age),
    )
    session.add(lease)
    session.commit()
    return lease


def test_two_live_suites_on_one_ref_are_one_violation_naming_both_pids(session: Session):
    _lease(session, "pre-push server-tests · loregarden@fix/a-thing", pid=101, age=200)
    _lease(session, "pre-push server-tests · loregarden@fix/a-thing", pid=202, age=10)

    violations = duplicate_push_suites(session)

    assert len(violations) == 1
    assert "pids 101, 202" in violations[0].detail
    assert "loregarden@fix/a-thing" in violations[0].detail
    assert live_duplicate_push_count(session) == 1


def test_one_push_running_two_different_suites_is_not_a_duplicate(session: Session):
    _lease(session, "pre-push server-tests · loregarden@fix/a-thing", pid=101)
    _lease(session, "pre-push client-tests · loregarden@fix/a-thing", pid=101)

    assert duplicate_push_suites(session) == []


def test_the_same_suite_on_two_different_refs_is_two_pushes_of_two_things(session: Session):
    _lease(session, "pre-push server-tests · loregarden@fix/a-thing", pid=101)
    _lease(session, "pre-push server-tests · loregarden@fix/another", pid=202)

    assert duplicate_push_suites(session) == []


def test_a_second_push_still_waiting_in_line_is_the_guard_working(session: Session):
    """A queued lease is a push that has not started a suite — nothing to report."""
    _lease(session, "pre-push server-tests · loregarden@fix/a-thing", pid=101)
    _lease(
        session,
        "pre-push server-tests · loregarden@fix/a-thing",
        pid=202,
        status=DockerLeaseStatus.WAITING,
    )

    assert duplicate_push_suites(session) == []


def test_work_that_is_not_a_push_is_not_read_as_one(session: Session):
    _lease(session, "run orch_e7594d · loregarden · lg-carry-product-3310", pid=101)
    _lease(session, "run orch_e7594d · loregarden · lg-carry-product-3310", pid=202)

    assert duplicate_push_suites(session) == []


def test_a_lease_whose_label_names_no_place_is_skipped_not_grouped(session: Session):
    """Two unplaceable labels are not evidence that they are the same ref."""
    _lease(session, "pre-push server-tests", pid=101)
    _lease(session, "pre-push server-tests", pid=202)

    assert duplicate_push_suites(session) == []


def test_the_invariant_is_report_only_and_names_what_a_person_does(session: Session):
    assert NO_TWO_PUSHES_OF_ONE_REF_RUN_TWO_SUITES.report_only
    assert NO_TWO_PUSHES_OF_ONE_REF_RUN_TWO_SUITES.unrepaired_action
