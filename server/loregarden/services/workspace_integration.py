"""Whether a workspace carries loregarden's rules and tools, and installing them.

Two installers, each a script in this checkout that writes a marker-delimited
block into another repo and has a read-only ``--check``:

- **hooks** — `scripts/install-workspace-hooks.sh`, the organization and
  silent-failure gates in that repo's `lefthook.yml`, for commits made by hand.
- **docs** — `scripts/install-workspace-docs.sh`, the section of that repo's
  `AGENTS.md` telling its agents their ticket is in a database, not a file.

Both write a launcher (`scripts/workspace_launcher.py`) that finds loregarden on
the machine it runs on, and record the *primary* checkout in the clone's git
config. A server running from a linked worktree — a branch server, or `task
server` started in one — would otherwise leave every workspace pointing at a
directory that disappears when the branch merges.

Each script reports a line per part it looked at, ``<state>: <path> …``; that
first word is what is parsed here, and a part that needs an install outranks one
that does not. A script that refuses (no `lefthook.yml`, not a git
repository) says why on stderr, and that reason is what the page shows.

Neither block belongs in loregarden itself: its own `lefthook.yml` runs the
gates directly and its own AGENTS.md is what the docs block summarises. A
workspace that is any checkout of loregarden's repository reports
``BUILT_IN`` instead of asking to have them installed.
"""

from __future__ import annotations

import logging
import os
import secrets
import subprocess
import sys
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from loregarden.config import settings
from loregarden.models.domain import Workspace
from loregarden.models.domain.enums import utcnow
from loregarden.services.change_pr import (
    WORKTREE_PLACEHOLDER,
    ChangeRequest,
    ChangeResult,
    open_change_pr,
)
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.shared_file_lock import (
    SharedFileBusy,
    SharedFileUnavailable,
    hold_shared_file,
)
from loregarden.services.workspace_paths import resolve_workspace_root

logger = logging.getLogger(__name__)

INSTALLER_TIMEOUT_SECONDS = 60

#: How the installer scripts are told which Python to run their halves with.
INSTALLER_PYTHON_ENV = "LOREGARDEN_PYTHON"


class Installer(StrEnum):
    HOOKS = "hooks"
    DOCS = "docs"


class InstallState(StrEnum):
    #: The managed block is present and matches what this checkout would write.
    CURRENT = "current"
    MISSING = "missing"
    #: Present, but written by an older loregarden or another checkout.
    OUTDATED = "outdated"
    #: The installer cannot run here; ``detail`` says why.
    UNAVAILABLE = "unavailable"
    #: The workspace is loregarden's own repository, which carries both natively.
    BUILT_IN = "built_in"


#: The first word of an installer's report line. Ours, but printed by a script.
_REPORTED: dict[str, InstallState] = {
    "ok": InstallState.CURRENT,
    "installed": InstallState.CURRENT,
    "refreshed": InstallState.CURRENT,
    "created": InstallState.CURRENT,
    "missing": InstallState.MISSING,
    "outdated": InstallState.OUTDATED,
}

_SCRIPTS: dict[Installer, str] = {
    Installer.HOOKS: "install-workspace-hooks.sh",
    Installer.DOCS: "install-workspace-docs.sh",
}


@dataclass(frozen=True)
class InstallerStatus:
    installer: Installer
    state: InstallState
    detail: str


class InstallerError(RuntimeError):
    """An install the script refused or could not run; the message says why."""


def git_common_dir(path: Path) -> subprocess.CompletedProcess[str]:
    """Ask git for the repository's shared ``.git`` directory, from any checkout of it."""
    return run_git(
        ["rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=path,
        capture_output=True,
        text=True,
        check=False,
    )


def primary_checkout() -> Path | None:
    """The checkout the installed blocks should point at, or None outside git."""
    result = git_common_dir(settings.repo_root)
    if result.returncode != 0:
        logger.warning(
            "cannot find loregarden's primary checkout from %s: %s",
            settings.repo_root,
            result.stderr.strip(),
        )
        return None
    return Path(result.stdout.strip()).resolve().parent


_BUILT_IN_DETAIL = (
    "This is loregarden's own repository: its lefthook.yml runs these gates and its "
    "AGENTS.md is the source of this section, so there is nothing to install."
)


def is_loregarden(workspace: Workspace, checkout: Path) -> bool:
    """Whether the workspace is a checkout (primary or linked) of loregarden itself."""
    root = resolve_workspace_root(workspace)
    if not root.is_dir():
        return False
    # A workspace that is not a git repository is not loregarden; the installer
    # that runs next reports it as unavailable, with git's reason.
    result = git_common_dir(root)
    return result.returncode == 0 and Path(result.stdout.strip()).resolve().parent == checkout


def _argv(
    installer: Installer, workspace: Workspace, *, check: bool, target: str | None = None
) -> list[str]:
    """The installer from the checkout this server runs from, aimed at the
    workspace's root, or at ``target`` (a pull request's throwaway worktree).

    Not the primary checkout's copy: the scripts resolve the primary themselves
    for the paths they render, and running main's scripts from a worktree meant
    a branch's changes to them were never the ones its tests exercised.
    """
    argv = [str(settings.repo_root / "scripts" / _SCRIPTS[installer])]
    if check:
        argv.append("--check")
    if installer is Installer.DOCS:
        argv += ["--slug", workspace.slug]
    argv.append(target or str(resolve_workspace_root(workspace)))
    return argv


def _installer_env() -> dict[str, str]:
    """The ambient environment, plus the interpreter the scripts should use.

    The server's own, already resolved. Left to the scripts, bare `python3`
    goes through PATH on every call — on a machine where that is a pyenv shim,
    ~6s of version resolution per call against a 60s timeout, and an older
    Python than the one the server runs.
    """
    return {**os.environ, INSTALLER_PYTHON_ENV: sys.executable}


#: How the installers prefix stderr that informs rather than explains a refusal —
#: "pointing the workspace at the primary checkout", printed from any worktree.
_NOTE_PREFIX = "note: "


def _refusal_reason(stderr: str) -> str:
    """The first stderr line that says why, passing over the scripts' notes.

    Taking the first line outright reported the worktree note as the reason an
    installer could not run whenever the server ran from a linked worktree.
    """
    return _first_line(
        "\n".join(line for line in stderr.splitlines() if not line.startswith(_NOTE_PREFIX))
    )


def _first_line(text: str) -> str:
    return next((line for line in text.splitlines() if line.strip()), "")


def _reported_state(line: str) -> InstallState | None:
    return _REPORTED.get(line.split(":", 1)[0].split(" ", 1)[0])


def _deciding_line(stdout: str) -> str:
    """The first line reporting a part that needs an install, else the first line.

    The first line alone read "ok" for a workspace whose pre-commit block was
    current while its pre-push commands or its launcher were not.
    """
    stale = (InstallState.MISSING, InstallState.OUTDATED)
    return next(
        (line for line in stdout.splitlines() if _reported_state(line) in stale),
        _first_line(stdout),
    )


def _run(installer: Installer, workspace: Workspace, *, check: bool) -> InstallerStatus:
    checkout = primary_checkout()
    if checkout is None:
        return InstallerStatus(
            installer,
            InstallState.UNAVAILABLE,
            "loregarden is not running from a git checkout, so there is no path to install",
        )
    if is_loregarden(workspace, checkout):
        return InstallerStatus(installer, InstallState.BUILT_IN, _BUILT_IN_DETAIL)
    try:
        completed = subprocess.run(
            _argv(installer, workspace, check=check),
            env=_installer_env(),
            capture_output=True,
            text=True,
            timeout=INSTALLER_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warning("%s installer failed to run for %s: %s", installer, workspace.slug, exc)
        return InstallerStatus(installer, InstallState.UNAVAILABLE, str(exc))
    reported = _deciding_line(completed.stdout)
    state = _reported_state(reported)
    if state is None:
        detail = _refusal_reason(completed.stderr) or reported or f"exit {completed.returncode}"
        return InstallerStatus(installer, InstallState.UNAVAILABLE, detail.removeprefix("skip: "))
    return InstallerStatus(installer, state, reported)


def installer_status(workspace: Workspace, installer: Installer) -> InstallerStatus:
    """What ``--check`` says. Writes nothing."""
    return _run(installer, workspace, check=True)


TARGET_FILE: dict[Installer, str] = {
    Installer.HOOKS: "lefthook.yml",
    Installer.DOCS: "AGENTS.md",
}


def install(workspace: Workspace, installer: Installer) -> InstallerStatus:
    """Write or refresh the block, then report what ``--check`` says now."""
    target = resolve_workspace_root(workspace) / TARGET_FILE[installer]
    holder = f"workspace_integration.install:{installer.value}:{workspace.slug}"
    try:
        with hold_shared_file(target, holder=holder):
            result = _run(installer, workspace, check=False)
    except (SharedFileBusy, SharedFileUnavailable) as exc:
        raise InstallerError(str(exc)) from exc
    if result.state in (InstallState.UNAVAILABLE, InstallState.BUILT_IN):
        raise InstallerError(result.detail)
    return installer_status(workspace, installer)


#: What each installer's pull request says it is. The body is the commit body too.
_PR_COPY: dict[Installer, tuple[str, str]] = {
    Installer.HOOKS: (
        "chore: refresh loregarden's managed hook block",
        "Written by loregarden's scripts/install-workspace-hooks.sh. The block runs "
        ".lefthook/scripts/workspace-gates.sh from loregarden, which holds the gate list.",
    ),
    Installer.DOCS: (
        "docs: refresh loregarden's section of AGENTS.md",
        "Written by loregarden's scripts/install-workspace-docs.sh. It tells this repo's "
        "agents that their tickets live in loregarden's database, and which tools reach them.",
    ),
}


def pull_request(
    workspace: Workspace, installer: Installer, *, gh_token: str | None
) -> ChangeResult:
    """Write or refresh the block as a pull request, never in the workspace's checkout.

    `change_pr` cuts a throwaway worktree from the remote's default branch, runs
    the installer there, then commits, pushes and opens the PR. Pushing runs
    that repository's own hooks, so this can take minutes. Refuses only where
    nothing can be installed (loregarden itself, or no repository). "Already
    current" is not checked here: the check reads the workspace's checkout and
    the PR is cut from the default branch, which can differ, so an unchanged
    tree is `change_pr`'s NO_CHANGE answer instead.
    """
    found = installer_status(workspace, installer)
    if found.state in (InstallState.UNAVAILABLE, InstallState.BUILT_IN):
        raise InstallerError(found.detail)
    title, body = _PR_COPY[installer]
    # The suffix keeps two requests in one second (a double click, two tabs)
    # from naming the same branch, which `change_pr` refuses.
    stamp = f"{utcnow().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    return open_change_pr(
        ChangeRequest(
            repo=resolve_workspace_root(workspace),
            branch=f"loregarden/refresh-{installer.value}-{stamp}",
            title=title,
            body=body,
            command=_argv(installer, workspace, check=False, target=WORKTREE_PLACEHOLDER),
        ),
        gh_token=gh_token,
    )
