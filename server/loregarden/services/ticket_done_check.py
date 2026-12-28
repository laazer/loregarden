"""Whether one ticket is finished, read from what is recorded, not from its state.

A ticket in state ``done`` has passed its stages. It is finished only when
its work is on the base and every criterion was answered for. This reads
the same records the gate and the delivery card read (`criterion_review`,
`base_delivery`), so the triage thread is told what the page shows.
"""

from __future__ import annotations

from dataclasses import dataclass

from loregarden.models.domain import CriterionDisposition, Delivery, DeliveryView, Ticket
from loregarden.services.base_delivery import delivery_of
from loregarden.services.criterion_review import ReviewCriterion, review_criteria
from loregarden.services.discovered_work import owned_children
from sqlmodel import Session

#: How many unproven criteria are quoted before the rest are counted.
NAMED = 3


@dataclass(frozen=True)
class TicketDoneCheck:
    ticket: Ticket
    delivery: DeliveryView
    criteria: list[ReviewCriterion]
    #: Direct children, for a ticket split into parts; empty for a leaf.
    parts: list[Ticket]

    @property
    def unproven(self) -> list[str]:
        return [c.text for c in self.criteria if c.disposition is None]

    @property
    def parts_on_base(self) -> int:
        return sum(1 for part in self.parts if part.on_base_sha)

    @property
    def finished(self) -> bool:
        if self.parts:
            return self.parts_on_base == len(self.parts) and not self.unproven
        return self.delivery.state is Delivery.ON_BASE and not self.unproven


def ticket_done_check(session: Session, ticket: Ticket) -> TicketDoneCheck:
    return TicketDoneCheck(
        ticket=ticket,
        delivery=delivery_of(session, ticket),
        criteria=review_criteria(session, ticket),
        parts=list(session.exec(owned_children(ticket.id)).all()),
    )


def done_check_lines(check: TicketDoneCheck) -> list[str]:
    """The check as prompt lines: one verdict line, then what is left."""
    ticket = check.ticket
    verdict = "FINISHED" if check.finished else "NOT finished"
    return [
        f"Done check for {ticket.external_id}: {verdict}.",
        f"- Stage: {ticket.workflow_stage_key or '—'} ({ticket.workflow_stage_status.value}); "
        f"state {ticket.state.value}",
        _delivery_line(check.delivery),
        *_parts_lines(check),
        *_criteria_lines(check.criteria),
    ]


def _delivery_line(delivery: DeliveryView) -> str:
    if delivery.state is Delivery.ON_BASE:
        return f"- Delivery: on {delivery.base or 'main'} at {delivery.on_base_sha[:9]}"
    if delivery.state is Delivery.LANDED_NOT_ON_BASE:
        held = (
            f"; its publish failed: {delivery.publish_failure}" if delivery.publish_failure else ""
        )
        return (
            f"- Delivery: landed on {delivery.branch or 'its branch'}, not on "
            f"{delivery.base or 'main'} yet (carried by {delivery.root_ref}'s publish{held})"
        )
    return "- Delivery: not landed"


def _parts_lines(check: TicketDoneCheck) -> list[str]:
    if not check.parts:
        return []
    off = [p for p in check.parts if not p.on_base_sha]
    named = ", ".join(p.external_id for p in off[:NAMED])
    more = f" and {len(off) - NAMED} more" if len(off) > NAMED else ""
    left = f"; not on main: {named}{more}" if off else ""
    return [f"- Parts: {check.parts_on_base} of {len(check.parts)} on main{left}"]


def _criteria_lines(criteria: list[ReviewCriterion]) -> list[str]:
    if not criteria:
        return ["- Criteria: none written"]
    counts = {d: sum(1 for c in criteria if c.disposition is d) for d in CriterionDisposition}
    waived = counts[CriterionDisposition.WAIVED]
    answered = counts[CriterionDisposition.MET] + counts[CriterionDisposition.DELEGATED] + waived
    line = (
        f"- Criteria: {answered} of {len(criteria)} answered for "
        f"(met {counts[CriterionDisposition.MET]}, delegated {counts[CriterionDisposition.DELEGATED]}"
        f"{f', waived {waived}' if waived else ''})"
    )
    if counts[CriterionDisposition.PERSON]:
        line += f"; {counts[CriterionDisposition.PERSON]} for the operator to judge at the gate"
    unproven = [c.text for c in criteria if c.disposition is None]
    if not unproven:
        return [line]
    quoted = [f"  - no proof recorded: {text}" for text in unproven[:NAMED]]
    more = [f"  - and {len(unproven) - NAMED} more with no proof"] if len(unproven) > NAMED else []
    return [line, *quoted, *more]
