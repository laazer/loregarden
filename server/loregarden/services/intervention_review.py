"""The weekly intervention review: the week's largest recurring cause ends in a ticket.

The absorb-adapt method (`agent_context/skills/absorb-adapt/SKILL.md`) turns
friction that repeats across tickets into a guard, but it ran only when someone
asked (lg-tickets-reach-2988). This is its scheduled half. Once a week per
workspace it reads the intervention metric (`interventions_in_window`, never
re-derived here) for the past 7 days and finds the cause that recurred most,
counting only the rows whose source can tell a person's action from the
harness's. A review that counted block-sourced rows would file a guard against a
cause no person ever acted on.
Then it does one of three things:

- **Updates** the open ticket that already covers that cause, bringing its counts
  up to date. That ticket is either one an earlier review filed, or a guard
  ticket an intervention of that cause was linked to
  (`intervention_guard_links`, lg-tickets-reach-2986).
- **Files** a ticket with the counts when none covers it, under the workspace's
  "Intervention guards" milestone.
- **Files nothing** when no cause recurred above the threshold, and says so.

Every review writes one `InterventionReviewRun`, whichever it did. That row is
the run record, and the newest row is the cadence.

"Recurring" means at least `MIN_INTERVENTIONS` interventions of the cause across
at least `MIN_TICKETS` tickets. A cause that hit one ticket five times is that
ticket's trouble, not a pattern. `UNRECORDED_BLOCK` is never a candidate: it
names blocks whose writer recorded no kind, so there is nothing to guard.
"""

from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import timedelta

from loregarden.core.timestamps import as_utc
from loregarden.models.domain import (
    InterventionCause,
    InterventionGuardLink,
    InterventionReviewRun,
    ReviewOutcome,
    Ticket,
    WorkItemType,
    Workspace,
    utcnow,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.intervention_guard import ensure_guard_milestone, text_shape
from loregarden.services.intervention_metric import (
    Intervention,
    InterventionAttribution,
    InterventionWindow,
    interventions_in_window,
)
from loregarden.services.tickets.ticket_growth_guard import guard_description_growth
from loregarden.services.tickets.ticket_service import TicketService
from sqlmodel import Session, col, func, select

logger = logging.getLogger(__name__)

REVIEW_DAYS = 7
REVIEW_EVERY = timedelta(days=REVIEW_DAYS)
#: A review that could not file is tried again this soon, not a week later.
RETRY_FAILED_AFTER = timedelta(hours=1)

#: Measured 2026-12-05 over the 7 days before: loregarden's largest cause was
#: decision with 11 interventions, blobert's decision with 19, lore-eden's
#: landing with 7. At this threshold all three file; a cause seen four times in
#: a week does not.
#:
#: **KEPT, and therefore effectively RAISED** (lg-carry-product-896). This review
#: now tallies only the ATTRIBUTABLE rows — the approval-sourced person count —
#: because a block event cannot tell a person's action from the harness's.
#: Measured over the 30 days to 2026-12-16: 442 attributable person-resolved
#: approvals against 231 unattributable block episodes, so the pool these
#: thresholds are applied to falls about a third and the same numbers are a
#: higher bar than they were. That is deliberate. Lowering them to restore the
#: old filing rate would re-admit by a threshold exactly the rows acceptance
#: criterion 7 refuses, and a fall in filings from here is the attribution
#: change, NOT the workspace getting better — read it as the latter and this
#: ticket's own failure shape has been reproduced by its own fix.
#:
#: What would justify revisiting them: a measured count of attributable-only
#: causes over several weeks showing a real recurring cause falling under the
#: bar. Not a drop in filings on its own, which is predicted.
MIN_INTERVENTIONS = 5
MIN_TICKETS = 2

#: Causes with nothing a change could guard against.
_NOT_CANDIDATES = frozenset({InterventionCause.UNRECORDED_BLOCK})
_COVERING_OUTCOMES = (ReviewOutcome.FILED, ReviewOutcome.UPDATED)

#: `created_by` on what this module files: the ticket's creation history names it.
REVIEW_CREATED_BY = "intervention_review"

_BLOCK_START = "<!-- intervention-review -->"
_BLOCK_END = "<!-- /intervention-review -->"
_BLOCK = re.compile(re.escape(_BLOCK_START) + r".*?" + re.escape(_BLOCK_END), re.DOTALL)
_SHAPES_LISTED = 5
_TICKETS_LISTED = 8


@dataclass(frozen=True)
class CauseTally:
    cause: InterventionCause
    count: int
    tickets: int

    @property
    def recurring(self) -> bool:
        return self.count >= MIN_INTERVENTIONS and self.tickets >= MIN_TICKETS


def tally_causes(interventions: list[Intervention]) -> list[CauseTally]:
    """Each candidate cause with its count and distinct tickets, largest first."""
    counts: Counter[InterventionCause] = Counter()
    tickets: dict[InterventionCause, set[str]] = defaultdict(set)
    for intervention in interventions:
        if intervention.cause in _NOT_CANDIDATES:
            continue
        counts[intervention.cause] += 1
        if intervention.ticket_id:
            tickets[intervention.cause].add(intervention.ticket_id)
    tallies = [CauseTally(cause, n, len(tickets[cause])) for cause, n in counts.items()]
    # Ties go to the cause spread over more tickets, then to the enum's name, so
    # the same week always picks the same cause.
    return sorted(tallies, key=lambda t: (-t.count, -t.tickets, t.cause.value))


def review_due(session: Session, workspace: Workspace) -> bool:
    """Whether this workspace's next review is due.

    It is due when the workspace has no review yet, or a week has passed since
    the last one. A failed review becomes due again after `RETRY_FAILED_AFTER`.
    """
    last = session.exec(
        select(InterventionReviewRun)
        .where(InterventionReviewRun.workspace_id == workspace.id)
        .order_by(col(InterventionReviewRun.created_at).desc())
    ).first()
    if last is None:
        return True
    wait = RETRY_FAILED_AFTER if last.outcome is ReviewOutcome.FAILED else REVIEW_EVERY
    return utcnow() - as_utc(last.created_at) >= wait


def run_weekly_reviews(session: Session) -> list[InterventionReviewRun]:
    """The reconcile step: review every live workspace whose review is due."""
    workspaces = session.exec(
        select(Workspace).where(col(Workspace.archived_at).is_(None)).order_by(Workspace.slug)
    ).all()
    return [review_workspace(session, ws) for ws in workspaces if review_due(session, ws)]


def review_workspace(session: Session, workspace: Workspace) -> InterventionReviewRun:
    """Review one workspace's week now, and record what was done."""
    window = interventions_in_window(session, workspace_slug=workspace.slug, days=REVIEW_DAYS)
    # The ATTRIBUTABLE rows only, filtered ONCE here and passed to everything
    # downstream. A block episode names the writing process and not whoever
    # ended the block, so a guard filed off those rows would name a cause no
    # person ever acted on. `MIN_INTERVENTIONS` is unchanged and is therefore a
    # higher bar than it was — see its comment.
    #
    # One filter, one population: the tally, the persisted weekly count and the
    # counts block all read `attributable`. Filtering again at each site is how
    # a person numerator came to sit over a mixed denominator.
    attributable = [
        i for i in window.interventions if i.attribution is InterventionAttribution.PERSON
    ]
    tallies = tally_causes(attributable)
    run = InterventionReviewRun(
        workspace_id=workspace.id,
        since=window.since,
        until=window.until,
        outcome=ReviewOutcome.NOTHING_RECURRING,
        interventions=len(attributable),
        finished_tickets=len(window.finished),
    )
    top = next((t for t in tallies if t.recurring), None)
    if top is None:
        largest = tallies[0] if tallies else None
        if largest is not None:
            run.cause, run.cause_count, run.cause_tickets = (
                largest.cause,
                largest.count,
                largest.tickets,
            )
        run.detail = _quiet_week(largest)
        session.add(run)
        session.commit()
        return run

    run.cause, run.cause_count, run.cause_tickets = top.cause, top.count, top.tickets
    block = _counts_block(workspace, window, attributable, top)
    covering = covering_ticket(session, workspace, top.cause)
    try:
        if covering is not None:
            _update(session, covering, block, run)
        else:
            _file(session, workspace, top, block, run)
    except ValueError as refused:
        session.rollback()
        return _failed(session, run, workspace, covering, str(refused))
    return run


def covering_ticket(
    session: Session, workspace: Workspace, cause: InterventionCause
) -> Ticket | None:
    """The open ticket already covering ``cause`` here, or None.

    An earlier review's ticket comes first, because it is the one that carries
    the weekly counts. After that, the open guard ticket that interventions of
    this cause were linked to most often.
    """
    filed = session.exec(
        select(Ticket)
        .join(InterventionReviewRun, col(InterventionReviewRun.ticket_id) == col(Ticket.id))
        .where(
            InterventionReviewRun.workspace_id == workspace.id,
            InterventionReviewRun.cause == cause,
            col(InterventionReviewRun.outcome).in_(_COVERING_OUTCOMES),
            col(Ticket.state).not_in(CLOSED_TICKET_STATES),
        )
        .order_by(col(InterventionReviewRun.created_at).desc())
    ).first()
    if filed is not None:
        return filed
    return session.exec(
        select(Ticket)
        .join(InterventionGuardLink, col(InterventionGuardLink.guard_ticket_id) == col(Ticket.id))
        .where(
            InterventionGuardLink.workspace_id == workspace.id,
            InterventionGuardLink.cause == cause,
            col(Ticket.state).not_in(CLOSED_TICKET_STATES),
        )
        .group_by(col(Ticket.id))
        .order_by(func.count().desc(), func.max(InterventionGuardLink.created_at).desc())
    ).first()


def _update(session: Session, ticket: Ticket, block: str, run: InterventionReviewRun) -> None:
    """Replace the ticket's counts block, or append one; refused past the description cap."""
    before = ticket.description or ""
    if _BLOCK.search(before):
        after = _BLOCK.sub(lambda _m: block, before, count=1)
    else:
        after = f"{before.rstrip()}\n\n{block}" if before.strip() else block
    guard_description_growth(before, after)
    ticket.description = after
    session.add(ticket)
    run.outcome = ReviewOutcome.UPDATED
    run.ticket_id = ticket.id
    run.detail = f"updated {ticket.external_id}: {_tally_phrase(run)}"
    session.add(run)
    session.commit()


def _file(
    session: Session,
    workspace: Workspace,
    top: CauseTally,
    block: str,
    run: InterventionReviewRun,
) -> None:
    """File the ticket and its run row in one commit."""

    def _record(ticket: Ticket) -> None:
        run.outcome = ReviewOutcome.FILED
        run.ticket_id = ticket.id
        session.add(run)

    milestone = ensure_guard_milestone(session, workspace)
    cause = top.cause.value
    ticket = TicketService(session).create_ticket(
        workspace_slug=workspace.slug,
        title=f"Recurring {cause} interventions in {workspace.slug}: find the cause and guard it",
        work_item_type=WorkItemType.FEATURE,
        parent_ticket_id=milestone.id,
        description=_filed_description(workspace, top, block),
        acceptance_criteria=[
            f"The weekly intervention review no longer finds {cause} the largest recurring "
            f"cause in {workspace.slug}, or this ticket records why the {cause} "
            "interventions that remain need a person.",
            "The fix is a guard (code, a gate, or a workflow change) that names the repeated "
            "interventions it stops, not a document.",
        ],
        created_by=REVIEW_CREATED_BY,
        on_insert=_record,
    )
    run.detail = f"filed {ticket.external_id}: {_tally_phrase(run)}"
    session.add(run)
    session.commit()


def _failed(
    session: Session,
    run: InterventionReviewRun,
    workspace: Workspace,
    covering: Ticket | None,
    error: str,
) -> InterventionReviewRun:
    """Record a review that could not file or update, and log it at warning.

    It is retried after `RETRY_FAILED_AFTER` instead of waiting a week.
    """
    action = f"update {covering.external_id}" if covering is not None else "file a ticket"
    logger.warning(
        "intervention review: could not %s for %s's %s interventions: %s",
        action,
        workspace.slug,
        run.cause.value if run.cause else "",
        error,
    )
    failed = InterventionReviewRun(
        workspace_id=run.workspace_id,
        since=run.since,
        until=run.until,
        outcome=ReviewOutcome.FAILED,
        cause=run.cause,
        cause_count=run.cause_count,
        cause_tickets=run.cause_tickets,
        interventions=run.interventions,
        finished_tickets=run.finished_tickets,
        ticket_id=covering.id if covering is not None else None,
        detail=f"could not {action}: {error}",
    )
    session.add(failed)
    session.commit()
    return failed


def _tally_phrase(run: InterventionReviewRun) -> str:
    cause = run.cause.value if run.cause else ""
    return (
        f"{cause} {run.cause_count} of {run.interventions} interventions "
        f"on {run.cause_tickets} tickets in {REVIEW_DAYS} days"
    )


def _quiet_week(largest: CauseTally | None) -> str:
    threshold = (
        f"no cause reached {MIN_INTERVENTIONS} interventions on {MIN_TICKETS} tickets "
        f"in {REVIEW_DAYS} days"
    )
    if largest is None:
        return f"{threshold}; there were no interventions"
    return (
        f"{threshold}; the largest was {largest.cause.value} with {largest.count} "
        f"on {largest.tickets} tickets"
    )


def _counts_block(
    workspace: Workspace,
    window: InterventionWindow,
    attributable: list[Intervention],
    top: CauseTally,
) -> str:
    """The weekly counts, between markers so the next review replaces them in place.

    `attributable` is the population the tally was taken over, not
    `window.interventions`: the share, the shapes and the per-ticket breakdown
    all have to cite the same rows the headline count came from, or the ticket
    prints a person numerator over a mixed denominator and evidence drawn from
    episodes the count excluded.
    """
    rows = [i for i in attributable if i.cause is top.cause]
    total = len(attributable)
    share = round(100 * top.count / total) if total else 0
    finished = len(window.finished)
    shapes = Counter(text_shape(i.detail) for i in rows).most_common(_SHAPES_LISTED)
    per_ticket = Counter(i.ticket_id for i in rows if i.ticket_id).most_common(_TICKETS_LISTED)
    lines = [
        _BLOCK_START,
        "## Weekly intervention review",
        "",
        f"{window.since:%Y-%m-%d} to {window.until:%Y-%m-%d} in {workspace.slug}: "
        f"{top.count} {top.cause.value} interventions on {top.tickets} tickets, "
        f"{share}% of all {total}. {finished} tickets finished in the same window.",
        "",
        "Most common shapes:",
        *[f"- {n}x {shape or '(no detail)'}" for shape, n in shapes],
        "",
        "Tickets hit most:",
        *[f"- {_label(window, tid)}: {n}" for tid, n in per_ticket],
        "",
        "Rewritten by each weekly review (services.intervention_review) while this ticket is "
        "open. Earlier weeks are in intervention_review_runs.",
        _BLOCK_END,
    ]
    return "\n".join(lines)


def _label(window: InterventionWindow, ticket_id: str | None) -> str:
    ticket = window.tickets.get(ticket_id) if ticket_id else None
    return ticket.external_id if ticket is not None else (ticket_id or "")


def _filed_description(workspace: Workspace, top: CauseTally, block: str) -> str:
    cause = top.cause.value
    return "\n".join(
        [
            f"The weekly intervention review found {cause} to be the largest recurring cause "
            f"of operator interventions in {workspace.slug}. People had to step in "
            f"{top.count} times, on {top.tickets} tickets, in {REVIEW_DAYS} days. No open "
            "ticket covered it.",
            "",
            "Work it with the absorb-adapt method (agent_context/skills/absorb-adapt/SKILL.md). "
            "Read the interventions behind these counts (loregarden_intervention_metric for "
            "the workspace, starting with the shapes and tickets below), find the one friction "
            "that repeats, and land the guard that stops it.",
            "",
            block,
        ]
    )
