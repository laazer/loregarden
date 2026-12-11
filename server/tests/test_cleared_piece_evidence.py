"""lg-work-model-2925 AC3 — `cleared_pieces_name_admitted_evidence`.

Re-entry for the tightening in `conceptual_transitions`: a stored ticket-kind
validation reference that is OUTSIDE the admitted set is reported rather than
invisible.

Report-only on purpose (`repair=None` plus `unrepaired_action`) with policy
`EXPECTED`. Only a person can resolve one — relink the edge, or re-set the flag
with a reason — and an edge present at clear time can legitimately be unlinked
afterwards, which is not a writer skipping the guard.

The live database holds ZERO rows in this shape (read-only, 2026-12-06: of
3,649 tickets, 0 with `is_conceptual=1`, 0 with a non-empty
`validation_reference_json`, 0 with a `baseline_estimate_cycles`), so the
detector is silent today and a detector that examines NOTHING would read as the
same clean zero. Every case below therefore constructs its row.
"""

from __future__ import annotations

import json

import pytest
from loregarden.models.domain import Artifact, InvariantReentry, Ticket, TicketState
from loregarden.services.acceptance_criteria import serialize_criteria
from loregarden.services.invariant_registry import (
    CLEARED_PIECES_NAME_ADMITTED_EVIDENCE,
    INVARIANTS,
)
from loregarden.services.seed import seed_database
from loregarden.services.tickets.ticket_dependencies import TicketDependencyService
from loregarden.services.tickets.ticket_relations import TicketRelationService
from sqlmodel import Session
from tests.factories import make_workspace_ticket

INVARIANT = CLEARED_PIECES_NAME_ADMITTED_EVIDENCE


@pytest.fixture(autouse=True)
def _seeded(db_session: Session) -> None:
    seed_database(db_session)


def _cleared_piece(
    session: Session,
    external_id: str,
    *,
    reference: dict | str,
) -> Ticket:
    """A piece already RESOLVED, carrying a stored reference, written straight
    onto the columns.

    Not through `clear_conceptual`: after this ticket lands that writer refuses
    the very state this invariant exists to find, so a fixture that went
    through it could only ever build the legal case. This is the row a person
    unlinking an edge after the clear leaves behind.
    """
    piece = make_workspace_ticket(session, external_id, state=TicketState.IN_PROGRESS)
    piece.acceptance_criteria_json = serialize_criteria(["It says what done means"])
    piece.is_conceptual = False
    piece.estimate_low_cycles, piece.estimate_high_cycles = 2, 5
    piece.baseline_estimate_cycles = 3
    piece.validation_reference_json = (
        reference if isinstance(reference, str) else json.dumps(reference)
    )
    session.add(piece)
    session.commit()
    session.refresh(piece)
    return piece


def _subjects(session: Session) -> list[str]:
    return [violation.subject_id for violation in INVARIANT.detect(session)]


# ---- the registration is the contract (AC3) -------------------------------


def test_the_invariant_is_registered_report_only_and_expected():
    """AC3's four decided fields, pinned so they cannot drift.

    Report-only AND `EXPECTED` together: `DEFECT` would escalate every
    legitimately-unlinked edge to a bug at the first ticket, and a `repair`
    would have to guess between relinking an edge and re-setting the flag.
    """
    assert INVARIANT in INVARIANTS
    assert INVARIANT.name == "cleared_pieces_name_admitted_evidence"
    assert INVARIANT.ticket == "lg-work-model-2925"
    assert INVARIANT.reentry is InvariantReentry.EXPECTED
    assert INVARIANT.repair is None
    assert INVARIANT.report_only is True
    assert INVARIANT.expected_because.strip()
    assert INVARIANT.unrepaired_action.strip()


@pytest.mark.parametrize("claim", ["unforgeable", "cannot be forged", "tamper-proof"])
def test_the_registration_claims_no_unforgeability(claim: str):
    """AC12: an admitted edge is itself agent-writable, so nothing written here
    may say the reference cannot be forged."""
    written = f"{INVARIANT.statement} {INVARIANT.expected_because} {INVARIANT.unrepaired_action}"
    assert claim not in written.lower()


# ---- the detector, against CONSTRUCTED rows (AC3) -------------------------


def test_a_stored_reference_outside_the_admitted_set_is_reported(db_session: Session):
    """The whole point: a cleared piece naming a DONE ticket it has no
    dependency, hierarchy or relation edge to is found.

    Kills the detector that examines nothing — which, with zero such rows on
    the live database, would otherwise report the same clean zero as a working
    one.
    """
    piece = _cleared_piece(db_session, "cpe-drifted", reference={"kind": "ticket", "ticket_id": ""})
    stranger = make_workspace_ticket(db_session, "cpe-stranger", state=TicketState.DONE)
    piece.validation_reference_json = json.dumps({"kind": "ticket", "ticket_id": stranger.id})
    db_session.add(piece)
    db_session.commit()

    violations = list(INVARIANT.detect(db_session))

    assert [v.subject_id for v in violations] == [piece.id]
    assert violations[0].ticket_id == piece.id
    assert stranger.id in violations[0].detail or stranger.external_id in violations[0].detail


@pytest.mark.parametrize("edge", ["prerequisite", "parent", "child", "related"])
def test_a_stored_reference_inside_the_admitted_set_is_not_reported(db_session: Session, edge: str):
    """Each admitted relation in turn. Kills the detector that reports every
    cleared piece carrying a ticket-kind reference, which would pass the test
    above while being useless."""
    piece = _cleared_piece(
        db_session, f"cpe-ok-{edge}", reference={"kind": "ticket", "ticket_id": ""}
    )
    evidence = make_workspace_ticket(db_session, f"cpe-ok-ev-{edge}", state=TicketState.DONE)
    if edge == "prerequisite":
        TicketDependencyService(db_session).add_dependency(piece.id, evidence.id)
    elif edge == "parent":
        piece.parent_ticket_id = evidence.id
    elif edge == "child":
        evidence.parent_ticket_id = piece.id
        db_session.add(evidence)
    else:
        TicketRelationService(db_session).add_relation(evidence.id, piece.id)
    piece.validation_reference_json = json.dumps({"kind": "ticket", "ticket_id": evidence.id})
    db_session.add(piece)
    db_session.commit()

    assert _subjects(db_session) == []


def test_an_artifact_kind_reference_is_not_this_invariants_business(db_session: Session):
    """The artifact branch has its own rule (`artifact.ticket_id == piece.id`),
    unchanged by this ticket. Kills the detector that treats any non-ticket
    reference as unadmitted because it cannot resolve a ticket from it."""
    piece = _cleared_piece(
        db_session, "cpe-artifact", reference={"kind": "ticket", "ticket_id": ""}
    )
    artifact = Artifact(ticket_id=piece.id, kind="diff", title="Tried it", content_json="{}")
    db_session.add(artifact)
    db_session.commit()
    db_session.refresh(artifact)
    piece.validation_reference_json = json.dumps({"kind": "artifact", "artifact_id": artifact.id})
    db_session.add(piece)
    db_session.commit()

    assert _subjects(db_session) == []


@pytest.mark.parametrize("stored", ["", "{}"])
def test_a_piece_carrying_no_reference_is_not_a_violation(db_session: Session, stored: str):
    """A piece that was never cleared, and the seeded majority. Kills the
    detector whose emptiness check is inverted — which, on a database where
    3,649 of 3,649 rows carry no reference, would report everything."""
    _cleared_piece(db_session, f"cpe-empty-{len(stored)}", reference=stored)

    assert _subjects(db_session) == []


def test_a_still_conceptual_piece_is_not_a_violation(db_session: Session):
    """The invariant is about CLEARED pieces: an unresolved one has not claimed
    anything yet."""
    piece = _cleared_piece(db_session, "cpe-still", reference={"kind": "ticket", "ticket_id": ""})
    stranger = make_workspace_ticket(db_session, "cpe-still-stranger", state=TicketState.DONE)
    piece.is_conceptual = True
    piece.validation_reference_json = json.dumps({"kind": "ticket", "ticket_id": stranger.id})
    db_session.add(piece)
    db_session.commit()

    assert _subjects(db_session) == []


def test_a_piece_naming_itself_is_reported(db_session: Session):
    """R3 again, on the read side: `collect_ticket_scope_ids` includes the
    root, so a detector sharing the gate's helper must share its subtraction
    too — or the self-certifying row is the one row it cannot see."""
    piece = _cleared_piece(db_session, "cpe-self", reference={"kind": "ticket", "ticket_id": ""})
    piece.validation_reference_json = json.dumps({"kind": "ticket", "ticket_id": piece.id})
    db_session.add(piece)
    db_session.commit()

    assert _subjects(db_session) == [piece.id]


def test_a_reference_naming_a_row_that_no_longer_exists_is_reported(db_session: Session):
    """A deleted evidence ticket is not an admitted relation either.

    Kills the detector that resolves the reference first and silently drops the
    row when the lookup returns nothing — "it failed" and "there is nothing"
    collapsing into one answer (CLAUDE.md, *No silent failures*).
    """
    piece = _cleared_piece(db_session, "cpe-gone", reference={"kind": "ticket", "ticket_id": ""})
    piece.validation_reference_json = json.dumps(
        {"kind": "ticket", "ticket_id": "cpe-no-such-ticket-9999"}
    )
    db_session.add(piece)
    db_session.commit()

    assert _subjects(db_session) == [piece.id]


def test_a_malformed_stored_reference_does_not_hide_the_real_violations(db_session: Session):
    """One corrupt row must not take the pass down with it, and must not be
    swallowed either: the detector still reports the drifted piece beside it.

    A detector that raises on the first unparseable row reports nothing at all,
    and the reconcile pass logs a sweep that found zero.
    """
    _cleared_piece(db_session, "cpe-corrupt", reference="not json at all")
    drifted = _cleared_piece(
        db_session, "cpe-beside", reference={"kind": "ticket", "ticket_id": ""}
    )
    stranger = make_workspace_ticket(db_session, "cpe-beside-stranger", state=TicketState.DONE)
    drifted.validation_reference_json = json.dumps({"kind": "ticket", "ticket_id": stranger.id})
    db_session.add(drifted)
    db_session.commit()

    assert drifted.id in _subjects(db_session)


def test_detection_is_deterministic_and_writes_nothing(db_session: Session):
    """Same input, same result: two passes over an unchanged database return
    the same subjects, and the first does not repair the second's work away.

    Report-only means `repair is None`, so there is nothing that could clear it
    — this pins that the DETECTOR has no write of its own either.
    """
    piece = _cleared_piece(db_session, "cpe-twice", reference={"kind": "ticket", "ticket_id": ""})
    stranger = make_workspace_ticket(db_session, "cpe-twice-stranger", state=TicketState.DONE)
    piece.validation_reference_json = json.dumps({"kind": "ticket", "ticket_id": stranger.id})
    db_session.add(piece)
    db_session.commit()
    revision_before = piece.revision

    first = _subjects(db_session)
    second = _subjects(db_session)

    assert first == second == [piece.id]
    db_session.refresh(piece)
    assert piece.revision == revision_before
    assert piece.is_conceptual is False
