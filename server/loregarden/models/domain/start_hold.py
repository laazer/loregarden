"""Why a leaf will not be dispatched, and the one control that clears it.

**Runnable** is derived, never stored (design 2.1): a leaf is runnable iff it is
not conceptual and its loaded acceptance criteria are non-empty. Identified
prerequisites are the dependency edges, and an empty edge set counts as
identified. Nobody marks a piece runnable; `services.runnable_readiness` derives
the hold on read.

A hold is **a refusal plus a history record**. It never sets
`TicketState.BLOCKED`, never becomes a `BlockKind`, never a `WaitingOnRef` — a
piece that will not run says why on the board and in autopilot instead of
silently never being picked. The codes are their own vocabulary for exactly that
reason: a `BlockKind` member spelled `no_criteria` would make the hold reachable
from the blocked filters and the approval inbox, which is the outcome this
replaces.

`StartWorkOutcome` is the other half. Start-now used to answer
`dict[str, str]`, collapsing every refusal to "refused — see the autopilot log":
the reason was built server-side and thrown away before the operator saw it.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlmodel import SQLModel


class StartHoldCode(StrEnum):
    """Which condition failed. Ordered as rendered: conceptual, then no_criteria."""

    #: The piece is still an unknown region; resolving it is the recorded moment.
    CONCEPTUAL = "conceptual"
    #: It cannot say what done means, so no stage can judge it.
    NO_CRITERIA = "no_criteria"


class StartHoldClearAction(StrEnum):
    """The single control offered for a hold; resolve_conceptual wins when both codes hold.

    One per hold, not one per code: both codes on one piece are cleared by
    resolving it (a resolution requires criteria anyway), so offering the
    criteria editor as well would advertise the same write twice.
    """

    RESOLVE_CONCEPTUAL = "resolve_conceptual"
    ADD_CRITERIA = "add_criteria"


class StartHold(SQLModel):
    """A not-runnable leaf's refusal: its codes, a reason each, one clear action."""

    #: Held codes in render order; never empty — "no hold" is `None`, not `[]`.
    codes: list[StartHoldCode]
    #: One short sentence per held code, and none for a code that did not fire.
    reasons: dict[StartHoldCode, str]
    clear_action: StartHoldClearAction


class StartWorkStatus(StrEnum):
    """What a Start-now ask did to one named ticket."""

    QUEUED = "queued"
    #: A driver refused it. `StartWorkOutcome.start_hold` is set when the
    #: refusal is a start hold, and null when it is anything else.
    REFUSED = "refused"
    NOT_READY = "not_ready"
    NOT_IN_PLAN = "not_in_plan"


class StartWorkOutcome(SQLModel):
    """One ticket's answer from `start_ready_work`, carrying the reason intact."""

    status: StartWorkStatus
    #: One sentence for the operator; the status alone does not name the cause.
    detail: str = ""
    #: Set only for a start-hold refusal, so the board can tell "this control
    #: clears it" from "nothing here clears it" (a prerequisite still running).
    start_hold: StartHold | None = None


def _named_id(value: str) -> str:
    """A reference id that names something, refusing the blank that names nothing."""
    if not value.strip():
        return ""
    return value.strip()


class ValidationTicketRef(BaseModel):
    """Evidence that the approach was tried: a ticket that is done."""

    #: Extras forbidden: a payload naming both ids is a shape nobody meant,
    #: and ignoring the stray one would record the wrong evidence silently.
    model_config = ConfigDict(extra="forbid")

    kind: Literal["ticket"] = "ticket"
    #: A UUID or an external id — both resolve (`services.tickets.ticket_ids`).
    ticket_id: str = Field(min_length=1)

    @field_validator("ticket_id")
    @classmethod
    def _names_a_ticket(cls, value: str) -> str:
        named = _named_id(value)
        if not named:
            raise ValueError("validation reference ticket_id names no ticket")
        return named


class ValidationArtifactRef(BaseModel):
    """Evidence that the approach was built: an artifact on the piece itself."""

    #: Extras forbidden: a payload naming both ids is a shape nobody meant,
    #: and ignoring the stray one would record the wrong evidence silently.
    model_config = ConfigDict(extra="forbid")

    kind: Literal["artifact"] = "artifact"
    artifact_id: str = Field(min_length=1)

    @field_validator("artifact_id")
    @classmethod
    def _names_an_artifact(cls, value: str) -> str:
        named = _named_id(value)
        if not named:
            raise ValueError("validation reference artifact_id names no artifact")
        return named


#: What a piece points at to show its approach was tried or built, not only
#: reasoned (Shape Up, "Show Progress"). Discriminated on `kind`: any other
#: shape is refused on clear, and empty means unset.
ValidationReference = Annotated[
    ValidationTicketRef | ValidationArtifactRef, Field(discriminator="kind")
]

#: Explicit, unlike most of this package: the module imports pydantic's `Field`,
#: and a star-export of it would shadow sqlmodel's for every consumer.
__all__ = [
    "StartHold",
    "StartHoldClearAction",
    "StartHoldCode",
    "StartWorkOutcome",
    "StartWorkStatus",
    "ValidationArtifactRef",
    "ValidationReference",
    "ValidationTicketRef",
]
