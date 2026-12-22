"""Clearing and re-setting a piece's conceptual flag — the recorded "resolved" moment.

Nobody marks a piece runnable (design 2.1 §2.1), so clearing the conceptual flag
IS the resolution, and it is the one transition that has to be earned:

    criteria + identified prerequisites + a point estimate inside the piece's own
    range + a validation reference naming a done ticket or an artifact on the
    piece.

The reference is the condition that is easy to leave out and the whole point of
the rest. Shape Up's "Show Progress": a scope slides back when the uphill work
was done "with their head instead of their hands", so a *reasoned* claim is not
evidence. Identified prerequisites are the dependency edges, and an empty edge
set counts as identified (operator answer d1178308) — there is nothing to query,
which is why no edge read appears below.

On success the point becomes `baseline_estimate_cycles`, which actual cycles are
later compared against. The range columns stay, so the original uncertainty
remains auditable.

Re-setting is the legitimate reverse — an unexpected unknown surfaces — and costs
a written reason, because a scope sliding back is a decision and not a no-op. A
re-set still obeys stage 1's completeness rules (`refuse_incomplete_piece`): a
conceptual piece carries both estimate bounds and all three risk parts, so this
cannot produce a state no other writer could.

**Both directions are one domain event each, append-only.** A second clear and a
re-set of an already-conceptual piece are REFUSED rather than silently absorbed:
with one event per transition, a no-op write would otherwise overwrite a baseline
that actual cycles are already being compared against and record a resolution
that did not happen.
"""

from __future__ import annotations

from loregarden.core.event_bus import EventBus
from loregarden.models.domain import (
    Artifact,
    EventType,
    Ticket,
    TicketState,
    ValidationArtifactRef,
    ValidationTicketRef,
    utcnow,
)
from loregarden.services.acceptance_criteria import load_criteria
from loregarden.services.hierarchy_service import collect_ticket_scope_ids
from loregarden.services.piece_model import (
    ValidationReferenceValue,
    parse_validation_reference,
    refuse_baseline_outside_range,
    resolve_piece_edit,
)
from loregarden.services.tickets.ticket_dependencies import TicketDependencyService, ancestor_ids
from loregarden.services.tickets.ticket_ids import TicketNotFound, resolve_one
from loregarden.services.tickets.ticket_relations import TicketRelationService
from sqlmodel import Session, select


def validation_ticket(session: Session, ref: str) -> Ticket:
    """The ticket a validation reference names, by UUID or by external id.

    Public because the invariant that re-reads stored references
    (`cleared_piece_evidence`) has to resolve them the same way this gate does:
    two resolve paths would disagree about which rows exist.

    Both spellings, because the reference's `ticket_id` is defined as a uuid or
    an external id (operator answer 4dd6482e) and the Resolve conceptual modal
    is a free-text field an operator pastes either into. `resolve_one` knows
    only the external spellings and the ticket number, so the primary key — the
    id the ticket page has in its own URL — has to be tried first.

    A reference naming no row is refused as a `ValueError`, not re-raised as
    `TicketNotFound`: that is a `RecoverableToolCondition` the API answers 404
    to, and this is not a missing endpoint resource but an illegal *clear*,
    whose refusal the modal shows to the operator inline and whose status the
    contract pins at 400.
    """
    found = session.get(Ticket, ref)
    if found is not None:
        return found
    try:
        return resolve_one(session, ref)
    except TicketNotFound as missing:
        raise ValueError(
            f"The validation reference names ticket {ref!r}, which does not exist; "
            "name a done ticket by its id or its external id"
        ) from missing


def admitted_evidence_ids(session: Session, piece: Ticket) -> set[str]:
    """The ids a ticket-kind validation reference may name for `piece`.

    The gate's own admissible set, assembled from four existing public readers,
    and deliberately not a general graph notion: it admits prerequisites,
    ancestors and descendants and refuses DEPENDENTS (a ticket that waits on the
    piece would otherwise certify its own blocker) and SIBLINGS (a shared parent
    is not evidence that the sibling tried this piece's approach). A shared
    `ticket_edges` module would invite the next caller to widen it and silently
    widen this gate, so it lives beside the gate instead. Its only two callers
    are the gate below and the invariant that reports a stored reference which
    has since drifted out of the set (`cleared_piece_evidence`).

    `collect_ticket_scope_ids` returns the ROOT as well as the descendants, so
    `piece.id` is subtracted: without that, a DONE conceptual piece could name
    itself and the self-certifying defect this check exists to close is rebuilt
    one level in.

    No workspace filter, anywhere: an edge is two ticket ids, and that they
    belong to different workspaces is deliberate here (`unmet_prerequisites`'
    docstring records the same absence) rather than a case to exclude.
    """
    admitted = set(TicketDependencyService(session).prerequisites(piece.id))
    admitted |= ancestor_ids(session, piece.id)
    admitted |= set(collect_ticket_scope_ids(session, piece.id))
    admitted |= set(TicketRelationService(session).related(piece.id))
    admitted.discard(piece.id)
    return admitted


def _refuse_unresolvable_reference(
    session: Session, piece: Ticket, reference: ValidationReferenceValue
) -> None:
    """Refuse a well-formed reference that names nothing, or names the wrong thing.

    Both kinds' rules are stated here together, because the asymmetry this
    function used to carry is exactly what a rule written inside one branch
    produces: the artifact branch required the artifact to sit on the piece and
    the ticket branch required only that some row exist and be DONE, so one
    function enforced two different theories of evidence and only one of them
    was written down.

    Shape alone is not evidence: `{"kind": "ticket", "ticket_id": "lg-nothing-9999"}`
    is a legal object pointing at no row.

    - **artifact**: the artifact must exist and sit on THIS piece, since an
      artifact filed elsewhere is somebody else's evidence and accepting it
      makes the reference unfalsifiable.
    - **ticket**: the ticket must exist, be DONE — one still in progress has not
      tried the approach yet — and stand in an admitted relation to the piece: a
      prerequisite of it, a ticket in its subtree (an ancestor or a descendant),
      or one explicitly related to it. That set was decided by operator question
      90bfc959-791b-4338-8d01-3bc11a8f8ff1 (confirmed 2026-12-06), which also
      rejected scoping the reference to the piece's own workspace — so there is
      no workspace filter anywhere on this path.

    Admission is not provenance. An admitted edge is itself agent-writable
    (`loregarden_link_dependency`, `loregarden_link_relation`, whose
    `created_by` is the bare string "agent"), so the relation check raises the
    cost of a reference nobody earned from zero to one extra tool call that
    leaves a durable edge on the ticket page. That is worth having and it is
    less than it sounds; write-side caller provenance is what would close it,
    and loregarden has no primitive for one (`mcp/caller.py`: the run id "is a
    claim, not a credential").
    """
    # Matched on the union's members rather than on `kind`: each branch resolves a
    # different row, so this is the two members' own rules and not a type switch
    # over one payload.
    match reference:
        case ValidationTicketRef():
            evidence = validation_ticket(session, reference.ticket_id)
            if evidence.state is not TicketState.DONE:
                raise ValueError(
                    f"The validation reference names {evidence.external_id}, which is "
                    f"{evidence.state.value} and not done; a reference shows the approach "
                    "was already tried, so the ticket it names has to be finished"
                )
            # After the DONE check, not instead of it: an in-progress prerequisite
            # is already linked, and answering it with the relation sentence would
            # ask the operator to build an edge that is there.
            if evidence.id not in admitted_evidence_ids(session, piece):
                raise ValueError(
                    f"The validation reference names {reference.ticket_id}, which is done "
                    f"but stands in no admitted relation to "
                    f"{piece.external_id or piece.id}: the ticket has to be a prerequisite "
                    "of this piece, sit in its subtree (an ancestor or a descendant of it), "
                    "or be explicitly related to it. Link it to this piece as `related` "
                    "from Linked tickets, or name an artifact on this piece instead"
                )
        case ValidationArtifactRef():
            artifact = session.exec(
                select(Artifact).where(Artifact.id == reference.artifact_id)
            ).first()
            if artifact is None:
                raise ValueError(
                    f"The validation reference names artifact {reference.artifact_id}, "
                    "which does not exist"
                )
            if artifact.ticket_id != piece.id:
                raise ValueError(
                    f"The validation reference names artifact {reference.artifact_id}, "
                    "which is filed on another ticket; the evidence has to be an "
                    "artifact on this piece"
                )


def _record(session: Session, piece: Ticket, payload: dict[str, object], *, actor: str) -> None:
    """One domain event for this transition, in the caller's transaction.

    `EventBus.add` rather than `publish`: the event and the columns are one
    write, so a refusal later in the same flush cannot leave an event claiming a
    transition that did not land.
    """
    EventBus().add(
        session,
        EventType.PIECE_CONCEPTUAL_CHANGED,
        workspace_id=piece.workspace_id,
        ticket_id=piece.id,
        payload={**payload, "actor": actor},
    )


def clear_conceptual(
    session: Session,
    piece: Ticket,
    *,
    validation_reference: object,
    baseline_estimate_cycles: int,
    actor: str,
) -> Ticket:
    """Resolve a conceptual piece, snapshotting its baseline. Refuses unless earned.

    Every refusal is a `ValueError` raised before anything is assigned, so a
    refused clear claims no revision: a half-applied one would leave the piece
    non-conceptual with no baseline — runnable, with nothing behind it.
    """
    if not piece.is_conceptual:
        raise ValueError(
            f"{piece.external_id or piece.id} is not conceptual, so there is nothing to "
            "resolve; clearing it again would overwrite the baseline its cycles are "
            "already compared against"
        )
    if not load_criteria(piece.acceptance_criteria_json):
        raise ValueError(
            "This piece has no success criteria, so resolving it would produce a piece "
            "that cannot say what done means; add its criteria first"
        )
    refuse_baseline_outside_range(
        baseline=baseline_estimate_cycles,
        estimate_low_cycles=piece.estimate_low_cycles,
        estimate_high_cycles=piece.estimate_high_cycles,
    )
    reference = parse_validation_reference(validation_reference)
    _refuse_unresolvable_reference(session, piece, reference)
    # Stage 1's rules judge the state the write would LEAVE, so the flag is
    # cleared through the same seam every other piece edit uses.
    resolve_piece_edit(piece, {"is_conceptual": False})

    piece.is_conceptual = False
    piece.baseline_estimate_cycles = baseline_estimate_cycles
    piece.validation_reference_json = reference.model_dump_json()
    piece.revision += 1
    piece.last_updated_by = actor
    piece.updated_at = utcnow()
    session.add(piece)
    _record(
        session,
        piece,
        {
            "is_conceptual": False,
            "baseline_estimate_cycles": baseline_estimate_cycles,
            "validation_reference": reference.model_dump(mode="json"),
        },
        actor=actor,
    )
    session.commit()
    session.refresh(piece)
    return piece


def mark_conceptual(session: Session, piece: Ticket, *, reason: str, actor: str) -> Ticket:
    """Send a resolved piece back to conceptual, recording which unknown surfaced.

    The baseline and the reference recorded by the clear are left in place: they
    are what a later cycle comparison reads, and the history is the record of
    both transitions rather than of the latest state.
    """
    if piece.is_conceptual:
        raise ValueError(
            f"{piece.external_id or piece.id} is already conceptual, so nothing changed; "
            "one event per transition means a no-op records nothing"
        )
    written = reason.strip()
    if not written:
        raise ValueError(
            "Marking a piece conceptual again needs a written reason: a scope sliding "
            "back is a decision, and the reason is the record of which unknown surfaced"
        )
    resolve_piece_edit(piece, {"is_conceptual": True})

    piece.is_conceptual = True
    piece.revision += 1
    piece.last_updated_by = actor
    piece.updated_at = utcnow()
    session.add(piece)
    _record(session, piece, {"is_conceptual": True, "reason": written}, actor=actor)
    session.commit()
    session.refresh(piece)
    return piece


def set_conceptual(
    session: Session,
    piece: Ticket,
    *,
    is_conceptual: bool,
    validation_reference: object | None = None,
    baseline_estimate_cycles: int | None = None,
    reason: str = "",
    actor: str,
) -> Ticket:
    """The transport's single entry point, which refuses the wrong combination.

    The client deliberately does not discriminate the body — the server owns
    legality — so the wrong combination is refused here rather than by a shape
    the caller had to pick correctly in advance. Each refusal names the condition
    that failed, because its text is shown to the operator verbatim.
    """
    if is_conceptual:
        if validation_reference is not None or baseline_estimate_cycles is not None:
            raise ValueError(
                "Marking a piece conceptual again takes a reason only: a validation "
                "reference and a baseline estimate are what CLEARING the flag records"
            )
        return mark_conceptual(session, piece, reason=reason, actor=actor)
    if reason.strip():
        raise ValueError(
            "Clearing the conceptual flag takes a validation reference and a baseline "
            "estimate, not a reason: a reason is what RE-SETTING the flag records"
        )
    if validation_reference is None or baseline_estimate_cycles is None:
        raise ValueError(
            "Clearing the conceptual flag needs both a validation reference showing the "
            "approach was tried or built and a baseline estimate inside this piece's "
            "estimate range"
        )
    return clear_conceptual(
        session,
        piece,
        validation_reference=validation_reference,
        baseline_estimate_cycles=baseline_estimate_cycles,
        actor=actor,
    )
