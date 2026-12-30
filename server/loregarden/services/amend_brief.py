"""What a reopened stage is told after a scope amend: the new criteria, not all of them.

An amend adds a criterion and reopens the implementing stage and all after it
(`scope_round._reopen_for_amend`). Test design is not reopened, so the
implementing stage is told which criteria have no designed test and to write
each one's test first (`_implement_brief`).

The settling stage is told which are left to settle. The settlements already recorded stay valid:
the ledger keys them by criterion text, and the amend changes no existing text.
The verifier was told to settle every criterion all the same, and did. After the
last amend on the 34 tickets amended in the 30 days to 2026-12-16, which added 45
criteria, 322 of their 418 settlements were rewritten.

So the settling stage's prompt, on its first turn after an amend, names only the
criteria nobody has settled. The others need no re-deriving here: the check
before the gate (`criterion_check`) reruns each one's pinned tests at HEAD and
checks its evidence's commit, and sends any that no longer hold back to this
stage by name. That check is the safety net for code the rework changed.
"""

from __future__ import annotations

from datetime import datetime

from loregarden.models.domain import (
    AgentRun,
    FindingDecision,
    RunStatus,
    Ticket,
    TicketDiscovery,
    WorkflowStageDef,
)
from loregarden.services.acceptance_criteria import load_criteria
from loregarden.services.criterion_gate_stages import settler_of
from loregarden.services.criterion_ledger import unsettled
from loregarden.services.scope_round import implementing_stage
from loregarden.services.spec_snapshot import recorded_spec
from loregarden.services.workflow_service import resolve_ticket_stages
from sqlmodel import Session, col, select

TEST_DESIGNER = "test_designer"


def _last_pass(
    session: Session, ticket: Ticket, stage_key: str, before: datetime
) -> AgentRun | None:
    return session.exec(
        select(AgentRun)
        .where(
            AgentRun.ticket_id == ticket.id,
            AgentRun.stage_key == stage_key,
            col(AgentRun.status) == RunStatus.SUCCEEDED,
            col(AgentRun.created_at) < before,
        )
        .order_by(col(AgentRun.created_at).desc())
    ).first()


def _amended_since(session: Session, ticket: Ticket, since: datetime) -> int:
    return len(
        session.exec(
            select(TicketDiscovery.id).where(
                TicketDiscovery.source_ticket_id == ticket.id,
                TicketDiscovery.decision == FindingDecision.AMEND,
                col(TicketDiscovery.decided_at) > since,
            )
        ).all()
    )


def _implement_brief(
    session: Session,
    ticket: Ticket,
    stages: list[WorkflowStageDef],
    implementing: WorkflowStageDef,
    before: datetime,
) -> str:
    """The criteria amended in since the tests were designed, which may have no test.

    "" when no test-design run passed (that stage is still to come, or the workflow
    has none), or when nothing was amended since. The criteria are the ones that
    run was not given; a run with no recorded spec leaves the unsettled ones.
    """
    designing = next(
        (s for s in stages if s.agent_id == TEST_DESIGNER and s.order < implementing.order), None
    )
    designed = _last_pass(session, ticket, designing.key, before) if designing else None
    if designed is None or designed.created_at is None:
        return ""
    amends = _amended_since(session, ticket, designed.created_at)
    if not amends:
        return ""
    given = recorded_spec(designed)
    untested = (
        [c for c in load_criteria(ticket.acceptance_criteria_json) if c not in given.criteria]
        if given
        else unsettled(session, ticket)
    )
    if not untested:
        return ""
    listed = "\n".join(f"- {c}" for c in untested)
    return (
        f"Since the tests were designed (run {designed.run_code}), {amends} scope finding(s) were "
        f"amended into {ticket.external_id} as criteria. Test design does not run again, so these "
        f"may have no test:\n\n{listed}\n\n"
        "For each one no test covers yet, write its test before the code and watch it fail for the "
        "reason the criterion gives. Test the whole class the criterion names, not only the case "
        "that was reported. Leave the tests of the other criteria as they are, and name the new "
        "tests in your report."
    )


def amend_brief(session: Session, ticket: Ticket, stage_key: str, *, before: datetime) -> str:
    """The brief for ``stage_key``'s run starting at ``before``, or "" when it is not one.

    For the stage that implements, see `_implement_brief`. Otherwise only for the
    stage that settles criteria, only when it has passed before, and
    only when an amend was decided since that pass. Its first pass, and a rework
    round with no amend, settle as they always have.
    """
    _, stages = resolve_ticket_stages(session, ticket)
    implementing = implementing_stage(stages)
    if implementing is not None and implementing.key == stage_key:
        return _implement_brief(session, ticket, stages, implementing, before)
    settler = settler_of(stages)
    if settler is None or settler.key != stage_key:
        return ""
    last = _last_pass(session, ticket, stage_key, before)
    if last is None or last.created_at is None:
        return ""
    amends = _amended_since(session, ticket, last.created_at)
    if not amends:
        return ""
    open_criteria = unsettled(session, ticket)
    standing = len(load_criteria(ticket.acceptance_criteria_json)) - len(open_criteria)
    head = (
        f"Since '{stage_key}' last passed (run {last.run_code}), {amends} scope finding(s) were "
        f"amended into {ticket.external_id} as criteria."
    )
    keep = (
        f"The other {standing} criteria stay settled: do not settle them again. The check before "
        "the gate reruns each one's pinned tests at HEAD and checks its evidence, and sends any "
        "that no longer hold back to this stage by name."
    )
    if not open_criteria:
        return f"{head} Every criterion is already settled. {keep}"
    listed = "\n".join(f"- {c}" for c in open_criteria)
    return f"{head} Settle only these, by their exact text:\n\n{listed}\n\n{keep}"
