"""The appetite, set before the blueprint, and the baseline taken when it is accepted.

`lg-cycles-one-2852` AC2. Shape Up's "Set Boundaries": estimates start with a
design and end with a number, appetites start with a number and end with a
design. So an initiative carries its appetite from the moment it is
established — before any blueprint, any piece or any plan exists — and the
blueprint is shaped to *it*, not the reverse.

Two shapes carry the whole criterion:

* **Append-only rows, no mutable current-value column.** Current is
  ``max(version)``, original is version 1 (`initiative_appetite_versions`).
* **Both estimate bounds are None whenever ANY baselined piece is
  unestimated.** `run_token_usage`'s rule applied to estimates. It makes the
  state AC6 forbids — a 0-0 range rendering as "inside appetite" —
  *unrepresentable* in the payload rather than merely forbidden in the
  component. Measured, 0 of 3510 live tickets carry ``estimate_low_cycles``, so
  Unknown is the only state production has, and a partial sum passed off as a
  total would read as "comfortably inside" for every one of today's seven
  initiatives.

What is refused, and what is not:

* an appetite below 1 — indistinguishable on screen from having none;
* a post-baseline write whose source is not the replan member — the appetite is
  frozen, and `lg-scope-control-2855` owns the review that passes it;
* accepting with no appetite, or with no pieces — a baseline against no
  appetite freezes nothing, and an empty one reads afterwards as "no growth"
  forever however much work is added.

An **uncomparable** baseline, and one whose low bound exceeds the appetite, are
both **accepted**. §4.2 says the appetite constrains the blueprint by being
visible, never by being enforced; refusing the first would refuse every
acceptance on the live database today, and enforcement at the point of
acceptance is `lg-scope-control-2855`'s circuit breaker, measured against the
original appetite.

Writes are HTTP only (D7). There is deliberately no MCP write tool: every such
write would have to carry an `AppetiteSource`, and the only source that needs a
tool is the replan review, which brings its own.
"""

from __future__ import annotations

import json
from datetime import datetime

from loregarden.models.domain import (
    AppetiteSource,
    AppetiteState,
    AppetiteView,
    BaselinePiece,
    BaselinePreview,
    BaselineView,
    InitiativeAppetiteVersion,
    InitiativeBaseline,
    WorkItemType,
)
from loregarden.services.cycle_accounting import initiative_cycles
from loregarden.services.initiative_coverage import initiative_coverage
from loregarden.services.initiative_service import load_initiative
from sqlmodel import Session, col, desc, select

#: An appetite of zero is not an appetite. It reads on screen exactly like
#: having none and makes every initiative instantly over it; `piece_model`
#: already establishes this bound for estimate ranges.
MIN_APPETITE_CYCLES = 1

#: The largest value `appetite_cycles` can store: SQLite's signed 64-bit
#: INTEGER maximum. The bound is the column's, not a policy — a larger value is
#: an `OverflowError` out of the driver, which reaches the caller as an
#: unhandled 500 on a request the server could have refused in words. A product
#: ceiling, if anyone ever wants one, is a different constant with its own
#: reason, so that a reader cannot mistake taste for storage.
MAX_APPETITE_CYCLES = 2**63 - 1

#: The one source a frozen appetite accepts. `lg-scope-control-2855` passes it.
_UNFREEZES = AppetiteSource.REPLAN_REVIEW


def _appetite_rows(session: Session, initiative_id: str) -> list[InitiativeAppetiteVersion]:
    return list(
        session.exec(
            select(InitiativeAppetiteVersion)
            .where(InitiativeAppetiteVersion.initiative_id == initiative_id)
            .order_by(col(InitiativeAppetiteVersion.version))
        ).all()
    )


def current_appetite(session: Session, initiative_id: str) -> InitiativeAppetiteVersion | None:
    """The appetite in force: the highest version. None when none is set."""
    return session.exec(
        select(InitiativeAppetiteVersion)
        .where(InitiativeAppetiteVersion.initiative_id == initiative_id)
        .order_by(desc(col(InitiativeAppetiteVersion.version)))
    ).first()


def original_appetite(session: Session, initiative_id: str) -> InitiativeAppetiteVersion | None:
    """Version 1 — the number the circuit breaker measures growth against."""
    return session.exec(
        select(InitiativeAppetiteVersion).where(
            InitiativeAppetiteVersion.initiative_id == initiative_id,
            InitiativeAppetiteVersion.version == 1,
        )
    ).first()


def latest_baseline(session: Session, initiative_id: str) -> InitiativeBaseline | None:
    return session.exec(
        select(InitiativeBaseline)
        .where(InitiativeBaseline.initiative_id == initiative_id)
        .order_by(desc(col(InitiativeBaseline.version)))
    ).first()


def _first_baseline_at(session: Session, initiative_id: str) -> datetime | None:
    """When a baseline first froze this appetite, which is what `frozen_at` reads."""
    row = session.exec(
        select(InitiativeBaseline)
        .where(InitiativeBaseline.initiative_id == initiative_id)
        .order_by(col(InitiativeBaseline.version))
    ).first()
    return row.created_at if row is not None else None


def set_appetite(
    session: Session,
    initiative_id: str,
    *,
    cycles: int,
    source: AppetiteSource,
    note: str = "",
    created_by: str = "",
) -> InitiativeAppetiteVersion:
    """Append an appetite version. Never updates the current row in place.

    An implementation that kept the newest row and overwrote it would satisfy
    every "current appetite" read and make "the original stays readable"
    silently false — which is the one thing the circuit breaker needs.
    """
    initiative = load_initiative(session, initiative_id)
    refuse_appetite_out_of_range(cycles)
    if latest_baseline(session, initiative.id) is not None and source is not _UNFREEZES:
        raise ValueError(
            "This appetite was frozen when the blueprint was accepted. "
            "Changing it now needs a replan review."
        )
    rows = _appetite_rows(session, initiative.id)
    row = InitiativeAppetiteVersion(
        initiative_id=initiative.id,
        version=(rows[-1].version + 1) if rows else 1,
        appetite_cycles=cycles,
        source=source,
        note=note,
        created_by=created_by,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def _snapshot(session: Session, initiative_id: str) -> list[BaselinePiece]:
    """One `BaselinePiece` per piece `initiative_coverage` covers, ordered by id.

    Members' subtrees included: a member keeps its own parent, so a walk down
    ``parent_ticket_id`` from the initiative would snapshot a smaller scope
    than the one growth is later measured against.
    """
    covered = [
        ticket
        for ticket in initiative_coverage(session, initiative_id).tickets()
        if ticket.id != initiative_id
    ]
    return sorted(
        (
            BaselinePiece(
                ticket_id=ticket.id,
                kind=ticket.kind,
                estimate_low_cycles=ticket.estimate_low_cycles,
                estimate_high_cycles=ticket.estimate_high_cycles,
                is_conceptual=ticket.is_conceptual,
            )
            for ticket in covered
        ),
        key=lambda piece: piece.ticket_id,
    )


def _compare(pieces: list[BaselinePiece], appetite_cycles: int) -> BaselinePreview:
    """Sum the pieces' estimates against the appetite, or report Unknown.

    A conceptual piece with no estimate is an unestimated piece. Exempting it —
    it legitimately has none, which is why it is conceptual — would quietly
    turn a partial sum back into a total.
    """
    unestimated = sum(
        1
        for piece in pieces
        if piece.estimate_low_cycles is None or piece.estimate_high_cycles is None
    )
    comparable = unestimated == 0
    low = sum(piece.estimate_low_cycles or 0 for piece in pieces) if comparable else None
    high = sum(piece.estimate_high_cycles or 0 for piece in pieces) if comparable else None
    return BaselinePreview(
        piece_count=len(pieces),
        estimate_low_total=low,
        estimate_high_total=high,
        unestimated_pieces=unestimated,
        comparable=comparable,
        # The LOW bound alone, and only when comparable. Flagging on a partial
        # sum that happens to clear the appetite is a confident claim built on
        # a total the server does not have.
        exceeds_appetite=comparable and low is not None and low > appetite_cycles,
    )


def _baseline_view(
    row: InitiativeBaseline, appetite_cycles: int, covered_ids: set[str]
) -> BaselineView:
    pieces = row.pieces()
    comparison = _compare(pieces, appetite_cycles)
    baselined = {piece.ticket_id for piece in pieces}
    return BaselineView(
        **comparison.model_dump(),
        version=row.version,
        accepted_at=row.created_at,
        # Pieces the baseline does not name, counted that way rather than as
        # `len(coverage) - piece_count`: a baselined piece later removed makes
        # that difference negative, and "-1 pieces added" answers nothing.
        pieces_added_since=len(covered_ids - baselined),
    )


def accept_blueprint(session: Session, initiative_id: str) -> BaselineView:
    """Freeze the appetite and snapshot the scope it was accepted at.

    Returns the comparison, which the dialog and the band both render and
    neither recomputes.
    """
    initiative = load_initiative(session, initiative_id)
    appetite = current_appetite(session, initiative.id)
    if appetite is None:
        raise ValueError(
            "This initiative has no appetite, so a baseline would freeze nothing and "
            "compare to nothing. Set an appetite first."
        )
    pieces = _snapshot(session, initiative.id)
    if not pieces:
        raise ValueError(
            "This initiative covers no pieces. A baseline of nothing reads afterwards as "
            "'no growth' forever, however much work is added."
        )
    previous = latest_baseline(session, initiative.id)
    row = InitiativeBaseline(
        initiative_id=initiative.id,
        version=(previous.version + 1) if previous is not None else 1,
        # The version accepted, not whichever is newest later: a replan appends
        # above it and the comparison recorded here was against this number.
        appetite_version=appetite.version,
        pieces_json=json.dumps([piece.model_dump(mode="json") for piece in pieces]),
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return _baseline_view(row, appetite.appetite_cycles, {piece.ticket_id for piece in pieces})


def appetite_state(session: Session, initiative_id: str) -> AppetiteState:
    """Everything the Appetite band, the plan payload and the MCP tool render.

    A read: it appends no version and no baseline, and two calls agree. Every
    comparison comes from here, so there is never a second source of truth for
    "is this inside the appetite".
    """
    initiative = load_initiative(session, initiative_id)
    current = current_appetite(session, initiative.id)
    spent = initiative_cycles(session, initiative.id)
    if current is None:
        # Null, not an appetite of 0: the band's empty state has to be
        # reachable, and all seven live initiatives are in exactly this state.
        return AppetiteState(
            appetite=None, cycles_spent=spent.cycles, baseline=None, baseline_preview=None
        )

    original = original_appetite(session, initiative.id) or current
    covered_ids = {
        ticket.id
        for ticket in initiative_coverage(session, initiative.id).tickets()
        if ticket.id != initiative.id
    }
    row = latest_baseline(session, initiative.id)
    pieces = _snapshot(session, initiative.id)
    return AppetiteState(
        appetite=AppetiteView(
            cycles=current.appetite_cycles,
            version=current.version,
            original_cycles=original.appetite_cycles,
            original_version=original.version,
            source=current.source,
            note=current.note,
            frozen_at=_first_baseline_at(session, initiative.id),
        ),
        cycles_spent=spent.cycles,
        baseline=(
            None if row is None else _baseline_view(row, current.appetite_cycles, covered_ids)
        ),
        # Nothing to preview for an initiative with no pieces: acceptance is
        # refused for one, so the dialog must not offer a sentence about
        # snapshotting nothing.
        baseline_preview=(_compare(pieces, current.appetite_cycles) if pieces else None),
    )


def refuse_appetite_out_of_range(cycles: int | None) -> None:
    """Refuse an appetite outside the range the column accepts, in words.

    Both ends, and both callers: `set_appetite` on its own, and ticket creation
    *before* anything is filed. The second is why this is a function rather
    than two lines inside `set_appetite` — raising once the row exists leaves an
    initiative the caller was told it did not create, and burns an
    `InitiativeNumberPool` number, a high-water mark no later create reuses.

    Refusing rather than clamping: the appetite is the number the whole
    blueprint is shaped to, so quietly substituting `MIN_APPETITE_CYCLES` would
    give an initiative an appetite nobody chose and nothing would contradict it.
    """
    if cycles is None:
        return
    if cycles < MIN_APPETITE_CYCLES:
        raise ValueError(
            f"An appetite is {MIN_APPETITE_CYCLES} cycle or more; got {cycles}. "
            "Zero reads as no appetite at all."
        )
    if cycles > MAX_APPETITE_CYCLES:
        raise ValueError(
            f"An appetite of {cycles} cycles is larger than the "
            f"{MAX_APPETITE_CYCLES} this column can store."
        )


def refuse_appetite_on_non_initiative(work_item_type: WorkItemType, cycles: int | None) -> None:
    """Refuse an `appetite_cycles` on anything but an initiative, before it is filed.

    Checked before the ticket is created, not after: a 400 raised once the row
    exists leaves a ticket behind that the caller was told failed. A type that
    silently swallowed the field would be worse — the caller would believe it
    set an appetite, and nothing would ever contradict it.
    """
    if cycles is None:
        return
    if work_item_type is not WorkItemType.INITIATIVE:
        raise ValueError(
            f"Only an initiative carries an appetite; work_item_type is {work_item_type.value}."
        )


def appetite_for_new_initiative(session: Session, initiative_id: str, cycles: int | None) -> None:
    """The `appetite_cycles` passthrough on ticket creation (D7).

    How "an initiative carries its appetite from the moment it is established"
    is reachable for an agent without an MCP write tool — the appetite is the
    input the blueprint is shaped to, so there must be a way to set one in the
    same call that establishes the initiative.
    """
    if cycles is None:
        return
    set_appetite(
        session,
        initiative_id,
        cycles=cycles,
        source=AppetiteSource.ESTABLISHED,
        created_by="establish",
    )


__all__ = [
    "MAX_APPETITE_CYCLES",
    "MIN_APPETITE_CYCLES",
    "accept_blueprint",
    "appetite_for_new_initiative",
    "appetite_state",
    "refuse_appetite_on_non_initiative",
    "refuse_appetite_out_of_range",
    "current_appetite",
    "latest_baseline",
    "original_appetite",
    "set_appetite",
]
