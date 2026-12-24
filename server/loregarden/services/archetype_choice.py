"""The only two writers of `tickets.archetype`: the lazy choice, and the re-choice.

lg-construction-view-2895. `choose_archetype` answers what an initiative's
structure is drawn as, writing the answer down the first time there is any
structure to draw. `set_archetype` is the explicit operator action that changes
it, and the only thing an operator can do on this ticket.

THE TRAP, and the reason this paragraph exists. `choose_archetype` WRITES on a
READ path: it fills the column lazily, so it must never be called from a
read-strict operation (`Effect.READ`, `ReadOperationWrote` in
`services/operations/spec.py`) — the failure would surface to whoever calls
that operation rather than to whoever wired it in. This ticket adds no read
operation that calls it, and lg-construction-view-2896 is the ticket that owns
the transport exposing the archetype: that is the stage that would otherwise
wire this into a read. Its transport must carry a stored value it reads, or
call this from a write.

WHY THE WRITE WAITS FOR THE FIRST PIECE (UX-4). The classifier is total and
answers Tower at zero pieces (rule 1), but writing that answer would freeze a
value picked from no evidence against the initiative forever — AC-3's freeze
holds against additions — and force the operator to spend an explicit
re-choice to get the shape they would have had for free. `init-pre-tinkercg-3`
is the live case: 0 subtree pieces against 97 `initiative_members` rows,
measured read-only on 2026-12-10.
"""

from __future__ import annotations

from dataclasses import dataclass

from loregarden.core.event_bus import EventBus
from loregarden.models.domain import (
    EventType,
    StructureArchetype,
    Ticket,
    WorkItemType,
    utcnow,
)
from loregarden.services.construction_archetype import (
    DependencyShape,
    classify_archetype,
    extract_dependency_shape,
)
from sqlmodel import Session

#: By VALUE, the spelling every transport sends. No normalization: the argument
#: is typed `str` so an unknown name is a 400 carrying UX-3's sentence (c)
#: rather than pydantic's 422 in its own wording, and `Castle` is unknown
#: whatever its case.
ARCHETYPES_BY_NAME = {member.value: member for member in StructureArchetype}

#: Rendered where `previous` is NULL. Not "None" and not the archetype the
#: classifier would have answered: nothing was chosen.
UNCHOSEN = "unchosen"


@dataclass(frozen=True)
class ArchetypeDecision:
    """What an initiative is drawn as, and whether that is written down."""

    archetype: StructureArchetype
    #: True when `tickets.archetype` now holds this value — either it already
    #: did, or this call wrote it.
    stored: bool
    #: The shape the subtree has now, whether or not it chose the answer.
    signals: DependencyShape


@dataclass(frozen=True)
class ArchetypeChange:
    """One re-choice: both ends of the move, and the sentence that reads it back."""

    ticket: Ticket
    previous: StructureArchetype | None
    chosen: StructureArchetype
    summary: str


def _require_initiative(ticket: Ticket) -> None:
    """Refuse a ticket that has no archetype to hold — UX-3's sentence (b).

    The ONE home of that sentence and the ONE spelling of the comparison
    (AC-3c). Both writers reach it, so the two cannot drift into two wordings,
    and `choose_archetype` reaches it BEFORE it reads the subtree or a stored
    value. That ordering is the whole remedy rather than tidiness: AC-3's
    freeze would hand a wrong row back unchanged forever, while `set_archetype`
    refuses the same row with this sentence before it could clear or correct
    it, so a non-initiative row written once could never be taken back.

    Placed ahead of the "nothing to shape" check in both writers, which is
    UX-3's order — (c) unknown name, (b) not an initiative, (d) nothing to
    shape, (a) same archetype — so an empty milestone is told it is not an
    initiative rather than being told it has no pieces.
    """
    if ticket.work_item_type is WorkItemType.INITIATIVE:
        return
    named = ticket.external_id or ticket.id
    raise ValueError(
        f"{named} is not an initiative, so it has no archetype; an archetype is "
        "chosen for the initiative whose structure is drawn"
    )


def choose_archetype(session: Session, initiative: Ticket) -> ArchetypeDecision:
    """The initiative's archetype: the stored one, or a fresh classification.

    A stored value is returned unchanged however the subtree has grown (AC-3),
    which is the freeze: the structure a person has been looking at does not
    rearrange itself because a piece was appended.

    Writes nothing while the subtree is empty, and writes nothing on a second
    call — a lazy fill that bumped the revision on every read would make a read
    path look like an edit on the ticket page and in the history.
    """
    _require_initiative(initiative)
    signals = extract_dependency_shape(session, initiative)
    stored = initiative.archetype
    if stored is not None:
        return ArchetypeDecision(archetype=stored, stored=True, signals=signals)
    chosen = classify_archetype(signals).archetype
    if signals.pieces < 1:
        return ArchetypeDecision(archetype=chosen, stored=False, signals=signals)
    initiative.archetype = chosen
    session.add(initiative)
    session.commit()
    session.refresh(initiative)
    return ArchetypeDecision(archetype=chosen, stored=True, signals=signals)


def set_archetype(
    session: Session,
    initiative: Ticket,
    *,
    archetype: str,
    actor: str,
    reason: str = "",
) -> ArchetypeChange:
    """Re-choose an initiative's archetype, recording who chose it and when.

    Every refusal is one sentence naming the condition that failed and what to
    do next, raised as `ValueError` BEFORE anything is assigned, so
    `run_operation` answers 400 carrying it verbatim and a refused call claims
    no revision and records no event. The order is fixed — unknown name, not an
    initiative, nothing to shape, same archetype — so an operator with a typo is
    told about the typo rather than about the ticket they named.

    No written reason is required: `reason` is optional and recorded on the
    domain event when given.
    """
    named = initiative.external_id or initiative.id
    chosen = ARCHETYPES_BY_NAME.get(archetype)
    if chosen is None:
        raise ValueError(
            f"`{archetype}` is not one of the archetypes this phase ships; "
            "choose Tower, Bridge or Village"
        )
    _require_initiative(initiative)
    # The same extractor the classifier reads, so "nothing to shape" cannot
    # disagree with the shape the drawing is made from.
    if extract_dependency_shape(session, initiative).pieces < 1:
        raise ValueError(
            f"{named} has no pieces in its subtree, so there is no structure to "
            "re-shape; its archetype is chosen when its first piece is added"
        )
    if initiative.archetype is chosen:
        raise ValueError(
            f"{named} is already {_render(chosen)}, so nothing changed; one record per "
            "choice means a no-op would overwrite who chose it and when"
        )

    previous = initiative.archetype
    initiative.archetype = chosen
    initiative.revision += 1
    initiative.last_updated_by = actor
    initiative.updated_at = utcnow()
    session.add(initiative)
    # `EventBus().add` rather than `publish`: the event and the columns are one
    # write, so a refusal later in the same flush cannot leave an event claiming
    # a choice that did not land (`conceptual_transitions._record`'s reasoning).
    EventBus().add(
        session,
        EventType.INITIATIVE_ARCHETYPE_CHANGED,
        workspace_id=initiative.workspace_id,
        ticket_id=initiative.id,
        payload={
            "previous": previous.value if previous is not None else None,
            "chosen": chosen.value,
            "actor": actor,
            "reason": reason,
        },
    )
    session.commit()
    session.refresh(initiative)
    return ArchetypeChange(
        ticket=initiative,
        previous=previous,
        chosen=chosen,
        summary=f"{named}: {_render(previous)} -> {_render(chosen)}, chosen by {actor}",
    )


def _render(archetype: StructureArchetype | None) -> str:
    """An archetype as UX-2's reply names it, title-cased; NULL as `unchosen`."""
    return UNCHOSEN if archetype is None else archetype.value.title()
