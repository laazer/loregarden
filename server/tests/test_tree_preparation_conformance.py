"""No tree is cut and run in without `tree_preparation`, and nothing else prepares one.

Each kind of thing missing from a fresh tree (`node_modules`, a `.venv`) was
fixed only where it was met, and each new tree-cutting site re-learned it: the
push checkout, the review checkout and the integration-merge checkout prepared
nothing, and the gate dry run only half. These two tests generate the space
instead of listing the sites a reviewer remembered:

- every module that runs `git worktree add` prepares the tree through
  `tree_preparation`, or is exempt here with the reason it needs nothing;
- no module but `tree_preparation` calls the two steps it consolidates, so a
  site cannot grow its own partial copy of them again.
"""

from __future__ import annotations

import re
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "loregarden"

#: `"worktree", "add"` as an argv, however the call spells the rest of it.
_CUTS_A_TREE = re.compile(r"""["']worktree["']\s*,\s*["']add["']""")
_PREPARES = re.compile(r"\b(prepare_tree|throwaway_tree)\(")
_STEPS = re.compile(r"\b(link_ignored_toolchains|provision_worktree)\(")

#: Modules that cut a tree and must not prepare it, with the reason.
EXEMPT = {
    "services/change_pr.py": (
        "runs a scripted edit in another repository and commits the whole tree with "
        "`git add -A`; anything installed into it would be swept into the pull request"
    ),
    "cli/main_build.py": (
        "loregarden's own build of origin/main, run only through scripts/loregarden-cli.sh, "
        "whose `uv run` installs its environment itself"
    ),
}

#: The module that owns the steps, and the two that define them.
_OWNERS = {
    "services/tree_preparation.py",
    "services/toolchain_links.py",
    "services/worktree_environment.py",
}


def _sources() -> dict[str, str]:
    return {
        path.relative_to(PACKAGE).as_posix(): path.read_text(encoding="utf-8")
        for path in PACKAGE.rglob("*.py")
    }


def test_every_module_that_cuts_a_tree_prepares_it_or_says_why_not():
    sources = _sources()
    cutters = {name for name, text in sources.items() if _CUTS_A_TREE.search(text)}

    # Control: the scan finds the sites it exists to watch. An empty result
    # (a regex that stopped matching) would make the assertion below vacuous.
    assert {"services/tree_preparation.py", "services/worktree_service.py"} <= cutters
    assert len(cutters) >= 5, cutters

    unprepared = sorted(
        name
        for name in cutters - EXEMPT.keys() - {"services/tree_preparation.py"}
        if not _PREPARES.search(sources[name])
    )
    assert not unprepared, (
        f"{unprepared} cut a worktree and never prepare it: call "
        "tree_preparation.prepare_tree (a tree you keep) or use throwaway_tree (one you "
        "remove), or add the module to EXEMPT with the reason it runs nothing that needs "
        "dependencies or environments"
    )
    stale = sorted(EXEMPT.keys() - cutters)
    assert not stale, f"{stale} no longer cut a tree; take them out of EXEMPT"


def test_only_tree_preparation_runs_the_steps_it_consolidates():
    callers = sorted(
        name for name, text in _sources().items() if name not in _OWNERS and _STEPS.search(text)
    )
    assert not callers, (
        f"{callers} call link_ignored_toolchains or provision_worktree directly; call "
        "tree_preparation.prepare_tree instead, so every tree is prepared one way"
    )
