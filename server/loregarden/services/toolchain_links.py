"""The dependencies loregarden puts in a worktree, and telling its old links from a ticket's work.

A ticket tree gets its own copy-on-write clone of each of the repository's
installed `node_modules` (`client/node_modules` in loregarden), made only where
git ignores that directory, so git never lists it (`copy_on_write` says why a
clone and not a link). Trees cut before 2026-12-19 got a symlink instead, and
`link_ignored_toolchains` replaces one when it next prepares the tree. Until
then the old link is told from the ticket's work as below.

A repository that ignores `client/node_modules/` ignores a directory and not a
symlink, so git lists such a link as an untracked file. Every reader of "what is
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

from loregarden.services.copy_on_write import clone_tree
from loregarden.services.git.git_subprocess import run_git
from pydantic import BaseModel, ConfigDict, ValidationError

logger = logging.getLogger(__name__)

#: The gitignored build output a gate needs and git never puts in a worktree: a
#: project's installed node dependencies. Cloned from the parent checkout rather
#: than installed: `npm ci` per ticket costs minutes, a stage run's sandbox has no
#: network to run it in, and a worktree of the same repo wants the same
#: dependencies by definition.
_DEPENDENCY_DIR = "node_modules"
_MANIFEST = "package.json"

#: A tracked template beside which a project keeps its ignored, local `.env`
#: (loremaker's `.env.tmpl` and `client/.env.tmpl`). The `.env` holds this
#: machine's settings and secrets, so a tree links the parent's one file rather
#: than copying it: nothing secret is duplicated, and a ticket's agent and gates
#: read the same configuration the checkout runs with.
_ENV_TEMPLATES = (".env.tmpl", ".env.template", ".env.example", ".env.sample")
_ENV_FILE = ".env"

#: Every manifest-like file a tree's provisioning asks about, listed in ONE
#: `git ls-files`: node projects (`package.json`), `.env` templates, and the
#: Python manifests `worktree_environment` installs from. One listing serves all
#: three, so provisioning a tree costs the single call `dependency_dirs` always
#: cost; three separate listings broke the per-stage git ceiling
#: (`test_stage_git_snapshot`).
_PYTHON_MANIFESTS = ("pyproject.toml", "uv.lock", "poetry.lock", ".python-version")
#: Read by `worktree_environment`: a tree whose lockfile differs from the
#: parent's needs its own install, not the parent's clone.
NODE_LOCK = "package-lock.json"
#: npm writes this into `node_modules` as the last step of an install, so a
#: directory without it is an install that never finished. An interrupted
#: `npm ci` left `client/node_modules` empty, it passed as installed, and the
#: suite's "Cannot find module .../.bin/jest" was recorded as the tests failing
#: (lg-build-verification-2758).
NPM_INSTALL_RECORD = ".package-lock.json"
#: A virtualenv's own marker, written when it is made; `uv sync` and poetry's
#: in-project env both make one.
VENV_RECORD = "pyvenv.cfg"
_TRACKED_NAMES = (_MANIFEST, NODE_LOCK, *_ENV_TEMPLATES, *_PYTHON_MANIFESTS)

#: That listing, by the commit the tree's HEAD names. Every read of a ticket tree
#: asks which of its paths are loregarden's links, and every stage hands a tree
#: out, so it must not cost a git call each time. The index is no key: each
#: stage's snapshot rewrites it. One entry per tree: its last answer replaces
#: its earlier ones. A manifest staged but not committed is therefore listed
#: from the commit that carries it, not before.
_MANIFESTS_BY_TREE: dict[str, tuple[str, tuple[str, ...]]] = {}


class ManifestListingFailed(RuntimeError):
    """git could not list a tree's tracked manifests, so nothing about them is known."""


def tracked_manifests(tree: Path) -> tuple[str, ...]:
    """``tree``'s tracked manifests (`_TRACKED_NAMES`), relative to it, outside ``node_modules``.

    Raises `ManifestListingFailed` when git cannot answer: "could not tell" must
    not read as "there are none".
    """
    head = _head_commit(tree)
    cached = _MANIFESTS_BY_TREE.get(str(tree))
    if head and cached is not None and cached[0] == head:
        return cached[1]
    specs = [spec for name in _TRACKED_NAMES for spec in (name, f":(glob)**/{name}")]
    done = run_git(
        ["ls-files", "-z", "--", *specs],
        cwd=str(tree),
        check=False,
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        raise ManifestListingFailed(
            f"git ls-files failed in {tree}: {(done.stderr or '').strip()[:400]}"
        )
    listed = tuple(
        sorted(
            path
            for path in done.stdout.split("\0")
            if path and _DEPENDENCY_DIR not in Path(path).parts
        )
    )
    if head:
        _MANIFESTS_BY_TREE[str(tree)] = (head, listed)
    return listed


def _named(tree: Path, names: tuple[str, ...], what: str) -> list[str] | None:
    try:
        listed = tracked_manifests(tree)
    except ManifestListingFailed as exc:
        logger.warning("%s; its %s are neither linked nor told from its work", exc, what)
        return None
    return [path for path in listed if Path(path).name in names]


def dependency_dirs(tree: Path) -> list[str]:
    """Where ``tree``'s node projects keep their dependencies, relative to it.

    A project is a directory with a tracked ``package.json``: ``client/`` in
    loregarden, ``asset_generation/web/frontend/`` in blobert. Tracked, because
    an untracked scratch project is not something the tree's gates run. A git
    that cannot answer names no project, with a warning, so the gate it would
    have served reports for itself.
    """
    manifests = _named(tree, (_MANIFEST,), "node dependencies")
    if manifests is None:
        return []
    return sorted(str(Path(manifest).parent / _DEPENDENCY_DIR) for manifest in manifests)


def env_files(tree: Path) -> list[str]:
    """Where ``tree``'s projects keep a local ``.env``, relative to it: beside a tracked template.

    A git that cannot answer names none, with a warning, so whatever needed the
    file reports for itself.
    """
    templates = _named(tree, _ENV_TEMPLATES, ".env files")
    if templates is None:
        return []
    return sorted({str(Path(template).parent / _ENV_FILE) for template in templates})


def git_dir(tree: Path) -> Path | None:
    """``tree``'s own git directory, read from its ``.git`` without asking git; None if unreadable."""
    try:
        dot_git = tree / ".git"
        if not dot_git.is_file():
            return dot_git if dot_git.is_dir() else None
        named = Path(dot_git.read_text(encoding="utf-8").strip().removeprefix("gitdir: "))
    except OSError:  # silent-ok: None is the answer, and every caller logs what it then skips
        return None
    return named if named.is_absolute() else tree / named


def _head_commit(tree: Path) -> str:
    """The commit ``tree``'s HEAD names, read from its git files; "" when it cannot be read.

    "" only costs the cache: the caller asks git, which answers for itself.
    """
    gitdir = git_dir(tree)
    if gitdir is None:
        return ""
    try:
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
    """Give a fresh worktree the parent checkout's installed dependencies.

    Without this the client gate runs `npx oxlint` in a tree with no
    node_modules, npx tries to fetch it over the network on every gate, and the
    300s budget expires — which the orchestrator handed to the stage's own agent
    as a code failure, re-running a stage that had already passed. Every ticket
    hit it, every transition. Only loregarden's own `client/` was provided at
    first, so blobert's `asset_generation/web/frontend` gate refused every
    commit in a ticket tree, where no agent could run `npm ci` to fix it.

    Each `node_modules` is the tree's own clone (`copy_on_write`); an old link
    to the parent's is replaced by one. Each project's ignored local ``.env``
    (see `_ENV_TEMPLATES`) is still linked: one file nobody installs over, and
    a loremaker tree reads the settings its checkout runs with.

    Best-effort: a project the parent has not installed, a copy that cannot be
    made, or a directory the ticket already has leave the gate to report for
    itself. An installed directory that is empty, or one git would not ignore,
    is warned about rather than copied.
    """
    _clone_dependencies(repo_path, worktree_path)
    for relative in env_files(worktree_path):
        source = repo_path / relative
        if source.is_file() and _ignored_in(repo_path, relative):
            _link(source, worktree_path / relative, relative, worktree_path)


def _clone_dependencies(repo_path: Path, worktree_path: Path) -> None:
    wanted = _to_clone(repo_path, worktree_path)
    if not wanted:
        return
    # git will not answer for a path through a symlink, so an old link is taken
    # away first and put back wherever no copy replaces it.
    for _, _, target, old_link in wanted:
        if old_link:
            target.unlink()
    ignored = _ignored_dirs(worktree_path, [relative for relative, *_ in wanted])
    for relative, source, target, old_link in wanted:
        if relative in ignored and _cloned(source, target, relative, worktree_path):
            continue
        if relative not in ignored:
            logger.warning(
                "%s is not ignored by git in worktree %s, so a copy would be committed as "
                "the ticket's work; it is not provided",
                relative,
                worktree_path,
            )
        if old_link:
            _link(source, target, relative, worktree_path)


def _to_clone(repo_path: Path, worktree_path: Path) -> list[tuple[str, Path, Path, bool]]:
    """Each project the tree lacks (or has only loregarden's old link for) that a copy serves."""
    wanted: list[tuple[str, Path, Path, bool]] = []
    for relative in dependency_dirs(worktree_path):
        source = repo_path / relative
        target = worktree_path / relative
        old_link = os.path.islink(target) and _points_at(target, source)
        if os.path.lexists(target) and not old_link:
            continue
        project = Path(relative).parent
        if parent_install_serves(project, repo_path, worktree_path):
            wanted.append((relative, source, target, old_link))
        elif not (worktree_path / project / NODE_LOCK).is_file() and source.is_dir():
            # A locked project is installed from its own lockfile and checked
            # afterwards (`worktree_environment`); an unlocked one has nothing
            # else to say it is short.
            logger.warning(
                "%s is empty in the parent checkout, so worktree %s gets no copy of it and "
                "whatever needs it will fail; install it there (`npm ci` in %s)",
                relative,
                worktree_path,
                source.parent,
            )
    return wanted


class _NpmLock(BaseModel):
    model_config = ConfigDict(extra="ignore")

    packages: dict[str, object] | None = None


def lock_declares_packages(lock: Path) -> bool:
    """False only for an npm lockfile listing no package but the project itself.

    npm installs nothing for one, not even an empty `node_modules`, so a check
    that wanted the directory reported a missing install that was never owed.
    A lockfile that cannot be read is taken to declare packages, so the check
    after installing reports whatever is short.
    """
    try:
        parsed = _NpmLock.model_validate_json(lock.read_bytes())
    except (OSError, ValidationError):
        # silent-ok: "declares packages" is the strict answer; the install and
        # the completeness check after it report the unreadable lockfile.
        return True
    return parsed.packages is None or any(name for name in parsed.packages)


def node_install_complete(project_dir: Path) -> bool:
    """Whether ``project_dir``'s ``node_modules`` holds an install that finished.

    With npm's lockfile that is npm's own record of finishing; a non-empty
    directory is not, because an interrupted install leaves one. Without it the
    installer may be yarn or pnpm, which keep other records, so anything
    installed is the most this can tell.
    """
    modules = project_dir / _DEPENDENCY_DIR
    if (project_dir / NODE_LOCK).is_file():
        return (modules / NPM_INSTALL_RECORD).is_file()
    return modules.is_dir() and any(os.scandir(modules))


def parent_install_serves(project: Path, repo_path: Path, tree: Path) -> bool:
    """Whether a copy of the parent's ``project/node_modules`` is the tree's install.

    Only where the parent installed something, from the lockfile the tree has at
    the same path. A lockfile the ticket changed, added or moved, or one the
    parent never installed, is installed from the tree's own instead
    (lor-extract-lore-36 changed one, lor-what-new-60 moved one). A project with
    no lockfile has nothing to compare, so the parent's install is what it gets.
    """
    if not node_install_complete(repo_path / project):
        return False
    ours = tree / project / NODE_LOCK
    if not ours.is_file():
        return True
    theirs = repo_path / project / NODE_LOCK
    try:
        return theirs.is_file() and ours.read_bytes() == theirs.read_bytes()
    except OSError:
        logger.warning(
            "Could not compare %s with the parent's; installing from it to be sure",
            ours,
            exc_info=True,
        )
        return False


def _cloned(source: Path, target: Path, relative: str, worktree_path: Path) -> bool:
    try:
        clone_tree(source, target)
    except OSError:
        logger.warning(
            "Could not copy %s into worktree %s; whatever needs it will report unavailable",
            relative,
            worktree_path,
            exc_info=True,
        )
        return False
    return True


def _ignored_dirs(tree: Path, relatives: list[str]) -> frozenset[str]:
    """Which of ``relatives`` git ignores in ``tree`` as directories, in one call.

    Asked with a trailing slash, so a ``node_modules/`` rule matches a directory
    the tree does not have yet. A git that cannot answer ignores nothing, so
    nothing is copied where it could be committed.
    """
    done = run_git(
        ["check-ignore", "-z", "--stdin"],
        cwd=str(tree),
        input="".join(f"{relative}/\0" for relative in relatives),
        check=False,
        capture_output=True,
        text=True,
    )
    # 0 some ignored, 1 none; anything else is git failing.
    if done.returncode > 1:
        logger.warning(
            "git check-ignore failed in %s; no dependencies are copied into it: %s",
            tree,
            (done.stderr or "").strip()[:400],
        )
        return frozenset()
    return frozenset(path.rstrip("/") for path in done.stdout.split("\0") if path)


def _link(source: Path, target: Path, relative: str, worktree_path: Path) -> None:
    if os.path.lexists(target):
        return
    try:
        target.symlink_to(source, target_is_directory=source.is_dir())
    except OSError:
        logger.warning(
            "Could not link %s into worktree %s; whatever needs it will report unavailable",
            relative,
            worktree_path,
            exc_info=True,
        )


def _ignored_in(repo_path: Path, relative: str) -> bool:
    """Whether the parent ignores ``relative``: a tracked or merely untracked `.env` is not ours to link."""
    done = run_git(
        ["check-ignore", "-q", "--", relative],
        cwd=str(repo_path),
        check=False,
        capture_output=True,
        text=True,
    )
    # 0 ignored, 1 not ignored; anything else is git failing, which links nothing.
    if done.returncode > 1:
        logger.warning(
            "git check-ignore failed in %s for %s; it is not linked into the tree: %s",
            repo_path,
            relative,
            (done.stderr or "").strip()[:400],
        )
    return done.returncode == 0


def own_toolchain_links(tree: Path) -> frozenset[str]:
    """The untracked paths in ``tree`` that are loregarden's own dependency links.

    Costs no git call in a tree without a link once its projects are known. A git that cannot answer
    discounts nothing, so the link is reported as before: "could not tell" must
    not read as "not the ticket's".
    """
    # The `.env` links are not counted: one is made only where the parent
    # ignores the file, and the tree shares those rules, so git never lists it.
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
