"""How a document reaches a stage prompt: its per-item delivery policy.

A document's policy is data stored beside its body, in the same `content_json`
(`content['delivery']`), so it is versioned with the document and needs no
table of its own. Three fields:

- `critical` — the document stays in force for the whole run, and the prompt
  tells the agent to re-read it after a context compaction removed it.
- `frequency` — whether it rides only the fresh stage prompt, or is restated in
  every resumed turn's message too.
- `mode` — whether the prompt carries its whole body, a pointer to it (title,
  summary, artifact id), or nothing.

The defaults reproduce the pointer index every document had before a policy
existed, so a row written before this module reads exactly as it rendered.
"""

from __future__ import annotations

import logging
from enum import StrEnum
from typing import Any, TypeVar

from pydantic import BaseModel, ConfigDict, StrictBool, ValidationError

logger = logging.getLogger(__name__)

_E = TypeVar("_E", bound=StrEnum)


class DeliveryFrequency(StrEnum):
    FIRST_TURN_ONLY = "first_turn_only"
    EVERY_TURN = "every_turn"


class DeliveryMode(StrEnum):
    INLINE = "inline"
    POINTER = "pointer"
    OMIT = "omit"


class DocumentDelivery(BaseModel):
    """One document's delivery policy; the defaults are a plain pointer."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    critical: StrictBool = False
    frequency: DeliveryFrequency = DeliveryFrequency.FIRST_TURN_ONLY
    mode: DeliveryMode = DeliveryMode.POINTER

    def stored(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    def over(self, base: DocumentDelivery) -> DocumentDelivery:  # noqa: ARG002 - a whole policy replaces its base
        """A whole policy names every field, so nothing of *base* survives."""
        return self


class DeliveryPatch(BaseModel):
    """The fields a writer named; each one left `None` keeps the previous value."""

    model_config = ConfigDict(frozen=True)

    critical: StrictBool | None = None
    frequency: DeliveryFrequency | None = None
    mode: DeliveryMode | None = None

    def over(self, base: DocumentDelivery) -> DocumentDelivery:
        return base.model_copy(update=self.model_dump(exclude_none=True))


def allowed_values(enum: type[StrEnum]) -> str:
    return ", ".join(member.value for member in enum)


def parse_enum(enum: type[_E], value: str, *, field: str) -> _E:
    """*value* as a member of *enum*, or a `ValueError` naming every allowed value."""
    try:
        return enum(value)
    except ValueError as exc:
        raise ValueError(
            f"{field} {value!r} is not one of the allowed values: {allowed_values(enum)}."
        ) from exc


def delivery_of(content: dict[str, Any], *, artifact_id: str = "") -> DocumentDelivery:
    """The policy stored in a document's *content*, or the defaults.

    A row with no `delivery` key predates policies and reads as the defaults
    quietly. A stored value that does not parse also reads as the defaults —
    the document still reaches the prompt as a pointer — but is logged, naming
    the row, because an operator who wrote `critical` and gets a pointer must be
    able to find which row lost it.
    """
    raw = content.get("delivery")
    if raw is None:
        return DocumentDelivery()
    try:
        return DocumentDelivery.model_validate(raw)
    except ValidationError as exc:
        logger.warning(
            "Document %s stores a delivery policy that does not parse (%r); it reads as "
            "the default %s: %s",
            artifact_id or "(unknown artifact)",
            raw,
            DocumentDelivery().stored(),
            exc.errors(include_url=False),
        )
        return DocumentDelivery()
