"""Invariant: no open ticket's latest handoff defers a required item.

The verdict holds the stage that wrote a handoff on every required item that is
not `complete` (`stage_verdict._handoff_signals`), and a deferral names work for
a later stage, so the author can never clear it. lg-cycles-one-2891 was paused
by the loop detector on exactly that on 2026-12-07. `handoff_writer` now refuses
the write (`required_deferral_refusal`); this reports any handoff stored before
the guard, or by a writer that got past it.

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
from loregarden.services.invariants import Invariant, Violation
from sqlmodel import Session, col, func, select

logger = logging.getLogger(__name__)


def _required_deferrals(artifact: Artifact) -> list[str]:
    """Keys of the required items a stored handoff marks deferred."""
    try:
        handoff = json.loads(artifact.content_json or "{}").get("handoff") or {}
    except (TypeError, ValueError, AttributeError):
        # Not this invariant's state, and the verdict ignores it the same way
        # (`stage_verdict._handoff_signals`); said here so a scan that skipped
        # it is not read as a scan that found it clean.
        logger.warning("Skipping malformed handoff artifact %s", artifact.id, exc_info=True)
        return []
    return [
        str(item.get("item_key", ""))
        for item in handoff.get("checklist") or []
        if item.get("required", True) and item.get("status") == HandoffItemStatus.DEFERRED
    ]


def tickets_held_on_a_required_deferral(session: Session) -> list[Violation]:
    """Open tickets whose newest handoff defers a required item."""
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
        keys = _required_deferrals(artifact)
        if not keys:
            continue
        found.append(
            Violation(
                subject_id=artifact.id,
                ticket_id=ticket.id,
                entered_at=artifact.created_at,
                detail=(
                    f"{ticket.external_id}'s latest handoff defers required item(s) "
                    f"{', '.join(keys)}, which hold the stage that wrote it until complete"
                ),
            )
        )
    return found


HANDOFFS_DEFER_NO_REQUIRED_ITEM = Invariant(
    name="handoffs_defer_no_required_item",
    ticket="lg-intervention-guards-3077",
    statement="no open ticket's latest handoff marks a required checklist item deferred",
    detect=tickets_held_on_a_required_deferral,
    repair=None,
    unrepaired_action=(
        "Requeue the stage that wrote the handoff (loregarden_requeue_ticket) and start "
        "orchestration: its next handoff is refused until the item is complete, not "
        "required, or blocked."
    ),
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 8),
    prevented_by=(
        "server/tests/test_handoff_required_deferral.py"
        "::test_a_required_deferred_item_is_refused_naming_the_alternatives"
    ),
)
