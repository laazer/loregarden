"""Invariant: two pre-push suites are never running for the same repo@branch.

A pre-push suite books a host lease labelled `pre-push <suite> · <repo>@<branch>`
(`capacity-run.sh`). Two pushes of one branch — a turn's own `git push` and the
control plane's chat publish — each booked one, each ran the same ~300-file
pytest selection, and neither knew the other existed. Ten pairs in one session
on 2026-12-15, every one hand-killed (lg-carry-product-3353).

`push_once.py` is the guard: one lock per (repository, pushed ref), held for the
whole suite, and the second holder exits 0 once the remote already carries its
tip. This reads the ledger back and says when a pair is live anyway — a push
from a checkout that predates the guard, or one that waited out the lock.

Report-only, and the report kills nothing. Which of a pair is the redundant one
is not a thing the ledger knows: both labels are honest, and stopping the wrong
one throws away the only suite that was testing new work. A person reads the
pair and decides. The pair also clears itself when either suite ends, so a
repair here would mostly race the thing it was repairing.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date

from loregarden.models.domain import InvariantReentry
from loregarden.models.domain.docker_tables import DockerLease
from loregarden.models.domain.enums_capacity import DockerLeaseStatus
from loregarden.services.capacity.capacity_label import parse_holder_label
from loregarden.services.invariants import Invariant, Violation
from sqlmodel import Session, select

#: Lease statuses that are a suite actually running, not one still in line. A
#: queued second push is the guard working — it is waiting, which is the point.
_LIVE = (DockerLeaseStatus.HELD,)

#: The label prefix `capacity-run.sh` writes for a push's suite.
_PRE_PUSH = "pre-push"


def _place(lease: DockerLease) -> str:
    """`repo@branch` for a lease, or "" when its label names no place."""
    label = parse_holder_label(lease.holder_label)
    if label.branch and label.worktree:
        return f"{label.worktree}@{label.branch}"
    return label.branch or label.worktree or ""


def _pre_push_leases(session: Session) -> list[DockerLease]:
    leases = session.exec(select(DockerLease).where(DockerLease.status.in_(_LIVE))).all()
    return [
        lease
        for lease in leases
        if parse_holder_label(lease.holder_label).what.startswith(_PRE_PUSH)
    ]


def duplicate_push_suites(session: Session) -> list[Violation]:
    """Live pre-push suites that share one repo@branch, one Violation per pair.

    Grouped by place and by what is running: two suites of one push (server-tests
    and client-tests on the same branch) are one push, not two, and `piped: true`
    means they do not even overlap. Two leases naming the *same* suite on one
    place are two pushes.
    """
    by_key: dict[tuple[str, str], list[DockerLease]] = defaultdict(list)
    for lease in _pre_push_leases(session):
        place = _place(lease)
        if not place:
            continue
        by_key[(place, parse_holder_label(lease.holder_label).what)].append(lease)

    violations: list[Violation] = []
    for (place, what), leases in sorted(by_key.items()):
        if len(leases) < 2:
            continue
        held = sorted(leases, key=lambda row: row.granted_at or row.requested_at)
        pids = ", ".join(str(lease.holder_pid) for lease in held)
        violations.append(
            Violation(
                subject_id=held[-1].id,
                ticket_id=held[-1].ticket_id,
                entered_at=held[-1].granted_at or held[-1].requested_at,
                detail=(
                    f"{len(held)} live '{what}' leases name {place} (pids {pids}): two pushes of "
                    f"one ref are each running the suite"
                ),
            )
        )
    return violations


def live_duplicate_push_count(session: Session) -> int:
    """How many duplicate (repo, ref) push suites are live right now. Read-only."""
    return len(duplicate_push_suites(session))


NO_TWO_PUSHES_OF_ONE_REF_RUN_TWO_SUITES = Invariant(
    name="no_two_pushes_of_one_ref_run_two_suites",
    ticket="lg-carry-product-3353",
    statement="no two live pre-push suites name the same repository and branch",
    detect=duplicate_push_suites,
    repair=None,
    reentry=InvariantReentry.DEFECT,
    prevented_by=(
        "server/tests/test_push_once.py::test_the_second_push_of_one_ref_waits_and_then_skips"
    ),
    unrepaired_action=(
        "read both leases on the capacity board and stop the one whose tip the remote already "
        "has; the guard (push_once.py) does this for any push from a checkout that ships it, so "
        "a pair here means one pusher predates it"
    ),
    since=date(2026, 12, 15),
)
