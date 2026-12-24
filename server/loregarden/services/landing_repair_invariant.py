"""No ticket waits at done for a person on a land failure an agent could fix.

A landing refused by its own suite (a FAILED verdict, `VerifyOutcome.agent_fixable`)
arms a repair turn on the terminal stage, as a conflict does
(`landing._offer_landing_repair`, lg-milestone-that-2831). Before that, every
such refusal blocked for a person: blob-sprite-studio-201 and -185 sat at done on
four `ruff` import-order errors.

A refusal that is not a landing writes no receipt, so the newest receipt then
belongs to an earlier attempt and says nothing about this block: the cause is
read from the block's own words first (`landing_uncommitted`'s
`UNCOMMITTED_REFUSAL_MARKER`), through the constant that refusal's own sentence
is built from, so the two spellings cannot drift.

So a ticket blocked on its terminal stage whose newest receipt is agent-fixable,
with auto-resolve on, the repair agent registered and attempts left, is a
landing that should have armed a turn and did not — unless a repair turn started
after that receipt: then the turn was taken, and the repair agent reported the
failure was not the ticket's to fix. Reported, not repaired: the
block has to be cleared for the landing to run again, and clearing a person's
block is a requeue (`loregarden_requeue_ticket`), after which the landing meets
the standing refusal and arms the turn without re-running the suite.
"""

from __future__ import annotations

from datetime import date

from loregarden.agents.registry import REPAIR_AGENT_ID, get_agent
from loregarden.models.domain import (
    AgentRun,
    Artifact,
    ArtifactKind,
    InvariantReentry,
    StageStatus,
    Ticket,
    TicketState,
)
from loregarden.services.block_classification import block_message_for
from loregarden.services.block_repair import repair_turns_spent
from loregarden.services.git.git_automation_config import resolve_git_automation
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.landing import parked_on_failed_landing
from loregarden.services.landing_refused import latest_receipt_verdict
from loregarden.services.landing_uncommitted import UNCOMMITTED_REFUSAL_MARKER
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from sqlmodel import Session, col, select


def _repair_took_the_newest_receipt(session: Session, ticket: Ticket) -> bool:
    """Whether a repair turn on the terminal stage started after the newest receipt.

    A turn that started after the refusal it would fix has had that refusal;
    a landing that fails again writes a newer receipt, and then the question
    is asked afresh.
    """
    receipt_at = session.exec(
        select(Artifact.created_at)
        .where(Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.LAND_VERIFICATION)
        .order_by(col(Artifact.created_at).desc())
        .limit(1)
    ).first()
    if receipt_at is None:
        return False
    return (
        session.exec(
            select(AgentRun.id).where(
                AgentRun.ticket_id == ticket.id,
                AgentRun.stage_key == ticket.workflow_stage_key,
                AgentRun.agent_id == REPAIR_AGENT_ID,
                AgentRun.created_at >= receipt_at,
            )
        ).first()
        is not None
    )


def unrouted_land_failures(session: Session) -> list[Ticket]:
    """Tickets parked at done on an agent-fixable land failure no repair turn took."""
    if get_agent(REPAIR_AGENT_ID) is None:
        return []
    candidates = session.exec(
        select(Ticket)
        .where(Ticket.state == TicketState.BLOCKED)
        .where(Ticket.workflow_stage_status == StageStatus.BLOCKED)
    ).all()
    found: list[Ticket] = []
    for ticket in candidates:
        if not parked_on_failed_landing(session, ticket):
            continue
        if UNCOMMITTED_REFUSAL_MARKER in block_message_for(session, ticket):
            # Read from the BLOCK's own words, not from a receipt. The
            # uncommitted refusal is not a landing and writes none, so the
            # newest receipt belongs to an earlier attempt: on
            # lg-code-knowledge-1335 that was a FAILED agent-fixable one, and
            # this detector reported `invariant_reentered` on every tick for a
            # block no repair turn could take (lg-milestone-that-3250). The
            # right repair there was never "commit your work" either — it was
            # bringing the stale checkout to the tip, which the ref movers now
            # do themselves.
            continue
        verdict = latest_receipt_verdict(session, ticket)
        if verdict is None or verdict.ok or not verdict.agent_fixable:
            continue
        workspace = workspace_for_ticket(session, ticket)
        if workspace is None:
            continue
        automation = resolve_git_automation(workspace, ticket)
        if not automation.auto_resolve_conflicts:
            continue
        if _repair_took_the_newest_receipt(session, ticket):
            # The turn was armed and ran on this very refusal; the ticket is
            # blocked because the repair agent concluded it was not the
            # ticket's to fix (ENOSPC, a flake, a failure already on the
            # target), which its brief tells it to report. 12 of the 13
            # December re-entries were this, not a missing turn.
            continue
        spent = repair_turns_spent(session, ticket, ticket.workflow_stage_key)
        if spent < automation.max_conflict_resolve_attempts:
            found.append(ticket)
    return found


def _detect(session: Session) -> list[Violation]:
    """`entered_at` is the ticket's `updated_at`, the block's own write as far as
    the row can say; a backlog ticket edited after `since` reads as re-entry."""
    return [
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=ticket.updated_at,
            detail=(
                f"{ticket.external_id}: blocked at '{ticket.workflow_stage_key}' on a land "
                "verification an agent could fix, with repair attempts left and none armed"
            ),
        )
        for ticket in unrouted_land_failures(session)
    ]


FIXABLE_LAND_FAILURES_GET_A_REPAIR_TURN = Invariant(
    name="fixable_land_failures_get_a_repair_turn",
    ticket="lg-milestone-that-2831",
    statement=(
        "no ticket is blocked at its terminal stage on an agent-fixable land verification "
        "while repair attempts remain"
    ),
    detect=_detect,
    repair=None,
    unrepaired_action=(
        "requeue the ticket (loregarden_requeue_ticket); its next landing meets the standing "
        "refusal and arms the repair turn without re-running the suite"
    ),
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 11, 30),
    prevented_by=(
        "server/tests/test_landing_verification_repair.py::"
        "test_a_failed_verification_arms_a_repair_turn_instead_of_blocking"
    ),
)
