"""What the Ticket Studio post-commit review pass READS, and whose children it reads.

`ensure_reviews_for_tickets` is the commit's last step. Over the 121-item reference
plan it ran 121 `session.get(Ticket, …)`, one per candidate id, and
`ensure_review_child` then ran `owned_children` once per candidate on top — a read
per row for a question one grouped query answers (lg-carry-product-3348).

Two things are pinned here, and the second is behaviour rather than speed:

* **C7 — grouped, not per candidate.** The read count must not grow with the number of
  candidate ids. The ticket's original wording asked for `link_review_to_siblings` to
  read each parent's children once per commit; measured, it already does, at 8 reads
  for the whole commit. The cost is `ensure_reviews_for_tickets`' own per-candidate
  reads, which is what these count.
* **C8 — the same definition of a child.** A grouped children read hand-written from a
  copy of `owned_children`'s filter is one edit away from a review that waits on an
  undecided finding. That is not slower, it is wrong, and no timing test sees it. The
  two tests at the bottom are the ones that do.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from loregarden.models.domain import (
    FindingDecision,
    RunStatus,
    Ticket,
    TicketDiscovery,
    WorkItemType,
    Workspace,
    utcnow,
)
from loregarden.services.integration_review import ensure_reviews_for_tickets
from loregarden.services.tickets.ticket_dependencies import TicketDependencyService
from loregarden.testing.factories import make_agent_run, make_ticket
from sqlalchemy import event
from sqlmodel import Session, select

#: `workflow_service._ID_CHUNK` sets the precedent: batched `IN (...)` reads chunk well
#: inside SQLite's 999-parameter limit. The reference plan's 129 ids are one chunk, so
#: one id read and one grouped children read is the whole budget.
ID_CHUNK = 400

#: Candidate ids handed to the pass in the flatness test, and twice that. Enough that a
#: read per candidate moves the count by dozens, few enough to stay quick.
CANDIDATES = 24


@dataclass(frozen=True)
class Reading:
    statements: int
    ticket_reads: int
    children_reads: int

    def __str__(self) -> str:
        return (
            f"{self.statements} statements, {self.ticket_reads} of them reads of the "
            f"tickets table and {self.children_reads} of them reads of a parent's children"
        )


def _classify(statements: list[str]) -> Reading:
    """Split what ran into the two reads C7 budgets.

    A read of a parent's children is the one that filters on `parent_ticket_id`;
    `owned_children`'s held-out-findings subquery rides along inside it. Everything
    else that touches `tickets` is a read of ticket rows by id.
    """
    ticket_reads, children_reads = 0, 0
    for text in statements:
        flat = " ".join(text.lower().split())
        if "from tickets" not in flat:
            continue
        # The WHERE clause, not the whole statement: a `session.get` selects every
        # column, `tickets.parent_ticket_id` among them, so a substring search over
        # the text calls every row read a children read and the budget never trips.
        _, _, predicate = flat.partition(" where ")
        if "parent_ticket_id" in predicate:
            children_reads += 1
        else:
            ticket_reads += 1
    return Reading(len(statements), ticket_reads, children_reads)


def review_pass_cost(session: Session, candidate_ids: list[str]) -> Reading:
    """What one `ensure_reviews_for_tickets` over ``candidate_ids`` reads."""
    engine = session.get_bind()
    statements: list[str] = []

    def record(_conn, _cursor, statement, _params, _context, _many) -> None:
        statements.append(statement)

    session.expire_all()
    event.listen(engine, "before_cursor_execute", record)
    try:
        ensure_reviews_for_tickets(session, candidate_ids)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    return _classify(statements)


# --- fixtures -----------------------------------------------------------------


def _workspace(session: Session) -> Workspace:
    return session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()


def _plain(session: Session, ticket_id: str, **fields) -> Ticket:
    ticket = make_ticket(session, workspace_id=_workspace(session).id, ticket_id=ticket_id)
    for name, value in fields.items():
        setattr(ticket, name, value)
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def _ineligible_candidates(session: Session, count: int) -> list[str]:
    """Childless FEATURES: the pass reads each one, reads its children, and creates
    nothing.

    A feature rather than a capability, so both of the per-candidate reads the
    criterion names are on the path — `ensure_reviews_for_tickets`' own
    `session.get` AND `ensure_review_child`'s `owned_children`. Childless, so no
    review is due: a candidate that needs one costs a `create_ticket`, and C7 is
    about the reads, so a fixture that also created N tickets would measure the
    create path's growth instead.
    """
    return [
        _plain(session, f"cand-{index}", work_item_type=WorkItemType.FEATURE).id
        for index in range(count)
    ]


@pytest.fixture(name="feature_with_children")
def feature_with_children_fixture(db_session: Session) -> Ticket:
    """A feature with six real children: one integration-review child is due."""
    feature = _plain(db_session, "feat", work_item_type=WorkItemType.FEATURE)
    for index in range(6):
        _plain(db_session, f"child-{index}", parent_ticket_id=feature.id)
    return feature


def _filed_finding(session: Session, source: Ticket, *, decision: FindingDecision | None) -> Ticket:
    """A finding filed as a child of ``source``, at ``decision``.

    A child of ``source`` is a SIBLING of the review child `ensure_review_child`
    creates under it, which is the only position from which `owned_children`'s filter
    decides whether the review waits on it.
    """
    run = make_agent_run(
        session,
        ticket_id=source.id,
        workspace_id=_workspace(session).id,
        run_code=f"run-{decision.value if decision else 'undecided'}",
        status=RunStatus.SUCCEEDED,
    )
    name = decision.value if decision else "undecided"
    filed = _plain(session, f"finding-{name}", parent_ticket_id=source.id)
    session.add(
        TicketDiscovery(
            filed_ticket_id=filed.id,
            source_ticket_id=source.id,
            agent_run_id=run.id,
            filed_at=utcnow(),
            decision=decision,
            decided_by="spec" if decision else "",
            decision_reason="test" if decision else "",
        )
    )
    session.commit()
    return filed


# --- C7: grouped reads, not a read per candidate ---------------------------------


def test_the_review_pass_reads_do_not_grow_with_the_candidate_count(db_session: Session):
    """C7's claim, stated as the thing a grouped query makes true.

    Twice the candidate ids, all inside one 400-id chunk, must cost the same reads:
    today each one costs a `session.get` of its own.
    """
    few = _ineligible_candidates(db_session, CANDIDATES)
    with_few = review_pass_cost(db_session, few)
    many = few + _ineligible_candidates(db_session, 2 * CANDIDATES)[CANDIDATES:]
    with_many = review_pass_cost(db_session, many)

    assert len(many) == 2 * len(few) <= ID_CHUNK
    assert with_many.statements == with_few.statements, (
        f"{len(few)} candidates cost {with_few} and {len(many)} cost {with_many}: the "
        "pass reads per candidate, not per chunk"
    )


def test_the_review_pass_reads_candidates_and_children_once_per_chunk(db_session: Session):
    """C7's budget, literally: at most one id read and one grouped children read per
    400-id chunk, against today's 121 `session.get` plus 120 per-candidate
    `owned_children`."""
    candidates = _ineligible_candidates(db_session, CANDIDATES)

    reading = review_pass_cost(db_session, candidates)

    assert reading.ticket_reads <= 1, (
        f"the pass read ticket rows {reading.ticket_reads} times for {len(candidates)} "
        f"candidates ({reading}); one chunk is one read"
    )
    assert reading.children_reads <= 1, (
        f"the pass read a parent's children {reading.children_reads} times for "
        f"{len(candidates)} candidates ({reading}); one grouped read answers all of them"
    )


def test_the_review_pass_still_creates_and_links_the_review_child(
    db_session: Session, feature_with_children: Ticket
):
    """The grouped reads must not cost the pass its job. A read-count test alone
    passes against a pass that reads once and then does nothing."""
    created = ensure_reviews_for_tickets(db_session, [feature_with_children.id])

    assert len(created) == 1, created
    review = db_session.get(Ticket, created[0])
    assert review is not None and review.is_integration_review
    assert review.parent_ticket_id == feature_with_children.id
    assert set(TicketDependencyService(db_session).prerequisites(review.id)) == {
        f"child-{index}" for index in range(6)
    }


def test_the_review_pass_is_idempotent_and_reads_no_more_the_second_time(
    db_session: Session, feature_with_children: Ticket
):
    """Resuming an interrupted commit runs this pass again. It must create nothing
    twice, and the re-run must not be the expensive arm."""
    first = ensure_reviews_for_tickets(db_session, [feature_with_children.id])
    again = ensure_reviews_for_tickets(db_session, [feature_with_children.id])

    assert again == []
    review = db_session.get(Ticket, first[0])
    assert review is not None
    assert len(TicketDependencyService(db_session).prerequisites(review.id)) == 6


# --- C8: one definition of whose children they are ---------------------------------


def test_an_undecided_finding_is_still_not_a_sibling_the_review_waits_on(
    db_session: Session, feature_with_children: Ticket
):
    """C8. `owned_children` holds out every finding that is not a follow-up, and an
    undecided one is not work yet. A review that waits on it cannot start until
    somebody decides a finding nobody has looked at — the deadlock
    `discovered_work.held_out_ids` exists to prevent, reached through a grouped read
    whose filter was copied rather than shared.
    """
    undecided = _filed_finding(db_session, feature_with_children, decision=None)

    created = ensure_reviews_for_tickets(db_session, [feature_with_children.id])

    review = db_session.get(Ticket, created[0])
    assert review is not None
    prerequisites = set(TicketDependencyService(db_session).prerequisites(review.id))
    assert undecided.id not in prerequisites, (
        "the review waits on an undecided finding: the grouped children read does not "
        "share owned_children's held-out-findings filter"
    )
    assert prerequisites == {f"child-{index}" for index in range(6)}


def test_a_follow_up_finding_is_still_a_sibling_the_review_waits_on(
    db_session: Session, feature_with_children: Ticket
):
    """C8's other half, and the one a filter that simply drops every finding fails.

    A FOLLOW_UP decision makes the finding its parent's work, so the review must run
    after it like any other sibling. Over-excluding is as wrong as under-excluding,
    and only this direction catches it.
    """
    follow_up = _filed_finding(
        db_session, feature_with_children, decision=FindingDecision.FOLLOW_UP
    )

    created = ensure_reviews_for_tickets(db_session, [feature_with_children.id])

    review = db_session.get(Ticket, created[0])
    assert review is not None
    assert follow_up.id in set(TicketDependencyService(db_session).prerequisites(review.id)), (
        "the review does not wait on a follow-up finding, which IS its parent's work"
    )


# --- the break pass -------------------------------------------------------------


@pytest.mark.parametrize(
    "decision",
    [d for d in FindingDecision if d is not FindingDecision.FOLLOW_UP],
    ids=lambda d: d.value,
)
def test_no_decision_but_follow_up_makes_a_finding_a_sibling_the_review_waits_on(
    db_session: Session, feature_with_children: Ticket, decision: FindingDecision
):
    """Kills the filter that only excludes an UNDECIDED finding.

    `held_out_ids` holds out every finding whose decision is not FOLLOW_UP — amended
    became a criterion of its source, dropped is not work at all, deferred is not
    work yet. A grouped read hand-written as `decision IS NULL` passes both of C8's
    two tests and still makes the review wait on a dropped finding, which closes
    nothing and holds the review forever. Only the whole enum catches it, which is
    why the criterion asks for the filter to be SHARED rather than restated.
    """
    finding = _filed_finding(db_session, feature_with_children, decision=decision)

    created = ensure_reviews_for_tickets(db_session, [feature_with_children.id])

    review = db_session.get(Ticket, created[0])
    assert review is not None
    assert finding.id not in set(TicketDependencyService(db_session).prerequisites(review.id)), (
        f"the review waits on a {decision.value} finding; owned_children holds out "
        "every decision but FOLLOW_UP"
    )


def test_the_review_pass_over_no_candidates_runs_no_queries(db_session: Session):
    """The empty case, and the `IN ()` one.

    `PlanCommit.run` reaches this with an empty created-id list on a resume that
    created nothing. A grouped read built without an empty-input guard either emits
    `IN ()` — which SQLite parses but which no index serves — or raises.
    """
    reading = review_pass_cost(db_session, [])

    assert reading.statements == 0, f"an empty candidate list still ran {reading}"


def test_the_grouped_reads_chunk_past_four_hundred_candidates(db_session: Session):
    """The boundary SQLite enforces.

    One `IN (...)` over every candidate passes every count in this file on a 129-item
    plan and raises `OperationalError: too many SQL variables` on the first plan past
    999 — which is exactly the larger plan this ticket exists to make possible. At
    401 candidates the reads must be two chunks, not one statement and not 401.
    """
    candidates = _ineligible_candidates(db_session, ID_CHUNK + 1)
    engine = db_session.get_bind()
    widest: list[int] = []

    def record(_conn, _cursor, _statement, params, _context, _many) -> None:
        widest.append(len(params) if params is not None else 0)

    db_session.expire_all()
    event.listen(engine, "before_cursor_execute", record)
    try:
        ensure_reviews_for_tickets(db_session, candidates)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert max(widest, default=0) <= ID_CHUNK, (
        f"one statement bound {max(widest, default=0)} parameters over "
        f"{len(candidates)} candidates; chunk at {ID_CHUNK}"
    )
    assert len(widest) <= 8, (
        f"{len(widest)} statements over {len(candidates)} candidates: two chunks of "
        "two reads is the budget, not a read per candidate"
    )
