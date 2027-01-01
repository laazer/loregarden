"""The invariant registry: every fix for a bad state repairs, watches, and proves.

Three groups. The registry's contract, which is what makes a registration more
than a comment: scheduled, named, and pointing at a prevention test that exists.
The runner's split of backlog from re-entry, which is the whole reason the
registry exists. And convergence on the production-shaped scenario: one pass
leaves nothing for a second to find.
"""

from __future__ import annotations

import ast
import json
import logging
import re
import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

_FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)
from unittest.mock import patch

import pytest
from loregarden.core.event_bus import event_bus
from loregarden.models.domain import (
    AgentRun,
    AgentSlot,
    Artifact,
    BlockKind,
    EventType,
    InvariantReentry,
    MonitorArtifactKind,
    MonitorCondition,
    OrchestrationRun,
    OrchestrationRunStatus,
    OrchestratorDecision,
    QueuedRun,
    QueuePosition,
    RunStatus,
    RunUsageStatus,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.invariant_registry import (
    EVERY_BLOCK_IS_SETTLED,
    EVERY_BUSY_LANE_HAS_AN_OCCUPANT,
    INVARIANTS,
)
from loregarden.services.invariants import Invariant, Violation, run_invariant
from loregarden.services.parallel_queue import ParallelQueueService, claim_free_slot
from loregarden.services.queue_slot_claims import RESERVATION_GRACE
from loregarden.services.reconciliation import PERIODIC_STEPS
from loregarden.testing.factories import make_ticket
from sqlalchemy import text as sql_text
from sqlmodel import Session, col, select

# REPO_ROOT is imported for its absence: the prevention-pointer check must NOT
# follow the override, and `test_a_prevention_pointer_resolves_in_the_branch_that_wrote_it`
# patches this module attribute to prove it. Removing the import would make that
# regression test raise instead of assert (lg-milestone-that-1428).
from tests.repo_paths import OWN_CHECKOUT_ROOT, REPO_ROOT  # noqa: F401

#: A ticket named by external id, never by a bare number (`ticket_ids.resolve_one`).
EXTERNAL_ID = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)+-\d+$")


# ---- the registry's contract ----------------------------------------------


def test_every_invariant_is_scheduled_exactly_once():
    scheduled = [step.name for step in PERIODIC_STEPS]
    for invariant in INVARIANTS:
        assert scheduled.count(invariant.name) == 1, (
            f"{invariant.name} is registered but scheduled {scheduled.count(invariant.name)} "
            "times; add `_invariant(...)` to reconciliation.PERIODIC_STEPS"
        )


def test_every_scheduled_invariant_is_registered():
    """The other direction: `no_ticket_is_blocked_by_a_live_run_refusal` ran on the
    timer for a week while absent from `INVARIANTS`, so none of the contract tests
    here ever looked at it."""
    registered = {invariant.name for invariant in INVARIANTS}
    unregistered = [
        step.invariant.name
        for step in PERIODIC_STEPS
        if step.invariant is not None and step.invariant.name not in registered
    ]
    assert unregistered == [], "scheduled but missing from invariant_registry.INVARIANTS"


def test_invariant_names_are_unique():
    names = [invariant.name for invariant in INVARIANTS]
    assert len(names) == len(set(names))


@pytest.mark.parametrize("invariant", INVARIANTS, ids=lambda i: i.name)
def test_every_invariant_names_its_ticket_by_external_id(invariant: Invariant):
    assert EXTERNAL_ID.match(invariant.ticket), invariant.ticket


def _test_functions(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, _FUNCTION_NODES)  # py-org: allow-isinstance
        and node.name.startswith("test_")
    }


@pytest.mark.parametrize(
    "invariant",
    [i for i in INVARIANTS if i.prevented_by],
    ids=lambda i: i.name,
)
def test_every_defect_invariant_points_at_a_prevention_test_that_exists(invariant: Invariant):
    """`prevented_by` is the claim a re-entry falsifies, so it must name a real test.

    DEFECT requires the field; EXPECTED may set it. Parametrize on
    `bool(invariant.prevented_by)` so an EXPECTED pointer cannot rot either.
    `__post_init__` is unchanged: EXPECTED still does not require the field.
    The test itself runs with the suite; this only proves the pointer is not stale,
    which a rename would otherwise make silently.
    """
    path, _, name = invariant.prevented_by.partition("::")
    # OWN_CHECKOUT_ROOT, not REPO_ROOT: `prevented_by` always names a test in
    # the same tree as the invariant it is declared beside, so a branch that
    # adds both must resolve it in its OWN checkout. The pre-gate criteria check
    # runs with `LOREGARDEN_REPO_ROOT` naming the PRIMARY checkout while cwd is
    # the ticket's worktree, and resolving through the override reported this
    # branch's own prevention test as missing (lg-milestone-that-1428).
    file = OWN_CHECKOUT_ROOT / path
    assert file.is_file(), f"{invariant.name}: {path} does not exist"
    assert name in _test_functions(file), f"{invariant.name}: {path} has no {name}"


def test_unresolved_open_shrink_is_audited_is_registered():
    """136 R12. DEFECT invariant; prevented_by is the writer census; scheduled once."""
    invariant = next(
        item for item in INVARIANTS if item.name == "unresolved_open_shrink_is_audited"
    )
    assert invariant.ticket == "lg-verdict-outcome-136"
    assert invariant.reentry is InvariantReentry.DEFECT
    assert invariant.prevented_by == (
        "server/tests/test_stage_verdict_writers.py::test_every_unresolved_writer_persists"
    )
    assert invariant.repair is not None
    scheduled = [step.name for step in PERIODIC_STEPS]
    assert scheduled.count("unresolved_open_shrink_is_audited") == 1


def test_a_defect_invariant_with_no_prevention_test_is_refused():
    with pytest.raises(ValueError, match="prevented_by"):
        _invariant(InvariantReentry.DEFECT, prevented_by="")


def test_an_expected_invariant_with_no_reason_is_refused():
    with pytest.raises(ValueError, match="expected_because"):
        _invariant(InvariantReentry.EXPECTED, expected_because="")


def test_a_report_only_invariant_must_say_what_a_person_does():
    probe = _invariant(InvariantReentry.DEFECT)
    with pytest.raises(ValueError, match="unrepaired_action"):
        Invariant(**{**probe.__dict__, "repair": None})


def test_an_expected_invariant_may_omit_prevented_by():
    """AC14.6. Do not change Invariant.__post_init__: EXPECTED still does not
    require the field. A pointer that is set is existence-checked; one that
    is not set is still legal.
    """
    invariant = Invariant(
        name="probe_invariant",
        ticket="lg-probe-1",
        statement="probe rows do not exist",
        detect=lambda _session: [],
        repair=lambda _session, _violations: 0,
        reentry=InvariantReentry.EXPECTED,
        since=date(2026, 9, 1),
        prevented_by="",
        expected_because="the world moves",
    )
    assert invariant.prevented_by == ""


# ---- backlog versus re-entry ------------------------------------------------

SINCE = date(2026, 9, 1)


class _Rows:
    """A detector over a mutable list, and a repair that empties it."""

    def __init__(self, violations: list[Violation]) -> None:
        self.violations = violations
        self.repaired: list[str] = []

    def detect(self, _session: Session) -> list[Violation]:
        return list(self.violations)

    def repair(self, _session: Session, violations: Sequence[Violation]) -> int:
        self.repaired.extend(v.subject_id for v in violations)
        self.violations = []
        return len(violations)


def _invariant(
    reentry: InvariantReentry,
    *,
    rows: _Rows | None = None,
    prevented_by: str = "server/tests/test_invariants.py::test_invariant_names_are_unique",
    expected_because: str = "the world moves",
) -> Invariant:
    rows = rows or _Rows([])
    return Invariant(
        name="probe_invariant",
        ticket="lg-probe-1",
        statement="probe rows do not exist",
        detect=rows.detect,
        repair=rows.repair,
        reentry=reentry,
        since=SINCE,
        prevented_by=prevented_by if reentry is InvariantReentry.DEFECT else "",
        expected_because=expected_because if reentry is InvariantReentry.EXPECTED else "",
    )


def _violation(ticket: Ticket, *, days_after_since: int | None) -> Violation:
    entered = (
        None
        if days_after_since is None
        else utcnow().replace(year=SINCE.year, month=SINCE.month, day=SINCE.day)
        + timedelta(days=days_after_since)
    )
    return Violation(subject_id=ticket.id, ticket_id=ticket.id, entered_at=entered, detail="probe")


def _findings(session: Session) -> list[Artifact]:
    return list(
        session.exec(
            select(Artifact).where(
                col(Artifact.kind) == MonitorArtifactKind.FINDING.value,
                col(Artifact.title).startswith(MonitorCondition.INVARIANT_REENTERED.value),
            )
        ).all()
    )


def _escalations(session: Session) -> list[Ticket]:
    return list(
        session.exec(
            select(Ticket).where(
                col(Ticket.work_item_type) == WorkItemType.BUG,
                col(Ticket.title).contains("probe_invariant"),
            )
        ).all()
    )


@pytest.fixture(name="probe_tickets")
def probe_tickets_fixture(db_session: Session) -> tuple[Ticket, Ticket]:
    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    return (
        make_ticket(db_session, workspace_id=workspace.id, external_id="lg-probe-old-1"),
        make_ticket(db_session, workspace_id=workspace.id, external_id="lg-probe-new-2"),
    )


def test_backlog_is_repaired_without_a_finding(db_session: Session, probe_tickets):
    old, _ = probe_tickets
    rows = _Rows([_violation(old, days_after_since=-10)])

    check = run_invariant(db_session, _invariant(InvariantReentry.DEFECT, rows=rows))

    assert (check.found, check.reentered, check.repaired) == (1, 0, 1)
    assert rows.repaired == [old.id]
    assert _findings(db_session) == []
    assert _escalations(db_session) == []


def test_a_reentry_is_recorded_and_escalated_at_the_first_ticket(
    db_session: Session, probe_tickets
):
    old, new = probe_tickets
    rows = _Rows([_violation(old, days_after_since=-10), _violation(new, days_after_since=3)])

    check = run_invariant(db_session, _invariant(InvariantReentry.DEFECT, rows=rows))

    assert (check.found, check.reentered, check.repaired) == (2, 1, 2)
    findings = _findings(db_session)
    assert [f.ticket_id for f in findings] == [new.id]
    payload = json.loads(findings[0].content_json or "{}")
    assert payload["evidence"]["invariant"] == "probe_invariant"
    assert "test_invariant_names_are_unique" in payload["summary"]
    bugs = _escalations(db_session)
    assert len(bugs) == 1, "one re-entry falsifies the guard; it must not wait for a second"
    assert new.external_id in bugs[0].description


def test_a_violation_with_no_entry_time_counts_as_reentry(db_session: Session, probe_tickets):
    _, new = probe_tickets
    rows = _Rows([_violation(new, days_after_since=None)])

    check = run_invariant(db_session, _invariant(InvariantReentry.DEFECT, rows=rows))

    assert check.reentered == 1


def test_reentry_is_recorded_before_repair_can_fail(db_session: Session, probe_tickets):
    """The record of what was wrong must survive a repair that raises."""
    _, new = probe_tickets
    rows = _Rows([_violation(new, days_after_since=3)])

    def broken(_session: Session, _violations: Sequence[Violation]) -> int:
        raise RuntimeError("repair blew up")

    invariant = _invariant(InvariantReentry.DEFECT, rows=rows)
    invariant = Invariant(**{**invariant.__dict__, "repair": broken})

    with pytest.raises(RuntimeError):
        run_invariant(db_session, invariant)
    assert [f.ticket_id for f in _findings(db_session)] == [new.id]


def test_an_expected_invariant_repairs_and_reports_nothing(db_session: Session, probe_tickets):
    _, new = probe_tickets
    rows = _Rows([_violation(new, days_after_since=3)])

    check = run_invariant(db_session, _invariant(InvariantReentry.EXPECTED, rows=rows))

    assert (check.found, check.reentered, check.repaired) == (1, 0, 1)
    assert _findings(db_session) == []


def test_a_ticketless_reentry_is_logged_because_a_finding_cannot_hold_it(
    db_session: Session, caplog
):
    rows = _Rows([Violation(subject_id="row-7", ticket_id=None, entered_at=None, detail="probe")])

    with caplog.at_level(logging.WARNING, logger="loregarden.services.invariants"):
        run_invariant(db_session, _invariant(InvariantReentry.DEFECT, rows=rows))

    assert "row-7" in caplog.text
    assert _findings(db_session) == [] and _escalations(db_session) == []


def test_an_expected_report_only_invariant_files_findings_and_no_bug(
    db_session: Session, probe_tickets
):
    """Only a person clears it, so it is reported every pass; the world entered
    it legitimately, so nothing is escalated as a broken guard."""
    _, new = probe_tickets
    rows = _Rows([_violation(new, days_after_since=3)])
    invariant = Invariant(
        **{
            **_invariant(InvariantReentry.EXPECTED, rows=rows).__dict__,
            "repair": None,
            "unrepaired_action": "Close it by hand.",
        }
    )

    check = run_invariant(db_session, invariant)

    unrepaired = db_session.exec(
        select(Artifact).where(
            col(Artifact.title).startswith(MonitorCondition.INVARIANT_UNREPAIRED.value)
        )
    ).all()
    assert (check.found, check.repaired) == (1, 0)
    assert [f.ticket_id for f in unrepaired] == [new.id]
    assert _escalations(db_session) == []


def _report_only(rows: _Rows, *, clears_resolved: bool = True) -> Invariant:
    return Invariant(
        **{
            **_invariant(InvariantReentry.DEFECT, rows=rows).__dict__,
            "repair": None,
            "unrepaired_action": "Close it by hand.",
            "clears_resolved": clears_resolved,
        }
    )


def test_a_report_only_finding_is_written_once_while_its_violation_stands(
    db_session: Session, probe_tickets
):
    """Nothing repairs these, so every pass finds the same rows: rewriting each
    finding per pass reached 6.37M occurrences on 383 `land_verification_ran`
    findings. The second pass writes nothing and escalates nothing new."""
    _, new = probe_tickets
    invariant = _report_only(_Rows([_violation(new, days_after_since=3)]))
    run_invariant(db_session, invariant)
    before = [(f.id, f.content_json) for f in _findings(db_session)]

    check = run_invariant(db_session, invariant)

    assert (check.found, check.reentered) == (1, 1)
    assert [(f.id, f.content_json) for f in _findings(db_session)] == before
    assert json.loads(before[0][1])["occurrences"] == 1


def test_a_report_only_finding_is_cleared_once_its_violation_is_gone(
    db_session: Session, probe_tickets
):
    """A person resolved it, or the detector stopped misreading it: a finding left
    behind reads as a live violation on the ticket page for ever."""
    old, new = probe_tickets
    rows = _Rows([_violation(old, days_after_since=-10), _violation(new, days_after_since=3)])
    invariant = _report_only(rows)
    run_invariant(db_session, invariant)
    assert len(_findings(db_session)) + len(_unrepaired(db_session)) == 2

    rows.violations = [_violation(new, days_after_since=3)]
    run_invariant(db_session, invariant)

    assert [f.ticket_id for f in _findings(db_session)] == [new.id]
    assert _unrepaired(db_session) == []


def test_a_detector_that_may_not_answer_keeps_its_findings(db_session: Session, probe_tickets):
    """An empty answer from a probe that could not ask is not "resolved"."""
    _, new = probe_tickets
    rows = _Rows([_violation(new, days_after_since=3)])
    invariant = _report_only(rows, clears_resolved=False)
    run_invariant(db_session, invariant)

    rows.violations = []
    run_invariant(db_session, invariant)

    assert [f.ticket_id for f in _findings(db_session)] == [new.id]


def _unrepaired(session: Session) -> list[Artifact]:
    return list(
        session.exec(
            select(Artifact).where(
                col(Artifact.title).startswith(MonitorCondition.INVARIANT_UNREPAIRED.value)
            )
        ).all()
    )


def test_a_block_written_around_settle_block_is_reported_as_a_missed_writer(
    db_session: Session, probe_tickets
):
    """The real DEFECT invariant, end to end: a writer that set blocking text and
    skipped `settle_block` is found, reported against its ticket, and settled."""
    _, ticket = probe_tickets
    ticket.state = TicketState.BLOCKED
    ticket.blocking_issues = "Orchestration lease expired for run orch_dead"
    ticket.block_kind = None
    db_session.add(ticket)
    db_session.commit()

    check = run_invariant(db_session, EVERY_BLOCK_IS_SETTLED)

    assert (check.found, check.reentered, check.repaired) == (1, 1, 1)
    db_session.refresh(ticket)
    assert ticket.block_kind is BlockKind.HARNESS
    assert [f.ticket_id for f in _findings(db_session)] == [ticket.id]
    assert run_invariant(db_session, EVERY_BLOCK_IS_SETTLED).found == 0


# ---- a lane busy with nothing (lg-milestone-that-775) -----------------------


def _slots(session: Session) -> list[AgentSlot]:
    ParallelQueueService(session).initialize_slots()
    return list(session.exec(select(AgentSlot).order_by(col(AgentSlot.slot_number))).all())


def _ghost(session: Session, ticket: Ticket, slot: AgentSlot, *, orch_id: str | None = None):
    """Slot 1's observed shape: busy, no occupant, claimed long enough ago that
    the reservation grace has passed, with a settled lane entry behind it."""
    slot.is_available = False
    slot.current_orchestration_run_id = None
    slot.current_run_id = None
    slot.assigned_at = utcnow() - RESERVATION_GRACE - timedelta(seconds=1)
    entry = QueuedRun(
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        slot_number=slot.slot_number,
        orchestration_run_id=orch_id,
        status=QueuePosition.STARTED,
        promoted_at=utcnow() - timedelta(minutes=5),
    )
    session.add(slot)
    session.add(entry)
    session.commit()
    return entry


def test_the_lane_invariant_is_registered_as_this_ticket_declares_it(db_session: Session):
    """The registration is the contract `fix_coverage` and the PR check resolve
    against, so its four decided fields are pinned rather than left to drift."""
    assert EVERY_BUSY_LANE_HAS_AN_OCCUPANT in INVARIANTS
    assert EVERY_BUSY_LANE_HAS_AN_OCCUPANT.name == "every_busy_lane_has_an_occupant"
    assert EVERY_BUSY_LANE_HAS_AN_OCCUPANT.ticket == "lg-milestone-that-775"
    assert EVERY_BUSY_LANE_HAS_AN_OCCUPANT.reentry is InvariantReentry.DEFECT
    assert EVERY_BUSY_LANE_HAS_AN_OCCUPANT.since == date(2026, 9, 21)
    assert EVERY_BUSY_LANE_HAS_AN_OCCUPANT.prevented_by == (
        "server/tests/test_queue_lanes.py"
        "::test_completion_releases_the_slot_the_entry_names_even_with_its_ids_cleared"
    )


def test_a_lane_busy_with_nothing_is_detected_reported_and_given_back(
    db_session: Session, probe_tickets
):
    """The real invariant end to end. Slot 1 sat `is_available=0` with both ids
    null for 23 minutes while the board drew it busy and nothing ran in it."""
    _, ticket = probe_tickets
    slot = _slots(db_session)[0]
    _ghost(db_session, ticket, slot)

    check = run_invariant(db_session, EVERY_BUSY_LANE_HAS_AN_OCCUPANT)

    assert (check.found, check.repaired) == (1, 1)
    assert check.reentered == 1, "a claim stamped after the guard landed falsifies it"
    db_session.refresh(slot)
    assert slot.is_available is True
    assert [f.ticket_id for f in _findings(db_session)] == [ticket.id], (
        "the slot names no ticket, so the finding hangs on the last entry that "
        "ran in that lane; without one it is a log line nobody reads"
    )
    assert list(EVERY_BUSY_LANE_HAS_AN_OCCUPANT.detect(db_session)) == []


def test_a_slot_claimed_and_not_yet_bound_is_not_a_violation(db_session: Session):
    """The first legal way a slot holds no ids. `claim_free_slot` takes the row
    with both null so two requests cannot read it as free, and the caller fills
    them in on `bind`. Reclaiming inside that window admits two orchestrations
    into one lane — which is why the DEFECT policy is honest only with this
    exclusion in place."""
    _slots(db_session)
    claimed = claim_free_slot(db_session)
    assert claimed is not None
    assert claimed.is_available is False
    assert claimed.current_orchestration_run_id is None and claimed.current_run_id is None

    assert list(EVERY_BUSY_LANE_HAS_AN_OCCUPANT.detect(db_session)) == []


def test_a_slot_held_for_repair_is_not_a_violation(db_session: Session, probe_tickets):
    """The second legal way. A provisional block keeps its lane rather than
    handing it to the next ticket, and `reconcile_slots` recognises the hold by
    the occupant id — so the detector must not undercut it."""
    _, ticket = probe_tickets
    slot = _slots(db_session)[0]
    orch = OrchestrationRun(
        run_code="orch_repair", ticket_id=ticket.id, workspace_id=ticket.workspace_id
    )
    db_session.add(orch)
    db_session.commit()
    slot.is_available = False
    slot.current_orchestration_run_id = orch.id
    slot.assigned_at = utcnow() - RESERVATION_GRACE - timedelta(seconds=1)
    db_session.add(slot)
    db_session.add(
        QueuedRun(
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            slot_number=slot.slot_number,
            orchestration_run_id=orch.id,
            status=QueuePosition.REPAIRING,
            promoted_at=utcnow() - timedelta(minutes=5),
        )
    )
    db_session.commit()

    assert list(EVERY_BUSY_LANE_HAS_AN_OCCUPANT.detect(db_session)) == []
    db_session.refresh(slot)
    assert slot.is_available is False, "the hold survives a detection pass"


def test_the_repair_gives_back_only_the_lanes_this_pass_detected(
    db_session: Session, probe_tickets
):
    """The repair is the ghost reclaim narrowed to its subjects, not a call to
    the whole `reconcile_slots` sweep. A sweep would also reclaim rows this pass
    never detected and never reported, and the count would say it repaired one."""
    old, new = probe_tickets
    first, second = _slots(db_session)[:2]
    _ghost(db_session, old, first)
    _ghost(db_session, new, second)

    violations = list(EVERY_BUSY_LANE_HAS_AN_OCCUPANT.detect(db_session))
    mine = [v for v in violations if v.subject_id == first.id]
    assert len(violations) == 2 and len(mine) == 1

    assert EVERY_BUSY_LANE_HAS_AN_OCCUPANT.repair(db_session, mine) == 1

    db_session.refresh(first)
    db_session.refresh(second)
    assert first.is_available is True
    assert second.is_available is False, "repaired a lane this pass never detected"


def test_the_repair_rechecks_each_subject_before_it_writes(db_session: Session, probe_tickets):
    """Detect and repair are two reads of a world that moves between them: the
    lane this pass found empty may have been claimed since. Writing from the
    stale read is how a release hands out a lane that is already taken."""
    _, ticket = probe_tickets
    slot = _slots(db_session)[0]
    _ghost(db_session, ticket, slot)
    violations = list(EVERY_BUSY_LANE_HAS_AN_OCCUPANT.detect(db_session))
    assert len(violations) == 1

    # A reservation took the lane between the two reads.
    slot.assigned_at = utcnow()
    db_session.add(slot)
    db_session.commit()

    assert EVERY_BUSY_LANE_HAS_AN_OCCUPANT.repair(db_session, violations) == 0
    db_session.refresh(slot)
    assert slot.is_available is False, "released a lane claimed since the pass detected it"


# ---- the corners the detector has to get right (test-break) -----------------


def test_a_ghost_lane_that_never_ran_anything_is_still_given_back(db_session: Session):
    """A slot can be busy with nothing and have no lane entry behind it at all —
    a reservation that died between `claim_free_slot` and `bind` leaves exactly
    that, and `_record_ghost_reclaim` already handles the shape ("and against
    nothing when the lane never ran anything").

    The lane is just as unusable, so it must still be found and released. A
    detector that reads the ticket by joining `queued_runs` drops this row
    silently, and the capacity is gone until someone restarts the server.
    """
    slot = _slots(db_session)[0]
    slot.is_available = False
    slot.current_orchestration_run_id = None
    slot.current_run_id = None
    slot.assigned_at = utcnow() - RESERVATION_GRACE - timedelta(seconds=1)
    db_session.add(slot)
    db_session.commit()

    violations = list(EVERY_BUSY_LANE_HAS_AN_OCCUPANT.detect(db_session))

    assert [v.subject_id for v in violations] == [slot.id]
    assert violations[0].ticket_id in (None, "")
    check = run_invariant(db_session, EVERY_BUSY_LANE_HAS_AN_OCCUPANT)
    assert (check.found, check.repaired) == (1, 1)
    db_session.refresh(slot)
    assert slot.is_available is True
    assert _findings(db_session) == [], (
        "a ticketless re-entry is logged, not filed (invariants._report)"
    )


def test_a_ghost_claimed_before_the_guard_landed_is_backlog_not_reentry(
    db_session: Session, probe_tickets
):
    """`since` splits the two, and the split is only real if the detector dates
    the row. `assigned_at` is the only date a slot carries and it is when the
    lane was taken, so a claim from before 2026-09-21 is backlog: repaired, and
    *not* reported as the guard having failed.

    A detector leaving `entered_at` None reports every pre-fix row as a
    re-entry (`invariants._entered_after` errs towards reporting), which would
    escalate a bug at the first ticket for a lane the fix was never asked to
    have prevented.
    """
    _, ticket = probe_tickets
    slot = _slots(db_session)[0]
    entry = _ghost(db_session, ticket, slot)
    before_the_guard = datetime(2026, 9, 1, tzinfo=timezone.utc).replace(tzinfo=None)
    slot.assigned_at = before_the_guard
    entry.promoted_at = before_the_guard - timedelta(minutes=5)
    db_session.add(slot)
    db_session.add(entry)
    db_session.commit()

    check = run_invariant(db_session, EVERY_BUSY_LANE_HAS_AN_OCCUPANT)

    assert (check.found, check.reentered, check.repaired) == (1, 0, 1)
    assert _findings(db_session) == []
    db_session.refresh(slot)
    assert slot.is_available is True, "backlog is still repaired"


def test_a_ghost_whose_claim_has_no_time_on_it_is_not_a_violation(
    db_session: Session, probe_tickets
):
    """The stricter answer, at the third caller. AC6 resolves an undatable claim
    towards leaving it alone, and the detector reads the same predicate as the
    lane and the sweep — so it must come to the same answer here rather than
    filing a DEFECT finding for a row the other two deliberately skip.
    """
    _, ticket = probe_tickets
    slot = _slots(db_session)[0]
    _ghost(db_session, ticket, slot)
    slot.assigned_at = None
    db_session.add(slot)
    db_session.commit()

    assert list(EVERY_BUSY_LANE_HAS_AN_OCCUPANT.detect(db_session)) == []


def test_a_lane_whose_occupant_died_is_not_this_invariants_business(
    db_session: Session, probe_tickets
):
    """Scope. "Busy with a run that finished" is the ordinary residue
    `reconcile_slots` has swept since before this ticket; "busy with nothing" is
    the state nothing could ever release. A detector that merges them reports a
    DEFECT re-entry every time a run exits uncleanly — a guard that cries wolf
    is retired by whoever is on call, and then the real one is gone too.
    """
    _, ticket = probe_tickets
    slot = _slots(db_session)[0]
    orch = OrchestrationRun(
        run_code="orch_dead",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        status=OrchestrationRunStatus.SUCCEEDED,
    )
    db_session.add(orch)
    db_session.commit()
    slot.is_available = False
    slot.current_orchestration_run_id = orch.id
    slot.assigned_at = utcnow() - RESERVATION_GRACE - timedelta(seconds=1)
    db_session.add(slot)
    db_session.commit()

    assert list(EVERY_BUSY_LANE_HAS_AN_OCCUPANT.detect(db_session)) == []


def test_detection_repairs_nothing_on_its_own(db_session: Session, probe_tickets):
    """`run_invariant` reports re-entries *before* repair erases them, so a
    detector that heals as it reads would file nothing and report a count that
    looks identical to a healthy pass."""
    _, ticket = probe_tickets
    slot = _slots(db_session)[0]
    _ghost(db_session, ticket, slot)

    first = list(EVERY_BUSY_LANE_HAS_AN_OCCUPANT.detect(db_session))
    second = list(EVERY_BUSY_LANE_HAS_AN_OCCUPANT.detect(db_session))

    assert [v.subject_id for v in first] == [v.subject_id for v in second] == [slot.id]
    db_session.refresh(slot)
    assert slot.is_available is False, "detect wrote to the row it was asked about"


def test_the_repair_does_not_reach_for_the_whole_sweep(db_session: Session, probe_tickets):
    """AC10 as a mechanical check, not an outcome. The behavioural test below
    catches a sweep that reclaims a second ghost; it cannot catch one that
    sweeps and then happens to find nothing else, which still hands the next
    unlucky row to a pass that never detected or reported it.
    """
    _, ticket = probe_tickets
    slot = _slots(db_session)[0]
    _ghost(db_session, ticket, slot)
    violations = list(EVERY_BUSY_LANE_HAS_AN_OCCUPANT.detect(db_session))

    with patch.object(ParallelQueueService, "reconcile_slots", autospec=True) as sweep:
        repaired = EVERY_BUSY_LANE_HAS_AN_OCCUPANT.repair(db_session, violations)

    assert sweep.call_count == 0, "the repair called reconcile_slots"
    assert repaired == 1
    db_session.refresh(slot)
    assert slot.is_available is True


def test_the_repair_says_where_a_person_reads_that_it_took_a_lane_back(
    db_session: Session, probe_tickets
):
    """The repair is the existing ghost reclaim, and the reclaim's visible half
    is the decision event: slot 1 sat busy with nothing for 23 minutes because
    giving it back was a log line nobody read. A repair that only flips the
    column is the silent version of the same fix.
    """
    _, ticket = probe_tickets
    slot = _slots(db_session)[0]
    _ghost(db_session, ticket, slot)

    run_invariant(db_session, EVERY_BUSY_LANE_HAS_AN_OCCUPANT)

    payloads = [
        json.loads(event.payload_json)
        for event in event_bus.ticket_history(db_session, ticket.id, limit=50)
        if event.type == EventType.ORCHESTRATOR_DECISION
    ]
    assert [p["decision"] for p in payloads] == [OrchestratorDecision.RECLAIMED_GHOST_LANE.value]
    assert payloads[0]["slot_number"] == slot.slot_number


def test_every_ghost_in_a_full_pool_is_found_in_one_pass(db_session: Session, probe_tickets):
    """Volume, and order-independence with it. The incident had one ghost; a
    restart loop can leave every lane that way, and a detector returning the
    first row it finds (`.first()`, `limit(1)`) would give one lane back per
    reconcile tick while the board stays full.
    """
    _, ticket = probe_tickets
    slots = _slots(db_session)
    for slot in slots:
        _ghost(db_session, ticket, slot)

    check = run_invariant(db_session, EVERY_BUSY_LANE_HAS_AN_OCCUPANT)

    assert (check.found, check.repaired) == (len(slots), len(slots))
    for slot in slots:
        db_session.refresh(slot)
        assert slot.is_available is True
    assert list(EVERY_BUSY_LANE_HAS_AN_OCCUPANT.detect(db_session)) == []


# ---- convergence on production's shape ---------------------------------------


@pytest.mark.parametrize("invariant", INVARIANTS, ids=lambda i: i.name)
def test_one_pass_leaves_nothing_for_the_next(prod_shape_session: Session, invariant: Invariant):
    """A repair that does not converge would refire forever and, for a DEFECT
    invariant, file a bug on every pass. Run on production's proportions, not a
    fixture of one row, because that is where an unhandled shape lives."""
    first = run_invariant(prod_shape_session, invariant)
    if invariant.report_only:
        # Nothing to converge: a person resolves each one. What must hold is
        # that every violation was reported, none repaired behind their back.
        assert first.repaired == 0
        assert first.reentered + first.unrepaired == first.found, f"{invariant.name}: {first}"
        return
    assert first.repaired == first.found, f"{invariant.name}: {first}"
    assert list(invariant.detect(prod_shape_session)) == []


def test_the_orchestration_parent_lease_invariant_is_registered(db_session: Session):
    """lg-machine-resource-1923 R6. A standing lease needs a state invariant.

    The parent lease is the longest-lived claim on this machine — a run averages
    17 minutes and the tail is 116 — so "an OCCUPYING parent whose run is over"
    is a state with a real window to enter. It is EXPECTED rather than DEFECT:
    `execute()`'s `finally` makes it unreachable through the driver, but a SIGKILL
    of the server skips every `finally` there is, and that is the world entering
    the state legitimately rather than a writer failing to guard it.

    `prevented_by` is still set, and `test_every_defect_invariant_points_at_a_prevention_test_that_exists`
    above parametrizes on the field rather than on the policy, so the pointer
    cannot rot even though EXPECTED does not require it.
    """
    invariant = next(
        (item for item in INVARIANTS if item.ticket == "lg-machine-resource-1923"), None
    )
    assert invariant is not None, "the parent lease ships with no invariant watching it"
    assert invariant.reentry is InvariantReentry.EXPECTED
    assert invariant.expected_because
    assert invariant.repair is not None, "a held lease nobody is using is repairable: release it"
    assert invariant.prevented_by == (
        "server/tests/test_orchestration_capacity.py"
        "::test_no_park_leaves_a_held_parent_after_execute_returns"
    )
    assert [step.name for step in PERIODIC_STEPS].count(invariant.name) == 1


def test_the_parent_lease_invariant_detects_and_releases_a_terminal_runs_hold(
    db_session: Session,
):
    """R6. The detector finds the prod shape, and one repair pass clears it.

    The shape is exactly what a killed server leaves: an OCCUPYING HOST lease
    with `holder_kind=ORCHESTRATION` whose `OrchestrationRun.status` is terminal.
    A live run's parent must survive the same pass, or the reconcile timer would
    free capacity out from under working orchestrations every 30 seconds.
    """
    from loregarden.models.domain import (
        CapacityPool,
        DockerFootprint,
        DockerHolderKind,
        DockerLease,
        DockerLeaseStatus,
    )
    from loregarden.services.capacity.docker_leases import reserve
    from loregarden.testing.factories import make_workspace
    from tests.test_capacity_host_pool import _set_ceiling

    invariant = next(
        (item for item in INVARIANTS if item.ticket == "lg-machine-resource-1923"), None
    )
    assert invariant is not None, "the parent lease ships with no invariant watching it"
    _set_ceiling(db_session, CapacityPool.HOST, cpus=7.0, memory_mb=48332, leases=6)
    workspace = make_workspace(db_session, slug="parent-invariant")
    held = {}
    for run_code, status in (
        ("orch_dead", OrchestrationRunStatus.SUCCEEDED),
        ("orch_live", OrchestrationRunStatus.RUNNING),
    ):
        ticket = make_ticket(db_session, workspace_id=workspace.id, external_id=f"lg-pi-{run_code}")
        run = OrchestrationRun(
            run_code=run_code, ticket_id=ticket.id, workspace_id=workspace.id, status=status
        )
        db_session.add(run)
        db_session.commit()
        claim = reserve(
            db_session,
            holder_label=f"run {run_code} · parent-invariant · {ticket.external_id}",
            footprint=DockerFootprint.LIGHT,
            pool=CapacityPool.HOST,
            holder_kind=DockerHolderKind.ORCHESTRATION,
            orchestration_run_id=run.id,
            ticket_id=ticket.id,
            workspace_id=workspace.id,
            takes_slot=False,
        )
        assert claim.granted, claim.message
        held[run_code] = claim.lease_id

    violations = list(invariant.detect(db_session))

    assert [v.subject_id for v in violations] == [held["orch_dead"]]
    assert invariant.repair(db_session, violations) == 1
    db_session.expire_all()
    assert db_session.get(DockerLease, held["orch_dead"]).status is DockerLeaseStatus.RELEASED
    assert db_session.get(DockerLease, held["orch_live"]).status is DockerLeaseStatus.HELD
    assert list(invariant.detect(db_session)) == [], "one pass must leave nothing for the next"


# ---- 1428: an integration merge run records what it ran on ------------------

MERGE_USAGE_INVARIANT = "integration_merge_runs_record_their_usage"
#: The test the invariant's guard stands on, named literally — a renamed test is
#: a `prevented_by` pointing at nothing, which
#: `test_every_defect_invariant_points_at_a_prevention_test_that_exists` catches.
MERGE_USAGE_PREVENTED_BY = (
    "server/tests/test_integration_merge_usage.py"
    "::test_a_merge_turn_records_its_model_and_tokens_on_every_exit"
)


def _merge_usage_invariant() -> Invariant:
    invariant = next((item for item in INVARIANTS if item.name == MERGE_USAGE_INVARIANT), None)
    assert invariant is not None, (
        "lg-milestone-that-1428 ships a usage recorder with no invariant watching it; "
        "a new one-shot caller that skips the sink is the re-entry shape"
    )
    return invariant


def test_integration_merge_runs_record_their_usage_is_registered():
    """AC7. Report-only, because a finished run's figures cannot be recovered:
    only a code fix stops the next one."""
    invariant = _merge_usage_invariant()

    assert invariant.ticket == "lg-milestone-that-1428"
    assert invariant.reentry is InvariantReentry.DEFECT
    assert invariant.repair is None
    assert invariant.unrepaired_action
    assert invariant.prevented_by == MERGE_USAGE_PREVENTED_BY
    assert [step.name for step in PERIODIC_STEPS].count(MERGE_USAGE_INVARIANT) == 1


def _merge_run(
    session: Session,
    ticket: Ticket,
    *,
    run_code: str,
    model: str | None,
    usage_status: RunUsageStatus | None,
    stage_key: str = "integration-merge",
) -> AgentRun:
    run = AgentRun(
        run_code=run_code,
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="repair",
        stage_key=stage_key,
        status=RunStatus.SUCCEEDED,
        started_at=utcnow(),
        finished_at=utcnow(),
        model=model,
        usage_status=usage_status,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def test_a_merge_run_that_recorded_nothing_is_a_violation(db_session: Session, probe_tickets):
    """The predicate reads the per-run record — `model` and `usage_status` on the
    row — never a config key. A detector whose predicate reads a setting reports
    zero forever once the setting is armed, while the state it was built to catch
    is still reachable.

    Both halves are required, and that is deliberate: a recorded model that
    merely *disagrees* with the agent pin is indistinguishable from a legitimate
    higher tier (`LOREGARDEN_TRIAGE_CLAUDE_MODEL`), so a detector written that
    way would false-positive on a correct run. `model IS NULL` **and**
    `usage_status IS NULL` means nothing even tried.
    """
    invariant = _merge_usage_invariant()
    _, ticket = probe_tickets
    unrecorded = _merge_run(
        db_session, ticket, run_code="run_unrecorded", model=None, usage_status=None
    )
    _merge_run(
        db_session,
        ticket,
        run_code="run_measured",
        model="sonnet",
        usage_status=RunUsageStatus.MEASURED,
    )
    _merge_run(
        db_session,
        ticket,
        run_code="run_tried_and_failed",
        model=None,
        usage_status=RunUsageStatus.UNAVAILABLE,
    )
    _merge_run(
        db_session,
        ticket,
        run_code="run_other_lane",
        model=None,
        usage_status=None,
        stage_key="implement",
    )

    violations = list(invariant.detect(db_session))

    assert [item.subject_id for item in violations] == [unrecorded.id], (
        "a run that recorded why it could not be priced has tried; another lane is "
        "not this invariant's subject"
    )
    assert violations[0].entered_at is not None, (
        "a violation must be datable, or every backlog run reads as re-entry"
    )


def test_the_unrecorded_shape_the_detector_meets_is_the_empty_string_not_null(
    db_session: Session, probe_tickets
):
    """The test above passes `usage_status=None`, and its docstring reads the
    predicate as `model IS NULL AND usage_status IS NULL`. Neither is the shape
    on disk. `agent_runs.usage_status` is declared `RunUsageStatus` with default
    `UNKNOWN`, which is the empty string, so the ORM writes `''` for that `None`
    — asserted below rather than assumed — and every row a recorder never
    touched carries `''` too. All 138 live `integration-merge` rows do.

    So the half of the predicate that catches a real un-wired caller is the
    `in_(_UNRECORDED)` arm, and it was only ever exercised by accident through
    a `None` the ORM coerced. A detector whose own test cannot distinguish the
    arm it needs from the arm it does not is one refactor away from matching
    nothing for the rest of its life, which is what `merge_turn_usage_record`'s
    module docstring says this one narrowly avoided being.

    This states the enum value the writer actually leaves, so narrowing the
    predicate to `usage_status IS NULL` fails here on the shape it would miss.
    """
    invariant = _merge_usage_invariant()
    _, ticket = probe_tickets
    untouched = _merge_run(
        db_session,
        ticket,
        run_code="run_untouched",
        model=None,
        usage_status=RunUsageStatus.UNKNOWN,
    )

    assert RunUsageStatus.UNKNOWN.value == "", "UNKNOWN is the column's stored default"
    stored = db_session.exec(
        select(AgentRun.usage_status).where(col(AgentRun.id) == untouched.id)
    ).one()
    assert stored is RunUsageStatus.UNKNOWN, (
        "a row the recorder never wrote reads back as UNKNOWN, never as NULL"
    )

    violations = list(invariant.detect(db_session))

    assert [item.subject_id for item in violations] == [untouched.id], (
        "a merge turn whose recorder never ran carries the empty string, and that "
        "is the shape an un-wired one-shot caller leaves"
    )


# ---- a prevention pointer names a file on the branch, not on another checkout ----


def test_a_prevention_pointer_resolves_in_the_branch_that_wrote_it(tmp_path: Path):
    """`prevented_by` names a test in THIS branch's tree, so resolving it must not
    follow `LOREGARDEN_REPO_ROOT`.

    The check that settles acceptance criteria before the gate runs with that
    variable naming the PRIMARY checkout while `cwd` is the ticket's worktree —
    `tests/repo_paths` says so in as many words, and `test_branch_owned_test_paths`
    guards one other suite against the same trap. So a branch registering an
    invariant whose prevention test is NEW sees
    `test_every_defect_invariant_points_at_a_prevention_test_that_exists` fail on a
    file sitting in its own tree. That is what lg-milestone-that-1428's gate
    reported: `server/tests/test_integration_merge_usage.py does not exist`, while
    the file was present and its 428 lines of tests passing in the worktree.

    Patching the module global is the whole gate in one call: `REPO_ROOT` is
    resolved once at import, and the check reads it at call time, so pointing it at
    another checkout is exactly what the pre-gate environment does. Resolving from
    `OWN_CHECKOUT_ROOT` instead makes this pass without weakening the check — a
    pointer that names nothing in its own tree still fails.
    """
    another_checkout = tmp_path / "another-checkout"
    another_checkout.mkdir()
    invariant = _merge_usage_invariant()

    with patch.object(sys.modules[__name__], "REPO_ROOT", another_checkout):
        test_every_defect_invariant_points_at_a_prevention_test_that_exists(invariant)


def test_a_prevention_pointer_that_names_nothing_in_its_own_tree_still_fails():
    """Resolving from `OWN_CHECKOUT_ROOT` must not cost the check its teeth.

    The weakness this exposes: the test above only asserts the pointer check
    PASSES for a pointer that is good, so neutering either assertion
    (`assert file.is_file() or True`) leaves it green — and leaves all 76
    parametrized cases and the decoy-checkout guard in
    `test_branch_owned_test_paths` green with it. The pointer check would then be
    a test that cannot fail, which is worse than not having it: a renamed or
    deleted prevention test is the one thing it exists to report.

    `MERGE_USAGE_PREVENTED_BY` says in as many words that a renamed test is
    caught here. This is what holds that claim up.

    Both ways a pointer goes stale are pinned, one per assertion: the file is
    gone, and the file is there but no longer holds that test.
    """
    invariant = _merge_usage_invariant()
    module, _, _ = invariant.prevented_by.partition("::")

    absent = replace(invariant, prevented_by="server/tests/test_no_such_module.py::test_absent")
    with pytest.raises(AssertionError, match="does not exist"):
        test_every_defect_invariant_points_at_a_prevention_test_that_exists(absent)

    renamed = replace(invariant, prevented_by=f"{module}::test_renamed_out_from_under_it")
    with pytest.raises(AssertionError, match="has no test_renamed_out_from_under_it"):
        test_every_defect_invariant_points_at_a_prevention_test_that_exists(renamed)


# ==========================================================================
# lg-code-knowledge-1189 AC5 — the denormalised anchor count reconciles
#
# SQLite's CHECK cannot reference another table, so `document_anchorings`
# carries `anchor_count` as a column beside the rows it counts. A number
# maintained in two places drifts, and a drifted count is a freshness claim made
# against a count nobody checked — so the CHECK is only half the fix and this
# invariant is the other half.
# ==========================================================================

ANCHOR_COUNT_INVARIANT = "anchor_counts_match_their_anchor_rows"


def _anchor_count_invariant() -> Invariant:
    return next(i for i in INVARIANTS if i.name == ANCHOR_COUNT_INVARIANT)


@pytest.fixture(name="skewed_anchoring")
def skewed_anchoring_fixture(db_session: Session) -> str:
    """One anchoring row claiming three anchors and holding one.

    Built in the fixture, not the test body: a setup failure in a test body is
    indistinguishable from the detector failing to find anything.
    """
    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    ticket = make_ticket(db_session, workspace_id=workspace.id, title="Anchored document")
    artifact = Artifact(
        ticket_id=ticket.id,
        run_id=None,
        kind="finding",
        title="Prior art",
        content_json=json.dumps({"format": "markdown", "body": "`pkg/widget.py`"}),
    )
    db_session.add(artifact)
    db_session.commit()
    db_session.execute(
        sql_text(
            "INSERT INTO document_anchorings "
            "(id, artifact_id, anchored_at, anchored_by, body_hash, anchor_count, state, "
            " foreign_citation_count) "
            "VALUES ('skew-1', :artifact, '2026-12-01T00:00:00', 'operator', 'beef', 3, "
            " 'drifted', 0)"
        ),
        {"artifact": artifact.id},
    )
    db_session.execute(
        sql_text(
            "INSERT INTO document_anchors (id, anchoring_id, path, blob_hash, resolution) "
            "VALUES ('skew-anchor-1', 'skew-1', 'pkg/widget.py', 'deadbeef', 'exact')"
        )
    )
    db_session.commit()
    return "skew-1"


def test_the_anchor_count_invariant_detects_a_skewed_count(db_session: Session, skewed_anchoring):
    invariant = _anchor_count_invariant()

    found = invariant.detect(db_session)

    assert [violation.subject_id for violation in found] == [skewed_anchoring]
    assert "3" in found[0].detail and "1" in found[0].detail


def test_the_anchor_count_repair_rewrites_the_column_from_the_rows(
    db_session: Session, skewed_anchoring
):
    """The repair direction matters: the ROWS are the fact and the column is the
    copy, so the column is rewritten. A repair that deleted anchor rows to match
    the column would converge too, and would destroy the anchor set."""
    invariant = _anchor_count_invariant()

    repaired = invariant.repair(db_session, invariant.detect(db_session))

    assert repaired == 1
    assert (
        db_session.execute(
            sql_text("SELECT anchor_count FROM document_anchorings WHERE id = :id"),
            {"id": skewed_anchoring},
        ).scalar_one()
        == 1
    )
    assert (
        db_session.execute(
            sql_text("SELECT COUNT(*) FROM document_anchors WHERE anchoring_id = :id"),
            {"id": skewed_anchoring},
        ).scalar_one()
        == 1
    )


def test_the_anchor_count_repair_converges(db_session: Session, skewed_anchoring):
    """One pass leaves nothing for the next."""
    invariant = _anchor_count_invariant()
    invariant.repair(db_session, invariant.detect(db_session))

    assert invariant.detect(db_session) == []


def test_the_anchor_count_repair_never_stamps_a_row_fresh(db_session: Session, skewed_anchoring):
    """AC10's other half, asserted where the repair lives. The reconciler's job
    is the COUNT; a repair that also "tidied" the state to fresh would be the
    bulk re-anchor AC9 forbids, arriving as a maintenance pass."""
    invariant = _anchor_count_invariant()
    invariant.repair(db_session, invariant.detect(db_session))

    assert (
        db_session.execute(
            sql_text("SELECT state FROM document_anchorings WHERE id = :id"),
            {"id": skewed_anchoring},
        ).scalar_one()
        == "drifted"
    )
