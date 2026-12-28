"""The two tables a friction record is stored in: the loop, and each filing of it.

Identity is the LOOP, not the ticket and not the run. Three acceptance criteria
put it there — filing creates no ticket, the same loop recurs across runs, and
the roll-up groups by an owner workspace that need not be the filing ticket's —
so the record cannot be an `artifacts` row keyed by ticket, which is what every
other agent-filed record here is.

`friction_loops.loop_key` carries a UNIQUE index and the service does
insert-or-get. SQLite has one writer, so that pair is the whole concurrency
fix; there is no lock and no transaction around a first filing.

The loop's own fields are set by its FIRST filing. A later filing appends
evidence, advances `last_seen_at`, and stores any disagreement on its OWN
evidence row — it never rewrites the loop, because a loop row that is
last-writer-wins is the quiet way a count starts lying. The one amendment: a
later filing may FILL a blank `outside_judge` or `improvement_metric`, never
change a set one, or a loop whose first filing was incomplete stays incomplete
forever and the actionability signal is unrepairable.

No `metric_value`, `measured_at` or `series` column: both answers are NAMED,
never measured. Storing a series is a different capability with no criterion
behind it.
"""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from loregarden.models.domain.enums import str_enum_column, utcnow
from loregarden.models.domain.friction_enums import FrictionExit, FrictionRole
from sqlmodel import Field, SQLModel


class FrictionLoop(SQLModel, table=True):
    """One loop that keeps forcing a person to step in, however many runs filed it."""

    __tablename__ = "friction_loops"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    #: `claim_slug(" ".join(loop.split()))` — a readable prefix plus a digest of
    #: the WHOLE name. Unique: two filings merge iff their normalized names are
    #: identical, case and punctuation significant.
    loop_key: str = Field(unique=True, index=True)
    #: The whitespace-normalized name, as the first filing wrote it.
    loop: str
    role: FrictionRole = Field(sa_column=str_enum_column(FrictionRole, index=True))
    proposed_exit: FrictionExit = Field(sa_column=str_enum_column(FrictionExit))
    #: Why a cheaper exit on this role's ladder could not have held the loop.
    #: Empty when the proposed exit IS the cheapest allowed one, which owes none.
    why_not_earlier: str = ""
    #: What besides the agent and the person can judge the result. Blank until
    #: some filing names it; a blank one keeps the loop out of the roll-up.
    outside_judge: str = ""
    #: Which number would show the loop got better. Named, never measured.
    improvement_metric: str = ""
    #: The workspace that owns the FIX — the roll-up's group heading. Not
    #: necessarily the workspace of any ticket a filing was made on, and a
    #: plain slug rather than a foreign key: the roll-up groups by what was
    #: stored, and a workspace removed later must not take the plan page down.
    proposed_owner_workspace: str = Field(index=True)
    #: Both answers named, each past the substance floor. Recomputed when a
    #: later filing fills a blank one.
    actionable: bool = False
    first_seen_at: datetime = Field(default_factory=utcnow)
    #: Advanced by every filing. Also a tie-break in the roll-up's loop order,
    #: so a build that never advances it makes that ordering silently constant.
    last_seen_at: datetime = Field(default_factory=utcnow)


class FrictionEvidence(SQLModel, table=True):
    """One filing of one loop: the run and ticket it came from, and what was manual."""

    __tablename__ = "friction_evidence"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    loop_id: str = Field(foreign_key="friction_loops.id", index=True)
    #: The ticket the filing run was on. The roll-up counts a loop only through
    #: these, scoped to the initiative's own plan graph.
    ticket_id: str = Field(foreign_key="tickets.id", index=True)
    #: The run that filed it, as the caller spelled it. Stored unvalidated: a
    #: filing from a chat turn, or from a stage whose run row is not written
    #: yet, is a filing the criteria ask for rather than one to refuse.
    run_id: str = ""
    what_was_manual: str = ""
    should_the_system_have_handled_it: bool = False
    #: Set on a LATER filing whose role, exit or owner workspace differed from
    #: the loop's, naming each differing field and the value this filing gave.
    #: Empty on a first filing and on every agreeing one — a disagreement
    #: stamped on every recurrence marks nothing.
    disagreement: str = ""
    created_at: datetime = Field(default_factory=utcnow, index=True)


__all__ = ["FrictionEvidence", "FrictionLoop"]
