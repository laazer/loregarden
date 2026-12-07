"""Which guard ticket a person-resolved intervention ended in (`services.intervention_guard`).

One row per intervention, never per guard: a guard's attach count is the number
of rows naming it, so there is no counter to drift from the links it counts.
``record_id`` (the approval, or the state change that entered the block) is
unique, so resolving the same intervention twice links it once.
"""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from loregarden.models.domain.enums import str_enum_column, utcnow
from loregarden.models.domain.intervention_enums import InterventionCause, InterventionSource
from sqlalchemy import Index
from sqlmodel import Field, SQLModel


class InterventionGuardLink(SQLModel, table=True):
    __tablename__ = "intervention_guard_links"
    __table_args__ = (
        Index("ix_intervention_guard_links_cause", "workspace_id", "cause", "signature"),
        Index("uq_intervention_guard_links_record", "record_id", unique=True),
    )

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id")
    #: The ticket that guards against this cause.
    guard_ticket_id: str = Field(foreign_key="tickets.id", index=True)
    #: The ticket the person intervened on; None for a card raised on no ticket.
    ticket_id: str | None = Field(default=None, foreign_key="tickets.id")
    cause: InterventionCause = Field(sa_column=str_enum_column(InterventionCause))
    #: What makes two interventions of one cause the same root cause.
    signature: str
    source: InterventionSource = Field(sa_column=str_enum_column(InterventionSource))
    #: The approval's id, or the id of the state change that entered the block.
    record_id: str
    #: The card's title or the block's reason, as the person saw it.
    detail: str = ""
    #: True on the intervention that filed the guard ticket.
    filed_guard: bool = False
    created_at: datetime = Field(default_factory=utcnow)


__all__ = ["InterventionGuardLink"]
