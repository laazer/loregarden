"""The gates the repo actually runs, and the drift between them and the catalog.

Read from the two lists that decide what runs, never retyped: the dispatcher's
own `--list` (`workspace-gates.sh`, the nine every workspace runs) and the
pre-commit `checks` group in `lefthook.yml` (this repository's 26 jobs). The
directive's negative list grew out of date once already — the dispatcher list
gained two rows in the seventeen days between this ticket's two plans — which is
why this is a check and not a convention.

Two failures this module refuses to produce:

- **"no gates" and "could not read the gates" are different outputs.**
  `organization_gate_service.list_gates` raises `GateListError` on purpose, and
  nothing here converts it to `[]`. A drift check comparing the catalog against
  an empty inventory reports green: a gate that examined nothing and exited 0.
- **An empty inventory is loud.** `catalog_drift` reports every catalog row as
  unmatched when the inventory is empty, rather than returning the symmetric
  difference of a set with nothing.

The one degradation is deliberate and reported: an unparseable `lefthook.yml`
keeps the dispatcher half and records a note, because losing the nine gates too
would turn one unreadable file into "no gate asserts anything".
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from loregarden.services.organization_gate_service import GateListError, list_gates
from loregarden.services.review_directive.catalog import GATE_COVERAGE, GateOrigin

logger = logging.getLogger(__name__)

LEFTHOOK = "lefthook.yml"

#: The group whose jobs are gates. `format-staged` is a sibling of this group,
#: not a member: it rewrites the tree rather than grading it.
_CHECKS_GROUP = "checks"


class GateInventoryError(RuntimeError):
    """The inventory could not be read, which is not the same as empty."""


@dataclass(frozen=True)
class GateInventory:
    """What the repo runs: dispatcher checkers, and this repo's own job names."""

    dispatcher: tuple[str, ...]
    jobs: tuple[str, ...]
    #: What could not be read, in words. Empty when both halves parsed.
    notes: tuple[str, ...] = field(default_factory=tuple)

    def keys(self) -> frozenset[str]:
        return frozenset(self.dispatcher) | frozenset(self.jobs)


def lefthook_check_jobs(text: str) -> tuple[str, ...]:
    """The pre-commit `checks` group's job names, in file order.

    Raises `yaml.YAMLError` for an unreadable document; an empty tuple means the
    document parsed and named no such group, which `gate_inventory` reports.
    """
    document = yaml.safe_load(text) or {}
    for job in (document.get("pre-commit") or {}).get("jobs") or []:
        if job.get("name") != _CHECKS_GROUP:
            continue
        return tuple(
            str(member["name"])
            for member in (job.get("group") or {}).get("jobs") or []
            if member.get("name")
        )
    return ()


def gate_inventory(repo_root: Path) -> GateInventory:
    """Both gate lists for the checkout at `repo_root`.

    The dispatcher half comes from the dispatcher this code ships with — the
    same script every workspace runs — so it does not depend on `repo_root`. A
    failure there propagates: see the module docstring.
    """
    try:
        dispatcher = tuple(list_gates())
    except (GateListError, OSError) as exc:
        raise GateInventoryError(f"could not list the dispatcher's gates: {exc}") from exc

    path = Path(repo_root) / LEFTHOOK
    notes: list[str] = []
    jobs: tuple[str, ...] = ()
    try:
        jobs = lefthook_check_jobs(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError, AttributeError, TypeError) as exc:
        # Not silence: the note travels with the inventory, the drift check
        # renders it, and the dispatcher half is kept so one unreadable file
        # cannot read as "no gate asserts anything".
        notes.append(
            f"{LEFTHOOK} could not be read ({exc.__class__.__name__}); its jobs are absent"
        )
        logger.warning("review directive: %s could not be parsed: %s", path, exc)
    else:
        if not jobs:
            notes.append(f"{LEFTHOOK} parsed and named no pre-commit {_CHECKS_GROUP!r} jobs")
    return GateInventory(dispatcher=dispatcher, jobs=jobs, notes=tuple(notes))


def catalog_drift(repo_root: Path, *, inventory: GateInventory | None = None) -> list[str]:
    """Both directions of drift between the catalog and the gates the repo runs.

    A gate with no catalog row means the directive is telling reviewers an old
    list. A catalog row naming no gate is worse: the directive goes on silencing
    a lane on behalf of a gate that no longer runs.
    """
    live = (inventory if inventory is not None else gate_inventory(repo_root)).keys()
    declared = {row.gate_key for row in GATE_COVERAGE}
    drift = [
        f"gate with no catalog row: {key} — add a row saying what it covers, "
        f"what it does not, and which lanes it takes out of scope"
        for key in sorted(live - declared)
    ]
    drift += [
        f"catalog row naming no gate the repo runs: {key} — delete the row, or "
        f"restore the gate it speaks for"
        for key in sorted(declared - live)
    ]
    return drift


def origins_for_workspace(slug: str) -> frozenset[GateOrigin]:
    """Which gate origins apply to `slug`: every workspace runs the dispatcher."""
    origins = {GateOrigin.DISPATCHER}
    # The origin IS the workspace whose own jobs it names, so the member is the
    # comparison rather than a literal beside it (`GateOrigin` is a `StrEnum`).
    if slug == GateOrigin.LOREGARDEN:
        origins.add(GateOrigin.LOREGARDEN)
    return frozenset(origins)


__all__ = [
    "GateInventory",
    "GateInventoryError",
    "catalog_drift",
    "gate_inventory",
    "lefthook_check_jobs",
    "origins_for_workspace",
]
