"""AC9, re-entry: a landing in the land-verify queue that holds no claim row.

The third of a bad state's four jobs (`docs/fixing-a-bad-state.md`). Prevention
is the take inside `land_ticket` plus AC7's census; this is the guard against a
writer that skips it — a path added after the census, a landing started from a
process where the take was patched out, a row deleted by hand.

**The floor is load-bearing and is the whole difficulty of the detector.** A
landing that was already in flight when the claim table's migration ran holds no
claim row BY CONSTRUCTION, and reads exactly like the defect. Measured
read-only on the live database (`data/loregarden.db`, 2027-01-02): lease
`5508e676-6388-4bc5-9402-711925c05c17` (`gates land-verify bd28248c0f01 ·
loremaker · lmkr-deploy-product-49`, pid 27461) was requested at 05:08:18, and
the newest applied migration `20270101_yielded_lane_on_orchestration_runs` is
stamped 2027-01-02 00:19:52 — so a detector with no floor would have named that
healthy landing on its first pass. The floor is the claim migration's own
`schema_migrations.applied_at`.

**And the discriminator is the land-verify label, not "a live lease".** The same
read found a HELD lease `cec4efec-af40-4d64-b157-f38a04993416` on this very
ticket (`run orch_a662f4 · loregarden · lg-carry-product-3534`) with no claim
row — an orchestration's own lease, which is not a landing and which a detector
keyed on "this ticket has a live lease and no claim" would report as the defect.
That row is this file's real near miss.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from loregarden.models.domain import (
    DockerFootprint,
    DockerHolderKind,
    DockerLease,
    DockerLeaseStatus,
    InvariantReentry,
    TicketLandingClaim,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.land_verify_label import LAND_VERIFY_LABEL_PREFIX
from loregarden.services.reconciliation import PERIODIC_STEPS
from sqlalchemy import text as sql_text
from sqlmodel import Session
from tests.factories import make_ticket, make_workspace
from tests.landing_claim_helpers import DEAD_PID, LIVE_OTHER_PID

#: The name the registry and `reconciliation.PERIODIC_STEPS` both carry. Looked
#: up by name rather than imported from a module, so the implementer may put the
#: detector where the import graph allows: `services.invariants` reaches the
#: orchestration service, and two families of import cycles have been paid for
#: exactly that way (`test_capacity_wait_reentry_invariant.py`).
INVARIANT_NAME = "queued_landings_hold_their_claim"

#: The migration whose `applied_at` is the floor. Named here because the
#: detector's correctness on its FIRST pass depends on this exact row existing.
CLAIM_MIGRATION_ID = "ticket_landing_claims"

#: A real label, trimmed from the live board: `gates land-verify <cut> · <workspace> · <id>`.
#: The prefix is `LAND_VERIFY_LABEL_PREFIX`; everything after it is free text, so
#: a detector matching the whole string rather than the prefix matches nothing.
LIVE_LABEL = f"{LAND_VERIFY_LABEL_PREFIX}bd28248c0f01 · loremaker · lmkr-deploy-product-49"

#: The near miss, also real: a live lease on a ticket that is NOT a landing.
ORCHESTRATION_LABEL = "run orch_a662f4 · loregarden · lg-carry-product-3534"


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="workspace")
def workspace_fixture(session):
    return make_workspace(session, slug="landing-reentry")


@pytest.fixture(name="ticket")
def ticket_fixture(session, workspace):
    return make_ticket(session, workspace_id=workspace.id, external_id="lg-carry-product-3534")


@pytest.fixture(name="invariant")
def invariant_fixture():
    registered = {inv.name: inv for inv in INVARIANTS}
    assert INVARIANT_NAME in registered, (
        f"{INVARIANT_NAME} is not in services/invariant_registry.py's INVARIANTS; "
        f"registered: {sorted(registered)}"
    )
    return registered[INVARIANT_NAME]


@pytest.fixture(name="migrated_at")
def migrated_at_fixture(session) -> datetime:
    """Stamp the claim migration as applied, which is what the floor reads.

    Written through the ledger's own table rather than mocked: the detector must
    read the real row, and a test that patches the lookup proves only that the
    patch works.
    """
    return _stamp_migration(session, utcnow() - timedelta(hours=1))


def _stamp_migration(session: Session, applied: datetime) -> datetime:
    """Record the claim table's migration as applied at ``applied``.

    The table is created here because `isolated_db` builds its schema from
    `SQLModel.metadata` and never runs a migration, so `schema_migrations` does
    not exist in a test database at all (`tests/db_templates.py`). Writing the
    real table rather than patching the lookup is the point: the detector must
    read the ledger the live database keeps.
    """
    session.execute(
        sql_text(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(id TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
    )
    session.execute(
        sql_text("INSERT OR REPLACE INTO schema_migrations (id, applied_at) VALUES (:id, :at)"),
        {"id": CLAIM_MIGRATION_ID, "at": applied.strftime("%Y-%m-%d %H:%M:%S")},
    )
    session.commit()
    return applied.replace(microsecond=0)


def _lease(
    session: Session,
    ticket,
    workspace,
    *,
    requested_at: datetime,
    status: DockerLeaseStatus = DockerLeaseStatus.WAITING,
    label: str = LIVE_LABEL,
    pid: int = LIVE_OTHER_PID,
) -> DockerLease:
    """A land-verify capacity lease, shaped as `acquire_gate_capacity` writes one."""
    lease = DockerLease(
        status=status,
        holder_kind=DockerHolderKind.AD_HOC,
        holder_label=label,
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        holder_pid=pid,
        footprint=DockerFootprint.HEAVY,
        requested_at=requested_at,
    )
    session.add(lease)
    session.commit()
    session.refresh(lease)
    return lease


def _claim(session: Session, ticket, workspace, *, pid: int = LIVE_OTHER_PID) -> None:
    session.add(TicketLandingClaim(ticket_id=ticket.id, workspace_id=workspace.id, holder_pid=pid))
    session.commit()


# --- the registration ----------------------------------------------------------------------


def test_the_invariant_is_registered_and_scheduled(invariant):
    """AC9. Registered in `invariant_registry.INVARIANTS` and run by the reconciler.

    `test_invariants.py` then holds the rest of the contract for it — a
    prevention pointer that resolves, convergence, a repair or an
    `unrepaired_action` — which is why none of that is restated here.
    """
    assert invariant.ticket == "lg-carry-product-3534"
    assert [step.name for step in PERIODIC_STEPS].count(INVARIANT_NAME) == 1
    assert invariant.reentry is InvariantReentry.DEFECT


# --- the detector --------------------------------------------------------------------------


def test_a_queued_landing_with_no_claim_row_is_named(
    session, ticket, workspace, invariant, migrated_at
):
    """AC9. The defect itself: in line for a heavy slot, holding no claim.

    This is the 2026-12-25 second land-verify as the ledger recorded it —
    "queued at place 3 in line" with nothing above it saying who was landing.
    """
    lease = _lease(session, ticket, workspace, requested_at=migrated_at + timedelta(minutes=5))

    [violation] = invariant.detect(session)

    assert violation.ticket_id == ticket.id
    assert lease.id in violation.detail
    assert str(LIVE_OTHER_PID) in violation.detail, "the detail must name a pid for a person"


def test_a_queued_landing_that_holds_its_claim_is_not_named(
    session, ticket, workspace, invariant, migrated_at
):
    """AC9's control. Every healthy landing in the queue holds a row, and the
    detector has to read it: one that ignores the claim table names every
    landing on the machine and a repair written from it would free their slots."""
    _lease(session, ticket, workspace, requested_at=migrated_at + timedelta(minutes=5))
    _claim(session, ticket, workspace)

    assert list(invariant.detect(session)) == []


def test_a_lease_requested_before_the_claim_migration_is_ignored(
    session, ticket, workspace, invariant, migrated_at
):
    """AC9. The floor. A landing in flight across the deploy holds no row by construction.

    Checked against the live board rather than imagined: lease `5508e676`
    (`lmkr-deploy-product-49`, pid 27461) was exactly this row on 2027-01-02, so
    without the floor the invariant's first pass reports a healthy landing as a
    defect and escalates it to a bug.
    """
    _lease(session, ticket, workspace, requested_at=migrated_at - timedelta(minutes=1))

    assert list(invariant.detect(session)) == []


@pytest.mark.parametrize("age_hours", [1, 5])
def test_the_floor_follows_the_migrations_own_stamp(
    session, ticket, workspace, invariant, age_hours
):
    """AC9. The floor is the row's value, not a date written into the source.

    Two different `applied_at` stamps, each with a lease a minute either side of
    it: a constant in the code satisfies at most one of them, and a floor read
    from the wrong column (the lease's own `requested_at`, `utcnow()`) satisfies
    neither.
    """
    applied = _stamp_migration(session, utcnow() - timedelta(hours=age_hours))
    _lease(session, ticket, workspace, requested_at=applied - timedelta(minutes=1))
    other = make_ticket(session, workspace_id=workspace.id, external_id="lg-carry-product-3599")
    _lease(session, other, workspace, requested_at=applied + timedelta(minutes=1))

    named = {violation.ticket_id for violation in invariant.detect(session)}

    assert named == {other.id}, "the floor did not land between the two leases"


def test_a_database_with_no_migration_ledger_still_judges_its_landings(
    session, ticket, workspace, invariant
):
    """AC9. No stamped migration means nothing predates the table, not "stop looking".

    Every test database and every `sandbox seed` database is built from
    `SQLModel.metadata` with no `schema_migrations` table at all, so a detector
    that needs the row to answer is off in precisely the places this invariant is
    exercised — and `test_invariants.py` would then prove convergence on a
    detector that never detects.
    """
    _lease(session, ticket, workspace, requested_at=utcnow())

    assert len(invariant.detect(session)) == 1


@pytest.mark.parametrize("status", [DockerLeaseStatus.HELD, DockerLeaseStatus.WAITING])
def test_both_waiting_and_held_leases_count(
    session, ticket, workspace, invariant, migrated_at, status
):
    """AC9. Queued and running are both "the cost is being spent".

    `WAITING` is the 35-minute line; `HELD` is the suite itself. A detector that
    watched only one of them misses half the class — and the incident's own pair
    was one of each.
    """
    _lease(
        session,
        ticket,
        workspace,
        requested_at=migrated_at + timedelta(minutes=5),
        status=status,
    )

    assert len(invariant.detect(session)) == 1


def test_a_released_lease_is_not_named(session, ticket, workspace, invariant, migrated_at):
    """AC9's boundary. 28,691 of the live board's land-verify leases are released.

    A detector that ignores status reports every landing this machine has ever
    run, which is a report nobody can read and an escalation that never closes.
    """
    lease = _lease(session, ticket, workspace, requested_at=migrated_at + timedelta(minutes=5))
    lease.status = DockerLeaseStatus.RELEASED
    lease.released_at = utcnow()
    session.add(lease)
    session.commit()

    assert list(invariant.detect(session)) == []


def test_a_live_lease_that_is_not_a_land_verify_is_not_named(
    session, ticket, workspace, invariant, migrated_at
):
    """AC9's real near miss, read off the live board on 2027-01-02.

    `cec4efec-af40-4d64-b157-f38a04993416`, status `held`, was this very
    ticket's own orchestration lease — `run orch_a662f4 · loregarden ·
    lg-carry-product-3534` — with no landing claim row anywhere, because it is
    not a landing. A detector keyed on "this ticket has a live lease and no
    claim" names it, and every agent run on the board beside it.
    """
    _lease(
        session,
        ticket,
        workspace,
        requested_at=migrated_at + timedelta(minutes=5),
        status=DockerLeaseStatus.HELD,
        label=ORCHESTRATION_LABEL,
    )

    assert list(invariant.detect(session)) == []


def test_another_tickets_claim_does_not_excuse_this_landing(
    session, workspace, ticket, invariant, migrated_at
):
    """AC9. The claim is looked up per ticket, not "is anything landing".

    A detector that asked whether ANY claim row exists goes quiet the moment one
    healthy landing is running — which is whenever the defect it watches for can
    happen at all.
    """
    other = make_ticket(session, workspace_id=workspace.id, external_id="lg-carry-product-3535")
    _claim(session, other, workspace)
    _lease(session, ticket, workspace, requested_at=migrated_at + timedelta(minutes=5))

    [violation] = invariant.detect(session)

    assert violation.ticket_id == ticket.id


def test_the_violation_is_dated_from_the_lease_not_the_pass(
    session, ticket, workspace, invariant, migrated_at
):
    """AC9. `entered_at` splits backlog from re-entry, so it must be the row's own instant.

    Stamped with `utcnow()` at detection, every violation reads as a re-entry
    forever and every one escalates to a bug.
    """
    requested = migrated_at + timedelta(minutes=5)
    _lease(session, ticket, workspace, requested_at=requested)

    [violation] = invariant.detect(session)

    assert violation.entered_at is not None
    assert violation.entered_at.replace(tzinfo=None) == requested.replace(tzinfo=None)


def test_a_dead_holder_is_still_named(session, ticket, workspace, invariant, migrated_at):
    """AC9. The detector reports the state, it does not second-guess liveness.

    A landing whose process is gone and whose lease is still queued is the state
    this invariant exists for; filtering it out on `pid_alive` leaves the one
    case nothing else clears.
    """
    _lease(
        session, ticket, workspace, requested_at=migrated_at + timedelta(minutes=5), pid=DEAD_PID
    )

    assert len(invariant.detect(session)) == 1


def test_the_detector_is_read_only_and_repeatable(
    session, ticket, workspace, invariant, migrated_at
):
    """AC9. Determinism: two passes over one state answer the same thing.

    A detector that stamps, clears or repairs as it reads cannot be run on the
    live database to report rows, which is what AC9 asks of it.
    """
    _lease(session, ticket, workspace, requested_at=migrated_at + timedelta(minutes=5))

    first = [(v.subject_id, v.detail) for v in invariant.detect(session)]
    second = [(v.subject_id, v.detail) for v in invariant.detect(session)]

    assert first == second
    assert len(first) == 1


def test_a_naive_requested_at_does_not_crash_the_floor_comparison(
    session, ticket, workspace, invariant, migrated_at
):
    """AC9. SQLite hands back naive datetimes; the floor must compare against one.

    `schema_migrations.applied_at` is TEXT and `docker_leases.requested_at` is a
    naive UTC datetime, so a detector that builds an aware floor raises
    `TypeError` on the first comparison — on the reconcile thread, where it is
    swallowed as one step failing and the invariant silently never runs.
    """
    _lease(
        session,
        ticket,
        workspace,
        requested_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(minutes=5),
    )

    assert len(invariant.detect(session)) == 1


# --- arm 2: the second landing of one ticket (criterion 9, amended) -------------------------


def test_two_live_land_verify_leases_for_one_ticket_are_named_even_with_a_claim_row(
    session, ticket, workspace, invariant, migrated_at
):
    """AC9, amended. The incident shape, which asking about the TICKET cannot see.

    The harmful state always contains one legitimate holder: landing #1 took the
    claim and is verifying, landing #2 skipped the take and queued a second heavy
    slot. A detector that skips every lease of a ticket holding a row reports
    nothing here — which is the 2026-12-25 pair on lg-carry-product-3423
    ("queued at place 3 in line") exactly as it would look after this fix.
    """
    first = _lease(
        session,
        ticket,
        workspace,
        requested_at=migrated_at + timedelta(minutes=5),
        status=DockerLeaseStatus.HELD,
    )
    second = _lease(
        session,
        ticket,
        workspace,
        requested_at=migrated_at + timedelta(minutes=35),
        pid=DEAD_PID,
    )
    _claim(session, ticket, workspace)

    violations = invariant.detect(session)

    assert [v.subject_id for v in violations] == [second.id], (
        "the earliest-requested lease is the landing that holds the claim; "
        f"only the one past it is the defect (first={first.id})"
    )


def test_the_second_landings_violation_names_both_leases_ids_and_pids(
    session, ticket, workspace, invariant, migrated_at
):
    """AC9's "giving each lease id and pid".

    One id alone sends a person to `ps` for one of two processes with no way to
    choose which landing to look at.
    """
    first = _lease(
        session,
        ticket,
        workspace,
        requested_at=migrated_at + timedelta(minutes=5),
        status=DockerLeaseStatus.HELD,
    )
    second = _lease(
        session,
        ticket,
        workspace,
        requested_at=migrated_at + timedelta(minutes=35),
        pid=DEAD_PID,
    )
    _claim(session, ticket, workspace)

    [violation] = invariant.detect(session)

    for named in (first.id, second.id, str(LIVE_OTHER_PID), str(DEAD_PID)):
        assert named in violation.detail, f"{named!r} missing from {violation.detail!r}"


def test_a_single_healthy_landing_is_still_not_named(
    session, ticket, workspace, invariant, migrated_at
):
    """AC9's control on arm 2. One lease is not "past the first" of anything.

    Without it, counting the leases names every ordinary landing on the machine,
    which is the failure mode the floor and the label test were both added for.
    """
    _lease(
        session,
        ticket,
        workspace,
        requested_at=migrated_at + timedelta(minutes=5),
        status=DockerLeaseStatus.HELD,
    )
    _claim(session, ticket, workspace)

    assert list(invariant.detect(session)) == []


def test_an_orchestration_lease_is_not_paired_with_a_landing_lease(
    session, ticket, workspace, invariant, migrated_at
):
    """AC9's near miss, now reachable through arm 2 as well as arm 1.

    `cec4efec-af40-4d64-b157-f38a04993416` (`run orch_a662f4 · loregarden ·
    lg-carry-product-3534`) was HELD on this very ticket beside its own work. An
    orchestration's lease is not a landing, so pairing one with a landing lease
    reports every agent run that happens to be landing its ticket.
    """
    _lease(
        session,
        ticket,
        workspace,
        requested_at=migrated_at + timedelta(minutes=5),
        status=DockerLeaseStatus.HELD,
        label=ORCHESTRATION_LABEL,
    )
    _lease(
        session,
        ticket,
        workspace,
        requested_at=migrated_at + timedelta(minutes=35),
        status=DockerLeaseStatus.HELD,
    )
    _claim(session, ticket, workspace)

    assert list(invariant.detect(session)) == []


def test_a_pair_requested_before_the_claim_migration_is_not_named(
    session, ticket, workspace, invariant, migrated_at
):
    """AC9. The floor applies to arm 2, not only arm 1.

    Two landings already in flight across the deploy hold no rows by
    construction, and the pair is as invisible to the claim table as the single
    lease 5508e676 was. Reporting them is the first pass naming history.
    """
    _lease(
        session,
        ticket,
        workspace,
        requested_at=migrated_at - timedelta(minutes=30),
        status=DockerLeaseStatus.HELD,
    )
    _lease(session, ticket, workspace, requested_at=migrated_at - timedelta(minutes=1))

    assert list(invariant.detect(session)) == []
