"""What the settling stage re-settles after a scope amend: the new criteria, not all of them.

An amend adds a criterion and reopens every stage after spec
(`scope_round._reopen_after_spec`). The settlements already recorded stay valid:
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

from loregarden.models.domain import AgentRun, FindingDecision, RunStatus, Ticket, TicketDiscovery
from loregarden.services.acceptance_criteria import load_criteria
from loregarden.services.criterion_gate_stages import settler_of
from loregarden.services.criterion_ledger import unsettled
from loregarden.services.workflow_service import resolve_ticket_stages
from sqlmodel import Session, col, select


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


def amend_brief(session: Session, ticket: Ticket, stage_key: str, *, before: datetime) -> str:
    """The brief for ``stage_key``'s run starting at ``before``, or "" when it is not one.

    Only for the stage that settles criteria, only when it has passed before, and
    only when an amend was decided since that pass. Its first pass, and a rework
    round with no amend, settle as they always have.
    """
    _, stages = resolve_ticket_stages(session, ticket)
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
