"""What renews an external-harness run's lease, and what must not (3507 AC1).

A lease nobody advances reaps every long stage, so the renewal is not a second
criterion — it is half of the same one. The three discriminators are measured
facts rather than design taste:

- **Run-attributed renews.** Over 446 settled external-harness runs, a stage
  produces 0 to 5 run-attributed MCP calls. That is sparse, which is why the
  lease is two hours and why the choke point is every tool rather than the two
  stage-boundary ones: `attach_artifact`, `attach_evidence`,
  `append_checkpoint` and `write_handoff` are what make the signal exist at all.
- **Session-attributed must not.** MCP session `mcp-session:7ec0f9f2` kept
  calling for fourteen hours after it abandoned the stage that held slot 1. A
  session-keyed lease never lapses, so a call naming no run stamps nothing.
- **Nothing else.** Not a pid, not worktree activity. PR #159 was closed for
  inferring liveness from observed activity; `run_lease.py`'s own header records
  it, and AC1 forbids the class rather than the instance.

Every test here drives `mcp.tools.execute_tool`, the real dispatch, rather than
the renewal helper: the criterion is about which calls renew, and a test that
called the helper directly would assert only that the helper works.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import AgentRun, ExternalHarness, RunStatus, Ticket
from loregarden.services.runs.run_lease import (
    EXTERNAL_HARNESS_LEASE,
    agent_run_lease_expired,
)
from sqlmodel import Session
from tests.external_lease_fixtures import (  # noqa: F401 - fixtures reach pytest by name
    check_out,
    go_quiet,
    single_ticket_fixture,
)

#: Quiet long enough that the sweep would take it on the next pass. Every test
#: here starts from a run that is already reapable, so "renewed" and "not
#: renewed" are distinguishable by the predicate and not only by a timestamp.
LAPSED = EXTERNAL_HARNESS_LEASE + timedelta(minutes=30)


@pytest.fixture(name="lapsed_run")
def lapsed_run_fixture(db_session: Session, single_ticket: Ticket) -> AgentRun:
    """A checked-out external run that has been silent past its lease."""
    _, runs = check_out(db_session, single_ticket)
    return go_quiet(db_session, runs[0], ago=LAPSED)


def _attach(session: Session, run_ref: str) -> dict:
    """An ordinary run-scoped call: the harness attaching an artifact mid-stage."""
    return json.loads(
        execute_tool(
            session,
            "loregarden_attach_artifact",
            {"run_id": run_ref, "kind": "log", "title": "mid-stage"},
        )
    )


def test_a_run_attributed_call_advances_the_lease(db_session: Session, lapsed_run: AgentRun):
    """AC1's first clause. The harness talking about this run is the signal."""
    assert agent_run_lease_expired(db_session, lapsed_run) is True, "fixture is not yet reapable"

    _attach(db_session, lapsed_run.run_code)

    db_session.refresh(lapsed_run)
    assert lapsed_run.last_seen_at is not None, (
        "a call the harness made naming this run left no stamp, so the lease it is "
        "supposed to renew can only ever lapse"
    )
    assert agent_run_lease_expired(db_session, lapsed_run) is False


def test_the_renewal_reaches_tools_that_are_not_stage_boundaries(
    db_session: Session, lapsed_run: AgentRun
):
    """A4. Renewing only on begin/finish is renewing on nothing.

    A stage's boundaries are one call each at its ends; the whole measured
    signal in between is artifacts, evidence, checkpoints and the handoff. A
    choke point placed at `begin_external_stage`/`finish_external_stage` passes
    the test above (it stamps at checkout) and renews nothing during a stage.
    Evidence rather than an artifact, so the two tests cannot both be satisfied
    by one tool's own handler having learnt to stamp.
    """
    execute_tool(
        db_session,
        "loregarden_attach_evidence",
        {
            "run_id": lapsed_run.run_code,
            "kind": "test",
            "evidence_kind": "test_red_green",
            "title": "mid-stage evidence",
        },
    )

    db_session.refresh(lapsed_run)
    assert agent_run_lease_expired(db_session, lapsed_run) is False, (
        "an ordinary mid-stage tool call did not renew the lease; the choke point is "
        "narrower than the dispatch"
    )


def test_a_call_naming_no_run_stamps_nothing(db_session: Session, lapsed_run: AgentRun):
    """AC1's second clause, and C5. The session is not the run.

    This is the same MCP session the harness renews from: it reads a ticket
    without naming a run, which is exactly what kept calling for fourteen hours
    after the stage was abandoned. A lease keyed on the session never lapses,
    so this call must leave the row as it found it.
    """
    before = lapsed_run.last_seen_at

    execute_tool(
        db_session,
        "loregarden_get_ticket",
        {"ticket_id": lapsed_run.ticket_id, "workspace_slug": "loregarden"},
    )

    db_session.refresh(lapsed_run)
    assert lapsed_run.last_seen_at == before
    assert agent_run_lease_expired(db_session, lapsed_run) is True, (
        "a call that named no run renewed the lease anyway, so the harness's session "
        "is vouching for a stage nobody is working on"
    )


def test_a_call_naming_a_settled_run_stamps_nothing(db_session: Session, lapsed_run: AgentRun):
    """AC1's third clause, first half, and RA5.

    A late call about a run that is already terminal must not write a liveness
    stamp onto it: the row is evidence an operator and the orchestration lease
    both read, and reviving it is how a reaped run starts vouching for its own
    orchestration again.
    """
    lapsed_run.status = RunStatus.FAILED
    db_session.add(lapsed_run)
    db_session.commit()
    before = lapsed_run.last_seen_at

    _attach(db_session, lapsed_run.run_code)

    db_session.refresh(lapsed_run)
    assert lapsed_run.last_seen_at == before, (
        "a settled run was stamped as alive by a call that arrived after it ended"
    )


def test_a_call_naming_a_non_external_run_stamps_nothing(
    db_session: Session, single_ticket: Ticket
):
    """AC1's third clause, second half. The lease belongs to the kind that has no other.

    A supervised run's liveness is its supervising thread, renewed every 120
    seconds by `supervised`. Stamping it from a tool call means an agent that
    keeps talking renews a run whose thread has died — the activity inference
    PR #159 was closed for, re-entering through the tool path.
    """
    from tests.factories import make_agent_run

    run = make_agent_run(
        db_session,
        workspace_id=single_ticket.workspace_id,
        ticket_id=single_ticket.id,
        run_code="run_builtin1",
        stage_key="plan",
        skill_name="",
        status="running",
        command="",
        stdout="",
        stderr="",
    )
    assert run.external_harness is None
    before = run.last_seen_at

    _attach(db_session, run.run_code)

    db_session.refresh(run)
    assert run.last_seen_at == before, (
        "a builtin run's lease was renewed by a tool call rather than by the thread supervising it"
    )


def test_a_harness_still_working_is_never_reaped(db_session: Session, lapsed_run: AgentRun):
    """RA1's mitigation, end to end: renewal and sweep in the same test.

    The predicate and the sweep are separate code, and a renewal the sweep does
    not consult protects nothing. 0.9% of external runs ran past two hours with
    no run-attributed call at all; a run that makes one must not be among them.
    """
    from loregarden.services.runs.run_service import settle_expired_agent_runs

    _attach(db_session, lapsed_run.run_code)

    assert settle_expired_agent_runs(db_session) == []
    db_session.refresh(lapsed_run)
    assert lapsed_run.status == RunStatus.RUNNING


def test_renewal_does_not_resurrect_the_orchestration_of_a_reaped_run(
    db_session: Session, single_ticket: Ticket
):
    """RA5, at the layer it actually bites.

    The renewal must stamp the run, not the orchestration lease behind it. A
    helper that also called `touch_lease` would re-arm the lane for a further
    ORCHESTRATION_LEASE on every call — which is the measured 26-minute residual
    hold of 2026-12-24, arriving through the renewal path instead of the
    settlement one.
    """
    orch_run, runs = check_out(db_session, single_ticket, harness=ExternalHarness.CODEX)
    run = go_quiet(db_session, runs[0], ago=LAPSED)
    db_session.refresh(orch_run)
    before = orch_run.last_seen_at

    _attach(db_session, run.run_code)

    db_session.refresh(orch_run)
    assert orch_run.last_seen_at == before, (
        "a run-scoped renewal also stamped the orchestration lease; the two leases "
        "answer different questions and one call must not answer both"
    )


# ---- where in dispatch the renewal sits --------------------------------


def test_a_tool_that_refuses_still_counts_as_the_harness_reporting(
    db_session: Session, lapsed_run: AgentRun
):
    """The renewal is above the handler, not after it.

    Mutation killer: moving the renewal below the handler, or into a success
    path, passes every test above and narrows the measured signal to calls that
    succeeded. A harness arguing with a tool is a harness reporting on its run —
    over 446 settled runs the whole signal is 0 to 5 calls, so losing the
    refused ones is losing a share of a signal that is already sparse.
    """
    with pytest.raises(Exception) as refused:
        execute_tool(
            db_session,
            "loregarden_attach_artifact",
            {
                "run_id": lapsed_run.run_code,
                "kind": "log",
                "title": "mid-stage",
                "content_json": "[]",
            },
        )

    db_session.refresh(lapsed_run)
    assert agent_run_lease_expired(db_session, lapsed_run) is False, (
        f"a call the tool itself refused ({refused.value}) left the lease unrenewed, so the "
        "renewal sits below the handler rather than above it"
    )


def test_a_call_too_malformed_to_dispatch_stamps_nothing(db_session: Session, lapsed_run: AgentRun):
    """The honest boundary of the clause above, measured rather than assumed.

    `normalize_tool_arguments` runs one line before the renewal, so a call that
    cannot even be normalised into something resolvable never reaches it. That
    is the right place for the line — normalisation is what turns a `run_id`
    into a run — but it makes "a tool that refuses still counts" narrower than
    it reads, and the narrowing is pinned here so the pair cannot be collapsed
    by moving the renewal to the top of the function.
    """
    before = lapsed_run.last_seen_at

    with pytest.raises(Exception):
        execute_tool(
            db_session,
            "loregarden_attach_artifact",
            {"run_id": lapsed_run.run_code, "title": "no kind at all"},
        )

    db_session.refresh(lapsed_run)
    assert lapsed_run.last_seen_at == before, (
        "a call rejected during argument normalisation renewed the lease; the renewal has "
        "moved above the normalisation that makes a run_id resolvable"
    )
