"""Everything a land verification's verdict depends on besides the two tips.

A refusal used to stand "until a tip moves" (`landing_refused`), as if the
tips were the whole input. They are not. The suite runs in a tree loregarden
prepared, with commands the workspace configured, against a fix-coverage text
the database holds, using tools on this machine. Change any of those and the
same tips can answer differently, but no ref moves, so the refusal stood:

- lg-carry-product-831: the fix-coverage record was corrected, and the
  refusal stood until a timestamp check was added for that one input;
- lor-what-new-60: the landing tree had no `node_modules` for a moved
  project. loregarden#1567 fixed how trees are prepared, lore-eden's stored
  setup was rewritten, and the refusal stood through both, until an empty
  commit moved the branch.

So a refusal records a digest of every input (`inputs_digest`), and stands
only while the inputs read now give the same digest. The inputs, each one a
named part so a person can see which one moved (`InputParts`):

- ``commands``: the configured verify commands and the capacity footprint
  they run under;
- ``fix_coverage``: the text the fix-coverage proof checks;
- ``setup``: the workspace's stored worktree setup steps;
- ``code``: the source of the loregarden modules that prepare the tree and
  build the command's environment (`ENVIRONMENT_MODULES`), read once per
  process because that is the code this process runs;
- ``parent``: what a tree copies from the primary checkout: each tracked
  lockfile there and the install that answers it, and each linked `.env`;
- ``tools``: the executables the steps and commands reach on PATH, by
  resolved path, size and modification time.

The whole package is not hashed: its import closure is every module, so every
loregarden merge would clear every refusal and the suite would rerun on tips it
had refused, which is what the guard exists to stop (2284).
`tests/test_land_verify_inputs.py` holds `ENVIRONMENT_MODULES` to its own
imports, so a module that starts shaping the tree is either listed or stated not
to.

A part that cannot be read is recorded as unreadable with a fresh nonce,
logged: a digest that cannot be computed must never match the one before it,
or a refusal would stand on inputs nobody read.
"""

from __future__ import annotations

import functools
import hashlib
import importlib.util
import json
import logging
import os
import shutil
import uuid
from collections.abc import Sequence
from pathlib import Path

from loregarden.models.domain import Workspace
from loregarden.services.git.native_git import git_binary
from loregarden.services.npm_install import NODE_LOCK, NPM_INSTALL_RECORD
from loregarden.services.toolchain_links import (
    ManifestListingFailed,
    env_files,
    tracked_manifests,
)

logger = logging.getLogger(__name__)

#: The modules whose code decides what the verified tree holds and what
#: environment its commands run in.
ENVIRONMENT_MODULES: tuple[str, ...] = (
    "loregarden.services.land_verification",
    "loregarden.services.command_never_started",
    "loregarden.services.tree_preparation",
    "loregarden.services.npm_install",
    "loregarden.services.toolchain_links",
    "loregarden.services.worktree_environment",
    "loregarden.services.copy_on_write",
    "loregarden.services.fix_coverage_proof",
    "loregarden.services.git.git_subprocess",
    "loregarden.services.git.native_git",
    "loregarden.services.capacity.capacity_environment",
    "loregarden.agents.cli_invocation",
    "loregarden.mcp.caller",
)

#: What the preparation steps and the usual verify commands run, found on PATH.
TOOLS: tuple[str, ...] = ("bash", "git", "node", "npm", "npx", "python3", "uv", "poetry")

#: npm's record of what an install holds, written into every `node_modules`.
_NODE_MODULES = "node_modules"

InputParts = dict[str, str]


def _digest(*chunks: bytes) -> str:
    hashed = hashlib.sha256()
    for chunk in chunks:
        hashed.update(len(chunk).to_bytes(8, "big"))
        hashed.update(chunk)
    return hashed.hexdigest()


def _text_digest(*texts: str) -> str:
    return _digest(*(text.encode() for text in texts))


def _unreadable(part: str, why: str) -> str:
    logger.warning(
        "land verification input %r could not be read (%s); a refusal recorded against it "
        "will not stand, so the landing may run again",
        part,
        why,
    )
    return f"unreadable:{uuid.uuid4().hex}"


def verification_inputs(
    workspace: Workspace,
    repo_root: Path,
    *,
    commands: Sequence[str],
    footprint: str,
    coverage_body: str,
) -> InputParts:
    """Each named input, digested. ``inputs_digest`` folds them into the one compared."""
    return {
        "commands": _text_digest(json.dumps({"commands": list(commands), "footprint": footprint})),
        "fix_coverage": _text_digest(coverage_body),
        "setup": _text_digest(workspace.worktree_setup_json or "[]"),
        "code": environment_code(),
        "parent": _parent_installs(repo_root),
        "tools": _tools(),
    }


def inputs_digest(parts: InputParts) -> str:
    return _text_digest(json.dumps(parts, sort_keys=True))


@functools.cache
def environment_code() -> str:
    """The digest of `ENVIRONMENT_MODULES`' source, as this process loaded it."""
    chunks: list[bytes] = []
    for name in ENVIRONMENT_MODULES:
        spec = importlib.util.find_spec(name)
        origin = spec.origin if spec is not None else None
        if origin is None:
            return _unreadable("code", f"module {name} has no source file")
        try:
            chunks.extend((name.encode(), Path(origin).read_bytes()))
        except OSError as exc:
            return _unreadable("code", f"{origin}: {exc}")
    return _digest(*chunks)


def _parent_installs(repo_root: Path) -> str:
    """What a tree copies from the primary checkout, read without cutting one."""
    try:
        manifests = tracked_manifests(repo_root)
    except ManifestListingFailed as exc:
        return _unreadable("parent", str(exc))
    chunks: list[bytes] = []
    for lock in sorted(path for path in manifests if Path(path).name == NODE_LOCK):
        project = repo_root / Path(lock).parent
        installed = project / _NODE_MODULES / NPM_INSTALL_RECORD
        chunks.extend((lock.encode(), _file_state(project / NODE_LOCK)))
        chunks.extend((f"{lock}:installed".encode(), _file_state(installed)))
    try:
        linked = env_files(repo_root)
    except ManifestListingFailed as exc:
        return _unreadable("parent", str(exc))
    for relative in sorted(linked):
        chunks.extend((relative.encode(), _file_state(repo_root / relative)))
    return _digest(*chunks)


def _file_state(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except FileNotFoundError:  # silent-ok: an absent file is part of the state, recorded as absence
        return b"\0absent"
    except OSError as exc:
        return _unreadable("parent", f"{path}: {exc}").encode()


def _tools() -> str:
    chunks: list[str] = []
    # The git every step and command runs is `git_binary`'s choice, which can
    # differ from PATH's on Apple silicon.
    found_tools = [(name, shutil.which(name)) for name in TOOLS]
    found_tools.append(("git_binary", shutil.which(git_binary())))
    for name, found in found_tools:
        if found is None:
            chunks.append(f"{name}:absent")
            continue
        resolved = os.path.realpath(found)
        try:
            stat = os.stat(resolved)
        except OSError as exc:
            return _unreadable("tools", f"{resolved}: {exc}")
        chunks.append(f"{name}:{resolved}:{stat.st_size}:{stat.st_mtime_ns}")
    return _text_digest(*chunks)
