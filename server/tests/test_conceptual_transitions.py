"""Clearing and re-setting is_conceptual: the recorded "resolved" moment.

lg-work-model-2853 R2 and R3 (AC2, AC3). Nobody marks a piece runnable;
clearing the conceptual flag IS the resolution, so it is the one transition
that has to be earned:

  criteria + identified prerequisites + a point estimate inside the piece's own
  range + a validation reference naming a done ticket or an artifact on the
  piece that shows the approach was tried or built, not only reasoned.

That last condition is Shape Up's "Show Progress": a scope slides back when the
uphill work was done "with their head instead of their hands", so a reference
to a *reasoned* artifact is not evidence. On success the point estimate becomes
the piece's baseline, which actual cycles are later compared against — which is
why the range columns stay: the original uncertainty has to remain auditable.

Re-setting is the legitimate reverse (an unexpected unknown surfaces) and costs
a recorded reason. Both directions are one domain event each, append-only, read
back from the ticket's own events.
"""

from __future__ import annotations

import json

import pytest
from loregarden.core.event_bus import EventBus
from loregarden.mcp.tools import normalize_tool_arguments
from loregarden.models.domain import (
    Artifact,
    EventType,
    Ticket,
    TicketState,
    UpdateTicketRequest,
    ValidationArtifactRef,
    ValidationTicketRef,
    WorkItemType,
)
from loregarden.services.acceptance_criteria import serialize_criteria
from loregarden.services.conceptual_transitions import clear_conceptual, mark_conceptual
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.piece_model import parse_validation_reference
from loregarden.services.seed import seed_database
from loregarden.services.tickets.ticket_dependencies import TicketDependencyService
from loregarden.services.tickets.ticket_ids import TicketNotFound
from loregarden.services.tickets.ticket_manual_edit import update_ticket_manual
from loregarden.services.tickets.ticket_relations import TicketRelationService
from sqlmodel import Session, select
from tests.factories import make_ticket, make_workspace, make_workspace_ticket
from tests.repo_paths import REPO_ROOT as _REPO_ROOT

CRITERIA = ["The resolved piece says what done means"]


@pytest.fixture(autouse=True)
def _seeded(db_session: Session) -> None:
    seed_database(db_session)


def _conceptual(
    session: Session,
    external_id: str = "ct-piece",
    *,
    criteria: list[str] | None = None,
    low: int | None = 2,
    high: int | None = 5,
) -> Ticket:
    """A legal conceptual piece: both estimate bounds and all three risk parts."""
    ticket = make_workspace_ticket(session, external_id, state=TicketState.BACKLOG)
    ticket.work_item_type = WorkItemType.FEATURE
    ticket.acceptance_criteria_json = serialize_criteria(CRITERIA if criteria is None else criteria)
    ticket.is_conceptual = True
    ticket.estimate_low_cycles, ticket.estimate_high_cycles = low, high
    ticket.risk_cause = "the shape of the importer is unknown"
    ticket.risk_effect = "the estimate could double"
    ticket.risk_impact = "the milestone slips a cycle"
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def _done_ticket(session: Session, external_id: str = "ct-evidence") -> Ticket:
    """The done ticket a reference names, built once per external id.

    Idempotent like `make_ticket`'s own `ticket_id` branch, and for the same
    reason: `_ref` is called more than once in a test that walks both
    transitions, and planting a second row with this spelling would make
    `ticket_ids.resolve_one` refuse the reference as ambiguous — a state no real
    writer can produce, since every writer generates a unique external id.
    """
    existing = session.exec(select(Ticket).where(Ticket.external_id == external_id)).first()
    if existing is not None:
        return existing
    return make_workspace_ticket(session, external_id, state=TicketState.DONE)


def _artifact_on(session: Session, ticket: Ticket, kind: str = "diff") -> Artifact:
    artifact = Artifact(ticket_id=ticket.id, kind=kind, title="Tried it", content_json="{}")
    session.add(artifact)
    session.commit()
    session.refresh(artifact)
    return artifact


def _events(session: Session, ticket: Ticket) -> list[dict]:
    """The piece's conceptual transitions, oldest first, payloads parsed."""
    rows = EventBus().list_recent(
        session,
        ticket_id=ticket.id,
        types=(EventType.PIECE_CONCEPTUAL_CHANGED,),
        limit=50,
    )
    return [json.loads(row.payload_json) for row in reversed(rows)]


def _admitted(session: Session, piece: Ticket, evidence: Ticket) -> Ticket:
    """Put `evidence` in an admitted relation to `piece`, and hand it back.

    lg-work-model-2925 AC2: a ticket-kind reference is only evidence when the
    ticket it names stands in one of the three admitted relations to the piece
    (operator question 90bfc959-791b-4338-8d01-3bc11a8f8ff1). Every clear in
    this module used to name an EDGE-LESS done ticket, which is exactly the
    reference the tightening refuses, so the edge is built centrally here
    rather than at each of the call sites.

    An explicit `related` edge, not a prerequisite or a parent link, because it
    is the one admitted relation with no cycle rule and no ancestor rule: the
    helper cannot then fail for a reason unrelated to what its caller asserts.
    `add_relation` is idempotent, so a test that clears twice is safe.
    """
    TicketRelationService(session).add_relation(piece.id, evidence.id, created_by="test")
    return evidence


def _ref(session: Session, ticket: Ticket) -> dict:
    """A valid validation reference: a done ticket admitted by `ticket`."""
    evidence = _admitted(session, ticket, _done_ticket(session))
    return {"kind": "ticket", "ticket_id": evidence.external_id}


# ---- the validation reference is a shape, parsed once (AC2) ----------------


def test_both_discriminated_shapes_parse(db_session: Session):
    """Operator answer 4dd6482e: exactly two shapes, and nothing else."""
    ticket_ref = parse_validation_reference({"kind": "ticket", "ticket_id": "lg-work-model-2847"})
    artifact_ref = parse_validation_reference(
        {"kind": "artifact", "artifact_id": "00000000-0000-4000-8000-000000000001"}
    )

    assert isinstance(ticket_ref, ValidationTicketRef)
    assert ticket_ref.ticket_id == "lg-work-model-2847"
    assert isinstance(artifact_ref, ValidationArtifactRef)


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"kind": "ticket"},
        {"ticket_id": "lg-work-model-2847"},
        {"kind": "artifact", "ticket_id": "lg-work-model-2847"},
        {"kind": "ticket", "artifact_id": "00000000-0000-4000-8000-000000000001"},
        {"kind": "commit", "sha": "deadbeef"},
        {"kind": "ticket", "ticket_id": ""},
        {"kind": "ticket", "ticket_id": "   "},
        "lg-work-model-2847",
        ["lg-work-model-2847"],
        42,
        None,
    ],
)
def test_any_other_shape_is_refused(raw: object):
    """Binding decision 5: "Any other shape is refused on clear".

    The matrix walks the swaps a hand-written payload actually makes: the
    discriminator missing, the wrong id field for the kind, a third kind, a
    bare string instead of an object, and a blank id — which a `{"kind":
    "ticket", "ticket_id": ""}` reference would otherwise record as evidence
    pointing at nothing.
    """
    with pytest.raises(ValueError):
        parse_validation_reference(raw)


def test_parsing_a_reference_needs_no_session(db_session: Session):
    """Binding decision 11: the pure rules live in `piece_model`, which takes no
    session — so the shape refusal happens before any query, and a malformed
    payload costs no read.
    """
    assert parse_validation_reference({"kind": "ticket", "ticket_id": "x"}).kind == "ticket"


# ---- clearing is refused unless every condition holds (AC2) ----------------


def test_clearing_is_refused_without_criteria(db_session: Session):
    """AC2: criteria first — a resolved piece that cannot say what done means
    is the very thing the no_criteria hold refuses to dispatch.
    """
    piece = _conceptual(db_session, criteria=[])

    with pytest.raises(ValueError, match="(?i)criteria"):
        clear_conceptual(
            db_session,
            piece,
            validation_reference=_ref(db_session, piece),
            baseline_estimate_cycles=3,
            actor="agent",
        )


@pytest.mark.parametrize("point", [1, 6, -1, 0])
def test_clearing_is_refused_for_a_point_outside_the_range(db_session: Session, point: int):
    """AC2: "an estimate inside its range" — [2, 5] here.

    Walks both sides of each bound plus zero and a negative, because the
    off-by-one mutant (`low < point < high`, or `point <= high` with no lower
    check) passes a single-sided test.
    """
    piece = _conceptual(db_session, low=2, high=5)

    with pytest.raises(ValueError, match="(?i)estimate"):
        clear_conceptual(
            db_session,
            piece,
            validation_reference=_ref(db_session, piece),
            baseline_estimate_cycles=point,
            actor="agent",
        )


@pytest.mark.parametrize("point", [2, 3, 5])
def test_a_point_on_either_bound_is_inside_the_range(db_session: Session, point: int):
    """AC2 boundary: inclusive. `refuse_incomplete_piece` already treats zero as
    a bound rather than a missing one, so the range is closed at both ends.
    """
    piece = _conceptual(db_session, f"ct-inside-{point}", low=2, high=5)

    cleared = clear_conceptual(
        db_session,
        piece,
        validation_reference=_ref(db_session, piece),
        baseline_estimate_cycles=point,
        actor="agent",
    )

    assert cleared.baseline_estimate_cycles == point


def test_a_zero_width_zero_valued_range_accepts_its_only_point(db_session: Session):
    """Boundary: low == high == 0 is a legal estimate (work-model stage 1 pinned
    zero as a bound), so the only point inside it must be accepted.
    """
    piece = _conceptual(db_session, "ct-zero", low=0, high=0)

    cleared = clear_conceptual(
        db_session,
        piece,
        validation_reference=_ref(db_session, piece),
        baseline_estimate_cycles=0,
        actor="agent",
    )

    assert cleared.baseline_estimate_cycles == 0
    assert cleared.is_conceptual is False


def test_clearing_is_refused_when_the_piece_has_no_estimate_range(db_session: Session):
    """AC2: "inside its range" has no meaning without one.

    A conceptual piece always carries both bounds (`refuse_incomplete_piece`),
    so this is the state a hand-written row or a migration backfill leaves —
    and accepting any point there would snapshot a baseline nothing can be
    compared against.
    """
    piece = _conceptual(db_session, "ct-no-range", low=None, high=None)
    piece.is_conceptual = True
    db_session.add(piece)
    db_session.commit()

    with pytest.raises(ValueError, match="(?i)estimate"):
        clear_conceptual(
            db_session,
            piece,
            validation_reference=_ref(db_session, piece),
            baseline_estimate_cycles=3,
            actor="agent",
        )


def test_clearing_is_refused_when_the_referenced_ticket_is_not_done(db_session: Session):
    """AC2: "naming a DONE ticket" — the reference is evidence that the approach
    was tried, and a ticket still in progress has not tried it yet.
    """
    piece = _conceptual(db_session)
    open_ticket = make_workspace_ticket(db_session, "ct-still-open", state=TicketState.IN_PROGRESS)

    with pytest.raises(ValueError, match="(?i)done"):
        clear_conceptual(
            db_session,
            piece,
            validation_reference={"kind": "ticket", "ticket_id": open_ticket.external_id},
            baseline_estimate_cycles=3,
            actor="agent",
        )


def test_clearing_is_refused_when_the_referenced_ticket_does_not_exist(db_session: Session):
    """AC2: an id that resolves to nothing is not evidence.

    Kills the implementation that checks only the shape: `{"kind": "ticket",
    "ticket_id": "lg-nothing-9999"}` is a well-formed object naming no row.
    """
    piece = _conceptual(db_session)

    with pytest.raises(ValueError) as refusal:
        clear_conceptual(
            db_session,
            piece,
            validation_reference={"kind": "ticket", "ticket_id": "lg-not-a-ticket-9999"},
            baseline_estimate_cycles=3,
            actor="agent",
        )
    # Not a TicketNotFound, which the API answers 404 to. This is an illegal
    # clear, and the contract pins a refusal at 400 so the modal can show the
    # sentence inline. `TicketNotFound` subclasses ValueError, so asserting the
    # base class alone passes against the bug this test exists to catch.
    assert not isinstance(refusal.value, TicketNotFound)
    assert "does not exist" in str(refusal.value)


def test_a_validation_ticket_may_be_named_by_its_uuid(db_session: Session):
    """AC2 + operator answer 4dd6482e: `ticket_id` is a uuid OR an external id.

    `resolve_one` knows the external spellings and the ticket number and not the
    primary key, so a reference carrying the id the ticket page has in its own
    URL used to be refused as a ticket that does not exist — half the documented
    input domain. The Resolve conceptual modal is a free-text field.
    """
    piece = _conceptual(db_session)
    evidence = _admitted(db_session, piece, _done_ticket(db_session))

    clear_conceptual(
        db_session,
        piece,
        validation_reference={"kind": "ticket", "ticket_id": evidence.id},
        baseline_estimate_cycles=3,
        actor="agent",
    )

    assert piece.is_conceptual is False
    assert piece.baseline_estimate_cycles == 3


def test_clearing_is_refused_when_the_artifact_is_on_another_ticket(db_session: Session):
    """AC2: "an artifact ON THE PIECE". An artifact filed elsewhere is somebody
    else's evidence, and accepting it makes the reference unfalsifiable.
    """
    piece = _conceptual(db_session)
    elsewhere = make_workspace_ticket(db_session, "ct-other", state=TicketState.IN_PROGRESS)
    artifact = _artifact_on(db_session, elsewhere)

    with pytest.raises(ValueError):
        clear_conceptual(
            db_session,
            piece,
            validation_reference={"kind": "artifact", "artifact_id": artifact.id},
            baseline_estimate_cycles=3,
            actor="agent",
        )


def test_an_artifact_on_the_piece_is_accepted(db_session: Session):
    """AC2: the other accepted shape, end to end."""
    piece = _conceptual(db_session)
    artifact = _artifact_on(db_session, piece)

    cleared = clear_conceptual(
        db_session,
        piece,
        validation_reference={"kind": "artifact", "artifact_id": artifact.id},
        baseline_estimate_cycles=4,
        actor="agent",
    )

    assert cleared.is_conceptual is False
    assert json.loads(cleared.validation_reference_json)["artifact_id"] == artifact.id


def test_an_empty_dependency_edge_set_counts_as_identified_prerequisites(db_session: Session):
    """Operator answer d1178308: no edges is "identified", not "unknown".

    Kills "at least one prerequisite edge" as the rule, which would make almost
    every piece in the database permanently unresolvable.
    """
    piece = _conceptual(db_session, "ct-no-edges")
    assert TicketDependencyService(db_session).prerequisites(piece.id) == []

    cleared = clear_conceptual(
        db_session,
        piece,
        validation_reference=_ref(db_session, piece),
        baseline_estimate_cycles=3,
        actor="agent",
    )

    assert cleared.is_conceptual is False


def test_a_malformed_reference_is_refused_by_the_transition_too(db_session: Session):
    """AC2: the refusal is on the write path, not only in the parser a caller
    might forget to call.
    """
    piece = _conceptual(db_session)

    with pytest.raises(ValueError):
        clear_conceptual(
            db_session,
            piece,
            validation_reference={"kind": "commit", "sha": "deadbeef"},
            baseline_estimate_cycles=3,
            actor="agent",
        )


# ---- a refused clear writes nothing at all (AC2) ---------------------------


def test_a_refused_clear_claims_no_revision_and_records_no_event(db_session: Session):
    """`piece_model`'s contract: raise before anything is assigned, so a refused
    write claims no revision. A half-applied clear would leave a piece
    non-conceptual with no baseline — runnable, with nothing behind it.
    """
    piece = _conceptual(db_session)
    before = (piece.revision, piece.is_conceptual, piece.baseline_estimate_cycles)

    with pytest.raises(ValueError):
        clear_conceptual(
            db_session,
            piece,
            validation_reference=_ref(db_session, piece),
            baseline_estimate_cycles=99,
            actor="agent",
        )

    db_session.rollback()
    db_session.refresh(piece)
    assert (piece.revision, piece.is_conceptual, piece.baseline_estimate_cycles) == before
    assert piece.validation_reference_json in ("", "{}")
    assert _events(db_session, piece) == []


# ---- a successful clear: the baseline and the event (AC2, AC3) -------------


def test_a_successful_clear_snapshots_the_baseline_and_keeps_the_range(db_session: Session):
    """AC2 + binding decision 6: the point becomes `baseline_estimate_cycles`
    and the range columns STAY, so the original uncertainty is still auditable
    when actual cycles are compared against the baseline.

    Kills the implementation that collapses the range into the baseline by
    clearing the bounds.
    """
    piece = _conceptual(db_session, low=2, high=5)

    cleared = clear_conceptual(
        db_session,
        piece,
        validation_reference=_ref(db_session, piece),
        baseline_estimate_cycles=3,
        actor="agent",
    )

    assert cleared.is_conceptual is False
    assert cleared.baseline_estimate_cycles == 3
    assert (cleared.estimate_low_cycles, cleared.estimate_high_cycles) == (2, 5)


def test_the_clear_event_carries_the_reference_and_the_baseline(db_session: Session):
    """AC3: "clearing carries the validation reference and the baseline estimate
    written" — one domain event per transition, readable from the ticket's events.
    """
    piece = _conceptual(db_session)
    evidence = _admitted(db_session, piece, _done_ticket(db_session, "ct-evidence-named"))

    clear_conceptual(
        db_session,
        piece,
        validation_reference={"kind": "ticket", "ticket_id": evidence.external_id},
        baseline_estimate_cycles=3,
        actor="agent",
    )

    (event,) = _events(db_session, piece)
    assert event["is_conceptual"] is False
    assert event["baseline_estimate_cycles"] == 3
    assert event["validation_reference"]["kind"] == "ticket"
    assert event["validation_reference"]["ticket_id"] in (evidence.external_id, evidence.id)


def test_clearing_a_piece_that_is_not_conceptual_is_refused(db_session: Session):
    """ASSUMPTION (recorded for the spec stage; see this run's artifact): the
    spec does not say what a second clear does. Refusing it is the reading that
    keeps the history honest — a silent no-op would let a later call overwrite
    a baseline that actual cycles are already being compared against, with a
    second event claiming a resolution that did not happen.
    """
    piece = _conceptual(db_session)
    clear_conceptual(
        db_session,
        piece,
        validation_reference=_ref(db_session, piece),
        baseline_estimate_cycles=3,
        actor="agent",
    )

    with pytest.raises(ValueError, match="(?i)conceptual"):
        clear_conceptual(
            db_session,
            piece,
            validation_reference=_ref(db_session, piece),
            baseline_estimate_cycles=4,
            actor="agent",
        )

    db_session.rollback()
    db_session.refresh(piece)
    assert piece.baseline_estimate_cycles == 3
    assert len(_events(db_session, piece)) == 1


def test_a_cleared_piece_is_runnable(db_session: Session):
    """AC2 → AC1, joined: resolving is what lifts the hold, so the two halves of
    the ticket have to agree on one row.
    """
    from loregarden.services.runnable_readiness import runnable_start_hold

    piece = _conceptual(db_session)
    assert runnable_start_hold(db_session, piece) is not None

    cleared = clear_conceptual(
        db_session,
        piece,
        validation_reference=_ref(db_session, piece),
        baseline_estimate_cycles=3,
        actor="agent",
    )

    assert runnable_start_hold(db_session, cleared) is None


# ---- re-setting it, with a reason (AC3) ------------------------------------


def _cleared(db_session: Session, external_id: str = "ct-reset") -> Ticket:
    piece = _conceptual(db_session, external_id)
    return clear_conceptual(
        db_session,
        piece,
        validation_reference=_ref(db_session, piece),
        baseline_estimate_cycles=3,
        actor="agent",
    )


@pytest.mark.parametrize("reason", ["", "   ", "\n\t"])
def test_re_setting_conceptual_without_a_reason_is_refused(db_session: Session, reason: str):
    """AC3: "a test covers refusing it without a reason".

    Blank and whitespace-only walk together because `""` is caught by any
    truthiness check and `"  "` only by a `.strip()` — and a reason of two
    spaces is exactly what a form submits when the operator tabs past the field.
    """
    piece = _cleared(db_session, f"ct-reset-{abs(hash(reason))}")

    with pytest.raises(ValueError, match="(?i)reason"):
        mark_conceptual(db_session, piece, reason=reason, actor="agent")

    db_session.rollback()
    db_session.refresh(piece)
    assert piece.is_conceptual is False


def test_re_setting_conceptual_with_a_reason_records_it(db_session: Session):
    """AC3: a scope legitimately slides back when an unexpected unknown surfaces,
    and the reason is the record of which unknown.
    """
    piece = _cleared(db_session, "ct-reset-ok")

    again = mark_conceptual(
        db_session,
        piece,
        reason="the importer's format turned out to be undocumented",
        actor="agent",
    )

    assert again.is_conceptual is True
    clear_event, reset_event = _events(db_session, piece)
    assert clear_event["is_conceptual"] is False
    assert reset_event["is_conceptual"] is True
    assert "undocumented" in reset_event["reason"]


def test_both_transitions_are_readable_from_the_tickets_own_history(db_session: Session):
    """AC3: "readable back from THE TICKET'S EVENTS".

    `event_bus.ticket_history` — what `/api/events/ticket/{id}/history` answers,
    and the only surface a reader asks for a ticket's events — is restricted to
    `TRANSITION_EVENTS`. A test that reads `list_recent` with an explicit type
    filter passes while that surface returns nothing, so this one goes through
    the restricted path on purpose.
    """
    piece = _cleared(db_session, "ct-history-surface")
    mark_conceptual(
        db_session, piece, reason="the importer's format turned out undocumented", actor="agent"
    )

    history = EventBus().ticket_history(db_session, piece.id)

    transitions = [e for e in history if e.type == EventType.PIECE_CONCEPTUAL_CHANGED]
    assert len(transitions) == 2, f"the ticket's own history hides them: {history}"
    assert [json.loads(e.payload_json)["is_conceptual"] for e in transitions] == [False, True]


def test_the_history_is_append_only_across_both_transitions(db_session: Session):
    """AC3: "kept in the piece's history as ONE domain event PER transition".

    The re-set must not rewrite or replace the clear event: the baseline and the
    reference recorded then are what a later cycle comparison reads, and a
    history that keeps only the latest state answers nothing.
    """
    piece = _cleared(db_session, "ct-append-only")

    mark_conceptual(db_session, piece, reason="an unknown surfaced", actor="agent")
    clear_conceptual(
        db_session,
        piece,
        validation_reference=_ref(db_session, piece),
        baseline_estimate_cycles=4,
        actor="agent",
    )

    events = _events(db_session, piece)
    assert [event["is_conceptual"] for event in events] == [False, True, False]
    assert events[0]["baseline_estimate_cycles"] == 3
    assert events[2]["baseline_estimate_cycles"] == 4


def test_re_setting_still_obeys_the_conceptual_completeness_rules(db_session: Session):
    """R3: `refuse_incomplete_piece` still applies — a conceptual piece carries
    both estimate bounds and all three risk parts.

    Kills a `mark_conceptual` that writes the flag directly and bypasses the
    stage-1 rules, which would produce a conceptual piece with no risk record:
    a state no other writer in the installation can create.
    """
    piece = _cleared(db_session, "ct-reset-incomplete")
    piece.risk_cause = piece.risk_effect = piece.risk_impact = ""
    db_session.add(piece)
    db_session.commit()

    with pytest.raises(ValueError, match="(?i)risk"):
        mark_conceptual(db_session, piece, reason="an unknown surfaced", actor="agent")

    db_session.rollback()
    db_session.refresh(piece)
    assert piece.is_conceptual is False
    assert len(_events(db_session, piece)) == 1


def test_re_setting_a_piece_that_is_already_conceptual_is_refused(db_session: Session):
    """The mirror of the double-clear assumption above: one event per actual
    transition means a no-op write records nothing and claims nothing.
    """
    piece = _conceptual(db_session, "ct-already")

    with pytest.raises(ValueError, match="(?i)conceptual"):
        mark_conceptual(db_session, piece, reason="still unknown", actor="agent")

    db_session.rollback()
    assert _events(db_session, piece) == []


# ---- the transport the modal uses (AC10) ----------------------------------


def test_rest_clears_conceptual_and_answers_with_the_resolved_ticket(client, db_session):
    """AC10: the Resolve conceptual modal submits "Clear conceptual" and then
    refetches — so the response has to be the resolved ticket, with the hold
    already gone, rather than a bare ok.
    """
    piece = _conceptual(db_session, "ct-rest")
    evidence = _admitted(db_session, piece, _done_ticket(db_session, "ct-rest-evidence"))

    res = client.post(
        f"/api/tickets/{piece.id}/conceptual",
        json={
            "is_conceptual": False,
            "validation_reference": {"kind": "ticket", "ticket_id": evidence.external_id},
            "baseline_estimate_cycles": 3,
        },
    )

    assert res.status_code == 200, res.text
    body = res.json()
    assert body["is_conceptual"] is False
    assert body["baseline_estimate_cycles"] == 3
    assert body["start_hold"] is None


def test_rest_refuses_a_bad_clear_with_400_and_keeps_the_piece_conceptual(client, db_session):
    """AC10 error state: "refuse keeps fields + inline reason + toast" — which
    needs a 400 carrying the reason, not a 500 and not a silent 200.
    """
    piece = _conceptual(db_session, "ct-rest-bad", low=2, high=5)
    evidence = _admitted(db_session, piece, _done_ticket(db_session, "ct-rest-bad-evidence"))

    res = client.post(
        f"/api/tickets/{piece.id}/conceptual",
        json={
            "is_conceptual": False,
            "validation_reference": {"kind": "ticket", "ticket_id": evidence.external_id},
            "baseline_estimate_cycles": 42,
        },
    )

    assert res.status_code == 400, res.text
    assert "estimate" in res.json()["detail"].lower()
    db_session.refresh(piece)
    assert piece.is_conceptual is True


def test_rest_re_sets_conceptual_only_with_a_reason(client, db_session):
    """AC3 over the transport: the same refusal the service makes."""
    piece = _cleared(db_session, "ct-rest-reset")

    refused = client.post(f"/api/tickets/{piece.id}/conceptual", json={"is_conceptual": True})
    assert refused.status_code == 400
    assert "reason" in refused.json()["detail"].lower()

    accepted = client.post(
        f"/api/tickets/{piece.id}/conceptual",
        json={"is_conceptual": True, "reason": "an unknown surfaced"},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["is_conceptual"] is True


# ---- every writer of the flag, not only this module's (AC2, AC3) -----------


def test_update_ticket_cannot_clear_the_conceptual_flag(db_session: Session):
    """The ordinary ticket patch is a second writer of the resolved moment.

    AC2 says clearing `is_conceptual` is refused unless the piece has criteria,
    an estimate inside its range and a validation reference; AC3 says every
    transition is one domain event readable back from the ticket's events.
    `operations.conceptual`'s own docstring claims the patch cannot do this
    ("which is why it is not part of `TICKET_UPDATE`'s patch"), but
    `UpdateTicketRequest.is_conceptual` is in `_AS_SENT` and
    `ticket_manual_edit._apply_work_model` assigns the column, so
    `loregarden_update_ticket` resolves a piece with no evidence, no baseline
    and no event.
    """
    piece = _conceptual(db_session)
    with pytest.raises(ValueError):
        update_ticket_manual(
            OrchestrationService(db_session),
            piece,
            UpdateTicketRequest(is_conceptual=False),
        )
    db_session.refresh(piece)
    assert piece.is_conceptual is True
    assert piece.baseline_estimate_cycles is None
    assert _events(db_session, piece) == []


def test_update_ticket_mcp_refuses_the_flag_by_name(db_session: Session):
    """The MCP whitelist refuses the field instead of dropping it.

    A whitelist that silently drops an argument answers 200 having changed
    nothing the caller asked for, which is the failure this repo calls a silent
    failure. So `loregarden_update_ticket` names the tool that owns the flag.
    """
    piece = _conceptual(db_session)
    with pytest.raises(ValueError, match="loregarden_set_ticket_conceptual"):
        normalize_tool_arguments(
            "loregarden_update_ticket",
            {"ticket_id": piece.external_id, "is_conceptual": False},
        )
    db_session.refresh(piece)
    assert piece.is_conceptual is True
    assert _events(db_session, piece) == []


def test_rest_patch_cannot_name_the_conceptual_flag(client, db_session):
    """PATCH /api/tickets/{id} refuses the field rather than applying it."""
    piece = _conceptual(db_session, external_id="ct-rest-patch")
    refused = client.patch(f"/api/tickets/{piece.id}", json={"is_conceptual": False})
    assert refused.status_code == 422, refused.text
    assert "is_conceptual" in refused.text
    db_session.refresh(piece)
    assert piece.is_conceptual is True
    assert piece.baseline_estimate_cycles is None
    assert _events(db_session, piece) == []


# ===========================================================================
# lg-work-model-2925 — a ticket-kind reference must stand in an admitted
# relation to the piece.
#
# The defect this section pins: the artifact branch required the artifact to
# sit on THIS piece ("an artifact filed elsewhere is somebody else's evidence
# and accepting it makes the reference unfalsifiable"), and the ticket branch
# required only that the row exist and be DONE. Any one of the 1,090 done
# tickets on the live database cleared any piece.
#
# The admitted set, decided by operator question
# 90bfc959-791b-4338-8d01-3bc11a8f8ff1 (confirmed 2026-12-06):
#
#     prerequisites(piece) ∪ ancestors(piece) ∪ subtree(piece) ∪ related(piece)
#     − {piece.id}
#
# It deliberately does NOT admit dependents or siblings, and carries NO
# workspace filter. Admission is not provenance: an admitted edge is itself
# agent-writable, so this raises forgery from zero cost to one extra tool call
# that leaves a durable edge (AC12).
# ===========================================================================


def _parented(session: Session, piece: Ticket, parent: Ticket) -> Ticket:
    """Hang `piece` under `parent`, straight onto the column."""
    piece.parent_ticket_id = parent.id
    session.add(piece)
    session.commit()
    session.refresh(piece)
    return piece


def _unwritten(session: Session, piece: Ticket) -> None:
    """A refused clear writes NOTHING: the recorded "resolved" moment did not happen.

    All four together, because each is a separate mutant: a guard that raises
    after `piece.is_conceptual = False`, one that snapshots the baseline first,
    one that stores the reference first, and one that records the
    PIECE_CONCEPTUAL_CHANGED event claiming the approach was tried.
    """
    session.rollback()
    session.refresh(piece)
    assert piece.is_conceptual is True
    assert piece.baseline_estimate_cycles is None
    assert piece.validation_reference_json in ("", "{}")
    assert _events(session, piece) == []


def _clear_with(session: Session, piece: Ticket, ticket_id: str, baseline: int = 3):
    return clear_conceptual(
        session,
        piece,
        validation_reference={"kind": "ticket", "ticket_id": ticket_id},
        baseline_estimate_cycles=baseline,
        actor="agent",
    )


# ---- REFUSED (AC1, AC2) ---------------------------------------------------


def test_a_done_ticket_in_no_admitted_relation_is_refused(db_session: Session):
    """AC1/AC2, the defect itself: a DONE ticket with no dependency, hierarchy
    or relation edge to the piece is not this piece's evidence.

    Kills the implementation shipped before this ticket, which checked only
    existence and `TicketState.DONE`.
    """
    piece = _conceptual(db_session, "ct-admit-piece")
    stranger = make_workspace_ticket(db_session, "ct-admit-stranger", state=TicketState.DONE)

    with pytest.raises(ValueError):
        _clear_with(db_session, piece, stranger.external_id)

    _unwritten(db_session, piece)


def test_a_done_sibling_is_refused(db_session: Session):
    """AC2: a shared parent is not evidence that the sibling tried this piece's
    approach, and siblings are not in the operator-decided set.

    Kills the widening that makes `test_work_model_fields.py`'s old fixture
    pass by admitting anything under the same parent.
    """
    parent = make_workspace_ticket(db_session, "ct-sib-parent", state=TicketState.IN_PROGRESS)
    piece = _parented(db_session, _conceptual(db_session, "ct-sib-piece"), parent)
    sibling = make_workspace_ticket(db_session, "ct-sib-evidence", state=TicketState.DONE)
    _parented(db_session, sibling, parent)

    with pytest.raises(ValueError):
        _clear_with(db_session, piece, sibling.external_id)

    _unwritten(db_session, piece)


def test_a_piece_cannot_be_its_own_evidence(db_session: Session):
    """R3/AC2: `collect_ticket_scope_ids` returns the ROOT as well as the
    descendants, so a union that forgets to subtract `piece.id` rebuilds the
    self-certifying defect one level in — and every other test still passes.

    Reachable: `clear_conceptual` needs `is_conceptual`, and nothing forbids a
    DONE ticket from being conceptual.
    """
    piece = _conceptual(db_session, "ct-self")
    piece.state = TicketState.DONE
    db_session.add(piece)
    db_session.commit()
    db_session.refresh(piece)

    with pytest.raises(ValueError):
        _clear_with(db_session, piece, piece.external_id)

    _unwritten(db_session, piece)


def test_a_done_ticket_that_waits_on_the_piece_is_refused(db_session: Session):
    """Out of scope, pinned: DEPENDENTS are not admitted. AC1's set is the
    prerequisites OF the piece; admitting the reverse direction would let a
    ticket that waits on the piece certify its own blocker.

    Kills the helper that reads the dependency edge in whichever direction it
    finds it (`ticket_id == piece.id` OR `depends_on_ticket_id == piece.id`).
    """
    piece = _conceptual(db_session, "ct-dependent-piece")
    dependent = make_workspace_ticket(db_session, "ct-dependent", state=TicketState.DONE)
    TicketDependencyService(db_session).add_dependency(dependent.id, piece.id)

    with pytest.raises(ValueError):
        _clear_with(db_session, piece, dependent.external_id)

    _unwritten(db_session, piece)


def test_an_unadmitted_ticket_is_refused_even_when_the_piece_has_admitted_edges(
    db_session: Session,
):
    """Membership, not emptiness. The piece HAS an admitted prerequisite here,
    and names a different, edge-less done ticket.

    Kills the guard written as "refuse only when the admitted set is empty",
    which passes every other refusal case in this module.
    """
    piece = _conceptual(db_session, "ct-member-piece")
    admitted = make_workspace_ticket(db_session, "ct-member-admitted", state=TicketState.DONE)
    TicketDependencyService(db_session).add_dependency(piece.id, admitted.id)
    stranger = make_workspace_ticket(db_session, "ct-member-stranger", state=TicketState.DONE)

    with pytest.raises(ValueError):
        _clear_with(db_session, piece, stranger.external_id)

    _unwritten(db_session, piece)


def test_an_admitted_ticket_that_is_not_done_is_refused_for_not_being_done(
    db_session: Session,
):
    """AC1: the reachability check is added AFTER the existing DONE check, not
    instead of it, and not before it.

    Kills the reordering that answers an in-progress prerequisite with the
    admitted-set sentence — which would tell the operator to link an edge that
    is already there.
    """
    piece = _conceptual(db_session, "ct-order-piece")
    open_prereq = make_workspace_ticket(
        db_session, "ct-order-prereq", state=TicketState.IN_PROGRESS
    )
    TicketDependencyService(db_session).add_dependency(piece.id, open_prereq.id)

    with pytest.raises(ValueError, match="(?i)not done"):
        _clear_with(db_session, piece, open_prereq.external_id)

    _unwritten(db_session, piece)


# ---- the refusal's own content (AC9) --------------------------------------


@pytest.mark.parametrize("spelling", ["external_id", "id"])
def test_the_refusal_names_the_id_given_and_all_three_admitted_relations(
    db_session: Session, spelling: str
):
    """AC9: the refusal names (a) the id that was GIVEN, (b) all three admitted
    relations, and (c) both ways out — link it as `related`, or use an
    `artifact` reference on this piece.

    Parametrized over the spelling because `_validation_ticket` accepts a uuid
    or an external id (operator answer 4dd6482e): a refusal that echoes the
    row's `external_id` leaves an operator who pasted the UUID unable to find
    the id they typed in the sentence they were shown.

    The three relations are matched by their nouns, not by the sentence, so a
    copy edit is not a test failure (the same rule AC8 applies to the hint).
    """
    piece = _conceptual(db_session, "ct-sentence-piece")
    stranger = make_workspace_ticket(db_session, "ct-sentence-stranger", state=TicketState.DONE)
    given = getattr(stranger, spelling)

    with pytest.raises(ValueError) as refusal:
        _clear_with(db_session, piece, given)

    said = str(refusal.value)
    lowered = said.lower()
    assert given in said, f"the refusal does not name the id the operator gave: {said}"
    assert "prerequisite" in lowered
    assert "subtree" in lowered or "tree" in lowered, said
    assert "related" in lowered
    assert "artifact" in lowered, "the cheaper way out is not offered"


# ---- ACCEPTED (AC1, AC2) --------------------------------------------------


def _resolved(session: Session, piece: Ticket) -> None:
    """The clear landed: flag down, baseline snapshotted, one event recorded."""
    session.refresh(piece)
    assert piece.is_conceptual is False
    assert piece.baseline_estimate_cycles == 3
    assert len(_events(session, piece)) == 1


def test_a_done_prerequisite_is_admitted(db_session: Session):
    """AC2 (a): a dependency edge the piece waits on."""
    piece = _conceptual(db_session, "ct-prereq-piece")
    prereq = make_workspace_ticket(db_session, "ct-prereq", state=TicketState.DONE)
    TicketDependencyService(db_session).add_dependency(piece.id, prereq.id)

    _clear_with(db_session, piece, prereq.external_id)

    _resolved(db_session, piece)


def test_a_done_parent_is_admitted(db_session: Session):
    """AC2 (b): an ancestor, read through `ancestor_ids`."""
    parent = make_workspace_ticket(db_session, "ct-anc-parent", state=TicketState.DONE)
    piece = _parented(db_session, _conceptual(db_session, "ct-anc-piece"), parent)

    _clear_with(db_session, piece, parent.external_id)

    _resolved(db_session, piece)


def test_a_done_grandparent_is_admitted(db_session: Session):
    """AC2 (b), two levels up. `ancestor_ids` walks the whole chain.

    Kills the helper that reads only `piece.parent_ticket_id`, which passes the
    direct-parent test above.
    """
    grandparent = make_workspace_ticket(db_session, "ct-anc2-gp", state=TicketState.DONE)
    parent = make_workspace_ticket(db_session, "ct-anc2-parent", state=TicketState.IN_PROGRESS)
    _parented(db_session, parent, grandparent)
    piece = _parented(db_session, _conceptual(db_session, "ct-anc2-piece"), parent)

    _clear_with(db_session, piece, grandparent.external_id)

    _resolved(db_session, piece)


def test_a_done_child_is_admitted(db_session: Session):
    """AC2 (b): a descendant, read through `collect_ticket_scope_ids`."""
    piece = _conceptual(db_session, "ct-desc-piece")
    child = make_workspace_ticket(db_session, "ct-desc-child", state=TicketState.DONE)
    _parented(db_session, child, piece)

    _clear_with(db_session, piece, child.external_id)

    _resolved(db_session, piece)


def test_a_done_grandchild_is_admitted(db_session: Session):
    """AC2 (b), two levels down. `collect_ticket_scope_ids` walks the subtree.

    Kills the helper that reads only the piece's direct children.
    """
    piece = _conceptual(db_session, "ct-desc2-piece")
    child = make_workspace_ticket(db_session, "ct-desc2-child", state=TicketState.IN_PROGRESS)
    _parented(db_session, child, piece)
    grandchild = make_workspace_ticket(db_session, "ct-desc2-gc", state=TicketState.DONE)
    _parented(db_session, grandchild, child)

    _clear_with(db_session, piece, grandchild.external_id)

    _resolved(db_session, piece)


@pytest.mark.parametrize("written_from", ["piece", "evidence"])
def test_a_done_ticket_joined_only_by_a_relation_is_admitted(
    db_session: Session, written_from: str
):
    """AC2 (c), "whichever end of the pair the row was written from".

    `TicketRelation` stores a pair ONCE, in canonical `min`-first id order, so
    the stored row's `ticket_id` is whichever id sorts lower and not whichever
    end the writer called from. A helper reading only `TicketRelation.ticket_id
    == piece.id` passes or fails on the accident of two UUIDs' sort order —
    flaky across runs, not deterministic. `TicketRelationService.related` reads
    both columns; this pins that the gate goes through it.
    """
    piece = _conceptual(db_session, f"ct-rel-piece-{written_from}")
    evidence = make_workspace_ticket(
        db_session, f"ct-rel-evidence-{written_from}", state=TicketState.DONE
    )
    relations = TicketRelationService(db_session)
    if written_from == "piece":
        relations.add_relation(piece.id, evidence.id)
    else:
        relations.add_relation(evidence.id, piece.id)

    _clear_with(db_session, piece, evidence.external_id)

    _resolved(db_session, piece)


def test_an_admitted_ticket_in_another_workspace_is_accepted(db_session: Session):
    """AC1/AC2: NO workspace filter, anywhere on this path.

    `unmet_prerequisites`' own docstring records cross-workspace edges as
    deliberate — "the absence of a restriction nobody had reason to add" — and
    the operator rejected the workspace-scoping variant under question
    90bfc959-791b-4338-8d01-3bc11a8f8ff1. This kills the fix that implements
    the admitted set with a `Ticket.workspace_id == piece.workspace_id` clause,
    which every other accepted case above would still pass.
    """
    piece = _conceptual(db_session, "ct-cross-piece")
    other = make_workspace(db_session, slug="ct-other-workspace")
    evidence = make_ticket(
        db_session,
        workspace_id=other.id,
        external_id="ct-cross-evidence",
        title="tried it elsewhere",
        state=TicketState.DONE,
    )
    TicketDependencyService(db_session).add_dependency(piece.id, evidence.id)

    _clear_with(db_session, piece, evidence.external_id)

    _resolved(db_session, piece)
    assert evidence.workspace_id != piece.workspace_id


@pytest.mark.parametrize("spelling", ["external_id", "id"])
def test_membership_is_tested_on_the_primary_key_whichever_spelling_was_pasted(
    db_session: Session, spelling: str
):
    """AC1: "membership is tested on `Ticket.id`, never on `external_id`".

    `_validation_ticket` may have resolved either spelling, so the check has to
    run on the RESOLVED row. Kills two mutants at once: comparing the raw
    `reference.ticket_id` string against the id set (which refuses every
    external-id reference, half the documented input domain, operator answer
    4dd6482e), and building the admitted set out of external ids (which
    refuses every UUID reference).
    """
    piece = _conceptual(db_session, f"ct-spelling-piece-{spelling}")
    evidence = make_workspace_ticket(
        db_session, f"ct-spelling-evidence-{spelling}", state=TicketState.DONE
    )
    TicketRelationService(db_session).add_relation(piece.id, evidence.id)

    _clear_with(db_session, piece, getattr(evidence, spelling))

    _resolved(db_session, piece)


def test_the_admitted_set_is_read_fresh_rather_than_assumed(db_session: Session):
    """Determinism: same piece, same evidence, refused before the edge exists
    and accepted after it, with no other input changed.

    Kills a cached or module-level admitted set, and pins that the refusal is
    about the EDGE and not about anything else in the fixture.
    """
    piece = _conceptual(db_session, "ct-fresh-piece")
    evidence = make_workspace_ticket(db_session, "ct-fresh-evidence", state=TicketState.DONE)

    with pytest.raises(ValueError):
        _clear_with(db_session, piece, evidence.external_id)
    _unwritten(db_session, piece)

    TicketRelationService(db_session).add_relation(piece.id, evidence.id)
    _clear_with(db_session, piece, evidence.external_id)

    _resolved(db_session, piece)


# ---- the artifact branch is untouched (AC3) -------------------------------


def test_an_artifact_on_the_piece_still_needs_no_ticket_edge(db_session: Session):
    """AC3: the artifact branch's rule is unchanged, and the new reachability
    check belongs to the ticket branch only.

    Kills the fix that hoists the admitted-set check above the `match`, which
    would make an artifact-kind reference on an edge-less piece start failing.
    """
    piece = _conceptual(db_session, "ct-artifact-only")
    artifact = _artifact_on(db_session, piece)

    clear_conceptual(
        db_session,
        piece,
        validation_reference={"kind": "artifact", "artifact_id": artifact.id},
        baseline_estimate_cycles=3,
        actor="agent",
    )

    _resolved(db_session, piece)


# ---- the agent contract and the honesty bar (AC11, AC12) ------------------


def _set_conceptual_description() -> str:
    from loregarden.mcp.tool_ids import McpTool
    from loregarden.mcp.tools import TOOL_DEFINITIONS

    (definition,) = [
        tool for tool in TOOL_DEFINITIONS if tool["name"] == McpTool.SET_TICKET_CONCEPTUAL
    ]
    return str(definition["description"])


def test_the_agent_contract_carries_the_tightened_ticket_rule(db_session: Session):
    """AC11: `mcp/tools.py` SET_TICKET_CONCEPTUAL is an agent contract, and in
    the same change its description states the rule a caller is held to.

    It still reads "<a DONE ticket>" today, which is the rule the server no
    longer enforces — an agent following the description verbatim now gets a
    400. Matched on the relation nouns rather than on a sentence, so a copy
    edit is not a failure.
    """
    description = _set_conceptual_description().lower()

    assert "prerequisite" in description
    assert "subtree" in description or "tree" in description
    assert "related" in description


def test_the_agent_contract_gets_no_operator_copy(db_session: Session):
    """AC11: no state copy, no hint, no link — it is not a surface a person reads."""
    description = _set_conceptual_description().lower()

    assert "linked tickets" not in description
    assert "http" not in description
    assert "modal" not in description


#: Claims AC12 forbids anywhere a reader treats as the rule. "proves" is in
#: because "the reference now proves the approach was tried" is the same claim
#: in softer words, and it is the sentence a later reviewer stops reading at.
_FORBIDDEN_CLAIMS = (
    "unforgeable",
    "cannot be forged",
    "tamper-proof",
    "tamper proof",
    "proves the approach",
    "guarantees the approach",
)


@pytest.mark.parametrize("claim", _FORBIDDEN_CLAIMS)
def test_no_surface_claims_the_validation_reference_is_unforgeable(claim: str):
    """AC12, the honesty bar, scanned at the source rather than through a call.

    An admitted edge is itself agent-writable (`loregarden_link_dependency`,
    `loregarden_link_relation`) and `operations/ticket_links.py:66` records
    `created_by` as the bare string "agent", so the tightening raises forgery
    from zero cost to one extra tool call that leaves a durable edge. That is
    worth doing and it is not unforgeability.

    Scanned over the files rather than asserted on one refusal, because AC12
    binds every surface this change writes — the gate's docstrings and
    refusals, the agent contract, and the operator hint — and a test that only
    reads the sentence it happened to trigger covers one of them.
    """
    surfaces = [
        _REPO_ROOT / "server/loregarden/services/conceptual_transitions.py",
        _REPO_ROOT / "server/loregarden/services/invariant_registry.py",
        _REPO_ROOT / "client/src/components/ResolveConceptualModal.tsx",
    ]
    for path in surfaces:
        assert path.exists(), path
        assert claim not in path.read_text().lower(), f"{path.name} claims {claim!r}"
    assert claim not in _set_conceptual_description().lower()


def test_the_shared_docstring_states_both_branches_and_cites_the_operator_question(
    db_session: Session,
):
    """AC3: both branches' rules are stated TOGETHER in
    `_refuse_unresolvable_reference`'s docstring, citing operator question
    90bfc959-791b-4338-8d01-3bc11a8f8ff1.

    "Stated together" is only fully checkable by reading; what is mechanical is
    that the one docstring holding both branches mentions both, and that the
    decision is cited the way the module already cites 4dd6482e and d1178308 —
    so the next reader finds the rule rather than re-asking the operator.
    """
    import loregarden.services.conceptual_transitions as module

    doc = (module._refuse_unresolvable_reference.__doc__ or "").lower()

    assert "90bfc959" in doc, "the operator decision is not cited"
    assert "artifact" in doc
    assert "prerequisite" in doc
    assert "related" in doc
