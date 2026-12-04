"""The dependency links loregarden puts in a worktree, and telling them from a ticket's work.

A ticket tree gets a symlink to each of the repository's own installed
`node_modules` (`client/node_modules` in loregarden). A
repository that ignores `client/node_modules/` ignores a directory and not a
symlink, so git lists the link as an untracked file. Every reader of "what is
dirty here" then took loregarden's link for the ticket's work: landing refused
lmkr-execution-leaves-11 over it, the stage-end commit would have committed an
absolute path into this machine, and a done ticket's tree was never removed.

Only loregarden's own link is discounted: untracked, and pointing at that same
path in the repository's main working tree. A real directory, a link anywhere
else, and a link someone committed or staged are still whatever git says they
are. That is why this is not a line in `info/exclude`, which cannot tell them
apart and which every worktree of the repository shares.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from loregarden.services.git_subprocess import run_git

logger = logging.getLogger(__name__)

#: The gitignored build output a gate needs and git never puts in a worktree: a
#: project's installed node dependencies. Linked from the parent checkout rather
#: than installed: `npm ci` per ticket costs minutes, a stage run's sandbox has no
#: network to run it in, and a worktree of the same repo wants the same
#: dependencies by definition.
_DEPENDENCY_DIR = "node_modules"
_MANIFEST = "package.json"

#: A tree's projects, by the commit its HEAD names. Every read of a ticket tree
#: asks which of its paths are loregarden's links, and every stage hands a tree
#: out, so naming the projects must not cost a git call each time. The index is
#: no key: each stage's snapshot rewrites it. One entry per tree: its last
#: answer replaces its earlier ones. A package.json staged but not committed
#: is therefore a project from the commit that carries it, not before.
_PROJECTS_BY_TREE: dict[str, tuple[str, tuple[str, ...]]] = {}


def dependency_dirs(tree: Path) -> list[str]:
    """Where ``tree``'s node projects keep their dependencies, relative to it.

    A project is a directory with a tracked ``package.json``: ``client/`` in
    loregarden, ``asset_generation/web/frontend/`` in blobert. Tracked, because
    an untracked scratch project is not something the tree's gates run. A git
    that cannot answer names no project, with a warning, so the gate it would
    have served reports for itself.
    """
    head = _head_commit(tree)
    cached = _PROJECTS_BY_TREE.get(str(tree))
    if head and cached is not None and cached[0] == head:
        return list(cached[1])
    done = run_git(
        ["ls-files", "-z", "--", _MANIFEST, f":(glob)**/{_MANIFEST}"],
        cwd=str(tree),
        check=False,
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        logger.warning(
            "git ls-files failed in %s; its node dependencies are neither linked nor "
            "told from its work: %s",
            tree,
            (done.stderr or "").strip()[:400],
        )
        return []
    projects = tuple(
        sorted(
            str(Path(manifest).parent / _DEPENDENCY_DIR)
            for manifest in done.stdout.split("\0")
            if manifest and _DEPENDENCY_DIR not in Path(manifest).parts
        )
    )
    if head:
        _PROJECTS_BY_TREE[str(tree)] = (head, projects)
    return list(projects)


def _head_commit(tree: Path) -> str:
    """The commit ``tree``'s HEAD names, read from its git files; "" when it cannot be read.

    "" only costs the cache: the caller asks git, which answers for itself.
    """
    try:
        dot_git = tree / ".git"
        gitdir = dot_git
        if dot_git.is_file():
            named = Path(dot_git.read_text(encoding="utf-8").strip().removeprefix("gitdir: "))
            gitdir = named if named.is_absolute() else tree / named
        head = (gitdir / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref: "):
            return head
        ref = head.removeprefix("ref: ")
        common = gitdir
        if (gitdir / "commondir").is_file():
            named = Path((gitdir / "commondir").read_text(encoding="utf-8").strip())
            common = named if named.is_absolute() else gitdir / named
        loose = common / ref
        if loose.is_file():
            return loose.read_text(encoding="utf-8").strip()
        for line in (common / "packed-refs").read_text(encoding="utf-8").splitlines():
            sha, _, name = line.partition(" ")
            if name == ref:
                return sha
    except OSError:  # silent-ok: an unreadable HEAD only skips the cache; git is asked instead
        return ""
    return ""


def link_ignored_toolchains(repo_path: Path, worktree_path: Path) -> None:
    """Point a fresh worktree at the parent checkout's installed dependencies.

    Without this the client gate runs `npx oxlint` in a tree with no
    node_modules, npx tries to fetch it over the network on every gate, and the
    300s budget expires — which the orchestrator handed to the stage's own agent
    as a code failure, re-running a stage that had already passed. Every ticket
    hit it, every transition. Only loregarden's own `client/` was linked at
    first, so blobert's `asset_generation/web/frontend` gate refused every
    commit in a ticket tree, where no agent could run `npm ci` to fix it.

    Best-effort: a project the parent has not installed, a link that cannot be
    made, or a directory the ticket already has are all fine and leave the gate
    to report for itself.
    """
    for relative in dependency_dirs(worktree_path):
        source = repo_path / relative
        target = worktree_path / relative
        if not source.is_dir() or os.path.lexists(target):
            continue
        try:
            target.symlink_to(source, target_is_directory=True)
        except OSError:
            logger.warning(
                "Could not link %s into worktree %s; gates needing it will report unavailable",
                relative,
                worktree_path,
                exc_info=True,
            )


def own_toolchain_links(tree: Path) -> frozenset[str]:
    """The untracked paths in ``tree`` that are loregarden's own dependency links.

    Costs no git call in a tree without a link once its projects are known. A git that cannot answer
    discounts nothing, so the link is reported as before: "could not tell" must
    not read as "not the ticket's".
    """
    linked = [path for path in dependency_dirs(tree) if os.path.islink(tree / path)]
    if not linked:
        return frozenset()
    untracked = _git_fields(
        tree, ["ls-files", "--others", "--exclude-standard", "-z", "--", *linked]
    )
    if not untracked:
        return frozenset()
    # git lists the main working tree first, from any of its worktrees.
    listed = _git_fields(tree, ["worktree", "list", "--porcelain", "-z"])
    if not listed:
        return frozenset()
    main = Path(listed[0].removeprefix("worktree "))
    return frozenset(path for path in untracked if _points_at(tree / path, main / path))


def _points_at(link: Path, source: Path) -> bool:
    """Whether ``link`` names ``source`` itself, whose own target, if any, is not followed."""
    target = link.parent / os.readlink(link)
    return target.name == source.name and target.parent.resolve() == source.parent.resolve()


def _git_fields(tree: Path, args: list[str]) -> list[str]:
    done = run_git(args, cwd=str(tree), check=False, capture_output=True, text=True)
    if done.returncode != 0:
        logger.warning(
            "git %s failed in %s; its dependency links count as untracked files: %s",
            args[0],
            tree,
            (done.stderr or "").strip()[:400],
        )
        return []
    return [field for field in done.stdout.split("\0") if field]
