"""The one table a wrong result is stored in: a correctness defect in completed work.

The twin of `friction_tables`, and never the same row. A friction loop counts
EFFORT — every place planning needed a person — and a wrong result counts
OUTCOME: work the pipeline finished, reported as success, that turned out to be
wrong. Counting one must never read the other's rows, which is what gives the
initiative two answers instead of one (`services/wrong_result/__init__.py`).

Identity is the STATEMENT SCOPED TO ITS TICKET. `result_key` carries a UNIQUE
index and the service does insert-or-get: a recurrence is the normal path, and
letting the index raise would turn the filing that proves the defect recurs into
a failed tool call. SQLite has one writer, so the index plus insert-or-get is
the whole concurrency fix; there is no lock here.

**What is deliberately NOT a column here:**

* No `state`, `stage_key`, `reopened_at` or any other field a workflow could
  read. AC5 is a prohibition — a filing is EVIDENCE and moves nothing — and the
  prohibition is enforced by what this table is not wired into. A column a
  transition could key on is how that prohibition stops holding quietly.
* No `block_ended_by` or equivalent. Falsified against the live database this
  ticket's plan stage: over all 4,946 `TicketStateChanged` events, not one of
  the 595 non-rollup block-ending events names a person, so a column for the
  ender would record nothing.
* No per-record evidence table. Unlike a friction loop, a wrong result's
  recurrence carries no second observation worth storing apart: the statement
  IS the defect, and `last_seen_at` is the whole of what a later filing adds.

`criterion` is `''` when NO criterion covered the defect, and that blank is the
POINT rather than missing data: it is the case the instrument was written for,
it is counted as `uncovered_by_any_criterion`, and the panel renders it as
"No criterion covered it". `criterion_settlement_id` is null both for the blank
and for a criterion the ticket really carries but never settled — a completed
ticket whose criteria were never settled is exactly the shape this records.
"""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from loregarden.models.domain.enums import str_enum_column, utcnow
from loregarden.models.domain.wrong_result_enums import DiscoveredBy
from sqlmodel import Field, SQLModel


class WrongResult(SQLModel, table=True):
    """One correctness defect in work the pipeline completed, however many runs filed it."""

    __tablename__ = "wrong_results"

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    #: The ticket id, then `claim_slug` of the whitespace-normalized statement —
    #: a readable prefix plus a digest of the WHOLE statement. Unique: two
    #: filings merge iff they name the same defect on the same ticket, case and
    #: punctuation significant.
    result_key: str = Field(unique=True, index=True)
    #: The ticket whose completed work was wrong. NAMED, never created and
    #: never moved: the roll-up reads this to scope the record to an initiative.
    ticket_id: str = Field(foreign_key="tickets.id", index=True)
    #: The defect as one sentence, whitespace-normalized, as the first filing
    #: wrote it. This is the record's identity within its ticket.
    what_was_wrong: str
    #: `CriterionSettlement.settled_by`'s spelling VERBATIM:
    #: `run:<run_code>` | `operator` | `control_plane`. Not enriched to an agent
    #: id or a stage — two spellings for one actor make the join to the
    #: settlement that claimed the criterion met a guess.
    completed_by: str
    #: The ticket's OWN criterion text, or `''` when none covered the defect.
    criterion: str = ""
    #: The settlement that claimed `criterion` met, when one exists. Null for a
    #: blank criterion AND for a real criterion the ticket never settled.
    criterion_settlement_id: str | None = Field(
        default=None, foreign_key="criterion_settlements.id", index=True
    )
    discovered_by: DiscoveredBy = Field(sa_column=str_enum_column(DiscoveredBy, index=True))
    #: One line of prose: how it was actually found, beside the route above.
    how_discovered: str = ""
    #: Its OWN answer, never encoded in `discovered_by`: the same route can
    #: carry either, and a vocabulary that held both would answer two questions.
    could_a_check_have_caught_it: bool = False
    #: The run that filed it, as the caller spelled it. Stored unvalidated: a
    #: filing from a chat turn, or from a stage whose run row is not written
    #: yet, is a filing the criteria ask for rather than one to refuse.
    run_id: str = ""
    #: The windowed counts and the table's default order both read this.
    first_seen_at: datetime = Field(default_factory=utcnow, index=True)
    #: Advanced by every later filing of the same defect.
    last_seen_at: datetime = Field(default_factory=utcnow)


__all__ = ["WrongResult"]
