"""A ticket's own scope, split off by the role that writes it, is its parent's work.

A ticket holds at most 12 criteria (`MAX_ACCEPTANCE_CRITERIA`), and the cap's
refusal tells a stage to file the overflow as a sibling. The roles that write a
ticket's scope did: of the findings filed by 2026-12-17, 27 were pieces of
their source's own scope (overflow past the cap, or a ticket "too broad for one
implement pass" split at triage). Each became a finding, spec deferred it, and
the source closed without it: almost none of them ever ran. A deferred finding
is no ticket's work (`discovered_work.held_out_ids`), and follow_up, the
decision that would hold the parent open, is refused under a parent that states
no criteria, which was true for half their sources.

So a scope-writing role files a piece with ``split_from_scope`` saying which of
the source's scope it carries, and the piece is decided follow_up as it is
filed: the parent waits for it, because the source's own scope is what it is
needed for. Being decided, it is out of every run's reach: only an operator can
re-decide it (`decide_finding` with ``revise``), with a reason.
"""

from __future__ import annotations

from loregarden.agents.registry import SPEC_AGENT_ID
from loregarden.models.domain import AgentRun, FindingDecision, Ticket, TicketDiscovery, utcnow
from sqlmodel import Session

#: The roles that write a ticket's scope, before its work starts. A reviewer's
#: finding is a claim about the work, not a piece of the scope, so it is not here.
SCOPE_WRITING_AGENTS = frozenset({"ticket_scoper", "planner", SPEC_AGENT_ID, "ui-design-decision"})


def check_split(session: Session, run: AgentRun, scope: str) -> str:
    """The scope a split carries, or ``""`` for no split. Raises ValueError when refused."""
    scope = scope.strip()
    if not scope:
        return ""
    source = session.get(Ticket, run.ticket_id)
    held = source.external_id if source else "the ticket you are on"
    if run.agent_id not in SCOPE_WRITING_AGENTS:
        raise ValueError(
            f"split_from_scope is for the roles that write {held}'s scope "
            f"({', '.join(sorted(SCOPE_WRITING_AGENTS))}); this run is {run.agent_id}. File "
            "what you found without it: it is a finding, and the spec decides it."
        )
    if source is None or source.parent_ticket_id is None:
        raise ValueError(
            f"{held} has no parent to wait for a piece of its scope. Keep the scope on "
            f"{held}, or file the piece without split_from_scope."
        )
    return scope


def decide_split(row: TicketDiscovery, run: AgentRun, scope: str, source_ref: str) -> None:
    """Decide a split piece follow_up on its discovery row, as it is filed."""
    row.split_scope = scope
    row.decision = FindingDecision.FOLLOW_UP
    row.decided_at = utcnow()
    row.decided_by = f"run:{run.id}"
    row.decision_reason = (
        f"Split from {source_ref}'s own scope when filed: {scope}. Its parent waits for it, "
        "as for the source."
    )
