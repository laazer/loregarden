"""Reading what npm installed: whether a `node_modules` is finished, and of which lockfile.

npm writes its own record of an install (`NPM_INSTALL_RECORD`) as the last step
of it, in the lockfile's format. So the record says two things: that the install
finished, and which packages at which versions it put there. `toolchain_links`
and `worktree_environment` decide from both whether a tree's dependencies are
the ones its lockfile names.
"""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import BaseModel, ConfigDict, ValidationError

#: The gitignored build output a gate needs and git never puts in a worktree: a
#: project's installed node dependencies. Cloned from the parent checkout where
#: that holds what the tree's lockfile names (`toolchain_links`), because
#: `npm ci` per ticket costs minutes; installed from the lockfile where not.
DEPENDENCY_DIR = "node_modules"
#: A tree whose lockfile the parent's install does not hold needs its own
#: install, not the parent's clone.
NODE_LOCK = "package-lock.json"
#: npm writes this into `node_modules` as the last step of an install, so a
#: directory without it is an install that never finished. An interrupted
#: `npm ci` left `client/node_modules` empty, it passed as installed, and the
#: suite's "Cannot find module .../.bin/jest" was recorded as the tests failing
#: (lg-build-verification-2758).
NPM_INSTALL_RECORD = ".package-lock.json"


class _NpmPackage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version: str = ""
    resolved: str = ""
    optional: bool = False


class _NpmLock(BaseModel):
    model_config = ConfigDict(extra="ignore")

    packages: dict[str, _NpmPackage] | None = None

    def installed(self) -> dict[str, _NpmPackage]:
        """The entries npm puts in a `node_modules`: not the project itself or its workspaces."""
        return {
            path: package
            for path, package in (self.packages or {}).items()
            if DEPENDENCY_DIR in Path(path).parts
        }


def _read_lock(lock: Path) -> _NpmLock | None:
    """``lock`` parsed; None when it cannot be read, which each caller answers for."""
    try:
        return _NpmLock.model_validate_json(lock.read_bytes())
    except (OSError, ValidationError):
        # silent-ok: None makes both callers take the strict answer, so the tree
        # installs from the lockfile, and npm names what is wrong with it.
        return None


def lock_declares_packages(lock: Path) -> bool:
    """False only for an npm lockfile listing no package but the project itself.

    npm installs nothing for one, not even an empty `node_modules`, so a check
    that wanted the directory reported a missing install that was never owed.
    A lockfile that cannot be read is taken to declare packages, so the check
    after installing reports whatever is short.
    """
    parsed = _read_lock(lock)
    return parsed is None or parsed.packages is None or any(name for name in parsed.packages)


def node_install_complete(project_dir: Path) -> bool:
    """Whether ``project_dir``'s ``node_modules`` holds an install that finished.

    With npm's lockfile that is npm's own record of finishing; a non-empty
    directory is not, because an interrupted install leaves one. Without it the
    installer may be yarn or pnpm, which keep other records, so anything
    installed is the most this can tell.
    """
    modules = project_dir / DEPENDENCY_DIR
    if (project_dir / NODE_LOCK).is_file():
        return (modules / NPM_INSTALL_RECORD).is_file()
    return modules.is_dir() and any(os.scandir(modules))


def install_matches_lock(project_dir: Path, lock: Path) -> bool:
    """Whether ``project_dir``'s finished install is the one ``lock`` names.

    Every package the lockfile names, at its version, and none it does not: a
    package the lockfile dropped would let an import of it pass here and fail
    everywhere else. npm leaves out an optional package this machine cannot run
    (another platform's binary), so an absent one of those is no difference.
    False when either file cannot be read or predates the format that lists
    packages: installing again costs minutes, a wrong yes refuses a landing.
    """
    wanted = _read_lock(lock)
    record = _read_lock(project_dir / DEPENDENCY_DIR / NPM_INSTALL_RECORD)
    if wanted is None or wanted.packages is None or record is None or record.packages is None:
        return False
    declared, held = wanted.installed(), record.installed()
    if held.keys() - declared.keys():
        return False
    return all(
        (held[path].version, held[path].resolved) == (package.version, package.resolved)
        if path in held
        else package.optional
        for path, package in declared.items()
    )
