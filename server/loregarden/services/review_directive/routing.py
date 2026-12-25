"""Which risk classes this diff calls for, and which AGENTS.md rows it touches.

Route, but never drop. A trigger list is a judgment call, so a class whose
triggers are too narrow has to stay visible as an index line rather than vanish
— otherwise the directive ships the basis for its own silence.

Two inputs, both already owned elsewhere and neither re-derived here:

- the changed paths, from `review_dispatch.changed_paths_outside_stage`, where
  `None` means *unknown* and `set()` means *genuinely empty*. The two are kept
  distinct the whole way through, because collapsing them is one character and
  tells a reviewer every class was filtered out when nothing was known.
- prefix matching, from `agent_scope.is_path_in_scope`; the AGENTS.md index,
  from `code_map.lookup_entries`. No second matcher and no second index.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from loregarden.services.agent_scope import is_path_in_scope
from loregarden.services.code_map import MAP_FILENAME, MapEntry, lookup_entries
from loregarden.services.review_directive.catalog import RISK_CLASSES, RiskClass, risks_for_lane

#: Roots a bare path in AGENTS.md may be written from, longest first so
#: `server/loregarden/services/x.py` is matched against `services/x.py` before
#: the bare-root fallback claims it.
_MAP_ROOTS = ("server/loregarden/", "client/src/", "server/", "client/", "")

#: How many touched paths a matched class names before it says how many more.
_SHOWN_PATHS = 3


@dataclass(frozen=True)
class RiskRouting:
    """What the diff matched, what it did not, and the map rows it touched.

    `unknown` is the `None` case carried forward rather than resolved: the
    renderer has to say so in words, because silence here reads as "this diff
    touches nothing risky", which is the opposite of what it means.
    """

    matched: tuple[RiskClass, ...]
    unmatched: tuple[RiskClass, ...]
    map_rows: tuple[MapEntry, ...]
    unknown: bool
    #: Changed paths per matched class name, sorted, so one diff renders the
    #: same block twice. A set has no order.
    touched: dict[str, tuple[str, ...]]


def _matching_paths(risk: RiskClass, changed: set[str]) -> tuple[str, ...]:
    return tuple(sorted(path for path in changed if is_path_in_scope(path, risk.triggers)))


def _specificity(risk: RiskClass, paths: tuple[str, ...]) -> int:
    """How precisely this class claims the diff: its longest matching trigger.

    A diff under `server/loregarden/db/versions` matches both the migrations
    class and the repo-wide waiver-truth class. The reviewer is told to read the
    migrations authority first, because the broad class matches every diff and
    would otherwise always be printed ahead of the one the diff called for.
    """
    return max(
        (
            len(trigger)
            for trigger in risk.triggers
            if any(is_path_in_scope(p, (trigger,)) for p in paths)
        ),
        default=0,
    )


def map_rows_for(repo_root: Path, changed: set[str]) -> tuple[MapEntry, ...]:
    """The AGENTS.md "where to look" rows whose paths the diff touches."""
    map_file = Path(repo_root) / MAP_FILENAME
    if not map_file.is_file():
        return ()
    rows: list[MapEntry] = []
    for entry in lookup_entries(map_file.read_text(encoding="utf-8")):
        prefixes = tuple(root + path for path in entry.paths for root in _MAP_ROOTS)
        if any(is_path_in_scope(path, prefixes) for path in changed):
            rows.append(entry)
    return tuple(rows)


def applicable_risks(
    changed_paths: set[str] | None, repo_root: Path, *, lane: str = ""
) -> RiskRouting:
    """Route `changed_paths` to the risk classes `lane` adjudicates.

    An unknown diff matches nothing and routes nothing: every class is listed
    unfiltered, which is what the renderer says out loud.
    """
    classes = risks_for_lane(lane) if lane else RISK_CLASSES
    if changed_paths is None:
        return RiskRouting(
            matched=(), unmatched=tuple(classes), map_rows=(), unknown=True, touched={}
        )
    touched = {risk.name: _matching_paths(risk, changed_paths) for risk in classes}
    matched = sorted(
        (risk for risk in classes if touched[risk.name]),
        key=lambda risk: (-_specificity(risk, touched[risk.name]), risk.name),
    )
    return RiskRouting(
        matched=tuple(matched),
        unmatched=tuple(risk for risk in classes if not touched[risk.name]),
        map_rows=map_rows_for(repo_root, changed_paths),
        unknown=False,
        touched={name: paths for name, paths in touched.items() if paths},
    )


def describe_touched(paths: tuple[str, ...]) -> str:
    """The paths a class matched, bounded and honest about what it left out."""
    shown = ", ".join(f"`{path}`" for path in paths[:_SHOWN_PATHS])
    if len(paths) > _SHOWN_PATHS:
        return f"{shown} (+{len(paths) - _SHOWN_PATHS} more changed paths it matches)"
    return shown


__all__ = ["RiskRouting", "applicable_risks", "describe_touched", "map_rows_for"]
