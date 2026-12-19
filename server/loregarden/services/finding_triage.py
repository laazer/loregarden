"""A finding nobody saw live is held for a person, not filed into its source's milestone.

The fix-churn audit of lg-carry-product-817 (2026-12-18, the "Fix-churn audit"
finding document on that milestone) measured the generator: 62 of its 169
children were filed by runs of other 817 children, two generations deep, and
35% of those closed won't-do (22 of 62) against 7% of the rest. Most were
latent cases a reviewer reasoned out of code, with no row in the bad state.
Filed beside its source (`agent_ticket_filing.place_finding`), each became a
child of the milestone under review, which therefore never closed, and its
integration branch kept re-landing.

So a run's finding says what shows it is live, or that it was reasoned
(`finding_intake.read_observation`):

- **Observed** (a run, a row, a PR, a log line): placed as before.
- **Reasoned**: filed under the workspace's "Findings to triage" milestone,
  made the first time it is needed, whose workflow is off so nothing drives
  it. It is still a finding of its source, so the source's spec still decides
  it before its gate (amend, defer or drop). It enters a milestone only on a
  person's decision: a run may not decide it `follow_up`
  (`refuse_run_follow_up`) or move it (`refuse_agent_reparent`); an
  operator's `follow_up` moves it beside its source (`scope_round`).

Every writer an agent reaches is guarded: the filing, the scope decision and
`loregarden_update_ticket`'s ``parent``. no detector: a person may move a
reasoned finding anywhere, and nothing recorded afterwards tells that move from
an agent's, so a detector could only flag the person's own decisions.
"""

from __future__ import annotations

from loregarden.models.domain import (
    VALID_HIERARCHY,
    Ticket,
    TicketDiscovery,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.agent_ticket_filing import FindingPlacement
from loregarden.services.finding_intake import REASONED
from loregarden.services.tickets.ticket_service import TicketService
from loregarden.services.tickets.ticket_tags import load_tags, serialize_tags
from sqlmodel import Session, col, select

#: The tag the triage milestone is found by.
TRIAGE_TAG = "findings-triage"
TRIAGE_TITLE = "Findings to triage"
TRIAGE_DESCRIPTION = (
    "Findings runs filed that nobody observed live: defects reasoned from code, with no run, "
    "row, log or pull request showing them. Each is still a finding of the ticket whose run "
    "filed it, and that ticket's spec may amend, defer or drop it. Only a person moves one "
    "into a milestone: decide it follow_up (loregarden_decide_finding), or set its parent. "
    "Nothing drives this milestone."
)
TRIAGE_CREATED_BY = "finding-triage"


def triage_home(session: Session, workspace_slug: str) -> Ticket:
    """The workspace's open triage milestone, made the first time it is needed.

    The oldest open one wins, so two made by a race converge on one. A slug that
    names no workspace reaches `TicketService.create_ticket`, which refuses it.
    """
    workspace = session.exec(select(Workspace).where(Workspace.slug == workspace_slug)).first()
    if workspace is not None:
        found = [
            ticket
            for ticket in session.exec(
                select(Ticket)
                .where(
                    Ticket.workspace_id == workspace.id,
                    Ticket.work_item_type == WorkItemType.MILESTONE,
                    col(Ticket.tags_json).contains(TRIAGE_TAG),
                    col(Ticket.state).not_in(CLOSED_TICKET_STATES),
                )
                .order_by(col(Ticket.created_at))
            ).all()
            if TRIAGE_TAG in load_tags(ticket.tags_json)
        ]
        if found:
            return found[0]
    home = TicketService(session).create_ticket(
        workspace_slug=workspace_slug,
        title=TRIAGE_TITLE,
        work_item_type=WorkItemType.MILESTONE,
        description=TRIAGE_DESCRIPTION,
        priority=3,
        created_by=TRIAGE_CREATED_BY,
    )
    home.tags_json = serialize_tags([*load_tags(home.tags_json), TRIAGE_TAG])
    home.workflow_disabled = True
    session.add(home)
    session.commit()
    session.refresh(home)
    return home


def place_in_triage(
    session: Session, workspace_slug: str, work_item_type: WorkItemType
) -> FindingPlacement:
    """A reasoned finding's placement: under the triage milestone, as a type it can hold."""
    home = triage_home(session, workspace_slug)
    allowed = VALID_HIERARCHY[WorkItemType.MILESTONE]
    kind = work_item_type if work_item_type in allowed else WorkItemType.BUG
    retyped = f", as a {kind.value}" if kind is not work_item_type else ""
    return FindingPlacement(
        home.id,
        kind,
        f"filed under {home.external_id} ({TRIAGE_TITLE}){retyped}: you said it was "
        f"{REASONED}, so it waits there for a person rather than joining your ticket's milestone",
    )


def _reasoned_row(session: Session, ticket_id: str) -> TicketDiscovery | None:
    return session.exec(
        select(TicketDiscovery).where(
            TicketDiscovery.filed_ticket_id == ticket_id,
            col(TicketDiscovery.observed).is_(False),
        )
    ).first()


def is_reasoned(discovery: TicketDiscovery) -> bool:
    """Whether the filer said nothing live showed this finding. False when it was not asked."""
    return discovery.observed is False


def in_triage(session: Session, ticket: Ticket) -> bool:
    """Whether ``ticket`` sits under a triage milestone."""
    parent = session.get(Ticket, ticket.parent_ticket_id) if ticket.parent_ticket_id else None
    return parent is not None and TRIAGE_TAG in load_tags(parent.tags_json)


def refuse_run_follow_up(finding: Ticket, discovery: TicketDiscovery, decided_by: str) -> None:
    """A run may not make a reasoned finding its source's parent's work; a person may."""
    if not is_reasoned(discovery) or not decided_by.startswith("run:"):
        return
    raise ValueError(
        f"{finding.external_id} was filed as {REASONED}: nothing live showed it, so only a "
        "person may decide it follow_up and put it into a milestone. Decide it amend (if it "
        "is this ticket's own work), defer (it stays in triage for a person) or drop."
    )


def refuse_agent_reparent(session: Session, ticket: Ticket, new_parent_id: str) -> None:
    """A pipeline agent may not move a reasoned finding out of triage. Call for agents only."""
    if new_parent_id == ticket.parent_ticket_id or _reasoned_row(session, ticket.id) is None:
        return
    raise ValueError(
        f"{ticket.external_id} is a finding filed as {REASONED}, held for a person: only a "
        "person moves it into a milestone. If you have since seen it live, say so in your "
        "stage report with the evidence."
    )


__all__ = [
    "REASONED",
    "TRIAGE_TAG",
    "in_triage",
    "is_reasoned",
    "place_in_triage",
    "refuse_agent_reparent",
    "refuse_run_follow_up",
    "triage_home",
]
