"""Invariant: a stage blocked on a usage limit with a known reset is parked to resume.

`run_provider_recovery._block_for_usage_limit` and `parallel_stage._park_on_usage_limit`
record a `USAGE_LIMIT_WAIT` marker whenever the provider names its reset, and
`parked_stage_resume.resume_usage_limit_waits` resumes the stage once it has
passed. A ticket blocked on such a limit with no marker waits for a person who
has nothing to decide. One did on the live database when this landed
(lg-tickets-reach-2983): blob-rust-terrain-112, blocked on 2026-09-29 on "Weekly
usage limit reached. It resets in 6 days.", two weeks before the marker existed,
and still blocked in December, holding its parent blob-rust-terrain-108.

The repair records the marker the writer would have, with the reset read from
the run that died, anchored at that run's end. A reset that has already passed
resumes on the next reconcile pass; if the limit hits again, the stage parks
again with the new reset.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timezone

from loregarden.models.domain import (
    AgentRun,
    BlockKind,
    InvariantReentry,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
)
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.usage_limit_wait import (
    pending_usage_limit_waits,
    read_wait,
    record_usage_limit_wait,
)
from loregarden.services.usage_limits import UsageLimit, run_usage_limit
from sqlalchemy.orm import defer
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Unparked:
    ticket: Ticket
    run: AgentRun
    limit: UsageLimit


def _parked_stages(session: Session) -> set[tuple[str, str]]:
    parked: set[tuple[str, str]] = set()
    for marker in pending_usage_limit_waits(session):
        wait = read_wait(marker)
        if wait is not None:
            parked.add((marker.ticket_id or "", wait.stage_key))
    return parked


def _last_run(session: Session, ticket: Ticket) -> AgentRun | None:
    # stdout is the agent's whole transcript (megabytes); it is read only when
    # stderr does not already name the limit.
    return session.exec(
        select(AgentRun)
        .options(defer(AgentRun.stdout))
        .where(AgentRun.ticket_id == ticket.id, AgentRun.stage_key == ticket.workflow_stage_key)
        .order_by(col(AgentRun.created_at).desc())
    ).first()


def _run_limit(run: AgentRun) -> UsageLimit | None:
    ended = (run.finished_at or run.created_at).replace(tzinfo=timezone.utc)
    return run_usage_limit(run.status, "", run.stderr or "", now=ended) or run_usage_limit(
        run.status, run.stdout or "", "", now=ended
    )


def _unparked(session: Session) -> list[_Unparked]:
    """Blocked stages whose last run died on a limit that names its reset, with no wait."""
    parked = _parked_stages(session)
    found: list[_Unparked] = []
    blocked = session.exec(
        select(Ticket).where(
            Ticket.state == TicketState.BLOCKED,
            Ticket.workflow_stage_status == StageStatus.BLOCKED,
            # Both writers declare a usage limit HARNESS; nothing else can be one.
            Ticket.block_kind == BlockKind.HARNESS,
        )
    ).all()
    for ticket in blocked:
        if (ticket.id, ticket.workflow_stage_key) in parked:
            continue
        run = _last_run(session, ticket)
        if run is None or run.status in (RunStatus.SUCCEEDED, RunStatus.CANCELLED):
            continue
        limit = _run_limit(run)
        if limit is None or limit.reset_at is None or not limit.clears_on_reset:
            continue
        found.append(_Unparked(ticket, run, limit))
    return found


def unparked_usage_limit_blocks(session: Session) -> list[Violation]:
    """Entered when the run that hit the limit ended."""
    return [
        Violation(
            subject_id=item.ticket.id,
            ticket_id=item.ticket.id,
            entered_at=item.run.finished_at or item.run.created_at,
            detail=(
                f"{item.ticket.external_id}'s '{item.ticket.workflow_stage_key}' is blocked on "
                f"a usage limit that resets {item.limit.reset_text or item.limit.reset_at} "
                "with nothing parked to resume it"
            ),
        )
        for item in _unparked(session)
    ]


def park_unparked_usage_limit_blocks(session: Session, violations: Sequence[Violation]) -> int:
    """Record the wait the writer would have; the resume pass takes it from there."""
    wanted = {violation.subject_id for violation in violations}
    repaired = [item for item in _unparked(session) if item.ticket.id in wanted]
    for item in repaired:
        record_usage_limit_wait(
            session,
            item.ticket.id,
            item.ticket.workflow_stage_key,
            run_id=item.run.id,
            reset_at=item.limit.reset_at,
        )
    if repaired:
        logger.warning(
            "Parked %d stage(s) blocked on a usage limit with no wait to resume them: %s",
            len(repaired),
            ", ".join(item.ticket.external_id for item in repaired[:20]),
        )
    return len(repaired)


USAGE_LIMIT_BLOCKS_ARE_PARKED = Invariant(
    name="usage_limit_blocks_are_parked",
    ticket="lg-tickets-reach-2983",
    statement=(
        "a stage blocked on a provider usage limit whose reset is known has a "
        "USAGE_LIMIT_WAIT marker, so the reconcile pass resumes it at the reset"
    ),
    detect=unparked_usage_limit_blocks,
    repair=park_unparked_usage_limit_blocks,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 5),
    prevented_by=(
        "server/tests/test_usage_limit_parking.py"
        "::test_every_writer_of_a_usage_limit_block_parks_the_stage"
    ),
)
