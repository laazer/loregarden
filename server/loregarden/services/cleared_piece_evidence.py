"""Invariant: a resolved piece's stored ticket reference still names admitted evidence.

Re-entry for the tightening in `conceptual_transitions`: `clear_conceptual` is
the one writer of `validation_reference_json` and now refuses a ticket-kind
reference whose target stands in no admitted relation to the piece. This reports
the rows that carry one anyway — a reference stored before the guard landed, or
a piece whose admitted edge was unlinked after the clear.

Report-only (`repair=None`) and `EXPECTED`, both deliberately. Only a person can
resolve a violation: relink the edge, or re-set the flag with a written reason.
And an edge present at clear time being unlinked afterwards is the world moving
legitimately, not a writer skipping the guard, so `DEFECT` would escalate it to a
bug at the first ticket.

Admission is not provenance: the admitted edges are themselves agent-writable, so
what this reports is a reference nobody linked, not a reference nobody earned.
"""

from __future__ import annotations

import json
from datetime import date

from loregarden.models.domain import InvariantReentry, Ticket, ValidationTicketRef
from loregarden.services.conceptual_transitions import admitted_evidence_ids, validation_ticket
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.piece_model import parse_validation_reference
from sqlmodel import Session, col, select

#: What the column holds when nothing was ever stored in it. `clear_conceptual`
#: writes a model dump, so neither spelling can come from a real clear.
_NO_REFERENCE = ("", "{}")


def _stored_reference(piece: Ticket) -> object | None:
    """The piece's stored reference as a parsed object, or None when it has none.

    Raises `ValueError` for a row that holds something which is neither empty
    nor a legal reference — the caller reports that as a violation rather than
    dropping it, since "it failed" and "there is nothing" must not collapse.
    """
    stored = (piece.validation_reference_json or "").strip()
    if stored in _NO_REFERENCE:
        return None
    return parse_validation_reference(json.loads(stored))


def cleared_pieces_naming_unadmitted_evidence(session: Session) -> list[Violation]:
    """Resolved pieces whose stored ticket reference is outside the admitted set.

    Only CLEARED pieces (`is_conceptual` false): a piece still conceptual has
    claimed nothing yet. Only ticket-kind references: the artifact branch has its
    own rule (`artifact.ticket_id == piece.id`), untouched by this invariant.

    A reference naming a row that no longer exists, and a stored value that does
    not parse at all, are both reported — neither is an admitted relation, and a
    detector that swallowed them would log a sweep that found nothing.

    Entered at the piece's `updated_at`: the column the clear last touched. A row
    edited after `since` for another reason reads as a re-entry, which errs
    towards reporting; the policy is `EXPECTED`, so nothing escalates on it.
    """
    rows = session.exec(
        select(Ticket)
        .where(col(Ticket.is_conceptual).is_(False))
        .where(col(Ticket.validation_reference_json).not_in(_NO_REFERENCE))
    ).all()
    found = (_violation(session, piece) for piece in rows)
    return [violation for violation in found if violation is not None]


def _violation(session: Session, piece: Ticket) -> Violation | None:
    """This one resolved piece's violation, or None when its reference is fine."""
    try:
        reference = _stored_reference(piece)
    except (ValueError, TypeError) as unreadable:
        return _reported(
            piece,
            f"carries a validation reference that cannot be read: {unreadable}",
        )
    # Matched on the union's member, like the gate itself: the artifact branch
    # has its own rule and is none of this invariant's business.
    match reference:
        case ValidationTicketRef():
            named = reference.ticket_id
        case _:
            return None
    try:
        evidence = validation_ticket(session, named)
    except ValueError:
        return _reported(piece, f"names {named} as its evidence, and no such ticket exists")
    if evidence.id in admitted_evidence_ids(session, piece):
        return None
    return _reported(
        piece,
        f"names {named} as its evidence, and that ticket is not a prerequisite of it, "
        "in its subtree, or related to it",
    )


def _reported(piece: Ticket, what: str) -> Violation:
    """One violation, dated by the column the clear last touched."""
    return Violation(
        subject_id=piece.id,
        ticket_id=piece.id,
        entered_at=piece.updated_at,
        detail=f"{piece.external_id or piece.id} was resolved and {what}",
    )


CLEARED_PIECES_NAME_ADMITTED_EVIDENCE = Invariant(
    name="cleared_pieces_name_admitted_evidence",
    ticket="lg-work-model-2925",
    statement=(
        "every resolved piece's ticket-kind validation reference names a ticket that is "
        "a prerequisite of it, in its subtree, or related to it"
    ),
    detect=cleared_pieces_naming_unadmitted_evidence,
    # Report-only: relinking the edge and re-setting the flag are different
    # decisions about what actually happened, and only a person can pick.
    repair=None,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 6),
    expected_because=(
        "an edge that existed when the piece was resolved can legitimately be unlinked "
        "afterwards, which leaves this state without any writer having skipped the guard"
    ),
    prevented_by=(
        "server/tests/test_conceptual_transitions.py"
        "::test_a_done_ticket_in_no_admitted_relation_is_refused"
    ),
    unrepaired_action=(
        "Link the named ticket to the piece as a prerequisite, a parent/child, or a "
        "`related` edge if it really was the evidence; otherwise re-set the piece "
        "conceptual with a written reason, or resolve it again naming an artifact on it"
    ),
)
