"""What a piece of work is for, chosen independently of its depth.

Its own module rather than ``enums.py``, which sits at the size cap. ``work_item_type``
says how deep a ticket sits; ``kind`` says what the work does.
"""

from __future__ import annotations

from enum import StrEnum

from loregarden.models.domain.work_item_types import WorkItemType


class WorkKind(StrEnum):
    BUILD = "build"
    FIX = "fix"
    INVESTIGATE = "investigate"
    SCAFFOLD = "scaffold"
    RENOVATE = "renovate"


def kind_for_type(work_item_type: WorkItemType) -> WorkKind:
    """The kind a ticket of this type starts with; the rule the migration backfilled by."""
    return WorkKind.FIX if work_item_type is WorkItemType.BUG else WorkKind.BUILD
