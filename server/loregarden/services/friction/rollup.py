"""The initiative's friction roll-up: one field on the plan view.

Answers one sentence from the operator's side: "which loops under this
initiative keep forcing a person to step in, how often, and which workspace
owns the fix?" A roll-up that cannot be read back as that sentence is not done,
whatever it renders.

**Two different joins meet here, and conflating them is the quiet defect.** A
loop belongs to a GROUP by its `proposed_owner_workspace` — the workspace that
owns the FIX, which need not be the workspace of any ticket it was filed on.
A loop is COUNTED by the tickets its evidence was filed on: it is under this
initiative iff at least one evidence row was filed on a ticket in the
initiative's own plan graph, and `evidence_count` counts only those rows. A
build that counts every evidence row of the loop reads high and looks right,
and the number the operator decides against is wrong.

`ticket_ids_in_plan_graph` is the ONE definition of that scope, shared with the
per-loop evidence read (`evidence.py`), because `len(evidence)` must equal that
loop's `evidence_count` in the same plan payload. Two spellings of one scope is
how a count and the list beneath it come to disagree.

Every order is stated and total, because the panel polls this every 30 seconds
and an order that falls through to whatever SQLite returned makes headings swap
while the operator is reading them:

* groups by loop count descending, then slug ascending;
* loops by evidence count descending, then `last_seen_at` descending, then
  `loop_key` ascending;
* incomplete records by `ticket_external_id` ascending, then loop name.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from loregarden.models.domain import Ticket
from loregarden.models.domain.friction_tables import FrictionEvidence, FrictionLoop
from loregarden.models.domain.initiative_schemas import (
    FrictionGroup,
    FrictionIncompleteRow,
    FrictionLoopRow,
    FrictionRollUp,
)
from loregarden.services.friction.record import answers_missing_for
from loregarden.services.friction.schemas import later_exits
from loregarden.services.initiative_graph import PlanContext, build_plan
from sqlmodel import Session, col, select


def ticket_ids_in_plan_graph(ctx: PlanContext) -> list[str]:
    """The initiative's OWN work items. Outside prerequisites are someone
    else's plan, and a loop filed on one is not this initiative's friction."""
    return [node.id for node in ctx.graph.nodes.values() if not node.external]


def plan_graph_ticket_ids(session: Session, initiative: Ticket, *, now: datetime) -> list[str]:
    """`ticket_ids_in_plan_graph` for a caller that has no `PlanContext` yet.

    The evidence endpoint's entry point. It builds the same plan the roll-up was
    computed from, so the endpoint's scope cannot drift from the count's.
    """
    return ticket_ids_in_plan_graph(build_plan(session, initiative, now=now))


def _evidence_in_scope(session: Session, ticket_ids: list[str]) -> list[FrictionEvidence]:
    if not ticket_ids:
        return []
    return list(
        session.exec(
            select(FrictionEvidence).where(col(FrictionEvidence.ticket_id).in_(ticket_ids))
        ).all()
    )


def _loops_by_id(session: Session, loop_ids: set[str]) -> dict[str, FrictionLoop]:
    if not loop_ids:
        return {}
    rows = session.exec(select(FrictionLoop).where(col(FrictionLoop.id).in_(loop_ids))).all()
    return {row.id: row for row in rows}


def _external_ids(session: Session, ticket_ids: set[str]) -> dict[str, str]:
    if not ticket_ids:
        return {}
    rows = session.exec(select(Ticket).where(col(Ticket.id).in_(ticket_ids))).all()
    return {row.id: row.external_id or row.id for row in rows}


def _loop_row(loop: FrictionLoop, evidence_count: int) -> FrictionLoopRow:
    return FrictionLoopRow(
        loop_key=loop.loop_key,
        loop=loop.loop,
        role=loop.role,
        cheapest_exit=loop.proposed_exit,
        later_exits=later_exits(loop.role, loop.proposed_exit),
        evidence_count=evidence_count,
        last_seen_at=loop.last_seen_at,
    )


def friction_rollup(session: Session, ctx: PlanContext) -> FrictionRollUp:
    """The roll-up for the plan `ctx` was built from.

    Takes the context rather than an id so the plan page's single read computes
    this too, the way `done_ledger` does — `GET /api/initiatives/{id}/plan` and
    `loregarden_get_initiative_plan` then cannot return two answers.
    """
    rows = _evidence_in_scope(session, ticket_ids_in_plan_graph(ctx))
    if not rows:
        return FrictionRollUp()

    counts: dict[str, int] = defaultdict(int)
    first_filing: dict[str, FrictionEvidence] = {}
    for row in rows:
        counts[row.loop_id] += 1
        held = first_filing.get(row.loop_id)
        # The EARLIEST filing names an incomplete record's ticket: the loop is
        # one row with many filings, and the first is where it came from.
        if held is None or (row.created_at, row.id) < (held.created_at, held.id):
            first_filing[row.loop_id] = row
    loops = _loops_by_id(session, set(counts))
    externals = _external_ids(session, {row.ticket_id for row in first_filing.values()})

    grouped: dict[str, list[FrictionLoopRow]] = defaultdict(list)
    incomplete: list[FrictionIncompleteRow] = []
    for loop_id, count in counts.items():
        loop = loops.get(loop_id)
        if loop is None:
            continue
        missing = answers_missing_for(loop)
        if missing:
            # Never a loop row: a not-actionable record is one line above the
            # groups, naming what it is missing and where to go and repair it.
            filing = first_filing[loop_id]
            incomplete.append(
                FrictionIncompleteRow(
                    loop=loop.loop,
                    missing=missing,
                    ticket_external_id=externals.get(filing.ticket_id, ""),
                )
            )
            continue
        grouped[loop.proposed_owner_workspace].append(_loop_row(loop, count))

    groups = [
        FrictionGroup(
            workspace_slug=slug,
            loop_count=len(loop_rows),
            loops=sorted(
                loop_rows,
                key=lambda row: (-row.evidence_count, -row.last_seen_at.timestamp(), row.loop_key),
            ),
        )
        for slug, loop_rows in grouped.items()
    ]
    groups.sort(key=lambda group: (-group.loop_count, group.workspace_slug))
    return FrictionRollUp(
        groups=groups,
        incomplete=sorted(incomplete, key=lambda row: (row.ticket_external_id, row.loop)),
        total_loops=sum(group.loop_count for group in groups),
    )
