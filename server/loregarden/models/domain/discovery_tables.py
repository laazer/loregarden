"""Findings an agent run filed about a ticket's work, and the scope decision on each.

lg-milestone-that-1216 was a milestone whose fan-out never ended: its review
lanes filed findings as new tickets, those tickets landed as its children, its
child pass ran them, their review lanes filed more, and 37 run-filed tickets
accumulated under one root.

The filing itself was not the defect. Nothing decided whether a finding was
part of the ticket's work. The reviewer who noticed it filed it, and the only
outcome a filing had was "new ticket". So each filing writes one directed row
here, *undecided* until the ticket's spec owner makes the scope decision
(`services.scope_round`):

- ``AMEND``: it was this ticket's work. It becomes an acceptance criterion of
  the source ticket, and the finding is closed into it.
- ``FOLLOW_UP``: real work beyond this ticket's criteria that its parent owns.
  The parent waits for it.
- ``DEFER``: real, but not this tree's work. It stays where it was filed and
  no parent waits for it.
- ``DROP``: not worth doing. The ticket is closed ``wont_do``.

Until it is decided, a finding is held out of its parent's work like a
deferred one, and its source ticket cannot reach its gate.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from uuid import uuid4

from loregarden.models.domain.enums import str_enum_column, utcnow
from sqlmodel import Field, SQLModel


class FindingDecision(str, Enum):
    """The spec owner's scope decision on one finding."""

    AMEND = "amend"
    FOLLOW_UP = "follow_up"
    DEFER = "defer"
    DROP = "drop"


class TicketDiscovery(SQLModel, table=True):
    __tablename__ = "ticket_discoveries"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    #: The ticket the run filed. A ticket is filed once, so this is unique.
    filed_ticket_id: str = Field(foreign_key="tickets.id", unique=True)
    #: The ticket the run was working on when it filed it: whose scope it questions.
    source_ticket_id: str = Field(foreign_key="tickets.id", index=True)
    agent_run_id: str = Field(foreign_key="agent_runs.id", index=True)
    #: The drive the filing run belonged to, when it had one: the per-drive cap
    #: counts on it.
    orchestration_run_id: str | None = Field(
        default=None, foreign_key="orchestration_runs.id", index=True
    )
    filed_at: datetime = Field(default_factory=utcnow)
    #: Null while undecided.
    decision: FindingDecision | None = Field(
        default=None, sa_column=str_enum_column(FindingDecision, None, nullable=True, index=True)
    )
    decided_at: datetime | None = None
    #: The spec run that decided it, or ``operator`` / ``backfill``.
    decided_by: str = ""
    #: Why, in the decider's words. Required for every decision.
    decision_reason: str = ""
    # The three below carry a server default: raw INSERTs that predate them
    # (`ticket_discoveries`'s backfill) omit them, and the migration adds them
    # with the same defaults.
    #: The files the finding names that its source ticket's runs had changed when
    #: it was filed (`finding_intake.own_work_paths`): a defect in that ticket's
    #: own work. JSON list; empty when it names none.
    own_work_paths_json: str = Field(default="[]", sa_column_kwargs={"server_default": "[]"})
    #: Open tickets the filing read like, which the filer said it differs from,
    #: and how (`finding_intake.refuse_likely_duplicate`). JSON list of external ids.
    distinct_from_json: str = Field(default="[]", sa_column_kwargs={"server_default": "[]"})
    distinct_reason: str = Field(default="", sa_column_kwargs={"server_default": ""})
    #: Set when a scope-writing role split this off its source's own scope
    #: (`finding_split`): which of that scope it carries. "" for a finding.
    split_scope: str = Field(default="", sa_column_kwargs={"server_default": ""})
    #: Whether the filer saw the defect live (a run, a row, a PR, a log line):
    #: False for one reasoned from code, which is filed in the workspace's triage
    #: milestone (`finding_triage`). None when it was not asked: a split piece, or
    #: a row filed before the question existed.
    observed: bool | None = None
    #: The evidence the filer named, or its words saying it was reasoned.
    observation: str = Field(default="", sa_column_kwargs={"server_default": ""})


class FindingOccurrence(SQLModel, table=True):
    """One more sighting of a defect already filed, recorded instead of a second ticket."""

    __tablename__ = "finding_occurrences"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    #: The open ticket the defect was already filed as.
    ticket_id: str = Field(foreign_key="tickets.id", index=True)
    #: The run that saw it again; None when an operator recorded it.
    agent_run_id: str | None = Field(default=None, foreign_key="agent_runs.id", index=True)
    #: The ticket that run was working on, where the defect showed up this time.
    source_ticket_id: str | None = Field(default=None, foreign_key="tickets.id", index=True)
    #: What was seen, in the recorder's words.
    evidence: str = ""
    recorded_by: str = ""
    recorded_at: datetime = Field(default_factory=utcnow)


__all__ = ["FindingDecision", "FindingOccurrence", "TicketDiscovery"]
