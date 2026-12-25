"""Who may renew an external-harness run's lease (3507 AC9).

AC1 put the renewal at `mcp.tools.execute_tool`, above every policy gate in
dispatch, and keyed it on the `run_id` *argument* alone. The argument is the
caller's own word: any local MCP caller — a pipeline agent loregarden
dispatched included — can name a foreign external-harness run and hold its lane
open indefinitely. That is the stranded-lane condition this ticket exists to
end, reachable again through the write that ended it (lg-carry-product-3520).

AC9's condition is *not* "arguments are untrusted". It is the distinction
`run_resolution.attributed_agent_run_id` already draws: a call that carries a
**server-issued transport run id** (the `X-Loregarden-Run` header on the HTTP
endpoint, `LOREGARDEN_MCP_RUN_ID` on the stdio server — attached only by
loregarden's own CLI invocation builders) is a call from a run loregarden
dispatched, and such a call may renew only that run. A call carrying none —
every external-harness call, whose MCP config has no such header — renews as
before, which is the whole of AC1's measured 0-5 calls per stage.

So the condition is **"no transport run OR it names this run"**, not "no
transport run" (RA10): if a harness transport ever starts sending the header,
its calls must keep renewing the run they name, and stop renewing any other.

Every test drives the real dispatch with the real `run_id` parameter the two
transports fill in, rather than the renewal helper: the criterion is about
which *calls* renew.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import (
    AgentRun,
    ExternalHarness,
    RunStatus,
    Ticket,
    WorkItemType,
)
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

#: Quiet far enough past the lease that "renewed" and "not renewed" are
#: distinguishable by the predicate and not only by a timestamp.
LAPSED = EXTERNAL_HARNESS_LEASE + timedelta(minutes=30)


@pytest.fixture(name="lapsed_run")
def lapsed_run_fixture(db_session: Session, single_ticket: Ticket) -> AgentRun:
    """A checked-out external-harness run that has been silent past its lease."""
    _, runs = check_out(db_session, single_ticket)
    return go_quiet(db_session, runs[0], ago=LAPSED)


@pytest.fixture(name="dispatched_run")
def dispatched_run_fixture(db_session: Session, single_ticket: Ticket) -> AgentRun:
    """A run loregarden dispatched itself: the foreign caller in these tests.

    Not external-harness, and supervised — which is exactly the kind whose
    `tools/call` carries a transport run id, because `cli_adapters` wrote that
    header into its own `--mcp-config`.
    """
    run = AgentRun(
        run_code="run_foreign",
        ticket_id=single_ticket.id,
        workspace_id=single_ticket.workspace_id,
        agent_id="backend_implementer",
        status=RunStatus.RUNNING,
    )
    run.started_at = datetime.now(timezone.utc) - timedelta(minutes=2)
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    return run


def _attach(session: Session, named_run: str, *, transport_run: str = "") -> dict:
    """An ordinary run-scoped call, as a caller with (or without) a run of its own.

    `transport_run` is `execute_tool`'s `run_id` parameter: what `api/mcp.py`
    fills from `X-Loregarden-Run` and `cli/mcp_server.py` from
    `LOREGARDEN_MCP_RUN_ID`. Empty is what a harness sends, because nothing
    gives a harness that header.
    """
    return json.loads(
        execute_tool(
            session,
            "loregarden_attach_artifact",
            {"run_id": named_run, "kind": "log", "title": "mid-stage"},
            run_id=transport_run,
        )
    )


# ---- the signal AC1 measured, which AC9 must leave alone ----------------


def test_a_call_carrying_no_transport_run_still_renews(db_session: Session, lapsed_run: AgentRun):
    """AC9's second limb. The harness carries no header, and must keep renewing.

    This is the whole of AC1's measured signal, so a guard written as "an
    argument is never trusted" fails here rather than quietly reaping every
    external stage on its two-hour mark.
    """
    assert agent_run_lease_expired(db_session, lapsed_run) is True, "fixture is not yet reapable"

    _attach(db_session, lapsed_run.run_code)

    db_session.refresh(lapsed_run)
    assert lapsed_run.last_seen_at is not None
    assert agent_run_lease_expired(db_session, lapsed_run) is False, (
        "a harness call carrying no transport run id stopped renewing, so AC1's only "
        "measured signal is gone and every external stage is reaped at two hours"
    )


def test_a_caller_naming_its_own_run_renews_it(db_session: Session, lapsed_run: AgentRun):
    """AC9's first limb, positive half, and RA10's reason for the OR.

    A transport that one day *does* send the header for a harness must keep
    renewing the run it names. Written against the external run itself so the
    condition cannot be satisfied by "refuse every call that carries a transport
    run", which passes the negative tests below and breaks this one.
    """
    _attach(db_session, lapsed_run.run_code, transport_run=lapsed_run.run_code)

    db_session.refresh(lapsed_run)
    assert agent_run_lease_expired(db_session, lapsed_run) is False, (
        "a call that carried a transport run id naming this very run did not renew it; "
        "the condition is 'no transport run OR it names this run', not 'no transport run'"
    )


# ---- the defect AC9 names ----------------------------------------------


def test_a_dispatched_run_cannot_renew_a_foreign_external_lane(
    db_session: Session, lapsed_run: AgentRun, dispatched_run: AgentRun
):
    """AC9's first limb. The defect itself: a foreign caller holding a lane.

    A pipeline agent loregarden dispatched makes an ordinary run-scoped call
    naming someone else's abandoned external-harness run. Before AC9 that call
    stamps `last_seen_at`, and the lane behind it is held for another two hours
    — per call, forever.
    """
    before = lapsed_run.last_seen_at

    _attach(db_session, lapsed_run.run_code, transport_run=dispatched_run.run_code)

    db_session.refresh(lapsed_run)
    assert lapsed_run.last_seen_at == before, (
        "a call from another run renewed this external-harness run's lease, so any "
        "local caller can hold a foreign lane open by naming its run id"
    )
    assert agent_run_lease_expired(db_session, lapsed_run) is True


def test_the_foreign_caller_renews_nothing_at_all(
    db_session: Session, lapsed_run: AgentRun, dispatched_run: AgentRun
):
    """Mutation killer: refusing the named run by renewing the *caller* instead.

    A guard written as "renew whichever run the transport names" passes the test
    above and re-enters AC1's third negative — a supervised run's liveness is its
    supervising thread (renewed every 120s by `supervised`), and stamping it from
    a tool call is the activity inference PR #159 was closed for.
    """
    before = dispatched_run.last_seen_at

    _attach(db_session, lapsed_run.run_code, transport_run=dispatched_run.run_code)

    db_session.refresh(dispatched_run)
    assert dispatched_run.last_seen_at == before, (
        "the refused renewal was redirected onto the calling run, which is a "
        "supervised kind whose lease AC1 forbids stamping from a tool call"
    )


def test_one_external_run_cannot_renew_another(db_session: Session, lapsed_run: AgentRun):
    """Mutation killer: keying the refusal on the *kind* of the calling run.

    "Refuse when the caller is a loregarden-dispatched run" passes every test
    above and still lets one harness hold another harness's lane. The
    discriminator is ownership — does the call name its own run — not kind.

    The second harness gets its own ticket: a second orchestration on one ticket
    is refused (`OrchestrationAlreadyRunning`), and rightly.
    """
    from loregarden.services.tickets.ticket_service import TicketService

    other_ticket = TicketService(db_session).create_ticket(
        workspace_slug="loregarden",
        title="Another harness, another terminal",
        work_item_type=WorkItemType.MILESTONE,
    )
    _, runs = check_out(db_session, other_ticket, harness=ExternalHarness.CURSOR)
    other = runs[0]
    before = lapsed_run.last_seen_at

    _attach(db_session, lapsed_run.run_code, transport_run=other.run_code)

    db_session.refresh(lapsed_run)
    assert lapsed_run.last_seen_at == before, (
        "a call carrying one external-harness run's transport id renewed a different "
        "external-harness run; the refusal is keyed on the caller's kind, not on whether "
        "the call names its own run"
    )


def test_ownership_is_judged_by_the_run_and_not_by_the_spelling_of_its_id(
    db_session: Session, lapsed_run: AgentRun
):
    """Mutation killer: a raw string comparison of two references to one run.

    `transport_run != arguments['run_id']` is the cheapest condition that passes
    every test above, and it refuses a call that names its own run by a different
    reference — the UUID in the header, the `run_...` code in the argument, which
    is exactly the pair the two transports produce (`api/mcp.py` is handed the
    header verbatim; an agent writes the code it was told). Both sides must be
    resolved before they are compared.
    """
    _attach(db_session, lapsed_run.run_code, transport_run=lapsed_run.id)

    db_session.refresh(lapsed_run)
    assert agent_run_lease_expired(db_session, lapsed_run) is False, (
        "a call naming its own run by run_code while its transport header carried the "
        "same run's UUID was refused; the two references were string-compared instead "
        "of resolved"
    )


def test_a_transport_run_that_does_not_resolve_renews_nothing(
    db_session: Session, lapsed_run: AgentRun
):
    """Boundary: a transport run id present but unresolvable fails closed.

    "No transport run" means the header was absent, not that it was unusable. A
    condition written as "resolve the transport run; if that fails, treat the
    call as header-less" hands the whole defect back to any caller willing to
    send a garbage header.
    """
    before = lapsed_run.last_seen_at

    _attach(db_session, lapsed_run.run_code, transport_run="run_does_not_exist")

    db_session.refresh(lapsed_run)
    assert lapsed_run.last_seen_at == before, (
        "an unresolvable transport run id was treated as no transport run id, so the "
        "ownership check is bypassed by sending a header that names nothing"
    )


def test_a_whitespace_transport_run_is_no_transport_run(db_session: Session, lapsed_run: AgentRun):
    """Boundary, the other way: a blank header is an absent header.

    `api/mcp.py` reads the header into a string; a proxy that sends
    `X-Loregarden-Run:` with nothing after it must not stop a harness renewing.
    Paired with the test above so the two boundaries cannot both be satisfied by
    one careless `strip()`-less truthiness check.
    """
    _attach(db_session, lapsed_run.run_code, transport_run="   ")

    db_session.refresh(lapsed_run)
    assert agent_run_lease_expired(db_session, lapsed_run) is False, (
        "a blank transport run id was treated as a caller claiming a run, so a harness "
        "behind a proxy that sets the header empty can never renew"
    )


def test_the_refusal_does_not_disturb_the_tool_it_sits_above(
    db_session: Session, lapsed_run: AgentRun, dispatched_run: AgentRun
):
    """The renewal is a sibling write, not a gate (RA2, and the a9 debt in scope).

    AC9 is ownership of the *lease*, not a policy boundary for the tool: the
    foreign call is still answered. A guard that refuses the call instead of the
    renewal would read as a fix for the orchestrated-tool gap this ticket
    explicitly stands outside of.
    """
    reply = _attach(db_session, lapsed_run.run_code, transport_run=dispatched_run.run_code)

    assert reply.get("artifact_id"), (
        f"the tool call itself was refused rather than only its lease renewal: {reply}"
    )
