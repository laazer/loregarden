"""A copy-on-write clone of a directory: a tree's own copy that shares the source's blocks.

A ticket tree's ``node_modules`` used to be a symlink to the parent checkout's.
`npm ci` deletes ``node_modules`` before it installs, and run through that link
it deleted the parent's: checked 2026-12-19 with npm 10, the parent emptied and
the link removed. Every tree cut afterwards was linked to the empty directory,
so the gate that needed it crashed in every ticket of the workspace until a
person reinstalled it (lore-eden's nightly canary, 2026-12-19; loregarden's own
``client/node_modules``, emptied for about 7 hours on 2026-12-14). Anything may
run `npm ci` in a tree: an agent repairing a gate, a repository's bootstrap
script, loregarden's own ``sync-deps.sh`` on a merge that moves the lockfile.

A clone gives each tree its own directory at almost no cost. On APFS one
``clonefile(2)`` call copies loregarden's ``client/node_modules`` (487 MB, 32,000
files) in 0.6 s and shares every block until a file changes; relative symlinks
(``.bin/*``) are copied as links. Elsewhere ``cp --reflink=auto`` clones where
the filesystem can and copies where it cannot.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

#: errno values that mean "this filesystem cannot clone", not "this clone failed":
#: a full copy still gives the tree its own directory.
_CANNOT_CLONE = frozenset({errno.ENOTSUP, errno.EXDEV, errno.EOPNOTSUPP})


def clone_tree(source: Path, target: Path) -> None:
    """Copy the directory ``source`` to ``target``, which must not exist, sharing blocks.

    Raises OSError when no copy was made; a partial copy is removed first. A
    ``target`` that is already there raises ``FileExistsError`` and is left
    alone: it is not this call's partial copy. Something else made it, such as
    the background ``npm ci`` of ``.claude/hooks/worktree_bootstrap.sh``, which
    a clone racing it once half deleted (2026-12-19).
    """
    if os.path.lexists(target):
        raise FileExistsError(errno.EEXIST, f"{target} already exists; not cloning over it")
    try:
        if sys.platform == "darwin":
            _clonefile_or_copy(source, target)
        else:
            _cp_reflink(source, target)
    except FileExistsError:
        # Made between the check above and the clone, by someone else: theirs, not a partial copy.
        raise
    except OSError:
        _remove_partial(target)
        raise


def _clonefile_or_copy(source: Path, target: Path) -> None:
    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    clonefile = libc.clonefile
    clonefile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
    clonefile.restype = ctypes.c_int
    if clonefile(os.fsencode(source), os.fsencode(target), 0) == 0:
        return
    code = ctypes.get_errno()
    if code not in _CANNOT_CLONE:
        raise OSError(code, f"clonefile {source} -> {target}: {os.strerror(code)}")
    logger.warning(
        "%s cannot be cloned to %s (%s); copying it in full instead, which is slower "
        "and uses its full size on disk",
        source,
        target,
        os.strerror(code),
    )
    shutil.copytree(source, target, symlinks=True)


def _cp_reflink(source: Path, target: Path) -> None:
    done = subprocess.run(
        ["cp", "-a", "--reflink=auto", str(source), str(target)],
        check=False,
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        raise OSError(f"cp --reflink {source} -> {target}: {(done.stderr or '').strip()[:400]}")


def _remove_partial(target: Path) -> None:
    if not os.path.lexists(target):
        return
    try:
        shutil.rmtree(target)
    except OSError:
        logger.warning("Could not remove the partial copy at %s", target, exc_info=True)
