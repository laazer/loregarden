"""A block reason names its cause, rebuilt from the failure's own words when it does not.

`db.block_text_guard` refuses a new reason that only points at the Timeline
tab. Two blocked tickets on the live database already held one when that
landed (lg-tickets-reach-2976): blob-mesh-surface-92, "Transition gate failed
at 'implement' — see the Timeline tab for details.", whose gate had said
"todo_validation_check FAIL — Todo snapshot artifact is invalid"; and
lmkr-execution-leaves-91, lefthook's banner cut off before its first word. The
six tickets this ticket was filed for said the same until their usage limits
parked them (lg-tickets-reach-2983).

The words were never lost: the writer that cut the reason filed the whole
failure as an ERROR artifact. `reason_from_latest_error` reads it back, and the
invariant puts its opening where the pointer was.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import Artifact, ArtifactKind, InvariantReentry, Ticket, TicketState
from loregarden.models.domain.block_kinds import names_a_cause
from loregarden.services.artifact_service import inline_block_reason
from loregarden.services.invariants import Invariant, Violation
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)


class _ErrorContent(BaseModel):
    model_config = ConfigDict(extra="ignore")

    message: str = ""
    stage_key: str = ""


def _error_message(artifact: Artifact) -> _ErrorContent | None:
    try:
        return _ErrorContent.model_validate_json(artifact.content_json or "{}")
    except ValidationError:
        logger.warning(
            "Error artifact %s on ticket %s is not readable; skipped when rebuilding a "
            "block reason",
            artifact.id,
            artifact.ticket_id,
            exc_info=True,
        )
        return None


def reason_from_latest_error(session: Session, ticket: Ticket, stage_key: str) -> str:
    """The latest ERROR artifact's words for this stage, cut to fit; "" when none has any.

    An artifact for another stage is used only when this stage has none, since
    a stage's own failure is the one its block is about.
    """
    artifacts = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.ERROR)
        .order_by(col(Artifact.created_at).desc())
    ).all()
    fallback = ""
    for artifact in artifacts:
        content = _error_message(artifact)
        if content is None or not names_a_cause(content.message):
            continue
        reason = inline_block_reason(content.message, stage_key)
        if content.stage_key == stage_key or artifact.title.endswith(f"— {stage_key}"):
            return reason
        fallback = fallback or reason
    return fallback


def _causeless(session: Session) -> list[Ticket]:
    blocked = session.exec(
        select(Ticket).where(Ticket.state == TicketState.BLOCKED, Ticket.blocking_issues != "")
    ).all()
    return [ticket for ticket in blocked if not names_a_cause(ticket.blocking_issues)]


def block_reasons_with_no_cause(session: Session) -> list[Violation]:
    """Entered at the ticket's last update, the nearest record of when it was blocked."""
    return [
        Violation(
            subject_id=ticket.id,
            ticket_id=ticket.id,
            entered_at=ticket.updated_at,
            detail=(
                f"{ticket.external_id} is blocked with a reason that names no cause: "
                f"{ticket.blocking_issues[:120]!r}"
            ),
        )
        for ticket in _causeless(session)
    ]


def name_the_cause(session: Session, violations: Sequence[Violation]) -> int:
    """Put the failure's own words where the pointer was. Returns how many were rebuilt."""
    wanted = {violation.subject_id for violation in violations}
    rebuilt: list[str] = []
    unread: list[str] = []
    for ticket in _causeless(session):
        if ticket.id not in wanted:
            continue
        reason = reason_from_latest_error(session, ticket, ticket.workflow_stage_key)
        if not reason:
            unread.append(ticket.external_id)
            continue
        ticket.blocking_issues = reason
        session.add(ticket)
        rebuilt.append(ticket.external_id)
    session.commit()
    if rebuilt:
        logger.warning(
            "Rebuilt %d block reason(s) that named no cause from their error artifacts: %s",
            len(rebuilt),
            ", ".join(rebuilt[:20]),
        )
    if unread:
        logger.warning(
            "%d blocked ticket(s) name no cause and have no error artifact to rebuild one "
            "from; open each and re-block it with its cause: %s",
            len(unread),
            ", ".join(unread[:20]),
        )
    return len(rebuilt)


BLOCK_REASONS_NAME_A_CAUSE = Invariant(
    name="block_reasons_name_a_cause",
    ticket="lg-tickets-reach-2976",
    statement=(
        "a blocked ticket's blocking_issues says what blocked it, not only 'see the Timeline tab'"
    ),
    detect=block_reasons_with_no_cause,
    repair=name_the_cause,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 5),
    prevented_by=(
        "server/tests/test_block_cause.py"
        "::test_every_reachable_writer_refuses_a_reason_that_names_no_cause"
    ),
)
