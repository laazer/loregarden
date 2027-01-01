"""What a finding must break to reopen a ticket whose code is already built.

A finding filed at review is decided before the gate, when implement, verify and
review have all passed. Amending it then runs every one of them again. In the 30
days to 2026-12-31 that was 54 of 85 scope rounds after review, and up to 83 hours
of agent time, mostly for defects no criterion covered. CLAUDE.md (*Knowing when a
ticket is done*) already says what such a defect is: its own ticket.

So a spec run may amend a built ticket only for a finding that breaks something the
ticket answers for, and it names which (`breaks`): one of the ticket's criteria,
`security`, or `regression`. Anything else stays filed. One in the ticket's own files
is raised to priority 1, as after the gate, because the ticket ships with it.

A ticket whose implementing stage is about to run is not built: a finding amended
then rides along with rework that happens anyway, and is free. An operator decides
as they like.
"""

from __future__ import annotations

from enum import Enum

from loregarden.models.domain import StageStatus, Ticket, WorkflowStageDef
from loregarden.services.acceptance_criteria import load_criteria
from loregarden.services.criterion_names import resolve_criterion


class Breaks(str, Enum):
    """What a finding may break, besides a criterion the ticket already states."""

    SECURITY = "security"
    REGRESSION = "regression"


LATE_RULE = (
    "This ticket is built: its implementing stage has passed, so an amend runs implement, "
    "verify and review again. Amend only a finding that breaks something the ticket already "
    "answers for, and say what in `breaks`: one of its criteria (its label is enough), "
    f"'{Breaks.SECURITY.value}' (this change opened a hole), or '{Breaks.REGRESSION.value}' "
    "(something that worked before this ticket no longer does). Decide any other real defect "
    "defer, even in this ticket's own files: it stays filed as its own ticket."
)


def is_built(stage_map: dict[str, StageStatus], implementing: WorkflowStageDef | None) -> bool:
    """Whether the ticket's implementing stage has passed and is not about to run again."""
    return implementing is not None and stage_map.get(implementing.key) is StageStatus.DONE


def broken_by(source: Ticket, breaks: str) -> str:
    """What a finding that may reopen ``source`` breaks, in words for the record. Raises if nothing."""
    said = breaks.strip()
    if said.lower() in {each.value for each in Breaks}:
        return said.lower()
    criteria = load_criteria(source.acceptance_criteria_json)
    named = resolve_criterion(criteria, said) if said else None
    if named is None:
        given = f"{said!r} is none of these" if said else "`breaks` was not given"
        raise ValueError(
            f"{LATE_RULE} {given}. {source.external_id}'s criteria: "
            + ("; ".join(criterion[:80] for criterion in criteria) or "none stated")
        )
    return f"criterion: {named[:200]}"
