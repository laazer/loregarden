"""The rules a piece of work's model fields must satisfy (design 2.1, stage 1).

Pure: no session, no I/O. Callers hand in the state a write would *leave*, not the
patch, because a patch that blanks one risk part on a conceptual ticket is only
wrong in the state it produces. Every refusal is a `ValueError`, which REST answers
as 400 and MCP raises as is; raise before anything is assigned, so a refused write
claims no revision.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final, TypedDict

from loregarden.models.domain import Ticket, WorkItemType, WorkKind
from loregarden.models.domain.work_kinds import kind_for_type

#: Columns a conceptual ticket must complete, and an estimate that stays a pair.
ESTIMATE_BOUNDS: Final = ("estimate_low_cycles", "estimate_high_cycles")
RISK_PARTS: Final = ("risk_cause", "risk_effect", "risk_impact")
PIECE_FIELD_NAMES: Final = (
    "kind",
    "is_conceptual",
    *ESTIMATE_BOUNDS,
    *RISK_PARTS,
    "is_integration_point",
    "is_theme",
)
#: The six fields `refuse_incomplete_piece` judges.
_JUDGED: Final = ("is_conceptual", *ESTIMATE_BOUNDS, *RISK_PARTS)

_NEW_DEFAULTS: Final[dict[str, Any]] = {
    "is_conceptual": False,
    "estimate_low_cycles": None,
    "estimate_high_cycles": None,
    "risk_cause": "",
    "risk_effect": "",
    "risk_impact": "",
    "is_integration_point": False,
    "is_theme": False,
}


class PieceFields(TypedDict, total=False):
    """The work-model fields a create may name; each omitted one takes its default."""

    kind: WorkKind | str | None
    is_conceptual: bool
    estimate_low_cycles: int | None
    estimate_high_cycles: int | None
    risk_cause: str
    risk_effect: str
    risk_impact: str
    is_integration_point: bool
    is_theme: bool


def piece_fields_of(ticket: Ticket) -> dict[str, Any]:
    """The ticket's nine work-model fields, as stored."""
    return ticket.model_dump(include=set(PIECE_FIELD_NAMES))


def parse_kind(raw: object) -> WorkKind:
    """The `WorkKind` named by ``raw``, or a refusal listing the five."""
    try:
        return WorkKind(raw)
    except ValueError as exc:
        members = ", ".join(kind.value for kind in WorkKind)
        raise ValueError(f"Unknown kind {raw!r}: must be one of {members}") from exc


def _range_refusals(low: int | None, high: int | None) -> list[str]:
    if (low is None) != (high is None):
        return ["estimate range needs both bounds (low and high) or neither"]
    if low is None or high is None:
        return []
    if low < 0 or high < 0:
        return ["estimate bounds cannot be negative"]
    if low > high:
        return [f"estimate low ({low}) is above high ({high})"]
    return []


def refuse_incomplete_piece(
    *,
    is_conceptual: bool,
    estimate_low_cycles: int | None,
    estimate_high_cycles: int | None,
    risk_cause: str,
    risk_effect: str,
    risk_impact: str,
) -> None:
    """Refuse a state with a malformed estimate, or a conceptual piece missing a part.

    A conceptual piece is an unknown region, so it must carry both estimate
    bounds and its risk record (each part non-blank after trimming). Zero is a
    bound, not a missing one.
    """
    reasons = _range_refusals(estimate_low_cycles, estimate_high_cycles)
    if is_conceptual:
        missing = [
            name
            for name, text in (
                ("risk cause", risk_cause),
                ("risk effect", risk_effect),
                ("risk impact", risk_impact),
            )
            if not text.strip()
        ]
        if estimate_low_cycles is None and estimate_high_cycles is None:
            missing.insert(0, "estimate range")
        if missing:
            reasons.append(f"A conceptual ticket is missing: {', '.join(missing)}")
    if reasons:
        raise ValueError("; ".join(reasons))


def resolve_new_piece(work_item_type: WorkItemType, fields: Mapping[str, Any]) -> dict[str, Any]:
    """The work-model column values for a new ticket, validated.

    ``kind`` defaults from the type by the rule the migration backfilled with.
    """
    unknown = sorted(set(fields) - set(PIECE_FIELD_NAMES))
    if unknown:
        raise TypeError(f"Unknown work-model fields: {', '.join(unknown)}")
    supplied = {name: value for name, value in fields.items() if value is not None}
    kind = supplied.pop("kind", None)
    piece = {
        "kind": kind_for_type(work_item_type) if kind is None else parse_kind(kind),
        **_NEW_DEFAULTS,
        **supplied,
    }
    refuse_incomplete_piece(**{name: piece[name] for name in _JUDGED})
    return piece


def resolve_piece_edit(ticket: Ticket, sent: Mapping[str, Any]) -> dict[str, Any]:
    """The nine fields the ticket would hold after an edit, refused unless they are whole.

    ``None`` means "not supplied", except for the estimate bounds, where a bound
    explicitly sent as ``None`` clears it. The caller passes only the fields that
    were sent, so an unsent bound is never mistaken for a cleared one.
    """
    edits = {
        name: value
        for name, value in sent.items()
        if name in PIECE_FIELD_NAMES and (value is not None or name in ESTIMATE_BOUNDS)
    }
    resulting = {**piece_fields_of(ticket), **edits}
    refuse_incomplete_piece(**{name: resulting[name] for name in _JUDGED})
    return resulting
