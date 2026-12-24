"""How much of a ticket's scope surveys may write: never more than the ticket's own.

The 12-criterion cap bounds a list's size, not who grew it, so passes filled
tickets up to it: on 2026-12-23, 201 of the 567 open tickets surveys had added
criteria to held more survey criteria than their own, 37 of them bugs. A small
fix became a project nobody had asked for (blob-sprite-studio-218: one
middleware, 4 criteria of its own, 7 from two passes).

So a finding adds criteria only while the ticket's own outnumber or match every
criterion surveys have added to it, and never to a bug, whose scope is its
defect. A finding past that still lands on the ticket's document, or is a ticket
of its own.
"""

from __future__ import annotations

from dataclasses import dataclass

from loregarden.models.domain import Ticket, WorkItemType
from loregarden.models.domain.survey_enums import SurveyTicketAction
from loregarden.models.domain.survey_tables import SurveyPassTicket
from loregarden.services.acceptance_criteria import load_criteria
from sqlmodel import Session, col, func, select


@dataclass(frozen=True)
class SurveyShare:
    """A ticket's criteria, split by who wrote them."""

    from_surveys: int
    own: int

    @property
    def outgrown(self) -> bool:
        return self.from_surveys > self.own


def added_by_pass(session: Session, ticket_id: str, pass_id: str) -> int:
    """Criteria one pass has added to one existing ticket so far."""
    return (
        session.exec(
            select(func.max(SurveyPassTicket.criteria_added)).where(
                SurveyPassTicket.ticket_id == ticket_id,
                SurveyPassTicket.pass_id == pass_id,
                SurveyPassTicket.action == SurveyTicketAction.APPENDED,
            )
        ).one()
        or 0
    )


def survey_share(session: Session, ticket: Ticket) -> SurveyShare:
    """Who wrote this ticket's criteria.

    `criteria_added` is a pass's running total for the ticket, repeated on the
    row of every finding it landed, so a pass counts once, at its highest. Rows
    from before 2026-12-23 hold one write's count, so a pass that wrote twice
    then is undercounted: the share errs toward allowing.

    A ticket a survey *created* is the survey's own spec, so only appended
    criteria count. Criteria removed since still count as added, so trimming a
    ticket does not make room for the next pass to fill.
    """
    per_pass = session.exec(
        select(func.max(SurveyPassTicket.criteria_added))
        .where(
            SurveyPassTicket.ticket_id == ticket.id,
            col(SurveyPassTicket.action) == SurveyTicketAction.APPENDED,
        )
        .group_by(col(SurveyPassTicket.pass_id))
    ).all()
    from_surveys = sum(count or 0 for count in per_pass)
    stored = len(load_criteria(ticket.acceptance_criteria_json))
    return SurveyShare(from_surveys=from_surveys, own=max(0, stored - from_surveys))


def why_no_criteria(session: Session, ticket: Ticket, adding: int) -> str | None:
    """Why this ticket takes no `adding` more criteria from a survey, or None if it does."""
    if adding <= 0:
        return None
    if ticket.work_item_type is WorkItemType.BUG:
        return "is a bug, whose scope is its defect"
    share = survey_share(session, ticket)
    if share.from_surveys + adding <= share.own:
        return None
    return (
        f"has {share.own} acceptance criteria of its own and surveys would have added "
        f"{share.from_surveys + adding}: surveys may not write more of a ticket than its author did"
    )
