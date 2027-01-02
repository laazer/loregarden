"""Acceptance criteria storage — the one place a ``list[str]`` becomes stored JSON.

Ticket creation and operator edits both route through here. They used to strip and
serialize independently, which is how PATCH ended up unable to write criteria at
all: with no shared seam, the update path simply never grew one.

Kept below the services so ``orchestration`` and ``ticket_service`` can both
reach it — ``ticket_service`` already imports ``orchestration``, so anything either
of them shares has to sit below both. The one service import is
``ticket_growth_guard``, which is pure scalars and sits below this module in turn:
the cap predicates and the refusal wording are shared with the description cap so
a reword cannot drift between the two.
"""

import json
from collections.abc import Iterable
from enum import StrEnum
from typing import Literal

from loregarden.core.json_payload import as_list
from loregarden.models.domain.work_item_types import WorkItemType
from loregarden.services.tickets.ticket_growth_guard import (
    SizeCapError,
    agent_refusal,
    operator_refusal,
    would_grow_past,
)
from pydantic import TypeAdapter

#: How incoming criteria combine with what the ticket already stores.
CriteriaMode = Literal["replace", "append"]

CRITERIA_MODES: tuple[str, ...] = ("replace", "append")

#: The most criteria a ticket may grow to. Past it, the work is a second ticket: a
#: list this long stops being checkable by one reviewer in one pass. Lists already
#: longer (78 tickets when the cap landed, 2026-10-21) stay editable, because the
#: guard refuses growth, not size.
MAX_ACCEPTANCE_CRITERIA = 12

#: The longest a criterion may be written. The count cap alone moved growth into
#: the criteria: average length went from 217 characters (2026-07) to 476
#: (2026-10, the month the count cap landed), and a spec stage at the cap
#: "settled" new scope by sharpening criteria in place. Measured 2026-12-17: the
#: 90th percentile of the 4,862 criteria written before the count cap was 637
#: characters. A criterion is one behaviour a test can pin; its detail belongs in
#: the spec's artifact. Criteria already longer stay as they are, unedited.
MAX_CRITERION_CHARS = 600


#: Only this module writes ``checked_criteria_json``, so anything else is a bug worth raising.
_CRITERIA_LIST = TypeAdapter(list[str])


def normalize_criteria(criteria: Iterable[str] | None) -> list[str]:
    """Strip each criterion and drop the ones that were only whitespace."""
    return [line.strip() for line in (criteria or []) if line.strip()]


#: Types whose work is their children's, so they are finished when those are and
#: may be created before anyone can say more.
_CONTAINER_TYPES = frozenset({WorkItemType.MILESTONE, WorkItemType.INITIATIVE})


class CriteriaOwed(StrEnum):
    """Why a new ticket may be created without a criterion: who writes it, and when.

    Only a service that files tickets by rule names one; no request can. Until the
    criterion is written the ticket is held from starting (`runnable_readiness`).
    """

    OPERATOR_ACCEPTS_FIRST = "operator_accepts_first"
    """A chat feature loop proposes the first criteria and the operator accepts them."""
    CHILDREN_CARRY_IT = "children_carry_it"
    """A feature that only groups findings; each child is filed with its own."""
    GITHUB_ISSUE = "github_issue"
    """An imported issue: whoever opened it did not write criteria, and none can be inferred."""


class MissingCriteriaError(ValueError):
    """A new work ticket was given no acceptance criterion."""


def missing_criteria_reason(
    work_item_type: WorkItemType, criteria: Iterable[str] | None, *, is_conceptual: bool = False
) -> str:
    """Why a new ticket of this type needs a criterion and has none; "" when it does not.

    A conceptual ticket is an unknown region: it owes criteria when it is resolved
    (`conceptual_transitions`), not when it is filed.
    """
    if work_item_type in _CONTAINER_TYPES or is_conceptual or normalize_criteria(criteria):
        return ""
    return (
        f"A new {work_item_type.value} needs at least one acceptance criterion: one "
        "behaviour that shows it is done. Without one nothing will start it"
    )


def require_criteria(
    work_item_type: WorkItemType, criteria: Iterable[str] | None, *, is_conceptual: bool = False
) -> None:
    """Refuse a new work ticket nobody could tell was done.

    Agents filed what they found in passing with no criteria, and nothing said so:
    130 of the 515 bugs filed in December 2026 had none, every one held from
    starting, and nobody was asked to write one.
    """
    reason = missing_criteria_reason(work_item_type, criteria, is_conceptual=is_conceptual)
    if reason:
        raise MissingCriteriaError(f"{reason}. Nothing was created.")


class CriterionLengthError(SizeCapError):
    """A write would store a new or edited criterion past :data:`MAX_CRITERION_CHARS`."""

    error_code = "criterion_length_cap"


def guard_criterion_length(before: Iterable[str] | None, after: Iterable[str] | None) -> None:
    """Refuse a write that stores a criterion longer than the cap, unless it was stored already.

    Only criteria not already stored verbatim are checked, so a ticket holding a
    long criterion from before the cap keeps it and may edit the others; editing
    the long one means writing it under the cap.
    """
    stored = set(normalize_criteria(before))
    long = [
        c for c in normalize_criteria(after) if c not in stored and len(c) > MAX_CRITERION_CHARS
    ]
    if not long:
        return
    worst = max(len(c) for c in long)
    raise CriterionLengthError(
        f"A criterion holds at most {MAX_CRITERION_CHARS} characters; this write has "
        f"{len(long)} longer (the longest {worst}), beginning {long[0][:80]!r}. Write each "
        "as one behaviour a test can pin. Put the detail (cases, wording, numbers, the "
        "census) in the spec or design artifact and point the criterion at it, or split a "
        "criterion that holds two behaviours into two.",
        cap=MAX_CRITERION_CHARS,
        before=0,
        after=worst,
        operator_message=(
            f"A criterion can be at most {MAX_CRITERION_CHARS} characters; one here is "
            f"{worst}. Shorten it or split it in two. Nothing was saved and your draft is "
            "still here."
        ),
    )


class AcceptanceCriteriaCapError(SizeCapError):
    """A write would grow a ticket's criteria past :data:`MAX_ACCEPTANCE_CRITERIA`."""

    error_code = "acceptance_criteria_cap"


def guard_criteria_growth(before: Iterable[str] | None, after: Iterable[str] | None) -> None:
    """Refuse a write that grows a criteria list past the cap, or writes a criterion too long.

    Every writer calls this with the list it found and the list it is about to
    store, so a list already over the cap may be edited or shortened, never grown.

    Both sides are normalized first, so the counts are of the list that would be
    *stored*: a 14-row request holding 12 criteria has not grown the ticket, and
    the count in a refusal is one the caller can recognize in what it sent. The
    client counts the same normalized list, so the two cannot disagree at a
    blank row.
    """
    guard_criterion_length(before, after)
    before_count = len(normalize_criteria(before))
    after_count = len(normalize_criteria(after))
    if not would_grow_past(before_count, after_count, MAX_ACCEPTANCE_CRITERIA):
        return
    raise AcceptanceCriteriaCapError(
        agent_refusal(
            what="acceptance criteria list",
            cap_text=f"{MAX_ACCEPTANCE_CRITERIA} criteria",
            before_text=str(before_count),
            after_text=str(after_count),
            instead="adding a criterion or rewriting the ones there",
        ),
        cap=MAX_ACCEPTANCE_CRITERIA,
        before=before_count,
        after=after_count,
        operator_message=operator_refusal(
            subject="This ticket",
            after_text=f"hold {after_count} acceptance criteria",
            cap_text=str(MAX_ACCEPTANCE_CRITERIA),
            remedy="Remove a criterion",
        ),
    )


def load_criteria(raw: str | None) -> list[str]:
    """Read a ticket's stored ``acceptance_criteria_json``.

    Tolerates the empty/NULL column that predates the field having a default, and
    a whitespace-only one, which `json.loads` raises on. Blank is unambiguously
    "no criteria"; anything else that will not parse still raises, because that
    is a corrupt value and not an absent one.
    """
    if not raw or not raw.strip():
        return []
    parsed = as_list(json.loads(raw))
    return normalize_criteria(parsed) if parsed is not None else []


def serialize_criteria(criteria: Iterable[str] | None) -> str:
    """Normalize and encode criteria for ``Ticket.acceptance_criteria_json``."""
    return json.dumps(normalize_criteria(criteria))


def load_checked(raw: str | None, criteria: Iterable[str]) -> list[str]:
    """Read ``checked_criteria_json``, keeping only criteria the ticket still has.

    Checks are stored by criterion text, not position, so reordering the list
    keeps them and rewording a criterion clears its check — it is a new claim.
    """
    if not raw:
        return []
    stored = set(normalize_criteria(_CRITERIA_LIST.validate_json(raw)))
    return [criterion for criterion in criteria if criterion in stored]


def serialize_checked(checked: Iterable[str] | None, criteria: Iterable[str]) -> str:
    """Encode the checked criteria, dropping any the ticket does not have."""
    wanted = set(normalize_criteria(checked))
    return json.dumps(list(dict.fromkeys(c for c in criteria if c in wanted)))


def merge_criteria(
    existing: Iterable[str] | None,
    incoming: Iterable[str] | None,
    mode: CriteriaMode = "replace",
) -> list[str]:
    """Combine stored criteria with incoming ones under ``mode``.

    ``append`` skips criteria already present verbatim. Stages in this control
    plane re-run — a gate autofix retry is routine — and an append that ran twice
    would otherwise leave the ticket with each criterion listed twice.
    """
    incoming_norm = normalize_criteria(incoming)
    if mode == "replace":
        return incoming_norm

    merged = normalize_criteria(existing)
    seen = set(merged)
    for criterion in incoming_norm:
        if criterion not in seen:
            merged.append(criterion)
            seen.add(criterion)
    return merged
