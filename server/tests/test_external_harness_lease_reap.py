"""An external-harness run's lease is judgeable, and the sweep settles it (3507).

This file used to be `test_external_harness_lease_exemption.py`, and it pinned
the opposite: `run_has_renewer` returned False for an externally-harnessed run,
`agent_run_lease_expired` returned False for anything with no renewer, and two
tests here existed so that "one `return False`" could not be quietly deleted.

The exemption's reason was real and is now paid for differently. 625's four
review runs died at 10.4 minutes against a 10-minute lease; the answer was to
exempt the kind, which made `RUNNING` undisprovable. Measured on 2026-12-23,
run_a4eeaf held execution slot 1 of 6 for 17.6 hours with four tickets queued
behind it, `cancel_requested_at` set and nothing in the system able to
acknowledge it. The lease is now TWO HOURS rather than ten minutes — clear of
the p90 of 29.2 minutes over 446 settled external-harness runs — and renewed by
any run-attributed MCP call, so a harness doing work still never meets it.

**What this file is for now** is that the exemption cannot come back: not as a
kind that answers no predicate (AC8's conformance test), and not as a ten-minute
clock applied to external stages (which is 625 again, and is the mutation these
tests exist to kill).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from loregarden.models.domain import (
    AgentRun,
    Approval,
    ExternalHarness,
    OrchestrationDriver,
    OrchestrationRun,
    OrchestrationRunStatus,
    RunStatus,
    StageStatus,
    Ticket,
)
from loregarden.services.runs import run_lease
from loregarden.services.runs.run_lease import (
    AGENT_RUN_LEASE,
    EXTERNAL_HARNESS_LEASE,
    agent_run_lease_expired,
)
from loregarden.services.runs.run_service import (
    settle_expired_agent_runs,
    settle_orphaned_agent_runs,
)
from sqlmodel import Session, select
from tests.external_lease_fixtures import (  # noqa: F401 - fixtures reach pytest by name
    PLAN_LANES,
    PLAN_STAGE,
    check_out,
    go_quiet,
    parallel_ticket_fixture,
    single_ticket_fixture,
    stage_status,
)
from tests.factories import make_ticket, make_workspace

#: Clear of the two-hour lease, and of any plausible slip in it.
WELL_PAST_THE_EXTERNAL_LEASE = EXTERNAL_HARNESS_LEASE + timedelta(minutes=30)
#: Past the 10-minute builtin lease and nowhere near the external one. The whole
#: of 625 lives in this gap: an implementation that merely deleted the exemption
#: and left the lease at ten minutes reaps every external stage in it.
INSIDE_THE_EXTERNAL_LEASE = AGENT_RUN_LEASE + timedelta(minutes=50)

#: D4, verbatim, as the FIRST LINE of a reaped run's stderr. The sentence is
#: copy an operator reads in "What stopped it", so it is pinned character for
#: character rather than by substring: a reworded version is a different
#: explanation and the criterion names this one.
LAPSE_LINE = (
    "Harness stopped reporting. Its lease lapsed after 2h with no run-attributed call; "
    "loregarden ended the run and returned the stage to pending. A harness that comes "
    "back is refused as a late completion."
)


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


def _bare_run(session, *, age, harness=ExternalHarness.CLAUDE_CODE, pid=None):
    """A RUNNING row of the shape the incident had, built without a workflow.

    The predicate reads the row, not the ticket, so the cheap shape is the
    honest one here; the suites that need a real stage to route use
    `external_lease_fixtures`.
    """
    ws = make_workspace(session, slug=f"proj-{harness.value if harness else 'builtin'}")
    ticket = make_ticket(session, workspace_id=ws.id, ticket_id="t-1")
    orch = OrchestrationRun(
        workspace_id=ws.id,
        ticket_id=ticket.id,
        run_code="ORCH-1",
        driver=OrchestrationDriver.EXTERNAL_MCP,
        external_harness=harness,
        status=OrchestrationRunStatus.RUNNING,
    )
    session.add(orch)
    session.commit()
    session.refresh(orch)
    run = AgentRun(
        workspace_id=ws.id,
        ticket_id=ticket.id,
        run_code="RUN-1",
        agent_id="static_qa",
        stage_key="review",
        status=RunStatus.RUNNING,
        started_at=datetime.now(timezone.utc) - age,
        external_harness=harness,
        handoff_pid=pid,
        orchestration_run_id=orch.id,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run, orch


# ---- AC1/AC8: the predicate can now judge the kind --------------------


def test_an_external_run_silent_past_its_lease_is_expired(session):
    """The defect, at the predicate. This assertion used to read `is False`."""
    run, _ = _bare_run(session, age=WELL_PAST_THE_EXTERNAL_LEASE)

    assert agent_run_lease_expired(session, run) is True


def test_an_external_run_inside_its_lease_is_not_expired(session):
    """625, as the mutation it would come back as.

    Deleting the exemption without giving the kind its own two-hour lease leaves
    every external stage judged by a ten-minute clock — which is what failed
    four review runs mid-analysis on 2026-09-01 and discarded verified work.
    A test that only asserted "an old external run is reaped" passes that
    implementation.
    """
    run, _ = _bare_run(session, age=INSIDE_THE_EXTERNAL_LEASE)

    assert agent_run_lease_expired(session, run) is False, (
        "an external run quiet for under the external lease was judged by some other "
        "lease; 625's reap is back"
    )


def test_the_external_lease_is_two_hours_because_the_copy_says_so(session):
    """RA7. D4's sentence hardcodes "after 2h"; the two change together or it lies.

    Nothing else in the design depends on the number, so this is the only place
    the coupling is written down as a check rather than as prose.
    """
    assert EXTERNAL_HARNESS_LEASE == timedelta(hours=2)
    assert "after 2h" in LAPSE_LINE


def test_the_renamed_predicate_asks_what_it_answers(session):
    """C3. `run_has_renewer` said "has a renewer" and meant "is locally supervised".

    Four non-test callers read it for the second meaning, which is why it keeps
    its body and loses its name. The old name must be gone, not aliased: an
    alias is a second answer to the question, and the posture for this work is
    to migrate every caller rather than leave a shim.
    """
    assert hasattr(run_lease, "run_has_local_supervisor")
    assert not hasattr(run_lease, "run_has_renewer"), (
        "the old name is still exported, so a caller can still ask the question the "
        "exemption was written from"
    )


def test_every_run_kind_that_can_be_in_flight_is_judgeable(session):
    """AC8, the class criterion. One test for an enum, not one criterion per value.

    The exemption was inherited by kind: `external_harness is not None` answered
    for every value `ExternalHarness` carries and for every value it gains. A
    harness added later must fail here rather than quietly inherit it, so this
    enumerates the enum itself instead of naming claude_code.
    """
    kinds: list[ExternalHarness | None] = [*ExternalHarness, None]
    unjudged = []
    for kind in kinds:
        lease = EXTERNAL_HARNESS_LEASE if kind is not None else AGENT_RUN_LEASE
        run, _ = _bare_run(session, age=lease + timedelta(minutes=30), harness=kind)
        if agent_run_lease_expired(session, run) is not True:
            unjudged.append(kind.value if kind else "none")

    assert unjudged == [], (
        f"these run kinds are silent past their own lease with no pid recorded and are "
        f"still reported alive: {unjudged}. A kind no predicate can judge reads as "
        "RUNNING forever, which is the state 3507 was filed for."
    )


def test_a_live_recorded_process_still_outranks_the_lease(session):
    """The fail-closed half that survives. Direct evidence beats a clock, both ways."""
    run, _ = _bare_run(session, age=WELL_PAST_THE_EXTERNAL_LEASE, pid=2147483646)

    # A recorded handoff pid that is gone settles it outright, with no waiting —
    # the one arm of this predicate the exemption never covered.
    assert agent_run_lease_expired(session, run) is True


# ---- AC2: the sweep settles it, and says what it judged on ------------


def test_the_sweeper_settles_an_external_run_past_its_lease(session):
    """The sweep, not just the predicate under it.

    Asserting the predicate alone passes an implementation whose sweeper stopped
    consulting it — and this file's previous version asserted the sweep for
    exactly that reason, in the other direction.
    """
    run, _ = _bare_run(session, age=WELL_PAST_THE_EXTERNAL_LEASE)

    reaped = settle_expired_agent_runs(session)

    assert [r.id for r in reaped] == [run.id]
    session.refresh(run)
    assert run.status == RunStatus.FAILED
    assert run.finished_at is not None


def test_the_sweeper_leaves_an_external_run_inside_its_lease_alone(session):
    """The discriminator. Without it "settle everything" passes the test above."""
    run, _ = _bare_run(session, age=INSIDE_THE_EXTERNAL_LEASE)

    assert settle_expired_agent_runs(session) == []

    session.refresh(run)
    assert run.status == RunStatus.RUNNING


def test_a_builtin_run_past_the_lease_is_still_reaped(session):
    """The other discriminator: the builtin kind's own lease did not move."""
    run, _ = _bare_run(session, age=AGENT_RUN_LEASE + timedelta(minutes=15), harness=None)

    reaped = settle_expired_agent_runs(session)

    assert [r.id for r in reaped] == [run.id]


# ---- AC7: what the reaped row says ------------------------------------


def test_the_reaped_run_carries_the_settlement_line_first(session):
    """AC7. The first line is the explanation; the block behind it is the diagnosis.

    625 AC3 put the diagnostic block there after three wrong diagnoses came from
    a row that stated a verdict and nothing it judged on. Dropping those lines to
    make a 200-character copy measurement true would re-open that defect, so both
    are asserted here and the order between them is the assertion.
    """
    run, _ = _bare_run(session, age=WELL_PAST_THE_EXTERNAL_LEASE)

    settle_expired_agent_runs(session)

    session.refresh(run)
    stderr = run.stderr or ""
    assert stderr.splitlines()[0] == LAPSE_LINE, (
        "the first line of a reaped external run's stderr is the sentence an operator "
        f"reads in 'What stopped it', and it is not this one: {stderr.splitlines()[:1]}"
    )
    for field in ("last renewed:", "lease:", "external_harness:", "handoff_pid:"):
        assert field in stderr, f"625 AC3's diagnostic block lost {field!r}: {stderr!r}"
    assert f"external_harness: {ExternalHarness.CLAUDE_CODE.value}" in stderr


def test_a_builtin_reap_does_not_borrow_the_harness_sentence(session):
    """The two reasons stay tellable apart in the row.

    One message for both kinds would pass every assertion above and tell an
    operator reading a reaped builtin run that a harness stopped reporting.
    """
    run, _ = _bare_run(session, age=AGENT_RUN_LEASE + timedelta(minutes=15), harness=None)

    settle_expired_agent_runs(session)

    session.refresh(run)
    assert LAPSE_LINE not in (run.stderr or "")
    assert "external_harness: none" in (run.stderr or "")


def test_the_reap_writes_no_block_and_no_approval(session):
    """AC7's second half: D5/D6. A card for a condition the sweep just handled.

    A notification is the inverse of this fix — the whole point is that nobody is
    paged for a slot that came back by itself — so the absence is asserted rather
    than left to the fact that nothing in the diff adds one.
    """
    run, _ = _bare_run(session, age=WELL_PAST_THE_EXTERNAL_LEASE)

    settle_expired_agent_runs(session)

    ticket = session.get(Ticket, run.ticket_id)
    assert ticket is not None
    assert not (ticket.blocking_issues or "").strip(), (
        f"the reap blocked the ticket: {ticket.blocking_issues!r}"
    )
    approvals = session.exec(select(Approval).where(Approval.run_id == run.id)).all()
    assert list(approvals) == [], "the reap asked a person for something"


def test_settling_orphaned_residue_does_not_take_a_stage_verdict(session):
    """625 AC2, on the other path that reaps an external run.

    `settle_orphaned_agent_runs` answers a different question — the parent is
    already terminal — and this ticket changes only its docstring's claim about
    the exemption. Its message must stay its own, so the two reasons are still
    tellable apart from the row.
    """
    run, orch = _bare_run(session, age=WELL_PAST_THE_EXTERNAL_LEASE)
    orch.status = OrchestrationRunStatus.FAILED
    session.add(orch)
    session.commit()

    settled = settle_orphaned_agent_runs(session)

    assert [r.id for r in settled] == [run.id]
    session.refresh(run)
    assert run.status == RunStatus.FAILED
    assert LAPSE_LINE not in (run.stderr or "")
    assert "lease expired" not in (run.stderr or "").lower(), run.stderr


# ---- AC2: a parallel member settles without routing the stage ---------


@pytest.mark.slow(
    reason=(
        "checking a parallel stage out renders one stage prompt per member against a "
        "real worktree, which is seconds the protocol itself costs; the three "
        "assertions share the one checkout rather than paying for three"
    )
)
def test_a_parallel_stage_settles_member_by_member(db_session: Session, parallel_ticket: Ticket):
    """The plan's trap 3, and the single worst outcome this change can have.

    `complete_run(advance_workflow=True)` on one member routes the whole stage off
    one lane's verdict, resetting its siblings' committed work. The shared
    settlement core carries `advance_workflow=not parallel` already; a copied
    branch in the sweep is what loses it, and a single-member test passes that
    copy.

    Three assertions, in the order a member-by-member settle makes them true:
    the lapsed member is settled, its live sibling is not touched, and the stage
    reconciles only once the last member has gone. The third is what stops "never
    route the stage from a member" being satisfied by never routing it at all —
    which strands the stage RUNNING with every member terminal, the shape 3507 is
    about one level up.
    """
    _, runs = check_out(db_session, parallel_ticket, stage_key=PLAN_STAGE)
    assert len(runs) == len(PLAN_LANES)
    lapsed, sibling = runs
    go_quiet(db_session, lapsed, ago=WELL_PAST_THE_EXTERNAL_LEASE)

    reaped = settle_expired_agent_runs(db_session)

    assert [r.id for r in reaped] == [lapsed.id]
    db_session.refresh(sibling)
    assert sibling.status == RunStatus.RUNNING, (
        "the sibling member was settled with the lapsed one; it had not gone quiet"
    )
    db_session.refresh(parallel_ticket)
    assert stage_status(db_session, parallel_ticket, PLAN_STAGE) == StageStatus.RUNNING, (
        "one member's lapse routed the stage while its sibling was still working"
    )
    assert parallel_ticket.workflow_stage_key == PLAN_STAGE

    # The last member goes quiet too: now the stage has nothing outstanding.
    go_quiet(db_session, sibling, ago=WELL_PAST_THE_EXTERNAL_LEASE)

    assert [r.id for r in settle_expired_agent_runs(db_session)] == [sibling.id]
    db_session.refresh(parallel_ticket)
    assert stage_status(db_session, parallel_ticket, PLAN_STAGE) != StageStatus.RUNNING, (
        "every member is terminal and the stage still reads running"
    )


def test_the_settlement_is_one_function_and_not_a_copied_branch(session):
    """AC2 names an extracted function, which no behavioural test can see.

    The behavioural equivalence between the three callers is asserted in
    `test_external_harness_cancel_settles.py`; what that cannot distinguish is
    a faithful copy from a shared call, and a copy is only wrong later. This
    reads the source rather than the behaviour, and says so.
    """
    # OWN_CHECKOUT_ROOT, not REPO_ROOT: the files asserted on are this branch's
    # own source, and REPO_ROOT follows `LOREGARDEN_REPO_ROOT` — which the stage
    # gate inherits pointing at the primary checkout, where this branch's new
    # `external_lease.py` does not exist yet. See `tests/repo_paths.py`.
    from tests.repo_paths import OWN_CHECKOUT_ROOT

    services = OWN_CHECKOUT_ROOT / "server" / "loregarden" / "services"
    callers = {
        "external_harness.py": services / "external_harness.py",
        "runs/run_service.py": services / "runs" / "run_service.py",
        "runs/run_cancellation.py": services / "runs" / "run_cancellation.py",
    }
    core = services / "runs" / "external_lease.py"
    assert core.exists(), (
        "the shared settlement core named by AC2 does not exist at services/runs/external_lease.py"
    )
    missing = [
        name for name, path in callers.items() if "settle_external_run" not in path.read_text()
    ]
    assert missing == [], (
        f"these settle an external-harness run without going through the shared core: "
        f"{missing}; 'exactly as a hand finish does' is then true only until one of them "
        "next changes"
    )
