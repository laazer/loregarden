"""Reconcile steps that resume a blocked stage whose cause clears by itself.

Two causes, both of which used to wait for a person who had nothing to decide:

- **A usage limit that has reset.** `run_completion` parks the stage behind a
  `USAGE_LIMIT_WAIT` marker holding the provider's reset time
  (`usage_limit_wait`); this resumes it once that time has passed, or sooner when
  the provider it waits for is released (`provider_limit_release`, or a person's
  clear).
- **A stranded stage.** `settle_stranded_stages` blocks a stage left RUNNING
  with no run and no drive behind it. Nothing judged the work: the run ended
  (a restart, a crash between committing the run and advancing the ticket)
  before its stage was settled. Boot already resumes these
  (`resume_interrupted_orchestrations`); the periodic pass settles them mid-day
  too, and they then sat until the next restart. This resumes them on the same
  pass, charged to the stage's transient-retry budget, so a stage that strands
  every time stops after `max_transient_retries` and stays with a person.

Both go through `requeue_and_plan_resume`, the step network waits use: a drive
that already owns the ticket is left alone, and an external harness or a
cancelled run is requeued for its own driver rather than driven from here.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from loregarden.models.domain import (
    AgentRun,
    Artifact,
    ProviderUnavailability,
    StageStatus,
    Ticket,
)
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.cli_settings import get_ticket_orchestration_runtime
from loregarden.services.interruption_messages import STRANDED_STAGE_MESSAGE
from loregarden.services.orchestration_recovery import (
    InterruptionResume,
    admit_resumes,
    requeue_and_plan_resume,
    schedule_interrupted_resumes,
)
from loregarden.services.provider_fallback import resolve_dispatch_choice
from loregarden.services.provider_unavailability import live_unavailability
from loregarden.services.stages.stage_retry_budget import resolve_stage_retry_budget
from loregarden.services.stages.stage_transient_retry import (
    count_transient_retries,
    recharge_after_requeue,
)
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.unasked_awaits import (
    UNASKED_POINTER,
    UnaskedAwait,
    block_unasked_awaits,
    unasked_awaits,
)
from loregarden.services.usage_limit_wait import (
    UsageLimitWait,
    has_reset,
    pending_usage_limit_waits,
    read_wait,
)
from sqlalchemy import or_
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

USAGE_LIMIT_RESUME_REASON = "The provider's usage limit has reset."
STRANDED_RESUME_REASON = (
    "The stage was left running with no run behind it; nothing judged the work, so it "
    "is re-run automatically."
)
UNASKED_RESUME_REASON = (
    "The stage was left awaiting a person, but no approval asked anyone; it is re-run "
    "so its own gate asks."
)


def _parked_on(ticket: Ticket, stage_key: str) -> bool:
    return (
        ticket.workflow_stage_key == stage_key
        and ticket.workflow_stage_status is StageStatus.BLOCKED
    )


def _start(session: Session, plans: list[tuple[Ticket, InterruptionResume]], why: str) -> list[str]:
    requests, handled = admit_resumes(session, plans)
    schedule_interrupted_resumes(requests)
    if handled:
        logger.warning(
            "%s; resumed %d parked ticket(s) (%d started now): %s",
            why,
            len(handled),
            len(requests),
            ", ".join(handled),
        )
    return handled


def _released_since(
    session: Session, marker: Artifact, wait: UsageLimitWait, ticket: Ticket
) -> bool:
    """Whether the provider this stage would run on was freed after it parked.

    Asked of the provider the stage would dispatch on now, and only when a mark on
    it was cleared since: a wait with no such release keeps its stated time, or a
    stage parked by something no mark records would restart on every pass.
    """
    workspace = workspace_for_ticket(session, ticket)
    if workspace is None:
        return False
    run = session.get(AgentRun, wait.run_id)
    adapter = resolve_dispatch_choice(
        session,
        workspace=workspace,
        ticket_adapter=get_ticket_orchestration_runtime(ticket).cli_adapter,
        agent_id=run.agent_id if run is not None else "",
        ticket_id=ticket.id,
        stage_key=wait.stage_key,
    ).adapter
    if adapter in live_unavailability(session, workspace.id):
        return False
    freed = select(ProviderUnavailability.id).where(
        ProviderUnavailability.adapter == adapter,
        col(ProviderUnavailability.cleared_at) >= marker.created_at,
    )
    return session.exec(freed).first() is not None


def resume_usage_limit_waits(session: Session, *, now: datetime | None = None) -> list[str]:
    """Requeue and restart every stage whose usage limit has reset or been lifted.

    A marker whose ticket is no longer blocked on its stage (a person got there
    first) is dropped without touching the ticket. One not yet due is kept.
    """
    now = now or utcnow()
    plans: list[tuple[Ticket, InterruptionResume]] = []
    for marker in pending_usage_limit_waits(session):
        wait = read_wait(marker)
        if wait is None:
            continue
        ticket = session.get(Ticket, marker.ticket_id)
        if not has_reset(wait, now=now) and (
            ticket is None or not _released_since(session, marker, wait, ticket)
        ):
            continue
        session.delete(marker)
        session.commit()
        if ticket is None or not _parked_on(ticket, wait.stage_key):
            continue
        plan = requeue_and_plan_resume(
            session, ticket, wait.stage_key, reason=USAGE_LIMIT_RESUME_REASON
        )
        if plan is not None:
            plans.append((ticket, plan))
    return _start(session, plans, "Usage limits have reset")


@dataclass(frozen=True)
class _Cause:
    """Why a stage is re-run: the requeue's reason and the retry marker's words."""

    marker: str
    reason: str
    what: str


_STRANDED = _Cause(
    marker="stranded_stage",
    reason=STRANDED_RESUME_REASON,
    what="was stranded with no run behind it",
)
_UNASKED = _Cause(
    marker="unasked_await",
    reason=UNASKED_RESUME_REASON,
    what="was left awaiting a person no approval asked",
)


def _plan_rerun(
    session: Session, ticket: Ticket, stage_key: str, cause: _Cause
) -> InterruptionResume | None:
    """Requeue `stage_key` for a re-run charged to its transient-retry budget.

    None when the budget is spent (the stage failed the same way every time, and
    its block already says it waits for a person) or when `requeue_and_plan_resume`
    declines (a drive owns the ticket, a person cancelled the last one, or an
    external harness drives it and gets the requeued stage back).
    """
    config = resolve_stage_retry_budget(session, ticket)
    spent = count_transient_retries(session, ticket.id, stage_key)
    if spent >= config.max_transient_retries:
        return None
    plan = requeue_and_plan_resume(session, ticket, stage_key, reason=cause.reason)
    # `requeue_stage` hands the stage a fresh budget (it goes through the manual
    # edit's PENDING reset), which deleted the markers this re-run is charged
    # against: a stage that stranded every time re-ran on every pass and the
    # budget above never filled. Re-charge what was spent, plus this re-run if
    # one starts (none does for an outside harness, which gets the stage back).
    charged = spent + (1 if plan is not None else 0)
    recharge_after_requeue(
        session,
        ticket.id,
        stage_key,
        charged=charged,
        reason=cause.marker,
        message=lambda attempt: (
            f"'{stage_key}' {cause.what}; re-run automatically "
            f"(retry {attempt} of {config.max_transient_retries})."
        ),
    )
    return plan


def _detector_block(ticket: Ticket) -> _Cause | None:
    """Which of the two detectors wrote this ticket's block, if either did."""
    if ticket.blocking_issues == STRANDED_STAGE_MESSAGE:
        return _STRANDED
    if ticket.blocking_issues == UNASKED_POINTER.format(stage=ticket.workflow_stage_key):
        return _UNASKED
    return None


def resume_stranded_stages(
    session: Session, *, ticket_ids: Iterable[str] | None = None
) -> list[str]:
    """Re-run every stage blocked as stranded or unasked that still has retry budget.

    Two blocks, one remedy. `settle_stranded_stages` blocks a stage left RUNNING
    with no run; `block_unasked_awaits` blocked a stage left awaiting a person
    nobody asked (blob-mesh-surface-152/153/154 sat in that block from October).
    In both, nothing judged the stage's work and nothing records a question for a
    person, so re-running it is the answer: the run judges the work, and a gate
    stage files its own approval on the way.
    """
    query = select(Ticket).where(
        Ticket.workflow_stage_status == StageStatus.BLOCKED,
        or_(
            Ticket.blocking_issues == STRANDED_STAGE_MESSAGE,
            col(Ticket.blocking_issues).startswith(UNASKED_POINTER.split("{stage}")[0]),
        ),
        col(Ticket.state).not_in(CLOSED_TICKET_STATES),
    )
    if ticket_ids is not None:
        query = query.where(col(Ticket.id).in_(list(ticket_ids)))
    plans: list[tuple[Ticket, InterruptionResume]] = []
    for ticket in session.exec(query).all():
        cause = _detector_block(ticket)
        if cause is None:
            continue
        plan = _plan_rerun(session, ticket, ticket.workflow_stage_key, cause)
        if plan is not None:
            plans.append((ticket, plan))
    return _start(session, plans, "Stranded stages")


def rerun_unasked_awaits(session: Session, items: list[UnaskedAwait]) -> int:
    """Re-run each stage awaiting a person nobody asked; block the ones that cannot be.

    The stage's own gate writer files the approval when the stage runs again, so
    the question gets asked by the code that knows what it is. A stage out of
    retry budget, or one a drive owns or a person stopped, is blocked as before
    (`block_unasked_awaits`), so the operator sees why. Returns how many moved.
    """
    plans: list[tuple[Ticket, InterruptionResume]] = []
    declined: list[UnaskedAwait] = []
    for item in items:
        plan = _plan_rerun(session, item.ticket, item.stage_key, _UNASKED)
        if plan is not None:
            plans.append((item.ticket, plan))
        else:
            declined.append(item)
    started = _start(session, plans, "Stages awaiting a person nobody asked")
    # A stage an outside harness drives was requeued for that harness and no
    # longer awaits; only the ones still awaiting are blocked.
    still = {(found.ticket.id, found.stage_key) for found in unasked_awaits(session)}
    unmoved = [item for item in declined if (item.ticket.id, item.stage_key) in still]
    requeued_for_harness = len(declined) - len(unmoved)
    return len(started) + requeued_for_harness + block_unasked_awaits(session, unmoved)
