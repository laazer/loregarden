"""Invariant: a landing in the land-verify capacity queue holds its claim row.

The re-entry job of lg-carry-product-3534's fix. Prevention is the take at the
top of `land_ticket` plus the caller census
(`tests/test_landing_claim_callers.py`); this is the guard against a writer that
skips it — a path added after the census, a landing whose take was patched out,
a row deleted by hand. The state it names is exactly the 2026-12-25 incident as
the ledger recorded it: "queued at place 3 in line" with nothing above it saying
who was landing.

Two arms, because the state has two shapes. **Arm 1** names a live land-verify
lease whose ticket holds no claim row at all. **Arm 2** names every live
land-verify lease past the earliest-requested one for a single ticket, whether
or not that ticket holds a row — because the harmful re-entry always contains
one legitimate holder: landing #1 took the claim and is verifying, landing #2
skipped the take and queued a second heavy slot. Asking whether the TICKET holds
a row is a proxy for whether THIS LANDING holds the claim, and the two answers
diverge in exactly the state this invariant was registered for
(lg-carry-product-3593).

Two discriminators, and both were checked against the live board on 2027-01-02
rather than reasoned. Both apply to BOTH arms:

- **The label, not "a live lease".** `cec4efec-af40-4d64-b157-f38a04993416`
  (`run orch_a662f4 · loregarden · lg-carry-product-3534`) was HELD on this very
  ticket with no claim row, because an orchestration's own lease is not a
  landing. A detector keyed on "this ticket has a live lease and no claim" names
  it and every agent run beside it.
- **The floor.** A landing already in flight when the claim table's migration
  ran holds no row BY CONSTRUCTION. Lease
  `5508e676-6388-4bc5-9402-711925c05c17` (`gates land-verify bd28248c0f01 ·
  loremaker · lmkr-deploy-product-49`, pid 27461) was requested at 05:08:18
  against a newest-applied migration stamped 2027-01-02 00:19:52, so a detector
  with no floor reports that healthy landing on its first pass.

Report-only. Releasing the capacity lease of a landing whose process still runs
turns a wasted slot into an overcommitted machine, and killing the process is a
person's call (`force_release_docker_lease` already exists for it).
"""

from __future__ import annotations

import logging
from datetime import date, datetime

from loregarden.models.domain import (
    DockerLease,
    DockerLeaseStatus,
    InvariantReentry,
    TicketLandingClaim,
)
from loregarden.services.capacity.docker_ledger import OCCUPYING
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.land_verify_label import LAND_VERIFY_LABEL_PREFIX
from sqlalchemy import text as sql_text
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: The claim table's migration, by the name its id ends with. Matched on the
#: suffix rather than the whole id because migration ids are date-prefixed
#: (`20270102_ticket_landing_claims`) and what this reads is the table, not the
#: day it shipped.
CLAIM_MIGRATION_SUFFIX = "ticket_landing_claims"

#: How `schema_migrations.applied_at` is written: TEXT, UTC, to the second.
_APPLIED_AT_FORMAT = "%Y-%m-%d %H:%M:%S"


def _naive(moment: datetime) -> datetime:
    """``moment`` as naive UTC, which is what the columns here hold.

    `docker_leases.requested_at` reads back naive (SQLAlchemy's SQLite DateTime
    drops the tzinfo) and `schema_migrations.applied_at` is TEXT, so a floor
    built aware raises `TypeError` on the first comparison — on the reconcile
    thread, where it is swallowed as one step failing and the invariant silently
    never runs.
    """
    return moment.replace(tzinfo=None) if moment.tzinfo is not None else moment


def claim_table_floor(session: Session) -> datetime | None:
    """When the claim table arrived, or None when nothing says.

    None means NO FLOOR, not "name nothing": every test database and every
    `sandbox seed` database is built from `SQLModel.metadata` with no
    `schema_migrations` table at all, so reading an absent ledger as "stop
    looking" switches the invariant off in precisely the places it is exercised.
    """
    has_ledger = session.execute(
        sql_text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'")
    ).first()
    if has_ledger is None:
        return None
    rows = session.execute(sql_text("SELECT id, applied_at FROM schema_migrations")).all()
    stamps: list[datetime] = []
    for migration_id, applied_at in rows:
        name = str(migration_id)
        if name != CLAIM_MIGRATION_SUFFIX and not name.endswith(f"_{CLAIM_MIGRATION_SUFFIX}"):
            continue
        # TEXT column, so always a string off the driver; parsed rather than
        # type-dispatched because a value that is not the format below is a
        # ledger nobody can read, not a different type.
        try:
            stamps.append(datetime.strptime(str(applied_at)[:19], _APPLIED_AT_FORMAT))
        except ValueError:
            logger.warning(
                "queued_landings_hold_their_claim: %s's applied_at is unreadable (%r); "
                "judging every landing instead of applying a floor",
                name,
                applied_at,
            )
    return max(stamps) if stamps else None


def _live_land_verify_leases(session: Session) -> list[DockerLease]:
    """Land-verify leases in line or running, earliest request first.

    Keyed on the label prefix rather than "a live lease": an orchestration's own
    lease is not a landing, and `cec4efec` was held on this very ticket with no
    claim row while this detector was being written.
    """
    return list(
        session.exec(
            select(DockerLease)
            .where(
                col(DockerLease.status).in_((DockerLeaseStatus.WAITING, *OCCUPYING)),
                col(DockerLease.holder_label).startswith(LAND_VERIFY_LABEL_PREFIX),
                col(DockerLease.ticket_id).is_not(None),
            )
            .order_by(col(DockerLease.requested_at))
        ).all()
    )


def _names(lease: DockerLease) -> str:
    """One lease as a person has to read it: which row, and which process."""
    return f"{lease.id} ({lease.holder_label or 'unlabelled'}, pid {lease.holder_pid})"


def _second_landing(lease: DockerLease, first: DockerLease) -> Violation:
    """Arm 2: ``lease`` is a land-verify past the first one for its ticket.

    Names BOTH leases, each with its pid, because one id alone sends a person to
    `ps` for one of two processes with no way to choose which landing to look at.
    """
    return Violation(
        subject_id=lease.id,
        ticket_id=lease.ticket_id,
        entered_at=lease.requested_at,
        detail=(
            f"land-verify lease {_names(lease)} is {lease.status.value} for a SECOND landing "
            f"of this ticket: lease {_names(first)} is already landing it, so one ticket is "
            "spending two heavy slots on the same tree"
        ),
    )


def _landing_without_a_claim(lease: DockerLease) -> Violation:
    """Arm 1: ``lease`` is the only landing of its ticket and holds no claim row."""
    return Violation(
        subject_id=lease.id,
        ticket_id=lease.ticket_id,
        entered_at=lease.requested_at,
        detail=(
            f"land-verify lease {_names(lease)} is {lease.status.value} for a landing that "
            "holds no ticket_landing_claims row, so a second landing of this ticket would "
            "queue a heavy slot of its own"
        ),
    )


def queued_landings_without_a_claim(session: Session) -> list[Violation]:
    """Land-verify leases that are a second landing, or hold no landing claim."""
    floor = claim_table_floor(session)
    violations: list[Violation] = []
    first_for: dict[str, DockerLease] = {}
    for lease in _live_land_verify_leases(session):
        if floor is not None and _naive(lease.requested_at) < floor:
            continue
        # `lease.ticket_id` is not None by the query above; narrowed for mypy.
        ticket_id = str(lease.ticket_id)
        first = first_for.get(ticket_id)
        if first is not None:
            violations.append(_second_landing(lease, first))
            continue
        first_for[ticket_id] = lease
        if session.get(TicketLandingClaim, ticket_id) is None:
            violations.append(_landing_without_a_claim(lease))
    return violations


QUEUED_LANDINGS_HOLD_THEIR_CLAIM = Invariant(
    name="queued_landings_hold_their_claim",
    ticket="lg-carry-product-3534",
    statement="every landing in the land-verify capacity queue holds its ticket's landing claim",
    detect=queued_landings_without_a_claim,
    repair=None,
    reentry=InvariantReentry.DEFECT,
    prevented_by=(
        "server/tests/test_landing_claim.py::"
        "test_a_second_landing_is_refused_before_it_queues_or_tests"
    ),
    unrepaired_action=(
        "Find the landing the lease names (its pid) and decide whether it is still working. "
        "Do NOT release the lease while its process runs — that converts a wasted slot into an "
        "overcommitted machine; use force_release_docker_lease once the process is gone."
    ),
    clears_resolved=True,
    since=date(2027, 1, 2),
)
