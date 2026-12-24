"""Finish a ticket parked on its terminal stage, because nothing else will.

Every other recovery path in this control plane works by dispatching an agent
on the stage that stopped: the repair turn re-arms it under the repair agent,
a requeue sets it PENDING for its own agent, a scope reroute pins a sibling.
The terminal stage has no agent, so none of them apply to it — and the one
thing that *does* run it, `finalize_workflow` from the orchestrator loop, is
reached only while an orchestration is alive.

That leaves a hole with no floor. `_finish_workflow` lands the work before it
marks the terminal stage done, and a failed landing blocks from there (768).
The orchestration finishes BLOCKED in the same second. When the landing's
cause is then cleared — the conflict resolved by hand, the target's ref put
back — clearing the block returns the terminal stage to PENDING, which is a
state only an orchestration loop consumes, and there is no longer a loop. The
ticket reads `in_progress`, with no blocking text, on a stage no dispatcher
will ever select: alive-looking and dead.

lg-initiatives-cross-754 sat exactly that way for three hours after its
conflict was resolved, and would have sat there indefinitely.

So the sweep retries the finish. It selects only tickets nothing live can
account for — no agent run, no orchestration — and hands each to
`finalize_workflow`, which is the same call the orchestrator would make. If
the landing now succeeds the ticket lands and derives done. If it still fails
it blocks again *with git's own reason*, which is visible, and a BLOCKED stage
is no longer PENDING, so the sweep does not select it twice.

A conflict is the exception: with `auto_resolve_conflicts` the landing arms a
resolver instead of blocking, which leaves the stage PENDING under the repair
pin. Only an orchestration consumes that pin, and the sweep runs because there
is none, so it starts one (`serve_stranded_resolver`) or blocks. A ticket
already holding the pin is not selected again: re-landing it would only arm
the same pin and log another dispatch, which is how six tickets looped every
~90s on 2026-11-27.
"""

from __future__ import annotations

import logging

from loregarden.agents.registry import REPAIR_AGENT_ID
from loregarden.core.workflow_terminal import find_terminal_stage
from loregarden.models.domain import (
    AgentRun,
    OrchestrationRun,
    OrchestratorDecision,
    StageStatus,
    Ticket,
    TicketState,
)
from loregarden.models.domain.status_groups import SETTLED_TICKET_STATES, UNFINISHED_RUN_STATUSES
from loregarden.services.block_repair import repair_pinned
from loregarden.services.discovered_work import has_owned_children
from loregarden.services.land_ticket import landing_would_succeed
from loregarden.services.landing import parked_on_failed_landing
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_run_start import LIVE_ORCHESTRATION_STATUSES
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from loregarden.services.stranded_resolver_pins import serve_stranded_resolver
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.workflow_service import resolve_ticket_stages
from loregarden.services.workflow_state import parse_stage_map
from sqlalchemy import ColumnElement
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


def _parked_on_terminal_stage(session: Session, ticket: Ticket) -> bool:
    """Whether this ticket's cursor sits on its own terminal stage, unfinished.

    The ticket row's `workflow_stage_status` describes the stage the cursor
    *left*, not the one it is on, so the stage map is the authority — the same
    reason `_finish_workflow` reads it rather than the row.
    """
    _, stages = resolve_ticket_stages(session, ticket)
    if not stages:
        return False
    terminal = find_terminal_stage(stages)
    if terminal is None or ticket.workflow_stage_key != terminal.key:
        return False
    instance, _ = OrchestrationService(session).ensure_workflow_instance(ticket, commit=False)
    if instance is None:
        return False
    return parse_stage_map(instance, stages).get(terminal.key) is StageStatus.PENDING


def _has_children(session: Session, ticket: Ticket) -> bool:
    return has_owned_children(session, ticket.id)


def _nothing_live_behind() -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    """Filters keeping out a ticket with a run or an orchestration still live.

    Both sweeps act on a ticket nothing is working on; acting under a live run
    would race it for the same stage.
    """
    live_run_tickets = select(AgentRun.ticket_id).where(
        col(AgentRun.status).in_(UNFINISHED_RUN_STATUSES)
    )
    live_orch_tickets = select(OrchestrationRun.ticket_id).where(
        col(OrchestrationRun.status).in_(LIVE_ORCHESTRATION_STATUSES)
    )
    return col(Ticket.id).not_in(live_run_tickets), col(Ticket.id).not_in(live_orch_tickets)


def finish_parked_terminal_tickets(
    session: Session, *, ticket_id: str | None = None
) -> list[Ticket]:
    """Finish every ticket parked on its terminal stage. Returns the ones tried.

    `ticket_id` narrows the sweep to one ticket, for a test or an operator
    asking about a specific one.
    """
    query = select(Ticket).where(
        Ticket.workflow_stage_status == StageStatus.PENDING,
        # A ticket in one of these has been decided; finishing it would overwrite the
        # decision. PARKED joins the terminal two for the reason `queue_repair` gives:
        # someone set it aside on purpose.
        col(Ticket.state).not_in(SETTLED_TICKET_STATES),
        # An operator who set the state by hand has decided, and `state_locked`
        # is how that is recorded; finishing past it would overwrite them.
        col(Ticket.state_locked).is_(False),
        *_nothing_live_behind(),
        # A resolver pin is `stranded_resolver_pins`' to serve, not a landing to retry.
        Ticket.next_agent != REPAIR_AGENT_ID,
    )
    if ticket_id:
        query = query.where(Ticket.id == ticket_id)

    orch = OrchestrationService(session)
    finished: list[Ticket] = []
    for ticket in session.exec(query).all():
        if not _parked_on_terminal_stage(session, ticket):
            continue
        # A parent's terminal stage summarises its children rather than landing
        # work of its own; that is `_finalize_aggregator_parent`'s, and it needs
        # the orchestration run this sweep does not have.
        if _has_children(session, ticket):
            continue
        stage_key = ticket.workflow_stage_key
        try:
            orch.finalize_workflow(ticket)
        except ValueError:
            # Not silent: the ticket stays parked and the next sweep will try
            # again, so the reason has to be readable now.
            logger.warning(
                "Could not finish ticket %s parked on its terminal stage",
                ticket.external_id,
                exc_info=True,
            )
            session.rollback()
            continue
        if repair_pinned(ticket, stage_key):
            serve_stranded_resolver(session, ticket)
        record_orchestrator_decision(
            session,
            ticket,
            decision=OrchestratorDecision.FINISHED_PARKED_TERMINAL_STAGE,
            stage_key=stage_key,
            reason=(
                f"Ticket sat on terminal stage '{stage_key}' with no orchestration to finish "
                f"it; retried the finish, which ended {ticket.state.value}."
            ),
            evidence={"state": ticket.state.value, "landed_sha": ticket.landed_sha},
        )
        finished.append(ticket)
    if finished:
        logger.warning(
            "Finished %d ticket(s) parked on a terminal stage: %s",
            len(finished),
            ", ".join(t.external_id for t in finished),
        )
    return finished


def finish_tickets_whose_landing_cleared(
    session: Session, *, ticket_id: str | None = None
) -> list[Ticket]:
    """Finish tickets blocked on their terminal stage whose landing would now succeed.

    The sweep above leaves a BLOCKED terminal stage alone on purpose: a
    landing that conflicts would conflict again every pass. But the block
    outlives its cause. 782's conflict was resolved and landed by hand, and the
    ticket stayed blocked until someone requeued it and started an
    orchestration with nothing to do but notice (lg-milestone-that-928).

    So this asks git, read-only, whether the landing would succeed now: the
    branch already contained in its target, or merging cleanly into it. Only
    then is the ticket handed to `finalize_workflow`, which lands and derives
    done. A landing that would still conflict is not selected again, so this
    retries nothing that has not changed.
    """
    return finish_cleared_landings(
        session, tickets_whose_landing_cleared(session, ticket_id=ticket_id)
    )


def tickets_whose_landing_cleared(
    session: Session, *, ticket_id: str | None = None
) -> list[Ticket]:
    """Tickets blocked by their landing, with nothing live behind them, whose
    landing git now says would succeed. Read-only."""
    query = select(Ticket).where(
        Ticket.state == TicketState.BLOCKED,
        # An initiative has no workspace (ck_tickets_workspace_binding), so nothing to land.
        col(Ticket.workspace_id).is_not(None),
        col(Ticket.state_locked).is_(False),
        *_nothing_live_behind(),
    )
    if ticket_id:
        query = query.where(Ticket.id == ticket_id)

    cleared: list[Ticket] = []
    for ticket in session.exec(query).all():
        workspace = workspace_for_ticket(session, ticket)
        if (
            workspace is not None
            and parked_on_failed_landing(session, ticket)
            and not _has_children(session, ticket)
            and landing_would_succeed(session, ticket, workspace)
        ):
            cleared.append(ticket)
    return cleared


def finish_cleared_landings(session: Session, tickets: list[Ticket]) -> list[Ticket]:
    """Hand each of ``tickets`` to `finalize_workflow`. Returns the ones that ended done.

    Selection is git's read-only prediction that the landing would succeed; the
    finish is what happened. The decision row says which: 160 of the first 195
    rows said "the landing now succeeds" about a finish that blocked again, and
    12 more about one that armed a resolver.
    """
    orch = OrchestrationService(session)
    finished: list[Ticket] = []
    for ticket in tickets:
        stage_key = ticket.workflow_stage_key
        try:
            orch.finalize_workflow(ticket)
        except ValueError:
            logger.warning(
                "Could not finish ticket %s whose landing cleared",
                ticket.external_id,
                exc_info=True,
            )
            session.rollback()
            continue
        record_orchestrator_decision(
            session,
            ticket,
            decision=OrchestratorDecision.FINISHED_CLEARED_LANDING,
            stage_key=stage_key,
            reason=_cleared_landing_reason(stage_key, ticket.state),
            evidence={"state": ticket.state.value, "landed_sha": ticket.landed_sha},
        )
        if ticket.state is TicketState.DONE:
            finished.append(ticket)
    if finished:
        logger.warning(
            "Finished %d ticket(s) whose landing block had cleared: %s",
            len(finished),
            ", ".join(t.external_id for t in finished),
        )
    return finished


def _cleared_landing_reason(stage_key: str, state: TicketState) -> str:
    """The history-rail sentence for one finish, by the state it actually reached."""
    blocked = f"Ticket was blocked on terminal stage '{stage_key}' by its landing"
    if state is TicketState.DONE:
        return f"{blocked}, and the landing now succeeds; finished it, which ended done."
    return (
        f"{blocked}. Git said the landing would now succeed, so the finish was retried, "
        f"but the landing did not complete: the ticket ended {state.value}."
    )
