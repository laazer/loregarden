"""The initiative's outcome roll-up, and the one word no effort count travels without.

Answers one sentence from the operator's side: "what has this initiative
completed that turned out to be wrong, and is its falling friction count
progress or abandonment?" A roll-up that cannot be read back as that sentence is
not done, whatever it renders.

**The way this answer goes wrong is by reading HIGH.** A record filed on a
ticket outside the plan graph, counted anyway, gives the operator a number that
looks right and is not. `ticket_ids_in_plan_graph` is IMPORTED from
`services.friction.rollup` and never respelled: it is the ONE definition of
"under this initiative", shared with the friction count beside it, and its
docstring says why outside prerequisites are someone else's plan. A local walk
over the plan graph's own nodes would look identical and would include them.
That import is the only thing this package takes from friction — it files
nothing into friction's tables and asks neither of friction's two questions,
which is why `test_friction_rollup.py`'s reader census LISTS this module rather
than hiding it.

**The window is `initiative_forecast.WINDOW_DAYS`, by import, never restated.**
The plan page already prints that window beside its pace figures. Restating the
number here would give the page two counts over silently different spans, and
nothing on screen would say which. The panel prints the length beside the counts
either way.

**Two counts of the same thing over two spans, and both are needed.** The
top-level `uncovered_by_any_criterion` is LIFETIME, because the table lists
every record whatever its age and the uncovered-only filter narrows against it —
a windowed denominator there would announce "2 of 1". The windowed pair is what
the reading is computed from. A build that uses one number for both passes
whichever test files its records inside the window, which is most of them.

Every order is stated and total, because the panel polls this every 30 seconds
and an order that falls through to whatever SQLite returned makes rows move
while the operator is reading them:

* groups by result count descending, then slug ascending;
* rows by `first_seen_at` descending, then `result_key` ascending.

This module is a READER. Nothing here writes: a roll-up that could write would
make a read of the plan page mutate the rows it reports, which is how a polled
surface comes to grow its own data.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta

from loregarden.core.timestamps import as_utc
from loregarden.models.domain import DomainEvent, EventType, Ticket, TicketState, Workspace
from loregarden.models.domain.friction_tables import FrictionEvidence
from loregarden.models.domain.initiative_schemas import (
    OutcomeRollUp,
    OutcomeWindowCounts,
    WrongResultGroup,
    WrongResultRow,
)
from loregarden.models.domain.wrong_result_enums import OutcomeReading
from loregarden.models.domain.wrong_result_tables import WrongResult
from loregarden.services.friction.rollup import ticket_ids_in_plan_graph
from loregarden.services.initiative_forecast import WINDOW_DAYS
from loregarden.services.initiative_graph import PlanContext
from sqlmodel import Session, col, select

#: The two states a ticket ENTERS when the initiative stops carrying it. Read
#: from the state-change EVENT, never from the ticket row: the criterion asks
#: which tickets entered one of these WITHIN each window, and a parked ticket
#: has no `resolved_at` to date it by — so a row-based derivation cannot see
#: the parked half at all, and parked is the state a person owes.
_ABANDONED_STATES = (TicketState.WONT_DO.value, TicketState.PARKED.value)


def read_outcome(current: OutcomeWindowCounts, previous: OutcomeWindowCounts) -> OutcomeReading:
    """The one word for these two windows. Pure, and the ONLY place it is decided.

    A second derivation — in the service, in the API layer, or in the client —
    is a second answer to one number, and the two disagree on the day the rule
    changes.

    The rule, in the order it is applied:

    1. **An empty outcome signal in EITHER window is never progress.** With
       nothing recorded, every difference is zero, every signal is flat, and a
       falling friction count reads as success for exactly the reason the
       dogfood log did: the instrument reports progress because it cannot see
       anything. This clause is first so the abandonment branch cannot pre-empt
       it either.
    2. **Effort fell AND any outcome signal failed to improve** =>
       `may_be_measuring_abandonment`. A DISJUNCTION, deliberately: wrong
       results not down, OR uncovered not down, OR abandoned up. Requiring all
       three to be flat-or-worse would pass every cell of a grid that moves the
       three together and miss the case where two improve and one holds still.
    3. Everything else is `progress` — including (effort rose, outcome worse),
       which gets the same word as real improvement. That is a known gap in the
       vocabulary, reported as one: the enum has exactly three members and no
       default, so a fourth reading is a deliberate change rather than a
       surprise.
    """
    if not current.wrong_results or not previous.wrong_results:
        return OutcomeReading.NOT_ENOUGH_DATA
    effort_fell = current.friction_records < previous.friction_records
    signal_failed_to_improve = (
        current.wrong_results >= previous.wrong_results
        or current.uncovered_by_any_criterion >= previous.uncovered_by_any_criterion
        or current.abandoned > previous.abandoned
    )
    if effort_fell and signal_failed_to_improve:
        return OutcomeReading.MAY_BE_MEASURING_ABANDONMENT
    return OutcomeReading.PROGRESS


def _results_in_scope(session: Session, ticket_ids: list[str]) -> list[WrongResult]:
    if not ticket_ids:
        return []
    return list(
        session.exec(select(WrongResult).where(col(WrongResult.ticket_id).in_(ticket_ids))).all()
    )


def _tickets_by_id(session: Session, ticket_ids: set[str]) -> dict[str, Ticket]:
    if not ticket_ids:
        return {}
    rows = session.exec(select(Ticket).where(col(Ticket.id).in_(ticket_ids))).all()
    return {row.id: row for row in rows}


def _in(at: datetime, since: datetime, until: datetime) -> bool:
    """Bounded at BOTH ends, and compared in UTC.

    `as_utc` because SQLite hands back a NAIVE datetime while `utcnow()` is
    aware: comparing the two raises, and the window would be decided by whether
    the row came from the session's identity map or from the database.

    A `previous` window implemented as "everything before the current one" makes
    the comparison a lifetime total against three weeks, and the effort count
    then falls every single window by construction.
    """
    return since <= as_utc(at) < until


def _friction_filings(session: Session, ticket_ids: list[str]) -> list[FrictionEvidence]:
    """The EFFORT count's rows: friction filings on tickets in this plan graph.

    Read here rather than taken off `FrictionRollUp.total_loops`, which is a
    LIFETIME loop count with no time dimension. The windowed pair is ADDED
    beside it, never substituted: windowing `total_loops` would make the
    neighbouring Friction tab's number shrink for no reason the operator can see.
    """
    if not ticket_ids:
        return []
    return list(
        session.exec(
            select(FrictionEvidence).where(col(FrictionEvidence.ticket_id).in_(ticket_ids))
        ).all()
    )


def _abandonments(session: Session, ticket_ids: list[str]) -> list[DomainEvent]:
    """Each entry into `wont_do` or `parked` on a ticket in this plan graph."""
    if not ticket_ids:
        return []
    events = session.exec(
        select(DomainEvent).where(
            DomainEvent.type == EventType.TICKET_STATE_CHANGED,
            col(DomainEvent.ticket_id).in_(ticket_ids),
        )
    ).all()
    return [
        event
        for event in events
        if json.loads(event.payload_json or "{}").get("state") in _ABANDONED_STATES
    ]


def _window_counts(
    results: list[WrongResult],
    filings: list[FrictionEvidence],
    abandoned: list[DomainEvent],
    *,
    since: datetime,
    until: datetime,
) -> OutcomeWindowCounts:
    """One window's four counts. No zero is suppressed.

    An absent count and a zero count render the same way in a template that
    tests truthiness, and the empty state is the one this surface ships in.
    """
    in_window = [row for row in results if _in(row.first_seen_at, since, until)]
    return OutcomeWindowCounts(
        friction_records=len([f for f in filings if _in(f.created_at, since, until)]),
        wrong_results=len(in_window),
        uncovered_by_any_criterion=len([row for row in in_window if not row.criterion]),
        abandoned=len([e for e in abandoned if _in(e.created_at, since, until)]),
    )


def _row(result: WrongResult, external_id: str) -> WrongResultRow:
    return WrongResultRow(
        result_key=result.result_key,
        ticket_id=result.ticket_id,
        ticket_external_id=external_id,
        what_was_wrong=result.what_was_wrong,
        criterion=result.criterion,
        completed_by=result.completed_by,
        discovered_by=result.discovered_by,
        how_discovered=result.how_discovered,
        could_a_check_have_caught_it=result.could_a_check_have_caught_it,
        first_seen_at=result.first_seen_at,
    )


def _owning_slugs(session: Session, tickets: dict[str, Ticket]) -> dict[str, str]:
    """Workspace id -> slug for the tickets that own these fixes.

    Read from `workspaces` rather than from `PlanContext.slugs`, which is built
    from the initiative's MILESTONES: a wrong result filed on a leaf in a
    workspace no milestone of this initiative sits in would otherwise be grouped
    under an empty heading — and that is the cross-workspace case the plan graph
    exists to hold (the largest here spans four).
    """
    ids = {ticket.workspace_id for ticket in tickets.values() if ticket.workspace_id}
    if not ids:
        return {}
    rows = session.exec(select(Workspace).where(col(Workspace.id).in_(ids))).all()
    return {row.id: row.slug for row in rows}


def _groups(results: list[WrongResult], tickets: dict[str, Ticket], slugs: dict[str, str]):
    """The rows grouped by the workspace that owns the FIX.

    Unlike a friction loop, a wrong result carries no proposed owner: the defect
    is in work a particular ticket delivered, so the workspace that owns the fix
    is that ticket's workspace. There is no other column to read, and inventing
    one would be a field no criterion asks for.
    """
    grouped: dict[str, list[WrongResultRow]] = defaultdict(list)
    for result in results:
        ticket = tickets.get(result.ticket_id)
        if ticket is None:
            continue
        slug = slugs.get(ticket.workspace_id or "", "")
        grouped[slug].append(_row(result, ticket.external_id or ticket.id))
    groups = [
        WrongResultGroup(
            workspace_slug=slug,
            result_count=len(rows),
            # TOTAL: newest first, tie-broken by the key. Two rows sharing
            # `first_seen_at` are the case a timestamp-only order cannot decide,
            # and the client re-sorts with the same tie-break.
            results=sorted(
                rows, key=lambda row: (-as_utc(row.first_seen_at).timestamp(), row.result_key)
            ),
        )
        for slug, rows in grouped.items()
    ]
    groups.sort(key=lambda group: (-group.result_count, group.workspace_slug))
    return groups


def outcome_rollup(session: Session, ctx: PlanContext, *, now: datetime) -> OutcomeRollUp:
    """The roll-up for the plan `ctx` was built from.

    Takes the context rather than an id so the plan page's single read computes
    this too, the way `friction` and `done_ledger` do — `GET /api/initiatives/
    {id}/plan` and `loregarden_get_initiative_plan` then cannot return two
    answers, and there is no second read tool to drift from this one.
    """
    ticket_ids = ticket_ids_in_plan_graph(ctx)
    results = _results_in_scope(session, ticket_ids)
    tickets = _tickets_by_id(session, {row.ticket_id for row in results})

    window = timedelta(days=WINDOW_DAYS)
    current_since = now - window
    previous_since = current_since - window
    filings = _friction_filings(session, ticket_ids)
    abandoned = _abandonments(session, ticket_ids)
    current = _window_counts(results, filings, abandoned, since=current_since, until=now)
    previous = _window_counts(
        results, filings, abandoned, since=previous_since, until=current_since
    )

    groups = _groups(results, tickets, _owning_slugs(session, tickets))
    return OutcomeRollUp(
        groups=groups,
        total_results=sum(group.result_count for group in groups),
        uncovered_by_any_criterion=len(
            [row for group in groups for row in group.results if not row.criterion]
        ),
        window_days=WINDOW_DAYS,
        current=current,
        previous=previous,
        reading=read_outcome(current, previous),
    )
