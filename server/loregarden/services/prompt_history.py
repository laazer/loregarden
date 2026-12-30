"""What each saved version of a prompt changed from the one before.

Agents and skills both save whole rows as snapshots, so a version's change is worked
out here on read, by one rule for both.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field

from loregarden.models.domain import SkillVersion, StudioAgentVersion, VersionChange


def _equal(_field: str, before: object, after: object) -> bool:
    return before == after


@dataclass(frozen=True)
class SnapshotFields:
    """Where a table's snapshot keeps its prompt, and what else in it a save can change."""

    body: str
    settings: tuple[str, ...]
    #: Whether a column means the same in both snapshots.
    same: Callable[[str, object, object], bool] = _equal


@dataclass(frozen=True)
class VersionStep:
    """One version beside what came before it."""

    row: StudioAgentVersion | SkillVersion
    snapshot: dict
    change: VersionChange
    changed_settings: list[str]
    #: None when this version was saved without its prompt.
    prompt: str | None
    #: The nearest earlier prompt that was saved.
    prompt_before: str | None
    snapshot_before: dict = field(default_factory=dict)


def version_steps(
    rows: Iterable[StudioAgentVersion | SkillVersion], fields: SnapshotFields
) -> Iterator[VersionStep]:
    """Every version with its change. `rows` come oldest first."""
    before: dict | None = None
    prompt_before: str | None = None
    for row in rows:
        snapshot = json.loads(row.snapshot_json or "{}")
        prompt = snapshot.get(fields.body)
        change, changed = VersionChange.FIRST, []
        if before is not None:
            # A column added since the last version is absent from it, not changed.
            changed = [
                name
                for name in fields.settings
                if name in snapshot
                and name in before
                and not fields.same(name, before[name], snapshot[name])
            ]
            # Only a role refresh ever saved a version without its prompt.
            prompt_changed = prompt is None or prompt.strip() != (prompt_before or "").strip()
            change = VersionChange.PROMPT if prompt_changed else VersionChange.SETTINGS
        yield VersionStep(row, snapshot, change, changed, prompt, prompt_before, before or {})
        before = snapshot
        prompt_before = prompt if prompt is not None else prompt_before
