"""Invariants: no open ticket's latest handoff holds a required item short of complete.

The verdict holds the stage that wrote a handoff on every required item that is
not `complete` (`handoff_requirements.item_holds_stage`, read by
`stage_verdict._handoff_signals`) and reruns the stage. A deferral names work
for a later stage, so the author can never clear it: lg-cycles-one-2891 was
paused by the loop detector on exactly that on 2026-12-07. An `incomplete` or
`blocked` item reruns the stage the same way: fifteen reruns in the fourteen
days to 2026-12-11 (lg-intervention-guards-3260). `handoff_writer` now refuses
every one (`incomplete_handoff_refusal`); these report any handoff stored before
the guard, or by a writer that got past it.

Two invariants, not one, because each guard landed on its own day and `since`
is what tells a backlog row from a re-entry.

Report-only: the handoff is the author's claim, and only a re-run of that stage
can write a corrected one.
"""

from __future__ import annotations

import json
import logging
from datetime import date

from loregarden.models.domain import Artifact, ArtifactKind, InvariantReentry, Ticket
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.handoff_feed import HandoffItemStatus
from loregarden.services.handoff_requirements import RequiredItemView, item_holds_stage
from loregarden.services.invariants import Invariant, Violation
from pydantic import ValidationError
from sqlmodel import Session, col, func, select

logger = logging.getLogger(__name__)


def _held_items(artifact: Artifact, statuses: frozenset[str]) -> list[str]:
    """Keys of the required items a stored handoff holds its stage on, in `statuses`."""
    try:
        handoff = json.loads(artifact.content_json or "{}").get("handoff") or {}
    except (TypeError, ValueError, AttributeError):
        # Not this invariant's state, and the verdict ignores it the same way
        # (`stage_verdict._handoff_signals`); said here so a scan that skipped
        # it is not read as a scan that found it clean.
        logger.warning("Skipping malformed handoff artifact %s", artifact.id, exc_info=True)
        return []
    held: list[str] = []
    for raw in handoff.get("checklist") or []:
        try:
            item = RequiredItemView.model_validate(raw)
        except ValidationError:
            logger.warning("Skipping malformed handoff item in artifact %s", artifact.id)
            continue
        if item_holds_stage(item) and item.status in statuses:
            held.append(item.item_key)
    return held


def _tickets_held_on(session: Session, statuses: frozenset[str], wording: str) -> list[Violation]:
    """Open tickets whose newest handoff holds a required item in `statuses`."""
    newest = (
        select(Artifact.ticket_id, func.max(Artifact.created_at).label("at"))
        .where(Artifact.kind == ArtifactKind.HANDOFF)
        .group_by(Artifact.ticket_id)
        .subquery()
    )
    rows = session.exec(
        select(Artifact, Ticket)
        .join(
            newest,
            (col(Artifact.ticket_id) == newest.c.ticket_id)
            & (col(Artifact.created_at) == newest.c.at),
        )
        .join(Ticket, col(Ticket.id) == col(Artifact.ticket_id))
        .where(Artifact.kind == ArtifactKind.HANDOFF)
        .where(col(Ticket.state).not_in(CLOSED_TICKET_STATES))
    ).all()
    found: list[Violation] = []
    for artifact, ticket in rows:
        keys = _held_items(artifact, statuses)
        if not keys:
            continue
        found.append(
            Violation(
                subject_id=artifact.id,
                ticket_id=ticket.id,
                entered_at=artifact.created_at,
                detail=(
                    f"{ticket.external_id}'s latest handoff {wording} required item(s) "
                    f"{', '.join(keys)}, which hold the stage that wrote it until complete"
                ),
            )
        )
    return found


_DEFERRED = frozenset({HandoffItemStatus.DEFERRED.value})
_UNFINISHED = frozenset({HandoffItemStatus.INCOMPLETE.value, HandoffItemStatus.BLOCKED.value})


def tickets_held_on_a_required_deferral(session: Session) -> list[Violation]:
    """Open tickets whose newest handoff defers a required item."""
    return _tickets_held_on(session, _DEFERRED, "defers")


def tickets_held_on_an_unfinished_required_item(session: Session) -> list[Violation]:
    """Open tickets whose newest handoff marks a required item incomplete or blocked."""
    return _tickets_held_on(session, _UNFINISHED, "leaves incomplete or blocked")


HANDOFFS_DEFER_NO_REQUIRED_ITEM = Invariant(
    name="handoffs_defer_no_required_item",
    ticket="lg-intervention-guards-3077",
    statement="no open ticket's latest handoff marks a required checklist item deferred",
    detect=tickets_held_on_a_required_deferral,
    repair=None,
    unrepaired_action=(
        "Requeue the stage that wrote the handoff (loregarden_requeue_ticket) and start "
        "orchestration: its next handoff is refused until the item is complete or not "
        "required."
    ),
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 8),
    prevented_by=(
        "server/tests/test_handoff_required_deferral.py"
        "::test_a_required_deferred_item_is_refused_naming_the_alternatives"
    ),
)


HANDOFFS_LEAVE_NO_REQUIRED_ITEM_UNFINISHED = Invariant(
    name="handoffs_leave_no_required_item_unfinished",
    ticket="lg-intervention-guards-3260",
    statement=(
        "no open ticket's latest handoff marks a required checklist item incomplete or blocked"
    ),
    detect=tickets_held_on_an_unfinished_required_item,
    repair=None,
    unrepaired_action=(
        "Requeue the stage that wrote the handoff (loregarden_requeue_ticket) and start "
        "orchestration: its next handoff is refused until every required item is complete "
        "or not required."
    ),
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 11),
    prevented_by=(
        "server/tests/test_handoff_required_deferral.py"
        "::test_every_required_item_short_of_complete_is_refused_and_named"
    ),
)
