"""One row per weekly intervention review (`services.intervention_review`).

The row is the run record: what the week's largest recurring cause was, how
often it recurred, and what the review did about it. A week that filed nothing
says so here too (`ReviewOutcome.NOTHING_RECURRING`), so "the review ran and
found nothing" and "the review never ran" are different answers. The newest
row per workspace is also the cadence: the next review is due a week after it.
"""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from loregarden.models.domain.enums import str_enum_column, utcnow
from loregarden.models.domain.intervention_enums import InterventionCause, ReviewOutcome
from sqlalchemy import Index
from sqlmodel import Field, SQLModel


class InterventionReviewRun(SQLModel, table=True):
    __tablename__ = "intervention_review_runs"
    __table_args__ = (Index("ix_intervention_review_runs_workspace", "workspace_id", "created_at"),)

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id")
    #: The window the metric was read over.
    since: datetime
    until: datetime
    outcome: ReviewOutcome = Field(sa_column=str_enum_column(ReviewOutcome))
    #: The largest cause the week saw, recurring or not; None when there were none.
    cause: InterventionCause | None = Field(
        default=None,
        sa_column=str_enum_column(InterventionCause, None, nullable=True),
    )
    cause_count: int = 0
    #: Distinct tickets that cause hit.
    cause_tickets: int = 0
    #: Interventions in the window the ATTRIBUTABLE rows only — the
    #: approval-sourced person count `cause_count` is a part of, never the mixed
    #: population (lg-carry-product-896). Block-sourced rows cannot tell a
    #: person's action from the harness's, so counting them here would put this
    #: number and `cause_count` over two different populations, which is what
    #: `_counts_block`'s share divides.
    interventions: int = 0
    finished_tickets: int = 0
    #: The ticket filed or updated; None when nothing was.
    ticket_id: str | None = Field(default=None, foreign_key="tickets.id")
    #: What happened, in words: the threshold a quiet week fell short of, or why filing failed.
    detail: str = ""
    created_at: datetime = Field(default_factory=utcnow)


__all__ = ["InterventionReviewRun"]
