"""The committed script a workspace's managed blocks call loregarden through.

The blocks are committed, and other people clone them, so they cannot name this
checkout's path. They run ``.lefthook/scripts/loregarden.sh``, a copy of
``scripts/templates/workspace-loregarden.sh``, which finds loregarden on the
machine it runs on. The copy holds only that lookup. The gates and the queue
stay in loregarden, so a change to them still needs no reinstall.

Installing also records this checkout in the clone's git config
(``loregarden.root``). It is per machine, shared by every worktree of the clone,
and never committed. With it recorded, a loregarden that later moves makes the
hooks refuse, instead of reading as a machine that never had one.

Stdlib only, like the installers that import it.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

from managed_block import RefusedError, read_lines, write_lines

LAUNCHER = ".lefthook/scripts/loregarden.sh"
CONFIG_KEY = "loregarden.root"

_TEMPLATE = Path(__file__).resolve().parent / "templates" / "workspace-loregarden.sh"

_EXECUTABLE = stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH

#: The line that makes a file at LAUNCHER ours to overwrite.
_MANAGED_LINE = "# loregarden launcher (managed)"


def launch(script: str) -> str:
    """How a managed block runs one of loregarden's scripts, from the repo's root."""
    return f"bash {LAUNCHER} {script}"


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    # A hook's GIT_DIR beats the directory, and would answer for another repository.
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
    return subprocess.run(
        ["git", *args], cwd=repo, env=env, capture_output=True, text=True, check=False
    )


def _is_current(target: Path) -> bool:
    if not target.exists() and not target.is_symlink():
        return False
    lines, _ = read_lines(target)
    if not any(line.startswith(_MANAGED_LINE) for line in lines):
        raise RefusedError(
            f"{target} exists and is not loregarden's launcher; rename it, then install again"
        )
    return lines == _TEMPLATE.read_text(encoding="utf-8").splitlines()


def _finds(repo: Path, common_dir: Path, loregarden_root: Path) -> bool:
    """Whether the launcher in this clone reaches this checkout without the environment."""
    recorded = _git(repo, "config", "--type=path", "--get", CONFIG_KEY).stdout.strip()
    root = Path(recorded) if recorded else common_dir.parent.parent / "loregarden"
    return root.resolve() == loregarden_root.resolve()


def sync_launcher(repo: Path, loregarden_root: Path, *, check: bool) -> int:
    """Write the launcher and record where loregarden is; with ``check``, only report.

    Call it before writing a block that runs the launcher, so a block never names
    a script that is not there.
    """
    target = repo / LAUNCHER
    current = _is_current(target)
    common = _git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if common.returncode != 0:
        # Only a direct call reaches this; the shell installers refuse a non-repository.
        print(f"note: {repo} is not a git repository; {CONFIG_KEY} not recorded", file=sys.stderr)
        found = True
    else:
        found = _finds(repo, Path(common.stdout.strip()), loregarden_root)

    if check:
        if not current:
            print(f"outdated: {repo} {LAUNCHER}")
        if not found:
            print(f"outdated: {repo} git config {CONFIG_KEY} does not lead to {loregarden_root}")
        return 0 if current and found else 1

    if not current:
        if _git(repo, "check-ignore", "-q", LAUNCHER).returncode == 0:
            raise RefusedError(
                f"{repo} ignores {LAUNCHER}, so its hooks would name a script nobody else "
                "gets; un-ignore it, then install again"
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        write_lines(target, _TEMPLATE.read_text(encoding="utf-8").splitlines(), "\n")
        # The hooks run it with bash, but a workspace may hold its hook scripts to
        # being executable (lore-eden's suite does).
        target.chmod(target.stat().st_mode | _EXECUTABLE)
        # stderr: the callers' stdout states what became of the block.
        print(f"note: wrote {target}", file=sys.stderr)
    if common.returncode == 0:
        recorded = _git(repo, "config", "--local", CONFIG_KEY, str(loregarden_root))
        if recorded.returncode != 0:
            raise RefusedError(
                f"could not record {CONFIG_KEY} in {repo}: {recorded.stderr.strip()}"
            )
    return 0
