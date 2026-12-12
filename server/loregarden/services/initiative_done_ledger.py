"""Whether an initiative is finished, counted the way finished has to mean.

The plan's ``done`` is the ticket state, and a parent reaches it by rollup the
moment its last child settles. In init-pre-tinkercg-3 (2026-11-12) the triage
thread reported lg-milestone-that-1429 done, and a turn later found its 31
files were only on a local branch: no landing, no PR, nothing on main. A
thread told to finish an initiative stops at the first ``done`` it believes,
so it needs a count that does not believe that one.

Finished here means every work-bearing ticket (a leaf of the plan) is closed
and every ``done`` leaf's work is on its workspace's base. Each leaf lands in
exactly one bucket, so the buckets sum to the total and nothing is counted
twice or dropped.

"Done, no landing recorded" is a question, not a verdict: on the live database
(2026-12-12, 37 such leaves in init-pre-tinkercg-3) it holds rollups, work
delivered by a PR outside the pipeline, and work closed without delivering.
"""

from __future__ import annotations

from loregarden.models.domain import Ticket, TicketState
from loregarden.models.domain.initiative_schemas import DoneLedgerView, LedgerItem
from loregarden.models.domain.plan_enums import NodeStatus
from loregarden.services.initiative_graph import PlanContext
from loregarden.services.runnable_readiness import leaf_map
from sqlmodel import Session

#: External ids named per bucket in the prompt before "and N more".
NAMED = 8


def _item(ticket: Ticket) -> LedgerItem:
    return LedgerItem(
        id=ticket.id, external_id=ticket.external_id or ticket.id[:8], title=ticket.title
    )


def _ordered(items: list[LedgerItem]) -> list[LedgerItem]:
    return sorted(items, key=lambda i: i.external_id)


def build_done_ledger(ctx: PlanContext, leaves: dict[str, bool]) -> DoneLedgerView:
    """Bucket the plan's own leaves. ``leaves`` is `leaf_map` over the graph's ids.

    Outside prerequisites are someone else's plan and are left out. A parent
    carries no delivery of its own here: its children are the leaves counted.
    """
    on_base: list[LedgerItem] = []
    landed: list[LedgerItem] = []
    unlanded: list[LedgerItem] = []
    dropped: list[LedgerItem] = []
    open_by_status: dict[NodeStatus, list[LedgerItem]] = {}
    for node in ctx.graph.nodes.values():
        if node.external or not leaves.get(node.id, True):
            continue
        ticket = node.ticket
        item = _item(ticket)
        if ticket.state == TicketState.WONT_DO:
            dropped.append(item)
        elif ticket.state == TicketState.DONE:
            if ticket.on_base_sha:
                on_base.append(item)
            elif ticket.landed_sha:
                landed.append(item)
            else:
                unlanded.append(item)
        else:
            open_by_status.setdefault(node.status, []).append(item)
    open_count = sum(len(items) for items in open_by_status.values())
    total = len(on_base) + len(landed) + len(unlanded) + len(dropped) + open_count
    return DoneLedgerView(
        on_base=_ordered(on_base),
        landed_not_on_base=_ordered(landed),
        done_not_landed=_ordered(unlanded),
        dropped=_ordered(dropped),
        open_by_status={status: _ordered(items) for status, items in open_by_status.items()},
        total=total,
        open_count=open_count,
        finished=total > 0 and open_count == 0 and not landed and not unlanded,
    )


def done_ledger(session: Session, ctx: PlanContext) -> DoneLedgerView:
    return build_done_ledger(ctx, leaf_map(session, list(ctx.graph.nodes)))


def _named(items: list[LedgerItem]) -> str:
    shown = ", ".join(i.external_id for i in items[:NAMED])
    more = len(items) - NAMED
    return shown + (f", and {more} more" if more > 0 else "")


#: Open statuses in the order a finisher works them: what stops progress first.
OPEN_ORDER = (
    NodeStatus.BLOCKED,
    NodeStatus.NEEDS_PERSON,
    NodeStatus.READY,
    NodeStatus.RUNNING,
    NodeStatus.WAITING,
)


def ledger_lines(ledger: DoneLedgerView) -> list[str]:
    """The ledger as prompt lines: the headline count, then each non-empty bucket by name."""
    if ledger.total == 0:
        return ["Done ledger: the plan has no work items yet. Nothing can finish until it does."]
    settled = len(ledger.on_base) + len(ledger.dropped)
    lines = [
        f"Done ledger: {settled} of {ledger.total} work items settled on main "
        f"({len(ledger.on_base)} on main, {len(ledger.dropped)} won't-do). "
        + ("FINISHED." if ledger.finished else "NOT finished.")
    ]
    if ledger.done_not_landed:
        lines.append(
            f"- done, no landing recorded ({len(ledger.done_not_landed)}): "
            f"{_named(ledger.done_not_landed)}"
        )
    if ledger.landed_not_on_base:
        lines.append(
            f"- landed, not on main yet ({len(ledger.landed_not_on_base)}): "
            f"{_named(ledger.landed_not_on_base)}"
        )
    rest = [s for s in ledger.open_by_status if s not in OPEN_ORDER]
    for status in (*OPEN_ORDER, *rest):
        items = ledger.open_by_status.get(status, [])
        if items:
            lines.append(f"- open, {status.value} ({len(items)}): {_named(items)}")
    return lines
