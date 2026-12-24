"""A transition gate that rewrites the tree it judges did not pass it.

A gate command that fixes as it checks (`ruff check --fix`, a formatter, a
generator) exits 0 once its fixes are written, and the stage's commit then holds
the tree as it was before the fix, or holds a fix nobody reviewed. blobert's
`py-review` hook ran `ruff check --fix`: its lint gate passed blob-sprite-studio-185
on every transition while rewriting four files, the rewrite sat uncommitted, and
the land refused the branch on exactly those four I001 errors
(lg-milestone-that-2831).

So the gate runner fingerprints the worktree around every command and turns a
pass that changed an existing file into a FAILED result naming the files, which
the gate autofix commits, or the stage's agent reviews and leaves in the tree
for the stage's own commit. Only files that already
existed are judged: a tracked file, or an untracked one present before the
command. A new untracked file is a report or a cache a gate wrote, and flagging
it would block every workspace whose gates leave output behind.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path

from loregarden.services.git.git_subprocess import run_git
from loregarden.services.own_tree_files import excluding_own_files

logger = logging.getLogger(__name__)

#: `git status --porcelain=v1` marks an untracked path with this XY code.
_UNTRACKED = "??"
#: A path that is gone has no content to hash; it still differs from one that is there.
_ABSENT = "absent"


@dataclass(frozen=True)
class TreeFingerprint:
    """The content of every path git reports as differing from HEAD."""

    #: path -> content hash (or `_ABSENT`)
    contents: dict[str, str]
    untracked: frozenset[str]


def fingerprint(repo_root: Path) -> TreeFingerprint | None:
    """The worktree's dirty paths and their content, or None when git cannot say.

    None is logged here: the caller keeps the gate's own verdict, which is the
    only verdict that existed before this guard, and says the guard did not run.
    """
    # Loregarden's own files in a ticket tree (the toolchain link, the handoff
    # export a gate reads) are not the gate's to judge: the runner writes them.
    status = run_git(
        [
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            *excluding_own_files(repo_root),
        ],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
    )
    if status.returncode != 0:
        logger.warning(
            "gate tree guard: git status failed in %s (%s); a gate that rewrites "
            "files will not be caught this transition",
            repo_root,
            (status.stderr or b"").decode(errors="replace").strip(),
        )
        return None
    contents: dict[str, str] = {}
    untracked: set[str] = set()
    entries = status.stdout.decode(errors="surrogateescape").split("\0")
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if len(entry) < 4:
            continue
        code, path = entry[:2], entry[3:]
        if code[0] in "RC":
            # A rename or copy carries its source as the next NUL field.
            index += 1
        if code == _UNTRACKED:
            untracked.add(path)
        contents[path] = _content_hash(repo_root / path)
    return TreeFingerprint(contents=contents, untracked=frozenset(untracked))


def rewritten(before: TreeFingerprint, after: TreeFingerprint) -> list[str]:
    """Existing files whose content the command changed, sorted.

    A path dirty only afterwards counts when it is tracked (a clean file the
    command edited); an untracked one is new output. A path dirty only before
    was put back to HEAD or deleted, which is also a change to an existing file.
    """
    changed = {
        path
        for path, digest in after.contents.items()
        if (path in before.contents and before.contents[path] != digest)
        or (path not in before.contents and path not in after.untracked)
    }
    changed |= {path for path in before.contents if path not in after.contents}
    return sorted(changed)


def _content_hash(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except IsADirectoryError:
        # A nested repository or submodule: its own status, not this one's.
        return "directory"
    except FileNotFoundError:
        return _ABSENT
    except OSError as exc:
        # Unreadable before and after reads the same, so it is no rewrite; it is
        # still said, since a file this guard cannot read is one it cannot judge.
        logger.warning("gate tree guard: cannot read %s (%s)", path, exc)
        return f"unreadable:{type(exc).__name__}"


#: How many rewritten paths the failure names before counting the rest.
_NAMED = 12


def rewrite_message(paths: list[str]) -> str:
    named = ", ".join(paths[:_NAMED])
    more = f" and {len(paths) - _NAMED} more" if len(paths) > _NAMED else ""
    return (
        f"the gate exited 0 but rewrote {len(paths)} file(s) it was judging: {named}{more}. "
        "It passed a tree that is not the one the stage will commit. Review the rewrite "
        "and leave it in the tree, where the stage's own commit takes it (do not commit "
        "it by hand), and make the gate fail when it fixes, e.g. "
        "ruff --exit-non-zero-on-fix."
    )
