"""What in a handoff holds the stage that wrote it: one definition, two readers.

`stage_verdict._handoff_signals` reads the newest stored handoff after a stage
ends and holds the stage on every shortfall named here, which reruns the whole
stage. `handoff_writer.write_handoff` asks the same question of the checklist
it is about to store and refuses it, naming every shortfall, so the agent fixes
it in the turn it is still in. The verdict stays the backstop for a stage that
never calls the tool.

They used to hold two copies: the verdict held a stage on any required item
that was not `complete`, and the writer refused only a required `deferred`
one. In the fourteen days to 2026-12-11, fifteen reruns were a required
`incomplete` or `blocked` item the writer had stored without a word
(lg-intervention-guards-3260).
"""

from __future__ import annotations

import importlib.util
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from loregarden.models.domain import Ticket
from loregarden.services.handoff_feed import HandoffItemStatus
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlmodel import Session

logger = logging.getLogger(__name__)

#: The workspace's own handoff gate, which also carries its pair catalog.
GATE_MODULE_RELPATH = "ci/scripts/gates/handoff_validation_check.py"


class ShortfallKind(StrEnum):
    """Why a required item holds the stage: written but not complete, or not written."""

    INCOMPLETE = "incomplete"
    MISSING = "missing"


class RequiredItemView(BaseModel):
    """The three fields of a checklist row the requirement reads."""

    model_config = ConfigDict(extra="ignore")

    item_key: str = ""
    status: str = ""
    required: bool = True


class _CatalogItem(BaseModel):
    """One pair-catalog entry from the workspace gate module."""

    model_config = ConfigDict(extra="ignore")

    item_key: str = ""
    required: bool = True


@dataclass(frozen=True)
class HandoffShortfall:
    """One required item that holds the stage, and what clears it."""

    item_key: str
    kind: ShortfallKind
    #: The status as written; empty for a missing item.
    status: str = ""

    @property
    def signal_name(self) -> str:
        """The verdict's and the ledger's stable name for it."""
        return f"handoff:{self.item_key} {self.kind.value}"

    def what_it_needs(self) -> str:
        """The sentence an author can act on in the same turn."""
        if self.kind is ShortfallKind.MISSING:
            return (
                f"{self.item_key!r} is required for this pair and was not written: add it, "
                f"'complete' with evidence"
            )
        return (
            f"{self.item_key!r} is required and {self.status!r}: write 'complete' with "
            f"evidence if this stage did it, or 'required': false with the reason if it "
            f"belongs to a later stage. A stage that cannot finish it reports needs_rework "
            f"or blocks the ticket (loregarden_block_ticket) instead of handing off"
        )


def item_holds_stage(item: RequiredItemView) -> bool:
    """A required item holds its stage until it is complete; nothing else does."""
    return bool(item.item_key) and item.required and item.status != HandoffItemStatus.COMPLETE


def handoff_shortfalls(
    checklist: Iterable[RequiredItemView], catalog_keys: Iterable[str] | None
) -> list[HandoffShortfall]:
    """Every item that holds the stage: required and not complete, then required and absent.

    `catalog_keys` is None when no pair catalog could be read, which checks
    only what was written.
    """
    items = list(checklist)
    found = [
        HandoffShortfall(item.item_key, ShortfallKind.INCOMPLETE, item.status)
        for item in items
        if item_holds_stage(item)
    ]
    present = {item.item_key for item in items if item.item_key}
    found.extend(
        HandoffShortfall(key, ShortfallKind.MISSING)
        for key in catalog_keys or ()
        if key not in present
    )
    return found


def required_catalog_keys(
    session: Session, ticket: Ticket, from_agent: str, to_agent: str
) -> tuple[str, ...] | None:
    """Required catalog keys for this pair, or None if the catalog cannot load."""
    if not from_agent or not to_agent:
        return None
    workspace = workspace_for_ticket(session, ticket)
    if workspace is None or not workspace.repo_path:
        return None
    catalogs = load_pair_catalogs(Path(workspace.repo_path) / GATE_MODULE_RELPATH)
    if catalogs is None:
        return None
    try:
        entries = catalogs[(from_agent, to_agent)]
    except (KeyError, TypeError):
        return None
    keys: list[str] = []
    for entry in entries:
        try:
            item = _CatalogItem.model_validate(entry)
        except ValidationError:
            continue
        if item.item_key and item.required:
            keys.append(item.item_key)
    return tuple(keys)


def load_pair_catalogs(path: Path) -> Mapping[Any, Any] | None:
    """The workspace gate's `PAIR_CATALOGS`, or None when there is none to read."""
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("_loregarden_handoff_catalog", path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception:  # noqa: BLE001
        # workspace catalog is optional; unloadable means
        # skip absent-key detection (R3), not a crash of collect_signals
        logger.exception("Could not load handoff pair catalog from %s", path)
        return None
    try:
        catalogs = module.PAIR_CATALOGS
    except AttributeError:
        logger.warning("Handoff catalog module %s has no PAIR_CATALOGS", path)
        return None
    return catalogs
