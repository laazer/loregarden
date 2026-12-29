"""Which part of a repository each scoped implementer writes.

A role doc declares the boundary ("Modify only code within `/client/**`");
`runs.run_scope_settlement` holds a stage run to it when the run ends, by the
files it changed. Routing reads the same table to send work to its owner.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

# Tools whose tool_input carries a target file path to create/modify.
FILE_WRITE_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})

# Agents restricted to a subtree of the repo, keyed by agent id, valued as
# repo-root-relative directory prefixes. Agents not listed here are
# unrestricted — most roles (planner, spec, reviewers, QA, ...) legitimately
# need broad read/write access. Only agents whose own role doc declares an
# explicit directory boundary are enforced here.
AGENT_PATH_SCOPES: dict[str, tuple[str, ...]] = {
    "backend_implementer": ("server",),
    "frontend_implementer": ("client",),
}

#: Files inside one implementer's subtree that the other's work regenerates:
#: these fixtures are recorded from the server's own responses.
SHARED_PATHS: tuple[str, ...] = ("client/src/test/fixtures/prod-shape",)


def is_path_in_scope(relative_path: str, allowed_prefixes: tuple[str, ...]) -> bool:
    return any(
        relative_path == prefix or relative_path.startswith(prefix + "/")
        for prefix in allowed_prefixes
    )


def layout_has_scopes(repo_root: Path) -> bool:
    """Whether ``repo_root`` is split the way `AGENT_PATH_SCOPES` assumes.

    lore-eden keeps its code in `python/` and `ts/`: holding its implementers to
    `server/` and `client/` would judge them by directories it does not have.
    """
    return all(
        (repo_root / prefix).is_dir()
        for prefixes in AGENT_PATH_SCOPES.values()
        for prefix in prefixes
    )


def crossed_paths(agent_id: str, changed: Iterable[str]) -> dict[str, list[str]]:
    """The files in ``changed`` that belong to another scoped agent, by that agent.

    Empty for an unscoped agent. A file in no scope (`docs/`, `.github/`) belongs
    to nobody, so it is not a crossing.
    """
    if agent_id not in AGENT_PATH_SCOPES:
        return {}
    crossed: dict[str, list[str]] = {}
    for path in changed:
        if is_path_in_scope(path, SHARED_PATHS):
            continue
        for owner, prefixes in AGENT_PATH_SCOPES.items():
            if owner != agent_id and is_path_in_scope(path, prefixes):
                crossed.setdefault(owner, []).append(path)
    return crossed
